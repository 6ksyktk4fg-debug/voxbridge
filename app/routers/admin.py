"""Routes d'administration protégées par ADMIN_TOKEN."""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.datastructures import UploadFile

from .. import audio as audio_tools
from ..pipeline import CLONE_NAME, Services
from ..providers.base import ProviderError, ProviderNotConfigured
from ..security import require_admin, save_upload_limited

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


def _services(request: Request) -> Services:
    return request.app.state.services


def _provider_http(exc: ProviderError) -> HTTPException:
    return HTTPException(503 if isinstance(exc, ProviderNotConfigured) else 502, exc.message)


@router.post("/voices/clone")
async def clone_voice(request: Request) -> dict:
    services = _services(request)
    s = services.settings
    form = await request.form(max_files=5)
    name = str(form.get("name") or CLONE_NAME).strip()[:100] or CLONE_NAME
    uploads = [
        f for f in [*form.getlist("files[]"), *form.getlist("files")] if isinstance(f, UploadFile)
    ]
    if not uploads:
        raise HTTPException(422, "Aucun échantillon (champ files[]).")
    replace = str(form.get("replace") or "").strip().lower() in {"1", "true", "yes", "oui"}
    if await services.pipeline.own_voice_id() and not replace:
        raise HTTPException(
            409,
            "Un clone actif existe déjà : renvoyer avec replace=true pour le remplacer "
            "(consomme un slot de voix).",
        )
    saved: list[Path] = []
    try:
        for up in uploads[:3]:
            saved.append(await save_upload_limited(up, s.clone_dir, s.max_audio_bytes))
        user_id = await services.db.get_or_create_user(s.owner_tg_id)
        result = await services.pipeline.clone_voice(user_id, saved, name)
    finally:
        for p in saved:
            audio_tools.safe_unlink(p, s.data_dir)
    return {"voice_id": result["voice_id"], "name": result["name"]}


@router.get("/voices")
async def list_voices(request: Request) -> list[dict]:
    try:
        voices = await _services(request).tts.list_voices()
    except ProviderError as exc:
        raise _provider_http(exc) from exc
    return [
        {
            "voice_id": v.get("voice_id"),
            "name": v.get("name"),
            "category": v.get("category"),
            "labels": v.get("labels") or {},
        }
        for v in voices
    ]


@router.post("/purge")
async def purge(request: Request) -> dict:
    return {"deleted": await _services(request).pipeline.purge_expired()}


@router.get("/models/tts")
async def tts_models(request: Request) -> list[dict]:
    try:
        models = await _services(request).tts.list_models()
    except ProviderError as exc:
        raise _provider_http(exc) from exc
    return [
        {
            "model_id": m.get("model_id"),
            "name": m.get("name"),
            "languages": [lang.get("language_id") for lang in m.get("languages") or []],
        }
        for m in models
        if m.get("can_do_text_to_speech")
    ]
