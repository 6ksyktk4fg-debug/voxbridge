"""Handlers aiogram (fins) + BotService (logique testable sans Telegram)."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiogram import BaseMiddleware, F, Router
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import CallbackQuery, ForceReply, FSInputFile, Message, TelegramObject

from .. import audio as audio_tools
from ..constants import SPEED_CHOICES, resolve_lang
from ..pipeline import CLONE_MAX_SECONDS, CLONE_MIN_SECONDS, JobResult, PipelineError, Services
from ..providers.base import ProviderError
from ..signal_anon import SignalAnon, SignalAnonError
from . import keyboards as kb
from . import texts as T

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Sécurité : whitelist appliquée AVANT tout handler (donc avant tout appel payant)
# ---------------------------------------------------------------------------
class AccessMiddleware(BaseMiddleware):
    def __init__(self, allowed_ids: set[int]):
        self.allowed_ids = allowed_ids

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        if user is None or user.id not in self.allowed_ids:
            log.warning("Accès refusé pour l'utilisateur Telegram %s", getattr(user, "id", None))
            try:
                if isinstance(event, CallbackQuery):
                    await event.answer(T.UNAUTHORIZED, show_alert=True)
                else:
                    await event.answer(T.UNAUTHORIZED)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                log.debug("Réponse de refus impossible")
            return None
        return await handler(event, data)


# ---------------------------------------------------------------------------
# Logique métier du bot
# ---------------------------------------------------------------------------
class BotService:
    def __init__(self, services: Services):
        self.services = services
        self.pipeline = services.pipeline
        self.db = services.db
        self.settings = services.settings
        self.pending_edit: dict[int, tuple[str, str]] = {}
        self.clone_sessions: dict[int, list[Path]] = {}
        # --- /anon : notes vocales anonymisées vers Signal ---
        self.anon_pending: set[int] = set()
        self.anon_sessions: dict[int, dict[str, Any]] = {}
        self.signal = SignalAnon(
            services.http,
            homeserver=self.settings.matrix_hs,
            token=self.settings.matrix_token,
            tts=self.pipeline.tts,
            stt=getattr(self.pipeline, "stt", None),
            voice_id=self.settings.matrix_signal_voice_id
            or self.settings.eleven_voice_id_other,
            tts_model=self.settings.eleven_tts_model,
            language=self.settings.owner_language,
            own_voice_id=self.settings.eleven_voice_id_own,
            wa_whitelist=tuple(
                part.strip()
                for part in (self.settings.matrix_anon_wa_whitelist or "").split(",")
                if part.strip()
            ),
            # « aci=libellé » : suffixe chaque portail avec le compte Signal qui l'envoie.
            account_labels={
                key.strip(): val.strip()
                for key, _, val in (
                    part.partition("=")
                    for part in (self.settings.matrix_signal_account_labels or "").split(",")
                )
                if key.strip() and val.strip()
            },
        )

    async def ctx(self, tg_id: int) -> tuple[int, dict[str, Any]]:
        uid = await self.db.get_or_create_user(tg_id)
        return uid, await self.db.get_settings(uid)

    async def own_ready(self) -> bool:
        return bool(await self.pipeline.own_voice_id())

    @staticmethod
    def route(st: dict[str, Any]) -> tuple[str, str, str, str | None, str | None]:
        """(source, cible, voix, bandeau, tour suivant)."""
        if st.get("conversation_mode"):
            a, b = st["conv_lang_a"], st["conv_lang_b"]
            if st.get("conv_turn") == "b":
                return b, a, "other", T.conversation_banner(st), "a"
            return a, b, "own", T.conversation_banner(st), "b"
        return st["source_lang"], st["target_lang"], st["voice"], None, None

    # ---- entrées ------------------------------------------------------------
    async def process_input(
        self,
        bot: Any,
        chat_id: int,
        tg_id: int,
        *,
        audio_path: Path | None = None,
        text: str | None = None,
    ) -> None:
        uid, st = await self.ctx(tg_id)
        src, tgt, voice, banner, next_turn = self.route(st)
        express = st["mode"] == "express"
        status = await bot.send_message(chat_id, T.PROCESSING)
        try:
            res = await self.pipeline.run(
                user_id=uid,
                target_lang=tgt,
                source_lang=src,
                audio_path=audio_path,
                text=text,
                voice=voice,
                generate_audio=express,
                kind="telegram",
            )
        except PipelineError as exc:
            await self._on_run_error(
                bot, chat_id, status.message_id, exc, voice, banner, text is not None
            )
            if next_turn and exc.job_id and (await self._job_has_translation(exc.job_id)):
                await self.db.update_settings(uid, conv_turn=next_turn)
            return
        if getattr(res, "auto_reverse", False):
            banner = T.auto_reverse_banner(
                res.detected_source_lang, self.settings.owner_language
            )
        if next_turn:
            await self.db.update_settings(uid, conv_turn=next_turn)
        if express and res.audio:
            await self.send_audio(
                bot, chat_id, res, caption=T.express_caption(res, banner), with_document=False
            )
            await self._safe(bot.delete_message(chat_id, status.message_id))
        else:
            await bot.edit_message_text(
                text=T.job_card(res, banner, from_text=text is not None),
                chat_id=chat_id,
                message_id=status.message_id,
                reply_markup=kb.job_keyboard(res.job_id, voice),
            )

    async def handle_text(self, bot: Any, chat_id: int, tg_id: int, text: str) -> None:
        if tg_id in self.pending_edit:
            job_id, voice = self.pending_edit.pop(tg_id)
            await self.generate(bot, chat_id, tg_id, job_id, voice, None, override=text)
            return
        await self.process_input(bot, chat_id, tg_id, text=text)

    async def handle_audio_file(self, bot: Any, chat_id: int, tg_id: int, path: Path) -> None:
        """Fichier déjà téléchargé : clonage en cours ou traduction."""
        try:
            if tg_id in self.clone_sessions:
                await self.add_clone_sample(bot, chat_id, tg_id, path)
                return
            if tg_id in self.anon_pending:
                await self.handle_anon_audio(bot, chat_id, tg_id, path)
                return
            try:
                duration = await audio_tools.probe_duration(path)
            except audio_tools.AudioError:
                await bot.send_message(chat_id, T.error("Fichier audio illisible."))
                return
            if duration > self.settings.max_audio_seconds:
                await bot.send_message(
                    chat_id,
                    T.TOO_LONG.format(sec=int(duration), max=self.settings.max_audio_seconds),
                )
                return
            await self.process_input(bot, chat_id, tg_id, audio_path=path)
        finally:
            if tg_id not in self.clone_sessions or path.parent != self._clone_dir(tg_id):
                audio_tools.safe_unlink(path, self.settings.data_dir)

    # ---- anonymisation vers Signal -----------------------------------------
    async def start_anon(self, tg_id: int) -> str:
        if not self.signal.configured:
            return (
                "⚠️ Envoi vers Signal non configuré "
                "(MATRIX_HS / MATRIX_TOKEN / voix manquants)."
            )
        self.anon_pending.add(tg_id)
        return (
            "🎭 Envoie-moi le vocal à anonymiser.\n"
            "Je le transcris, je te montre le texte, puis tu choisis la conversation Signal "
            "qui le recevra avec une voix étrangère."
        )

    async def handle_anon_audio(
        self, bot: Any, chat_id: int, tg_id: int, path: Path
    ) -> None:
        self.anon_pending.discard(tg_id)
        status = await bot.send_message(chat_id, "🎙️ Transcription…")
        try:
            text = await self.signal.transcribe(path)
            rooms = await self.signal.rooms()
        except (SignalAnonError, ProviderError) as exc:
            await bot.edit_message_text(
                chat_id=chat_id, message_id=status.message_id, text=T.error(str(exc))
            )
            return
        if not rooms:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=status.message_id,
                text=T.error("Aucune conversation Signal pontée pour l'instant."),
            )
            return
        self.anon_sessions[tg_id] = {"text": text, "rooms": rooms}
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=status.message_id,
            text=(
                f"📝 Texte transcrit :\n« {text[:700]} »\n\n"
                "Choisis la conversation Signal qui doit recevoir ce vocal "
                "(voix étrangère, texte ci-dessus) :"
            ),
            reply_markup=kb.anon_keyboard(rooms),
        )

    async def send_anon(
        self, bot: Any, chat_id: int, tg_id: int, idx: int, mid: int | None = None
    ) -> None:
        session = self.anon_sessions.get(tg_id)
        if not session:
            await bot.send_message(chat_id, T.error("Session expirée, renvoie le vocal."))
            return
        rooms = session["rooms"]
        if idx < 0 or idx >= len(rooms):
            await bot.send_message(chat_id, T.error("Conversation inconnue."))
            return
        room = rooms[idx]
        texte = str(session.get("text") or "")
        # Voix : session clavier /waq = voix du propriétaire dans la langue cible ;
        # session /anon = voix étrangère (défaut historique, inchangé).
        own_voice = bool(session.get("voice_id"))
        voice_label = "ta voix" if own_voice else "voix étrangère"
        kind = "Vocal WhatsApp" if session.get("label") == "whatsapp" else "Vocal anonymisé"
        if mid:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=mid,
                text=f"🔊 Synthèse ({voice_label}) et envoi vers « {room['name']} »…",
            )
        else:
            await bot.send_message(
                chat_id, f"🔊 Synthèse ({voice_label}) et envoi vers « {room['name']} »…"
            )
        workdir = self.settings.tmp_dir / f"anon-{tg_id}-{uuid.uuid4().hex[:6]}"
        try:
            ogg, duration = await self.signal.anonymized_voice(
                texte,
                workdir,
                voice_id=session.get("voice_id"),
                language=session.get("language"),
                tempo=session.get("tempo"),
            )
            await self.signal.send_voice(
                room["room_id"], ogg, duration, caption=texte[:200]
            )
        except (SignalAnonError, ProviderError) as exc:
            await bot.send_message(chat_id, T.error(str(exc)))
            return
        finally:
            import shutil

            shutil.rmtree(workdir, ignore_errors=True)
        self.anon_sessions.pop(tg_id, None)
        await bot.send_message(
            chat_id,
            f"✅ {kind} envoyé dans « {room['name']} » "
            f"({duration:.1f} s, {voice_label}).",
        )

    # ---- boutons ------------------------------------------------------------
    async def generate(
        self,
        bot: Any,
        chat_id: int,
        tg_id: int,
        job_id: str,
        voice: str,
        message_id: int | None,
        override: str | None = None,
    ) -> None:
        uid, st = await self.ctx(tg_id)
        job = await self.db.get_job(job_id)
        if not job or job["user_id"] != uid:
            await bot.send_message(chat_id, T.JOB_NOT_FOUND)
            return
        if message_id:
            await self._safe(
                bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=None
                )
            )
        status = await bot.send_message(chat_id, T.GENERATING)
        try:
            res = await self.pipeline.synthesize_job(
                job_id, voice=voice, translation_override=override
            )
        except PipelineError as exc:
            await bot.edit_message_text(
                text=T.error(exc.message),
                chat_id=chat_id,
                message_id=status.message_id,
                reply_markup=kb.job_keyboard(job_id, voice)
                if exc.code not in {"job_cancelled", "job_not_found"}
                else None,
            )
            return
        await self._safe(bot.delete_message(chat_id, status.message_id))
        await self.send_audio(bot, chat_id, res, with_document=True)
        if message_id:
            await self._safe(
                bot.edit_message_text(
                    text=T.job_card(res, footer=T.DONE_SUFFIX),
                    chat_id=chat_id,
                    message_id=message_id,
                    reply_markup=None,
                )
            )

    async def cancel(
        self, bot: Any, chat_id: int, tg_id: int, job_id: str, message_id: int | None
    ) -> None:
        uid, _ = await self.ctx(tg_id)
        job = await self.db.get_job(job_id)
        if job and job["user_id"] == uid:
            await self.pipeline.cancel_job(job_id)
        self.pending_edit.pop(tg_id, None)
        if message_id:
            await self._safe(
                bot.edit_message_text(
                    text=T.CANCELLED, chat_id=chat_id, message_id=message_id, reply_markup=None
                )
            )
        else:
            await bot.send_message(chat_id, T.CANCELLED)

    async def request_edit(
        self, bot: Any, chat_id: int, tg_id: int, job_id: str, voice: str
    ) -> None:
        self.pending_edit[tg_id] = (job_id, voice)
        await bot.send_message(
            chat_id,
            T.EDIT_PROMPT,
            reply_markup=ForceReply(input_field_placeholder=T.EDIT_PLACEHOLDER),
        )

    async def change_job_language(
        self,
        bot: Any,
        chat_id: int,
        tg_id: int,
        job_id: str,
        voice: str,
        code: str,
        message_id: int | None,
    ) -> None:
        uid, _ = await self.ctx(tg_id)
        job = await self.db.get_job(job_id)
        if not job or job["user_id"] != uid or not job.get("transcript"):
            await bot.send_message(chat_id, T.JOB_NOT_FOUND)
            return
        await self.pipeline.cancel_job(job_id)
        try:
            res = await self.pipeline.run(
                user_id=uid,
                target_lang=code,
                source_lang=job.get("source_lang") or "auto",
                text=job["transcript"],
                voice=voice,
                generate_audio=False,
                kind="telegram",
            )
        except PipelineError as exc:
            await bot.send_message(chat_id, T.error(exc.message))
            return
        res.transcript = job["transcript"]
        card = T.job_card(res)
        keyboard = kb.job_keyboard(res.job_id, voice)
        if message_id:
            await bot.edit_message_text(
                text=card, chat_id=chat_id, message_id=message_id, reply_markup=keyboard
            )
        else:
            await bot.send_message(chat_id, card, reply_markup=keyboard)

    # ---- envoi audio -----------------------------------------------------------
    async def send_audio(
        self,
        bot: Any,
        chat_id: int,
        res: JobResult,
        caption: str | None = None,
        with_document: bool = True,
    ) -> None:
        if not res.audio:
            return
        mp3 = res.audio.path_mp3
        if res.audio.path_ogg and Path(res.audio.path_ogg).exists():
            await bot.send_voice(chat_id, FSInputFile(res.audio.path_ogg), caption=caption)
        else:
            await bot.send_audio(
                chat_id,
                FSInputFile(mp3, filename=f"voxbridge-{res.target_lang}.mp3"),
                caption=caption,
            )
            with_document = False
        if with_document:
            await bot.send_document(
                chat_id, FSInputFile(mp3, filename=f"voxbridge-{res.target_lang}.mp3")
            )

    # ---- commandes simples --------------------------------------------------------
    async def cmd_start(self, tg_id: int) -> str:
        _, st = await self.ctx(tg_id)
        value, mode = self.pipeline.effective_speed(st.get("tts_speed"))
        return T.welcome(st, await self.own_ready(), T.speed_line(value, mode))

    async def speed_menu(self, tg_id: int) -> tuple[str, float]:
        _, st = await self.ctx(tg_id)
        value, mode = self.pipeline.effective_speed(st.get("tts_speed"))
        return T.speed_menu(value, mode), value

    async def set_speed(self, tg_id: int, value: float) -> str:
        if value not in SPEED_CHOICES:
            return T.SPEED_INVALID
        uid, _ = await self.ctx(tg_id)
        st = await self.db.update_settings(uid, tts_speed=value)
        active, mode = self.pipeline.effective_speed(st.get("tts_speed"))
        return T.speed_set(active, mode)

    async def toggle_mode(self, tg_id: int) -> str:
        uid, st = await self.ctx(tg_id)
        new = "express" if st["mode"] == "verify" else "verify"
        await self.db.update_settings(uid, mode=new)
        return T.mode_changed(new)

    async def toggle_voice(self, tg_id: int) -> str:
        uid, st = await self.ctx(tg_id)
        new = "other" if st["voice"] == "own" else "own"
        await self.db.update_settings(uid, voice=new)
        return T.voice_changed(new, await self.own_ready())

    async def set_target(self, tg_id: int, code: str) -> str:
        uid, _ = await self.ctx(tg_id)
        await self.db.update_settings(uid, target_lang=code)
        return T.target_set(code)

    async def set_source(self, tg_id: int, code: str) -> str:
        uid, _ = await self.ctx(tg_id)
        await self.db.update_settings(uid, source_lang=code)
        return T.source_set(code)

    async def conversation(self, tg_id: int, arg: str | None) -> tuple[str, bool]:
        """Renvoie (texte, afficher le choix de langue B)."""
        uid, st = await self.ctx(tg_id)
        if arg and arg.strip().lower() == "reset":
            st = await self.db.update_settings(uid, conv_turn="a")
            return T.CONVERSATION_RESET + "\n" + T.conversation_banner(st), False
        if st["conversation_mode"]:
            await self.db.update_settings(uid, conversation_mode=False, conv_turn="a")
            return T.CONVERSATION_OFF, False
        lang_a = st["source_lang"] if st["source_lang"] != "auto" else "fr"
        await self.db.update_settings(uid, conv_lang_a=lang_a, conv_turn="a")
        return T.CHOOSE_CONV_B, True

    async def set_conversation_b(self, tg_id: int, code: str) -> str:
        uid, _ = await self.ctx(tg_id)
        st = await self.db.update_settings(
            uid, conversation_mode=True, conv_lang_b=code, conv_turn="a"
        )
        return T.conversation_on(st)

    async def credits(self) -> str:
        month = (await self.pipeline.stats())["tts_characters_month"]
        try:
            sub = await self.services.tts.subscription()
        except ProviderError as exc:
            return T.credits(None, month, exc.message)
        return T.credits(sub, month)

    async def history_text(self, tg_id: int) -> str:
        uid, _ = await self.ctx(tg_id)
        return T.history(await self.db.list_jobs(uid, 5))

    async def stats_text(self) -> str:
        return T.stats(await self.pipeline.stats())

    async def send_last(self, bot: Any, chat_id: int, tg_id: int) -> None:
        uid, _ = await self.ctx(tg_id)
        for job in await self.db.list_jobs(uid, 10, with_audio=True):
            audio_info = await self.pipeline.audio_for_job(job)
            if audio_info:
                res = self.pipeline._result_from_job(job, audio_info, "own")
                await self.send_audio(bot, chat_id, res, caption=T.express_caption(res))
                return
        await bot.send_message(chat_id, T.NO_LAST_AUDIO.format(ttl=self.settings.audio_ttl_hours))

    # ---- clonage --------------------------------------------------------------------
    def _clone_dir(self, tg_id: int) -> Path:
        return self.settings.clone_dir / str(tg_id)

    def _clear_clone(self, tg_id: int) -> None:
        for p in self.clone_sessions.pop(tg_id, []):
            audio_tools.safe_unlink(p, self.settings.data_dir)

    async def start_clone(self, bot: Any, chat_id: int, tg_id: int) -> None:
        self._clear_clone(tg_id)
        if not self.services.tts.configured:
            await bot.send_message(chat_id, T.CLONE_NO_KEY)
            return
        self.clone_sessions[tg_id] = []
        self._clone_dir(tg_id).mkdir(parents=True, exist_ok=True)
        await bot.send_message(chat_id, T.CLONE_INTRO, reply_markup=kb.clone_keyboard(False))

    def clone_sample_path(self, tg_id: int, suffix: str = ".ogg") -> Path:
        d = self._clone_dir(tg_id)
        d.mkdir(parents=True, exist_ok=True)
        return d / f"sample-{uuid.uuid4().hex[:8]}{suffix}"

    async def add_clone_sample(self, bot: Any, chat_id: int, tg_id: int, path: Path) -> None:
        samples = self.clone_sessions.setdefault(tg_id, [])
        if path.parent != self._clone_dir(tg_id):
            dest = self.clone_sample_path(tg_id, path.suffix or ".ogg")
            path.replace(dest)
            path = dest
        try:
            await audio_tools.probe_duration(path)
        except audio_tools.AudioError:
            audio_tools.safe_unlink(path, self.settings.data_dir)
            await bot.send_message(chat_id, T.CLONE_ERRORS["bad_audio"])
            return
        samples.append(path)
        total = await self.pipeline.samples_duration(samples)
        ready = total >= CLONE_MIN_SECONDS
        lines = [T.CLONE_PROGRESS.format(sec=int(total), n=len(samples))]
        if ready:
            lines.append(T.CLONE_READY.format(sec=int(total)))
            if total > CLONE_MAX_SECONDS:
                lines.append(T.CLONE_TOO_LONG_WARN)
        elif len(samples) >= 3:
            self._clear_clone(tg_id)
            await bot.send_message(chat_id, T.CLONE_MAX_SAMPLES.format(sec=int(total)))
            return
        await bot.send_message(chat_id, "\n".join(lines), reply_markup=kb.clone_keyboard(ready))

    async def create_clone(
        self, bot: Any, chat_id: int, tg_id: int, confirmed: bool = False
    ) -> None:
        if not confirmed and await self.pipeline.own_voice_id():
            # Un clone actif existe : confirmation explicite (le remplacement consomme un slot).
            await bot.send_message(
                chat_id, T.CLONE_CONFIRM, reply_markup=kb.clone_confirm_keyboard()
            )
            return
        samples = list(self.clone_sessions.get(tg_id, []))
        uid, _ = await self.ctx(tg_id)
        status = await bot.send_message(chat_id, T.CLONE_WORKING)
        try:
            result = await self.pipeline.clone_voice(uid, samples)
        except PipelineError as exc:
            msg = T.CLONE_ERRORS.get(exc.code, T.error(exc.message))
            await bot.edit_message_text(text=msg, chat_id=chat_id, message_id=status.message_id)
            if exc.code in {"too_short", "sample", "bad_audio"}:
                self._clear_clone(tg_id)
            return
        self.clone_sessions.pop(tg_id, None)
        self._clear_clone(tg_id)
        remaining = None
        try:
            sub = await self.services.tts.subscription()
            if isinstance(sub.get("character_limit"), int | float):
                remaining = int(sub["character_limit"] - sub.get("character_count", 0))
        except ProviderError:
            pass
        await bot.edit_message_text(
            text=T.clone_done(result["voice_id"], remaining),
            chat_id=chat_id,
            message_id=status.message_id,
        )

    async def cancel_clone(self, bot: Any, chat_id: int, tg_id: int) -> None:
        self._clear_clone(tg_id)
        await bot.send_message(chat_id, T.CLONE_CANCELLED)

    # ---- utilitaires ------------------------------------------------------------------
    async def _job_has_translation(self, job_id: str) -> bool:
        job = await self.db.get_job(job_id)
        return bool(job and job.get("translation"))

    async def _on_run_error(
        self,
        bot: Any,
        chat_id: int,
        message_id: int,
        exc: PipelineError,
        voice: str,
        banner: str | None,
        from_text: bool,
    ) -> None:
        job = await self.db.get_job(exc.job_id) if exc.job_id else None
        if job and job.get("translation"):
            res = self.pipeline._result_from_job(job, None, voice)
            await bot.edit_message_text(
                text=T.job_card(res, banner, from_text, footer=T.error(exc.message)),
                chat_id=chat_id,
                message_id=message_id,
                reply_markup=kb.job_keyboard(job["id"], voice),
            )
        else:
            await bot.edit_message_text(
                text=T.error(exc.message), chat_id=chat_id, message_id=message_id
            )

    @staticmethod
    async def _safe(coro: Awaitable[Any]) -> None:
        try:
            await coro
        except Exception:  # noqa: BLE001 - message déjà supprimé/modifié : sans gravité
            log.debug("Action Telegram ignorée", exc_info=True)


# ---------------------------------------------------------------------------
# Handlers aiogram
# ---------------------------------------------------------------------------
router = Router(name="voxbridge")


def _parse_job_cb(data: str) -> tuple[str, str]:
    _, v, job_id = data.split(":", 2)
    return ("own" if v == "o" else "other"), job_id


@router.message(CommandStart())
async def on_start(message: Message, service: BotService) -> None:
    await message.answer(
        await service.cmd_start(message.from_user.id),  # type: ignore[union-attr]
        reply_markup=kb.main_keyboard(),
    )


@router.callback_query(F.data == "anon01")
async def cb_anon_start(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    bot, chat_id, tg_id, _ = _cb_ctx(cb)
    await bot.send_message(chat_id, await service.start_anon(tg_id))


@router.message(Command("aide", "help"))
async def on_help(message: Message) -> None:
    await message.answer(T.HELP)


@router.message(Command("langue"))
async def on_langue(message: Message) -> None:
    await message.answer(T.CHOOSE_TARGET, reply_markup=kb.language_keyboard("tl"))


@router.message(Command("source"))
async def on_source(message: Message) -> None:
    await message.answer(
        T.CHOOSE_SOURCE, reply_markup=kb.language_keyboard("sl", include_auto=True)
    )


@router.message(Command("mode"))
async def on_mode(message: Message, service: BotService) -> None:
    await message.answer(await service.toggle_mode(message.from_user.id))  # type: ignore[union-attr]


@router.message(Command("voix"))
async def on_voix(message: Message, service: BotService) -> None:
    await message.answer(await service.toggle_voice(message.from_user.id))  # type: ignore[union-attr]


@router.message(Command("vitesse"))
async def on_vitesse(message: Message, service: BotService) -> None:
    text, current = await service.speed_menu(message.from_user.id)  # type: ignore[union-attr]
    await message.answer(text, reply_markup=kb.speed_keyboard(current))


@router.message(Command("conversation"))
async def on_conversation(message: Message, command: CommandObject, service: BotService) -> None:
    text, ask_b = await service.conversation(message.from_user.id, command.args)  # type: ignore[union-attr]
    await message.answer(text, reply_markup=kb.language_keyboard("cv") if ask_b else None)


@router.message(Command("cloner"))
async def on_cloner(message: Message, service: BotService) -> None:
    await service.start_clone(message.bot, message.chat.id, message.from_user.id)  # type: ignore[union-attr]


@router.message(Command("credits"))
async def on_credits(message: Message, service: BotService) -> None:
    await message.answer(await service.credits())


@router.message(Command("dernier"))
async def on_dernier(message: Message, service: BotService) -> None:
    await service.send_last(message.bot, message.chat.id, message.from_user.id)  # type: ignore[union-attr]


@router.message(Command("historique"))
async def on_historique(message: Message, service: BotService) -> None:
    await message.answer(await service.history_text(message.from_user.id))  # type: ignore[union-attr]


@router.message(Command("stats"))
async def on_stats(message: Message, service: BotService) -> None:
    await message.answer(await service.stats_text())


@router.message(Command("anon"))
async def cmd_anon(message: Message, service: BotService) -> None:
    await message.answer(await service.start_anon(message.from_user.id))


@router.callback_query(F.data.startswith("anr:"))
async def cb_anon_room(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    try:
        idx = int((cb.data or "anr:0").split(":", 1)[1])
    except (IndexError, ValueError):
        idx = 0
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    await service.send_anon(bot, chat_id, tg_id, idx, mid)


@router.callback_query(F.data == "anx")
async def cb_anon_cancel(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    service.anon_sessions.pop(tg_id, None)
    service.anon_pending.discard(tg_id)
    if mid:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=mid, text="❌ Anonymisation annulée."
        )


@router.callback_query(F.data.startswith("war:"))
async def cb_wa_room(cb: CallbackQuery, service: BotService) -> None:
    """Route clavier /waq : envoi de la note vocale traduite dans WhatsApp."""
    await cb.answer()
    try:
        idx = int((cb.data or "war:0").split(":", 1)[1])
    except (IndexError, ValueError):
        idx = 0
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    await service.send_anon(bot, chat_id, tg_id, idx, mid)


@router.callback_query(F.data == "wax")
async def cb_wa_cancel(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    service.anon_sessions.pop(tg_id, None)
    if mid:
        await bot.edit_message_text(
            chat_id=chat_id, message_id=mid, text="❌ Envoi WhatsApp annulé."
        )


@router.message(F.voice | F.audio | F.video_note | (F.document.mime_type.startswith("audio/")))
async def on_audio(message: Message, service: BotService) -> None:
    media = message.voice or message.audio or message.video_note or message.document
    tg_id = message.from_user.id  # type: ignore[union-attr]
    s = service.settings
    if media is None:
        return
    if (media.file_size or 0) > s.max_audio_bytes:
        await message.answer(T.TOO_BIG.format(mb=s.max_audio_mb))
        return
    duration = getattr(media, "duration", None)
    if tg_id not in service.clone_sessions and duration and duration > s.max_audio_seconds:
        await message.answer(T.TOO_LONG.format(sec=duration, max=s.max_audio_seconds))
        return
    suffix = (
        ".ogg"
        if message.voice
        else (Path(getattr(media, "file_name", "") or "a.bin").suffix or ".bin")
    )
    if message.video_note:
        suffix = ".mp4"
    if tg_id in service.clone_sessions:
        dest = service.clone_sample_path(tg_id, suffix)
    else:
        s.tmp_dir.mkdir(parents=True, exist_ok=True)
        dest = s.tmp_dir / f"tg-{uuid.uuid4().hex}{suffix}"
    try:
        await message.bot.download(media, destination=dest)  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001
        log.exception("Téléchargement Telegram impossible")
        audio_tools.safe_unlink(dest, s.data_dir)
        await message.answer(T.GENERIC_ERROR)
        return
    await service.handle_audio_file(message.bot, message.chat.id, tg_id, dest)


@router.message(F.text & ~F.text.startswith("/"))
async def on_text(message: Message, service: BotService) -> None:
    await service.handle_text(
        message.bot,
        message.chat.id,
        message.from_user.id,  # type: ignore[union-attr]
        message.text or "",
    )


@router.message()
async def on_other(message: Message) -> None:
    await message.answer(T.UNSUPPORTED)


# ---- callbacks ----
def _cb_ctx(cb: CallbackQuery) -> tuple[Any, int, int, int | None]:
    msg = cb.message
    chat_id = msg.chat.id if msg else cb.from_user.id
    return cb.bot, chat_id, cb.from_user.id, (msg.message_id if msg else None)


@router.callback_query(F.data.startswith("gen:"))
async def cb_generate(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    voice, job_id = _parse_job_cb(cb.data or "")
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    await service.generate(bot, chat_id, tg_id, job_id, voice, mid)


@router.callback_query(F.data.startswith("cancel:"))
async def cb_cancel(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    _, job_id = _parse_job_cb(cb.data or "")
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    await service.cancel(bot, chat_id, tg_id, job_id, mid)


@router.callback_query(F.data.startswith("edit:"))
async def cb_edit(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    voice, job_id = _parse_job_cb(cb.data or "")
    bot, chat_id, tg_id, _ = _cb_ctx(cb)
    await service.request_edit(bot, chat_id, tg_id, job_id, voice)


@router.callback_query(F.data.startswith("jlang:"))
async def cb_job_lang_menu(cb: CallbackQuery) -> None:
    await cb.answer()
    _, v, job_id = (cb.data or "").split(":", 2)
    if cb.message:
        await cb.message.edit_reply_markup(  # type: ignore[union-attr]
            reply_markup=kb.language_keyboard(f"jl:{v}:{job_id}")
        )


@router.callback_query(F.data.startswith("jl:"))
async def cb_job_lang(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    _, v, job_id, code = (cb.data or "").split(":", 3)
    bot, chat_id, tg_id, mid = _cb_ctx(cb)
    voice = "own" if v == "o" else "other"
    if resolve_lang(code):
        await service.change_job_language(bot, chat_id, tg_id, job_id, voice, code, mid)


@router.callback_query(F.data.startswith("pg:"))
async def cb_page(cb: CallbackQuery) -> None:
    await cb.answer()
    prefix, _, page = (cb.data or "")[3:].rpartition(":")
    if cb.message and page.isdigit():
        await cb.message.edit_reply_markup(  # type: ignore[union-attr]
            reply_markup=kb.language_keyboard(prefix, int(page), include_auto=prefix == "sl")
        )


@router.callback_query(F.data.startswith("tl:"))
async def cb_target(cb: CallbackQuery, service: BotService) -> None:
    code = resolve_lang((cb.data or "")[3:])
    if not code:
        await cb.answer()
        return
    text = await service.set_target(cb.from_user.id, code)
    await cb.answer(text)
    if cb.message:
        await cb.message.edit_text(text)  # type: ignore[union-attr]


@router.callback_query(F.data.startswith("sl:"))
async def cb_source(cb: CallbackQuery, service: BotService) -> None:
    code = resolve_lang((cb.data or "")[3:], allow_auto=True)
    if not code:
        await cb.answer()
        return
    text = await service.set_source(cb.from_user.id, code)
    await cb.answer(text)
    if cb.message:
        await cb.message.edit_text(text)  # type: ignore[union-attr]


@router.callback_query(F.data.startswith("cv:"))
async def cb_conv_b(cb: CallbackQuery, service: BotService) -> None:
    code = resolve_lang((cb.data or "")[3:])
    await cb.answer()
    if code and cb.message:
        await cb.message.edit_text(await service.set_conversation_b(cb.from_user.id, code))  # type: ignore[union-attr]


@router.callback_query(F.data == "clone:go")
async def cb_clone_go(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    bot, chat_id, tg_id, _ = _cb_ctx(cb)
    await service.create_clone(bot, chat_id, tg_id)


@router.callback_query(F.data == "clone:replace")
async def cb_clone_replace(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    bot, chat_id, tg_id, _ = _cb_ctx(cb)
    await service.create_clone(bot, chat_id, tg_id, confirmed=True)


@router.callback_query(F.data.startswith("sp:"))
async def cb_speed(cb: CallbackQuery, service: BotService) -> None:
    try:
        value = float((cb.data or "")[3:])
    except ValueError:
        await cb.answer()
        return
    text = await service.set_speed(cb.from_user.id, value)
    await cb.answer(text)
    if cb.message:
        await cb.message.edit_text(text)  # type: ignore[union-attr]


@router.callback_query(F.data == "clone:cancel")
async def cb_clone_cancel(cb: CallbackQuery, service: BotService) -> None:
    await cb.answer()
    bot, chat_id, tg_id, _ = _cb_ctx(cb)
    await service.cancel_clone(bot, chat_id, tg_id)
