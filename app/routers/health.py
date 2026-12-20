"""Santé et état de configuration (publics, sans secret)."""

from __future__ import annotations

import time

from fastapi import APIRouter, Request

from ..audio import ffmpeg_available
from ..constants import APP_VERSION, LANGUAGES, TTS_SUPPORTED

router = APIRouter()


@router.get("/health")
async def health(request: Request) -> dict:
    services = request.app.state.services
    return {
        "status": "ok",
        "version": APP_VERSION,
        "uptime_s": int(time.monotonic() - services.started_at),
    }


@router.get("/api/config/status")
async def config_status(request: Request) -> dict:
    services = request.app.state.services
    s = services.settings
    db_voice = await services.db.default_voice_id()
    return {
        "version": APP_VERSION,
        "providers": {
            "stt": {
                "provider": s.stt_provider,
                "model": s.stt_model if s.stt_provider == "openai" else s.eleven_stt_model,
                "configured": s.stt_configured,
            },
            "translate": {
                "provider": s.translate_provider,
                "model": s.translate_model,
                "configured": s.translate_configured,
            },
            "tts": {
                "provider": "elevenlabs",
                "model": s.eleven_tts_model,
                "model_stable": s.eleven_tts_model_stable,
                "model_fast": s.eleven_tts_model_fast,
                "speed_mode": s.tts_speed_mode,
                "speed": s.tts_speed if s.tts_speed_mode != "native" else s.eleven_tts_speed_native,
                "configured": s.tts_configured,
            },
        },
        "telegram": {
            "configured": bool(s.telegram_bot_token),
            "running": services.bot_running,
            "mode": s.telegram_mode,
            "allowed_ids_defined": bool(s.allowed_ids),
        },
        "voices": {
            "own_defined": bool(db_voice or s.eleven_voice_id_own),
            "own_source": "db" if db_voice else ("env" if s.eleven_voice_id_own else None),
            "other_defined": bool(s.eleven_voice_id_other),
        },
        "web_access_configured": bool(s.web_access_token),
        "admin_configured": bool(s.admin_token),
        "ffmpeg": ffmpeg_available(),
        "defaults": {
            "source_lang": s.default_source_lang,
            "target_lang": s.default_target_lang,
            "conversation_mode": s.conversation_mode,
        },
        "audio_ttl_hours": s.audio_ttl_hours,
        "max_audio_mb": s.max_audio_mb,
        "max_audio_seconds": s.max_audio_seconds,
    }


@router.get("/api/languages")
async def languages() -> list[dict]:
    return [
        {
            "code": code,
            "label": info["label"],
            "tts_supported": code in TTS_SUPPORTED,
            "variant": info["variant"],
        }
        for code, info in LANGUAGES.items()
    ]
