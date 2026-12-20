"""Routes de traduction protégées par WEB_ACCESS_TOKEN."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from .. import audio as audio_tools
from ..constants import MAX_SYNTH_CHARS, resolve_lang
from ..models import SettingsIn, SynthesizeIn
from ..pipeline import PipelineError, Services
from ..security import (
    audio_signature,
    audio_signature_valid,
    require_link_token,
    require_web,
    require_web_or_token,
    save_upload_limited,
)

router = APIRouter(prefix="/api", dependencies=[Depends(require_web)])
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _services(request: Request) -> Services:
    return request.app.state.services


async def _web_user(services: Services) -> int:
    return await services.db.get_or_create_user(services.settings.owner_tg_id)


def _parse_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "oui"}


def _settings_out(st: dict, services: Services) -> dict:
    speed, speed_mode = services.pipeline.effective_speed(st.get("tts_speed"))
    return {
        "default_source_lang": st["source_lang"],
        "default_target_lang": st["target_lang"],
        "mode": st["mode"],
        "voice": st["voice"],
        "conversation_mode": bool(st["conversation_mode"]),
        "conv_lang_a": st["conv_lang_a"],
        "conv_lang_b": st["conv_lang_b"],
        "conv_turn": st["conv_turn"],
        "tts_speed": speed,
        "tts_speed_mode": speed_mode,
    }


async def check_input_audio(services: Services, path: Path) -> float:
    try:
        duration = await audio_tools.probe_duration(path)
    except audio_tools.AudioError as exc:
        raise HTTPException(422, "Fichier audio illisible.") from exc
    if duration > services.settings.max_audio_seconds:
        raise HTTPException(
            422,
            f"Audio trop long ({int(duration)} s, max {services.settings.max_audio_seconds} s).",
        )
    return duration


@router.post("/translate")
async def translate(
    request: Request,
    audio: UploadFile | None = File(None),
    text: str | None = Form(None),
    source_lang: str = Form("auto"),
    target_lang: str = Form(...),
    mode: str = Form("verify"),
    voice: str = Form("own"),
    generate_audio: str | None = Form(None),
    fast: str | None = Form(None),
) -> dict:
    services = _services(request)
    s = services.settings
    has_audio = audio is not None and bool(audio.filename or audio.size)
    has_text = bool(text and text.strip())
    if has_audio == has_text:
        raise HTTPException(400, "Fournir exactement un champ : « audio » ou « text ».")
    target = resolve_lang(target_lang)
    source = resolve_lang(source_lang, allow_auto=True) or "auto"
    if not target:
        raise HTTPException(422, "Langue cible inconnue.")
    if mode not in {"verify", "express"}:
        raise HTTPException(422, "mode doit valoir « verify » ou « express ».")
    if voice not in {"own", "other"}:
        raise HTTPException(422, "voice doit valoir « own » ou « other ».")
    gen = _parse_bool(generate_audio, mode == "express")
    user_id = await _web_user(services)

    path: Path | None = None
    try:
        if has_audio:
            length = request.headers.get("content-length")
            if length and length.isdigit() and int(length) > s.max_audio_bytes + 1024 * 1024:
                raise HTTPException(413, f"Fichier trop volumineux (max {s.max_audio_mb} Mo).")
            path = await save_upload_limited(audio, s.tmp_dir, s.max_audio_bytes)  # type: ignore[arg-type]
            await check_input_audio(services, path)
        result = await services.pipeline.run(
            user_id=user_id,
            target_lang=target,
            source_lang=source,
            audio_path=path,
            text=None if has_audio else text,
            voice=voice,
            generate_audio=gen,
            kind="web",
            fast=_parse_bool(fast, False),
        )
    finally:
        if path is not None:
            audio_tools.safe_unlink(path, s.data_dir)
    return result.public()


@router.post("/synthesize")
async def synthesize(request: Request, body: SynthesizeIn) -> dict:
    services = _services(request)
    if len(body.text) > MAX_SYNTH_CHARS:
        raise HTTPException(413, f"Texte trop long (max {MAX_SYNTH_CHARS} caractères).")
    target = resolve_lang(body.target_lang)
    if not target:
        raise HTTPException(422, "Langue cible inconnue.")
    user_id = await _web_user(services)
    pipe = services.pipeline
    if body.job_id:
        job = await services.db.get_job(body.job_id)
        if not job or job["user_id"] != user_id:
            raise HTTPException(404, "Demande introuvable.")
        override = (
            body.text if body.text.strip() != (job.get("translation") or "").strip() else None
        )
        result = await pipe.synthesize_job(
            body.job_id, voice=body.voice, fast=body.fast, translation_override=override
        )
    else:
        result = await pipe.synthesize_text(
            user_id=user_id, text=body.text, target_lang=target, voice=body.voice, fast=body.fast
        )
    out = result.public()
    return {
        "job_id": out["job_id"],
        "audio": out["audio"],
        "timings_ms": {"tts": out["timings_ms"].get("tts", 0)},
        "characters_used": out["characters_used"],
    }


@router.get("/audio/{audio_id}")
async def get_audio(request: Request, audio_id: str) -> FileResponse:
    services = _services(request)
    if not UUID_RE.match(audio_id):
        raise HTTPException(404, "Audio introuvable.")
    row = await services.db.get_audio(audio_id)
    if not row or not Path(row["path_mp3"]).is_file():
        raise HTTPException(404, "Audio introuvable ou expiré.")
    return FileResponse(
        row["path_mp3"], media_type="audio/mpeg", filename=f"voxbridge-{audio_id[:8]}.mp3"
    )


@router.get("/history")
async def history(request: Request, limit: int = Query(20, ge=1, le=200)) -> list[dict]:
    services = _services(request)
    user_id = await _web_user(services)
    jobs = await services.db.list_jobs(user_id, limit)
    return [
        {
            "job_id": j["id"],
            "kind": j["kind"],
            "state": j["state"],
            "source_lang": j["source_lang"],
            "target_lang": j["target_lang"],
            "transcript": j["transcript"],
            "translation": j["translation"],
            "timings_ms": j["timings"],
            "audio_id": j["audio_id"],
            "created_at": j["created_at"],
        }
        for j in jobs
    ]


@router.get("/stats")
async def stats(request: Request) -> dict:
    return await _services(request).pipeline.stats()


@router.get("/settings")
async def get_settings_route(request: Request) -> dict:
    services = _services(request)
    return _settings_out(await services.db.get_settings(await _web_user(services)), services)


@router.post("/settings")
async def post_settings(request: Request, body: SettingsIn) -> dict:
    services = _services(request)
    fields: dict = {}
    if body.default_source_lang is not None:
        src = resolve_lang(body.default_source_lang, allow_auto=True)
        if not src:
            raise HTTPException(422, "Langue source inconnue.")
        fields["source_lang"] = src
    for key_in, key_db in (
        ("default_target_lang", "target_lang"),
        ("conv_lang_a", "conv_lang_a"),
        ("conv_lang_b", "conv_lang_b"),
    ):
        value = getattr(body, key_in)
        if value is not None:
            code = resolve_lang(value)
            if not code:
                raise HTTPException(422, f"Langue inconnue : {key_in}.")
            fields[key_db] = code
    if body.mode:
        fields["mode"] = body.mode
    if body.voice:
        fields["voice"] = body.voice
    if body.conversation_mode is not None:
        fields["conversation_mode"] = body.conversation_mode
    if body.tts_speed is not None:
        fields["tts_speed"] = round(body.tts_speed, 3)
    st = await services.db.update_settings(await _web_user(services), **fields)
    return _settings_out(st, services)


link_router = APIRouter()


@link_router.get("/tr", dependencies=[Depends(require_link_token)])
async def tr_get(
    request: Request,
    q: str = Query(..., min_length=1, max_length=MAX_SYNTH_CHARS),
    t: str = Query("", description="langue cible"),
    token: str = Query(""),
    audio: int = Query(0),
    json_out_tr: int = Query(0, alias="json"),
    tg_out: int = Query(0, alias="tg"),
    url_out: int = Query(0, alias="url"),
    fmt: str = Query("mp3", pattern="^(mp3|ogg)$"),
    voice: str = Query("own", pattern="^(own|other)$"),
) -> Response:
    """Version courte pour un clavier : texte -> traduction (ou audio, lien, URL)."""
    return await _tr_core(
        request,
        q,
        t,
        voice,
        bool(audio) or bool(json_out_tr) or bool(tg_out) or bool(url_out),
        want_json=bool(json_out_tr),
        want_tg=bool(tg_out),
        want_url=bool(url_out),
        fmt=fmt,
    )


@link_router.get("/audio/{audio_id}/{fmt}")
async def link_audio_fmt(
    request: Request, audio_id: str, fmt: str, sig: str = Query("")
) -> FileResponse:
    """Lecture d'un audio via lien signé en MP3 ou en OGG/Opus (vocal)."""
    services = _services(request)
    if fmt not in ("mp3", "ogg"):
        raise HTTPException(404, "Format audio inconnu.")
    if not audio_signature_valid(audio_id, sig, services.settings.link_token):
        raise HTTPException(401, "Lien audio invalide ou expiré.")
    if not UUID_RE.match(audio_id):
        raise HTTPException(404, "Audio introuvable.")
    user_id = await _web_user(services)
    row = await services.db.get_audio(audio_id)
    if not row or int(row.get("user_id") or 0) not in (0, user_id):
        raise HTTPException(404, "Audio introuvable.")
    path = Path(row[f"path_{fmt}"] or "")
    if not path.name or not path.exists():
        raise HTTPException(404, "Audio expiré (purge après 24 h).")
    media = "audio/ogg" if fmt == "ogg" else "audio/mpeg"
    return FileResponse(path, media_type=media, filename=f"voxbridge-{audio_id[:8]}.{fmt}")


@link_router.get("/audio/{audio_id}")
async def link_audio(request: Request, audio_id: str, sig: str = Query("")) -> FileResponse:
    """Lecture d'un audio via lien signé (aucun jeton dans l'URL)."""
    services = _services(request)
    if not audio_signature_valid(audio_id, sig, services.settings.link_token):
        raise HTTPException(401, "Lien audio invalide ou expiré.")
    if not UUID_RE.match(audio_id):
        raise HTTPException(404, "Audio introuvable.")
    user_id = await _web_user(services)
    row = await services.db.get_audio(audio_id)
    if not row or int(row.get("user_id") or 0) not in (0, user_id):
        raise HTTPException(404, "Audio introuvable.")
    path = Path(row["path_mp3"])
    if not path.exists():
        raise HTTPException(404, "Audio expiré (purge après 24 h).")
    return FileResponse(path, media_type="audio/mpeg", filename=f"voxbridge-{audio_id[:8]}.mp3")


@link_router.post("/tr", dependencies=[Depends(require_link_token)])
async def tr_post(request: Request) -> Response:
    """Variante JSON pour les Skills qui préfèrent POST : {"q": ..., "t": ..., "audio": true}."""
    try:
        body = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "Corps JSON invalide.") from exc
    q = str(body.get("q") or body.get("text") or "").strip()
    if not q:
        raise HTTPException(400, "Champ q (texte) requis.")
    if len(q) > MAX_SYNTH_CHARS:
        raise HTTPException(413, f"Texte trop long (max {MAX_SYNTH_CHARS} caractères).")
    voice = str(body.get("voice") or "own")
    if voice not in ("own", "other"):
        raise HTTPException(400, "voice doit valoir own ou other.")
    fmt_in = str(body.get("fmt") or "mp3")
    if fmt_in not in ("mp3", "ogg"):
        fmt_in = "mp3"
    return await _tr_core(
        request,
        q,
        str(body.get("t") or body.get("to") or ""),
        voice,
        bool(body.get("audio")) or bool(body.get("json")) or bool(body.get("url")),
        want_json=bool(body.get("json")),
        want_url=bool(body.get("url")),
        fmt=fmt_in,
    )


async def _send_telegram_audio(res: Any, settings: Any) -> str | None:
    """Dépose le vocal (OGG) et le MP3 dans la conversation Telegram du propriétaire."""
    token = settings.telegram_bot_token
    chat = settings.owner_tg_id
    if not token or not chat or not res.audio or not res.audio.path_ogg:
        return None
    base = f"https://api.telegram.org/bot{token}"
    caption = (res.translation or "")[:900]
    try:
        ogg = await asyncio.to_thread(Path(res.audio.path_ogg).read_bytes)
        mp3 = await asyncio.to_thread(Path(res.audio.path_mp3).read_bytes)
    except OSError as exc:
        return f"Lecture audio impossible : {exc}"
    async with httpx.AsyncClient(timeout=90) as client:
        try:
            r1 = await client.post(
                f"{base}/sendVoice",
                data={"chat_id": chat, "caption": caption},
                files={"voice": ("voxbridge.ogg", ogg, "audio/ogg")},
            )
            r2 = await client.post(
                f"{base}/sendAudio",
                data={"chat_id": chat, "title": f"VoxBridge — {res.target_lang}"},
                files={"audio": ("voxbridge.mp3", mp3, "audio/mpeg")},
            )
        except httpx.HTTPError as exc:
            return f"Envoi Telegram impossible : {type(exc).__name__}"
    ok = r1.status_code == 200 and r2.status_code == 200
    return "ok" if ok else f"Telegram a répondu {r1.status_code}/{r2.status_code}"


async def _tr_core(
    request: Request,
    q: str,
    t: str,
    voice: str,
    audio: bool,
    want_json: bool = False,
    want_tg: bool = False,
    want_url: bool = False,
    fmt: str = "mp3",
) -> Response:
    services = _services(request)
    user_id = await _web_user(services)
    st = await services.db.get_settings(user_id)
    target = resolve_lang(t) if t else st["target_lang"]
    if not target or target == "auto":
        raise HTTPException(400, "Langue cible invalide.")
    try:
        res = await services.pipeline.run(
            user_id=user_id,
            target_lang=target,
            source_lang="auto",
            text=q,
            voice=voice,
            generate_audio=audio,
            kind="link",
        )
    except PipelineError as exc:
        return JSONResponse(pipeline_error_payload(exc), status_code=exc.status)
    if not audio:
        return Response(
            content=res.translation,
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    if not res.audio:
        raise HTTPException(502, "Génération audio impossible.")
    if want_url:
        base = services.settings.public_base_url.rstrip("/") or str(request.base_url).rstrip("/")
        sig = audio_signature(res.audio.id, services.settings.link_token)
        suffix = "" if fmt == "mp3" else f"/{fmt}"
        return Response(
            content=f"{base}/audio/{res.audio.id}{suffix}?sig={sig}",
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    if want_tg:
        envoi = await _send_telegram_audio(res, services.settings)
        suffix = (
            "\n✅ Vocal + MP3 envoyés dans Telegram."
            if envoi == "ok"
            else f"\n⚠️ Envoi Telegram : {envoi or 'non configuré'}"
        )
        return Response(
            content=(res.translation or "") + suffix,
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    if want_json:
        base = services.settings.public_base_url.rstrip("/") or str(request.base_url).rstrip("/")
        return JSONResponse(
            {
                "text": res.translation,
                "source_text": res.transcript,
                "target_lang": res.target_lang,
                "audio_url": (
                    f"{base}/audio/{res.audio.id}?sig="
                    f"{audio_signature(res.audio.id, services.settings.link_token)}"
                ),
                "duration_s": res.audio.duration_s,
            }
        )
    data = await asyncio.to_thread(Path(res.audio.path_mp3).read_bytes)
    return Response(
        content=data,
        media_type="audio/mpeg",
        headers={
            "Content-Disposition": f'inline; filename="voxbridge-{res.target_lang}.mp3"',
            "Cache-Control": "no-store",
        },
    )


quick_router = APIRouter(prefix="/api")


@quick_router.get("/quick", dependencies=[Depends(require_web_or_token)])
async def quick(
    request: Request,
    text: str = Query(..., min_length=1, max_length=MAX_SYNTH_CHARS),
    to: str = Query("", description="langue cible (code ou libellé)"),
    voice: str = Query("own", pattern="^(own|other)$"),
    fmt: str = Query("mp3", pattern="^(mp3|ogg)$"),
    json_out: int = Query(0, alias="json"),
    text_out: int = Query(0),
) -> Response:
    """Texte -> traduction -> audio, en un seul appel (claviers iOS, raccourcis)."""
    services = _services(request)
    user_id = await _web_user(services)
    st = await services.db.get_settings(user_id)
    target = resolve_lang(to) if to else st["target_lang"]
    if not target or target == "auto":
        raise HTTPException(400, "Langue cible invalide.")
    try:
        res = await services.pipeline.run(
            user_id=user_id,
            target_lang=target,
            source_lang="auto",
            text=text,
            voice=voice,
            generate_audio=not text_out,
            kind="quick",
        )
    except PipelineError as exc:
        payload = pipeline_error_payload(exc)
        return JSONResponse(payload, status_code=exc.status)
    if text_out:
        # Claviers qui insèrent du texte : traduction seule, aucun crédit TTS consommé.
        return Response(
            content=res.translation,
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )
    if not res.audio:
        raise HTTPException(502, "Génération audio impossible.")
    path = res.audio.path_ogg if (fmt == "ogg" and res.audio.path_ogg) else res.audio.path_mp3
    data = await asyncio.to_thread(Path(path).read_bytes)
    if json_out:
        return JSONResponse(
            {
                "translation": res.translation,
                "target_lang": res.target_lang,
                "audio_url": f"/api/audio/{res.audio.id}",
                "duration_s": res.audio.duration_s,
                "timings_ms": res.timings_ms,
            }
        )
    media = "audio/ogg" if fmt == "ogg" else "audio/mpeg"
    return Response(
        content=data,
        media_type=media,
        headers={
            "Content-Disposition": f'inline; filename="voxbridge-{res.target_lang}.{fmt}"',
            "Cache-Control": "no-store",
        },
    )


def pipeline_error_payload(exc: PipelineError) -> dict:
    return {"detail": exc.message, "code": exc.code, "job_id": exc.job_id}


# ---------------------------------------------------------------------------
# Clavier iOS / raccourcis : texte saisi -> vocal anonymisé vers Signal / WhatsApp
# ---------------------------------------------------------------------------
def _anon_keyboard(rooms: list[dict[str, str]], max_items: int = 10) -> dict[str, Any]:
    rows: list[list[dict[str, str]]] = [
        [{"text": f"🎭 {r['name'][:32]}", "callback_data": f"anr:{i}"}]
        for i, r in enumerate(rooms[:max_items])
    ]
    rows.append([{"text": "❌ Annuler", "callback_data": "anx"}])
    return {"inline_keyboard": rows}


@link_router.get("/anonq", dependencies=[Depends(require_link_token)])
async def anonq(
    request: Request,
    q: str = Query(..., min_length=1, max_length=MAX_SYNTH_CHARS),
    token: str = Query(""),
) -> Response:
    """Un clavier n'affiche pas de dialogue : on pousse le choix du salon dans Telegram.

    Réponse = une phrase courte, insérable telle quelle dans le champ de saisie.
    Aucun crédit TTS n'est consommé ici : la synthèse part au tap sur un salon.
    """
    services = _services(request)
    service = getattr(services, "bot_service", None)
    text = " ".join(q.split()).strip()
    if not text:
        return Response("⚠ Texte vide.", media_type="text/plain; charset=utf-8")
    if service is None or not service.signal.configured:
        return Response("⚠ Anonymisation non configurée.", media_type="text/plain; charset=utf-8")
    try:
        rooms = await service.signal.rooms()
    except Exception:  # noqa: BLE001
        return Response(
            "⚠ Pont Signal/WhatsApp injoignable.", media_type="text/plain; charset=utf-8"
        )
    if not rooms:
        return Response("⚠ Aucune conversation pontée.", media_type="text/plain; charset=utf-8")

    tg_id = services.settings.owner_tg_id
    service.anon_sessions[tg_id] = {"text": text, "rooms": rooms}
    payload = {
        "chat_id": tg_id,
        "text": (
            f"⌨️ Texte reçu du clavier :\n« {text[:700]} »\n\n"
            "Choisis la conversation qui doit recevoir ce vocal "
            "(voix étrangère, texte ci-dessus) :"
        ),
        "reply_markup": _anon_keyboard(rooms),
    }
    token_tg = services.settings.telegram_bot_token
    if not token_tg:
        return Response("⚠ Bot Telegram non configuré.", media_type="text/plain; charset=utf-8")
    try:
        resp = await services.http.post(
            f"https://api.telegram.org/bot{token_tg}/sendMessage", json=payload, timeout=25
        )
        if resp.status_code != 200:
            return Response(
                "⚠ Telegram a refusé le message.", media_type="text/plain; charset=utf-8"
            )
    except httpx.HTTPError:
        return Response("⚠ Telegram injoignable.", media_type="text/plain; charset=utf-8")
    return Response(
        "✅ Texte reçu — choisis le salon dans Telegram (VoxBridge).",
        media_type="text/plain; charset=utf-8",
    )


# ---------------------------------------------------------------------------
# Clavier iOS / raccourcis : texte saisi -> traduction -> note vocale WhatsApp
# avec la voix du propriétaire (pas d'anonymisation : le pont envoie depuis son compte)
# ---------------------------------------------------------------------------
def _wa_keyboard(rooms: list[dict[str, str]], max_items: int = 40) -> dict[str, Any]:
    """Boutons : conversations WhatsApp (route clavier /waq).

    Deux boutons par ligne : au-delà d'une dizaine de conversations pontées, une
    seule colonne limitée à 10 boutons masque silencieusement les contacts dont le
    nom vient après le 10e (« Alice Martin »).
    """
    pairs: list[list[dict[str, str]]] = []
    for i, r in enumerate(rooms[:max_items]):
        btn = {"text": f"💬 {r['name'][:24]}", "callback_data": f"war:{i}"}
        if i % 2 == 0:
            pairs.append([btn])
        else:
            pairs[-1].append(btn)
    pairs.append([{"text": "❌ Annuler", "callback_data": "wax"}])
    return {"inline_keyboard": pairs}


@link_router.get("/waq", dependencies=[Depends(require_link_token)])
async def waq(
    request: Request,
    q: str = Query(..., min_length=1, max_length=MAX_SYNTH_CHARS),
    token: str = Query(""),
    t: str = Query(""),
) -> Response:
    """Clavier iOS : texte -> traduction -> proposition d'envoi WhatsApp.

    La traduction part **tout de suite** (chemin du pipeline, donc même prompt et même
    variante que /tr : aucun crédit TTS) et le choix du destinataire est poussé dans
    Telegram, un bouton par conversation WhatsApp. Le tap synthétise avec la **voix de
    l'utilisateur dans la langue cible** et dépose une vraie note vocale par le pont mautrix.

    Réponse = une phrase courte, insérable telle quelle dans le champ de saisie.
    """
    services = _services(request)
    service = getattr(services, "bot_service", None)
    text = " ".join(q.split()).strip()
    if not text:
        return Response("⚠ Texte vide.", media_type="text/plain; charset=utf-8")
    if service is None or not service.signal.configured:
        return Response(
            "⚠ Envoi WhatsApp non configuré.", media_type="text/plain; charset=utf-8"
        )
    target = resolve_lang(t) if t else services.settings.default_target_lang
    if not target:
        return Response("⚠ Langue cible invalide.", media_type="text/plain; charset=utf-8")
    token_tg = services.settings.telegram_bot_token
    if not token_tg:
        return Response("⚠ Bot Telegram non configuré.", media_type="text/plain; charset=utf-8")
    try:
        rooms = await service.signal.rooms(network="whatsapp", max_items=40)
    except Exception:  # noqa: BLE001
        return Response("⚠ Pont WhatsApp injoignable.", media_type="text/plain; charset=utf-8")
    if not rooms:
        return Response(
            "⚠ Aucune conversation WhatsApp pontée (échange d'abord un message).",
            media_type="text/plain; charset=utf-8",
        )
    try:
        uid = await services.db.get_or_create_user(services.settings.owner_tg_id)
        res = await services.pipeline.run(
            user_id=uid,
            target_lang=target,
            source_lang="auto",
            text=text,
            voice="own",
            generate_audio=False,  # aucun crédit TTS avant le choix du destinataire
            kind="translate",
        )
    except PipelineError as exc:
        return Response(f"⚠ {exc.message}", media_type="text/plain; charset=utf-8")
    except Exception:  # noqa: BLE001
        return Response("⚠ Traduction impossible.", media_type="text/plain; charset=utf-8")
    translation = (res.translation or "").strip() or text
    tg_id = services.settings.owner_tg_id
    tempo = services.pipeline.effective_speed(None)[0]
    service.anon_sessions[tg_id] = {
        "text": translation,
        "source": text,
        "rooms": rooms,
        "voice_id": services.settings.eleven_voice_id_own,
        "language": target,
        "tempo": tempo,
        "label": "whatsapp",
    }
    payload = {
        "chat_id": tg_id,
        "text": (
            "⌨️ Clavier → WhatsApp\n"
            f"Source : « {text[:400]} »\n"
            f"Traduit ({target}) : « {translation[:400]} »\n\n"
            "Choisis la conversation WhatsApp qui recevra ce vocal (ta voix) :"
        ),
        "reply_markup": _wa_keyboard(rooms),
    }
    try:
        resp = await services.http.post(
            f"https://api.telegram.org/bot{token_tg}/sendMessage", json=payload, timeout=25
        )
        if resp.status_code != 200:
            return Response(
                "⚠ Telegram a refusé le message.", media_type="text/plain; charset=utf-8"
            )
    except httpx.HTTPError:
        return Response("⚠ Telegram injoignable.", media_type="text/plain; charset=utf-8")
    return Response(
        "✅ Traduit — choisis la conversation WhatsApp dans Telegram (VoxBridge).",
        media_type="text/plain; charset=utf-8",
    )
