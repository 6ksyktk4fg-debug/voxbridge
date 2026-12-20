"""Orchestrateur STT -> traduction -> TTS, métriques, purge et clonage."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from . import audio as audio_tools
from .config import Settings
from .constants import (
    MODELS_IGNORING_SPEED,
    SPEED_MAX,
    SPEED_MIN,
    default_variant,
    guess_language,
)
from .db import Database, utc_before
from .providers import make_stt, make_translator, make_tts
from .providers.base import (
    ProviderError,
    ProviderNotConfigured,
    STTProvider,
    TranslateProvider,
)
from .providers.tts_elevenlabs import ElevenLabsTTS

log = logging.getLogger(__name__)

CLONE_MIN_SECONDS = 60
CLONE_MAX_SECONDS = 180
CLONE_NAME = "VoxBridge"
CLONE_DESCRIPTION = "Clone personnel VoxBridge"
CLONE_LABELS = {"language": "fr", "use_case": "personal"}


class PipelineError(Exception):
    """Erreur métier : message court destiné à l'utilisateur, code HTTP associé."""

    def __init__(
        self, message: str, status_code: int = 500, code: str = "error", job_id: str | None = None
    ):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code
        self.job_id = job_id


@dataclass
class AudioInfo:
    id: str
    duration_s: float
    path_mp3: Path
    path_ogg: Path | None
    format: str = "mp3"

    @property
    def url(self) -> str:
        return f"/api/audio/{self.id}"

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "url": self.url,
            "format": self.format,
            "duration_s": self.duration_s,
        }


@dataclass
class JobResult:
    job_id: str
    transcript: str
    detected_source_lang: str | None
    target_lang: str
    translation: str
    audio: AudioInfo | None
    timings_ms: dict[str, int]
    characters_used: int
    state: str
    voice: str = "own"
    auto_reverse: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "transcript": self.transcript,
            "detected_source_lang": self.detected_source_lang,
            "target_lang": self.target_lang,
            "translation": self.translation,
            "audio": self.audio.public() if self.audio else None,
            "timings_ms": self.timings_ms,
            "characters_used": self.characters_used,
            "state": self.state,
        }


@dataclass
class SpeedPlan:
    """Comment appliquer la vitesse : jamais les deux mécanismes à la fois sur un même effet."""

    mode: str
    value: float
    native: float | None  # voice_settings.speed envoyé à ElevenLabs
    atempo: float | None  # ralentissement FFmpeg après génération


def _ms(start: float) -> int:
    return int(round((time.perf_counter() - start) * 1000))


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, int(round(pct / 100 * len(ordered) + 0.5)) - 1))
    return float(ordered[k])


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2


class Pipeline:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        stt: STTProvider,
        translator: TranslateProvider,
        tts: ElevenLabsTTS,
    ):
        self.settings = settings
        self.db = db
        self.stt = stt
        self.translator = translator
        self.tts = tts
        self._locks: dict[str, asyncio.Lock] = {}

    # ---- voix -----------------------------------------------------------------
    async def own_voice_id(self) -> str:
        """Base en priorité (clone créé à chaud), variable d'env en valeur initiale."""
        return (await self.db.default_voice_id()) or self.settings.eleven_voice_id_own

    def auto_reverse_target(
        self, *, source_setting: str, detected: str | None, target_lang: str
    ) -> str | None:
        """Langue cible forcée quand le vocal entrant ne vient pas du propriétaire.

        Renvoie la langue du propriétaire (défaut « fr ») si le vocal est dans une autre langue
        et que la source est en détection auto ; None sinon (aucune interférence avec un
        choix explicite de l'utilisateur).
        """
        if not self.settings.auto_reverse:
            return None
        owner = (self.settings.owner_language or "fr").strip().lower() or "fr"
        if source_setting and source_setting.lower() != "auto":
            return None
        if not detected:
            return None
        if detected.lower().split("-")[0] == owner.split("-")[0]:
            return None
        if target_lang.lower().split("-")[0] == owner.split("-")[0]:
            return None
        return owner

    async def resolve_voice_id(self, voice: str) -> str:
        own = await self.own_voice_id()
        if voice == "other":
            other = self.settings.eleven_voice_id_other
            if not other:
                raise PipelineError(
                    "Voix neutre non configurée (ELEVEN_VOICE_ID_OTHER).",
                    503,
                    "voice_other_missing",
                )
            if own and other == own:
                raise PipelineError(
                    "La voix neutre ne peut pas être votre voix clonée.", 409, "voice_conflict"
                )
            return other
        if not own:
            raise PipelineError(
                "Votre voix n'est pas encore clonée. Lancez /cloner (ou l'onglet « Ma voix »).",
                409,
                "voice_own_missing",
            )
        return own

    # ---- chaîne principale ------------------------------------------------------
    async def run(
        self,
        *,
        user_id: int,
        target_lang: str,
        source_lang: str = "auto",
        audio_path: Path | None = None,
        text: str | None = None,
        voice: str = "own",
        generate_audio: bool = False,
        kind: str = "translate",
        fast: bool = False,
    ) -> JobResult:
        if (audio_path is None) == (text is None):
            raise PipelineError("Fournir exactement un audio ou un texte.", 400, "bad_input")
        job_id = str(uuid.uuid4())
        timings = {"stt": 0, "translate": 0, "tts": 0, "total": 0}
        start = time.perf_counter()
        src = source_lang or "auto"
        auto_reverse = False
        await self.db.create_job(
            job_id, user_id, kind=kind, source_lang=src, target_lang=target_lang, state="processing"
        )
        norm: Path | None = None
        try:
            if audio_path is not None:
                self.settings.tmp_dir.mkdir(parents=True, exist_ok=True)
                norm = self.settings.tmp_dir / f"{job_id}.mp3"
                await audio_tools.normalize_for_stt(audio_path, norm)
                t = time.perf_counter()
                stt_res = await self.stt.transcribe(norm, None if src == "auto" else src)
                timings["stt"] = _ms(t)
                transcript = stt_res.text
                detected = stt_res.language or (
                    src if src != "auto" else (self.settings.stt_language_hint or None)
                )
                await self.db.add_usage(
                    user_id, self.stt.name, "stt", stt_res.model, float(stt_res.duration_s or 0)
                )
                if not transcript:
                    raise PipelineError("Aucune parole détectée dans l'audio.", 422, "empty_audio")
                forced = self.auto_reverse_target(
                    source_setting=src, detected=detected, target_lang=target_lang
                )
                if forced:
                    log.info(
                        "Sens inverse automatique : vocal en %s -> %s (voix neutre)",
                        detected,
                        forced,
                    )
                    target_lang = forced
                    voice = "other"
                    auto_reverse = True
                    await self.db.update_job(job_id, target_lang=target_lang)
                prompt_source = detected or "auto"
            else:
                transcript = (text or "").strip()
                if not transcript:
                    raise PipelineError("Texte vide.", 400, "empty_text")
                # Pas de STT : heuristique locale pour l'affichage, détection laissée au LLM.
                detected = src if src != "auto" else guess_language(transcript)
                prompt_source = src

            t = time.perf_counter()
            tr = await self.translator.translate(
                transcript, prompt_source, target_lang, default_variant(target_lang)
            )
            timings["translate"] = _ms(t)
            if tr.tokens_total is not None:
                await self.db.add_usage(
                    user_id, self.translator.name, "translate", tr.model, float(tr.tokens_total)
                )
            translation = tr.text
            await self.db.update_job(
                job_id,
                transcript=transcript,
                translation=translation,
                source_lang=detected or src,
                state="pending",
            )

            audio_info: AudioInfo | None = None
            chars = 0
            if generate_audio:
                t = time.perf_counter()
                audio_info = await self._tts(job_id, user_id, translation, target_lang, voice, fast)
                timings["tts"] = _ms(t)
                chars = len(translation)
            timings["total"] = _ms(start)
            state = "generated" if audio_info else "pending"
            await self.db.update_job(
                job_id,
                state=state,
                timings_json=json.dumps(timings),
                audio_id=audio_info.id if audio_info else None,
                chars_tts=chars,
            )
            return JobResult(
                job_id,
                transcript,
                detected,
                target_lang,
                translation,
                audio_info,
                timings,
                chars,
                state,
                voice,
                auto_reverse,
            )
        except Exception as exc:
            timings["total"] = _ms(start)
            err = await self._fail(job_id, exc, timings)
            raise err from (None if err is exc else exc)
        finally:
            if norm is not None:
                audio_tools.safe_unlink(norm, self.settings.data_dir)

    async def synthesize_job(
        self,
        job_id: str,
        *,
        voice: str = "own",
        fast: bool = False,
        translation_override: str | None = None,
    ) -> JobResult:
        """Génère l'audio d'un job en attente (bouton « Générer » / correction de texte)."""
        lock = self._locks.setdefault(job_id, asyncio.Lock())
        async with lock:
            job = await self.db.get_job(job_id)
            if not job:
                raise PipelineError("Demande introuvable ou expirée.", 404, "job_not_found")
            if job["state"] == "cancelled":
                raise PipelineError("Demande annulée.", 409, "job_cancelled")
            if translation_override is not None:
                job["translation"] = translation_override.strip()
                await self.db.update_job(job_id, translation=job["translation"])
            elif job["state"] == "generated" and job.get("audio_id"):
                existing = await self._existing_audio(job["audio_id"])
                if existing:
                    return self._result_from_job(job, existing, voice)
            translation = job.get("translation") or ""
            if not translation:
                raise PipelineError("Aucune traduction à synthétiser.", 409, "no_translation")
            timings = dict(job.get("timings") or {"stt": 0, "translate": 0, "total": 0})
            t = time.perf_counter()
            try:
                audio_info = await self._tts(
                    job_id, job["user_id"], translation, job["target_lang"], voice, fast
                )
            except Exception as exc:
                err = await self._fail(job_id, exc, timings)
                raise err from (None if err is exc else exc)
            timings["tts"] = _ms(t)
            timings["total"] = (
                int(timings.get("stt", 0)) + int(timings.get("translate", 0)) + timings["tts"]
            )
            await self.db.update_job(
                job_id,
                state="generated",
                audio_id=audio_info.id,
                chars_tts=len(translation),
                timings_json=json.dumps(timings),
            )
            job.update(state="generated", timings=timings)
            return self._result_from_job(job, audio_info, voice, chars=len(translation))

    async def synthesize_text(
        self,
        *,
        user_id: int,
        text: str,
        target_lang: str,
        voice: str = "own",
        fast: bool = False,
    ) -> JobResult:
        job_id = str(uuid.uuid4())
        await self.db.create_job(
            job_id,
            user_id,
            kind="synthesize",
            source_lang=target_lang,
            target_lang=target_lang,
            transcript=text,
            translation=text,
            state="pending",
        )
        return await self.synthesize_job(job_id, voice=voice, fast=fast)

    async def cancel_job(self, job_id: str) -> bool:
        job = await self.db.get_job(job_id)
        if not job or job["state"] == "generated":
            return False
        await self.db.update_job(job_id, state="cancelled")
        return True

    # ---- vitesse -------------------------------------------------------------------
    def effective_speed(self, user_speed: float | None) -> tuple[float, str]:
        """Valeur active (préférence utilisateur sinon défaut du mode) et mode."""
        mode = "native" if self.settings.tts_speed_mode == "native" else "post"
        default = (
            self.settings.eleven_tts_speed_native if mode == "native" else self.settings.tts_speed
        )
        value = float(user_speed) if user_speed else float(default)
        return round(min(SPEED_MAX, max(SPEED_MIN, value)), 3), mode

    def speed_plan(self, model: str, user_speed: float | None) -> SpeedPlan:
        value, mode = self.effective_speed(user_speed)
        if abs(value - 1.0) < 1e-3:
            return SpeedPlan(mode, 1.0, None, None)
        if mode == "native":
            # atempo uniquement si le modèle ignore speed (sinon cumul = voix étirée).
            return SpeedPlan(mode, value, value, value if model in MODELS_IGNORING_SPEED else None)
        return SpeedPlan(mode, value, None, value)

    # ---- internes -----------------------------------------------------------------
    async def _synthesize_with_fallback(
        self, text: str, voice_id: str, model: str, target: str, user_speed: float | None
    ) -> tuple[bytes, str, SpeedPlan, int]:
        plan = self.speed_plan(model, user_speed)
        try:
            res = await self.tts.synthesize(text, voice_id, model, target, plan.native)
            return res.audio, res.model, plan, res.characters
        except ProviderError as exc:
            stable = self.settings.eleven_tts_model_stable
            # 400/422 : modèle refusé ; 5xx/réseau : panne. 401/404/429 (clé, voix, quota) :
            # changer de modèle n'y changerait rien.
            retryable = exc.status is None or exc.status >= 500 or exc.status in (400, 422)
            if not stable or stable == model or not retryable:
                raise
            log.warning("TTS %s en échec (%s) : repli sur %s", model, exc.status, stable)
            plan = self.speed_plan(stable, user_speed)
            res = await self.tts.synthesize(text, voice_id, stable, target, plan.native)
            return res.audio, res.model, plan, res.characters

    async def _tts(
        self, job_id: str, user_id: int, text: str, target: str, voice: str, fast: bool
    ) -> AudioInfo:
        if not self.tts.configured:
            raise PipelineError(
                "TTS indisponible : ELEVENLABS_API_KEY manquante.", 503, "tts_not_configured"
            )
        voice_id = await self.resolve_voice_id(voice)
        model = self.settings.eleven_tts_model_fast if fast else self.settings.eleven_tts_model
        user_speed = (await self.db.get_settings(user_id)).get("tts_speed")
        audio_bytes, used_model, plan, chars = await self._synthesize_with_fallback(
            text, voice_id, model, target, user_speed
        )
        audio_id = str(uuid.uuid4())
        self.settings.audio_dir.mkdir(parents=True, exist_ok=True)
        mp3 = self.settings.audio_dir / f"{audio_id}.mp3"
        if plan.atempo is not None:
            raw = self.settings.audio_dir / f"{audio_id}.raw.mp3"
            await asyncio.to_thread(raw.write_bytes, audio_bytes)
            try:
                await audio_tools.change_tempo(raw, mp3, plan.atempo)
            except audio_tools.AudioError:
                log.warning("atempo impossible pour %s : audio conservé à vitesse native", audio_id)
                raw.replace(mp3)
            finally:
                audio_tools.safe_unlink(raw, self.settings.data_dir)
        else:
            await asyncio.to_thread(mp3.write_bytes, audio_bytes)
        ogg: Path | None = self.settings.audio_dir / f"{audio_id}.ogg"
        try:
            await audio_tools.to_opus(mp3, ogg)  # type: ignore[arg-type]
        except audio_tools.AudioError:
            log.warning("Conversion Opus impossible pour %s", audio_id)
            ogg = None
        try:
            duration = await audio_tools.probe_duration(mp3)
        except audio_tools.AudioError:
            duration = 0.0
        size = mp3.stat().st_size
        await self.db.insert_audio(audio_id, job_id, mp3, ogg, duration, size)
        await self.db.add_usage(user_id, self.tts.name, "tts", used_model, float(chars))
        log.info(
            "TTS %s : modèle=%s vitesse=%s (%s, native=%s, atempo=%s) durée=%ss",
            audio_id,
            used_model,
            plan.value,
            plan.mode,
            plan.native,
            plan.atempo,
            duration,
        )
        return AudioInfo(audio_id, duration, mp3, ogg)

    async def _existing_audio(self, audio_id: str) -> AudioInfo | None:
        row = await self.db.get_audio(audio_id)
        if not row or not Path(row["path_mp3"]).exists():
            return None
        ogg = Path(row["path_ogg"]) if row.get("path_ogg") else None
        return AudioInfo(row["id"], float(row["duration_s"] or 0), Path(row["path_mp3"]), ogg)

    async def audio_for_job(self, job: dict[str, Any]) -> AudioInfo | None:
        return await self._existing_audio(job["audio_id"]) if job.get("audio_id") else None

    def _result_from_job(
        self,
        job: dict[str, Any],
        audio_info: AudioInfo | None,
        voice: str,
        chars: int | None = None,
    ) -> JobResult:
        return JobResult(
            job["id"],
            job.get("transcript") or "",
            job.get("source_lang"),
            job["target_lang"],
            job.get("translation") or "",
            audio_info,
            dict(job.get("timings") or {}),
            chars if chars is not None else int(job.get("chars_tts") or 0),
            job["state"],
            voice,
        )

    async def _fail(self, job_id: str, exc: Exception, timings: dict[str, int]) -> PipelineError:
        if isinstance(exc, PipelineError):
            err = exc
        elif isinstance(exc, ProviderNotConfigured):
            err = PipelineError(f"{exc.message}.", 503, "not_configured")
        elif isinstance(exc, ProviderError):
            err = PipelineError(f"{exc.message}.", 502, "provider_error")
        elif isinstance(exc, audio_tools.AudioError):
            err = PipelineError(
                "Fichier audio illisible ou format non pris en charge.", 422, "bad_audio"
            )
        else:
            log.exception("Erreur inattendue sur le job %s", job_id)
            err = PipelineError("Erreur interne, réessayez.", 500, "internal")
        err.job_id = job_id
        log.warning("Job %s en échec : %s", job_id, err.message)
        try:
            await self.db.update_job(job_id, state="failed", timings_json=json.dumps(timings))
        except Exception:  # noqa: BLE001 - ne jamais masquer l'erreur d'origine
            log.exception("Impossible de marquer le job %s en échec", job_id)
        return err

    # ---- purge -------------------------------------------------------------------
    async def purge_expired(self, ttl_hours: float | None = None) -> int:
        ttl = self.settings.audio_ttl_hours if ttl_hours is None else ttl_hours
        root = self.settings.data_dir
        removed = 0
        for row in await self.db.expired_audios(utc_before(ttl)):
            audio_tools.safe_unlink(row.get("path_mp3"), root)
            audio_tools.safe_unlink(row.get("path_ogg"), root)
            await self.db.delete_audio_row(row["id"])
            removed += 1
        # Fichiers temporaires orphelins (> 1 h)
        cutoff = time.time() - 3600
        if self.settings.tmp_dir.exists():
            for p in self.settings.tmp_dir.iterdir():
                if p.is_file() and p.stat().st_mtime < cutoff:
                    audio_tools.safe_unlink(p, root)
        if removed:
            log.info("Purge : %s audio(s) expiré(s) supprimé(s)", removed)
        return removed

    # ---- statistiques -------------------------------------------------------------
    async def stats(self) -> dict[str, Any]:
        rows = await self.db.recent_timings(200)
        stages: dict[str, dict[str, float | int | None]] = {}
        for stage in ("stt", "translate", "tts", "total"):
            vals = [float(r.get(stage, 0)) for r in rows if r.get(stage)]
            stages[stage] = {
                "count": len(vals),
                "median_ms": _median(vals),
                "p95_ms": _percentile(vals, 95),
            }
        month_start = datetime.now(UTC).strftime("%Y-%m-01T00:00:00Z")
        chars_total = await self.db.usage_sum("tts")
        chars_month = await self.db.usage_sum("tts", month_start)
        return {
            "jobs_sampled": len(rows),
            "stages": stages,
            "tts_characters_total": int(chars_total),
            "tts_characters_month": int(chars_month),
            "estimated_credits_month": int(chars_month),
            "translate_tokens_month": int(await self.db.usage_sum("translate", month_start)),
            "stt_seconds_month": round(await self.db.usage_sum("stt", month_start), 1),
        }

    # ---- clonage ------------------------------------------------------------------
    async def samples_duration(self, samples: list[Path]) -> float:
        total = 0.0
        for p in samples:
            total += await audio_tools.probe_duration(p)
        return round(total, 1)

    async def clone_voice(
        self, user_id: int, samples: list[Path], name: str = CLONE_NAME
    ) -> dict[str, Any]:
        if not self.tts.configured:
            raise PipelineError(
                "Clonage indisponible : ELEVENLABS_API_KEY manquante.", 503, "tts_not_configured"
            )
        if not samples:
            raise PipelineError("Aucun échantillon reçu.", 422, "too_short")
        try:
            total = await self.samples_duration(samples)
        except audio_tools.AudioError as exc:
            raise PipelineError("Échantillon illisible.", 422, "bad_audio") from exc
        if total < CLONE_MIN_SECONDS:
            raise PipelineError(
                f"Échantillons trop courts : {int(total)} s sur {CLONE_MIN_SECONDS} s minimum.",
                422,
                "too_short",
            )
        work = self.settings.clone_dir / f"wav-{uuid.uuid4().hex}"
        work.mkdir(parents=True, exist_ok=True)
        try:
            wavs = []
            for i, p in enumerate(samples):
                wavs.append(await audio_tools.to_wav_mono_44k(p, work / f"sample{i + 1}.wav"))
            try:
                voice_id = await self.tts.add_voice(name, wavs, CLONE_DESCRIPTION, CLONE_LABELS)
            except ProviderError as exc:
                if exc.message == "quota":
                    raise PipelineError(
                        "Quota de voix clonées atteint sur le compte ElevenLabs.", 409, "quota"
                    ) from exc
                if exc.message == "sample":
                    raise PipelineError(
                        "ElevenLabs a refusé les échantillons (trop courts, "
                        "bruités ou plusieurs voix).",
                        422,
                        "sample",
                    ) from exc
                code = 503 if isinstance(exc, ProviderNotConfigured) else 502
                raise PipelineError(f"{exc.message}.", code, "provider_error") from exc
            except audio_tools.AudioError as exc:
                raise PipelineError(
                    "Conversion des échantillons impossible.", 422, "bad_audio"
                ) from exc
            await self.db.add_voice_profile(user_id, voice_id, name)
            for p in samples:  # suppression immédiate après succès
                audio_tools.safe_unlink(p, self.settings.data_dir)
            log.info("Voix clonée créée (%s s d'échantillons)", total)
            return {"voice_id": voice_id, "name": name, "seconds": total}
        finally:
            shutil.rmtree(work, ignore_errors=True)


# ---- conteneur de services -----------------------------------------------------------
@dataclass
class Services:
    settings: Settings
    db: Database
    http: httpx.AsyncClient
    pipeline: Pipeline
    started_at: float = field(default_factory=time.monotonic)
    bot_running: bool = False
    background: list[asyncio.Task[Any]] = field(default_factory=list)
    # Renseigné par le runner : permet aux routes HTTP de pousser des boutons Telegram
    # dans la même session que le bot (routes clavier -> /anonq).
    bot_service: Any = None

    @property
    def tts(self) -> ElevenLabsTTS:
        return self.pipeline.tts


def ensure_dirs(settings: Settings) -> None:
    for d in (settings.data_dir, settings.audio_dir, settings.tmp_dir, settings.clone_dir):
        d.mkdir(parents=True, exist_ok=True)


async def build_services(settings: Settings) -> Services:
    ensure_dirs(settings)
    db = Database(
        settings.db_path,
        defaults={
            "source_lang": settings.default_source_lang,
            "target_lang": settings.default_target_lang,
            "mode": "verify",
            "voice": "own",
            "conversation_mode": settings.conversation_mode,
            "conv_lang_a": "fr",
            "conv_lang_b": settings.default_target_lang,
            "conv_turn": "a",
        },
    )
    await db.connect()
    http = httpx.AsyncClient(timeout=httpx.Timeout(settings.http_timeout_s, connect=10.0))
    pipeline = Pipeline(
        settings,
        db,
        make_stt(settings, http),
        make_translator(settings, http),
        make_tts(settings, http),
    )
    return Services(settings, db, http, pipeline)


async def close_services(services: Services) -> None:
    for task in services.background:
        task.cancel()
    for task in services.background:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
    await services.http.aclose()
    await services.db.close()
