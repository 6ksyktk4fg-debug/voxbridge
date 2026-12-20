"""TTS + gestion des voix ElevenLabs."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import httpx

from ..constants import MODELS_WITHOUT_LANGUAGE_CODE
from .base import ProviderError, ProviderNotConfigured, TTSProvider, TTSResult, http_error_message

log = logging.getLogger(__name__)
ELEVEN_BASE = "https://api.elevenlabs.io/v1"
DEFAULT_VOICE_SETTINGS = {
    "stability": 0.5,
    "similarity_boost": 0.8,
    "style": 0.0,
    "use_speaker_boost": True,
}


class ElevenLabsTTS(TTSProvider):
    name = "elevenlabs"

    def __init__(self, client: httpx.AsyncClient, api_key: str):
        self.client = client
        self.api_key = api_key

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {"xi-api-key": self.api_key}

    def _require(self, stage: str = "TTS") -> None:
        if not self.configured:
            raise ProviderNotConfigured(stage, f"{stage} : ELEVENLABS_API_KEY manquante")

    async def _get(self, path: str, stage: str) -> Any:
        self._require(stage)
        try:
            resp = await self.client.get(f"{ELEVEN_BASE}{path}", headers=self._headers())
        except httpx.HTTPError as exc:
            raise ProviderError(stage, f"{stage} : ElevenLabs injoignable") from exc
        if resp.status_code != 200:
            log.warning("ElevenLabs GET %s HTTP %s : %s", path, resp.status_code, resp.text[:300])
            raise ProviderError(
                stage, http_error_message(stage, resp.status_code), resp.status_code
            )
        return resp.json()

    async def synthesize(
        self,
        text: str,
        voice_id: str,
        model_id: str,
        language_code: str | None = None,
        speed: float | None = None,
    ) -> TTSResult:
        self._require()
        voice_settings: dict[str, Any] = dict(DEFAULT_VOICE_SETTINGS)
        if speed is not None:
            voice_settings["speed"] = round(speed, 3)
        body: dict[str, Any] = {
            "text": text,
            "model_id": model_id,
            "voice_settings": voice_settings,
        }
        if language_code and model_id not in MODELS_WITHOUT_LANGUAGE_CODE:
            body["language_code"] = language_code
        try:
            resp = await self.client.post(
                f"{ELEVEN_BASE}/text-to-speech/{voice_id}",
                params={"output_format": "mp3_44100_128"},
                headers={**self._headers(), "Accept": "audio/mpeg"},
                json=body,
            )
        except httpx.HTTPError as exc:
            log.warning("TTS réseau : %s", type(exc).__name__)
            raise ProviderError("TTS", "TTS : ElevenLabs injoignable") from exc
        if resp.status_code != 200:
            log.warning("TTS HTTP %s : %s", resp.status_code, resp.text[:300])
            msg = http_error_message("TTS", resp.status_code)
            if resp.status_code == 404:
                msg = "TTS : voix introuvable sur le compte ElevenLabs"
            raise ProviderError("TTS", msg, resp.status_code)
        return TTSResult(audio=resp.content, model=model_id, characters=len(text))

    async def list_models(self) -> list[dict[str, Any]]:
        data = await self._get("/models", "Modèles")
        return data if isinstance(data, list) else []

    async def list_voices(self) -> list[dict[str, Any]]:
        data = await self._get("/voices", "Voix")
        return list(data.get("voices", [])) if isinstance(data, dict) else []

    async def subscription(self) -> dict[str, Any]:
        data = await self._get("/user/subscription", "Abonnement")
        return data if isinstance(data, dict) else {}

    async def add_voice(
        self, name: str, files: list[Path], description: str, labels: dict[str, str]
    ) -> str:
        self._require("Clonage")
        handles = [p.open("rb") for p in files]
        try:
            multipart = [
                ("files", (p.name, fh, "audio/wav")) for p, fh in zip(files, handles, strict=True)
            ]
            resp = await self.client.post(
                f"{ELEVEN_BASE}/voices/add",
                headers=self._headers(),
                data={"name": name, "description": description, "labels": json.dumps(labels)},
                files=multipart,
                timeout=180,
            )
        except httpx.HTTPError as exc:
            raise ProviderError("Clonage", "Clonage : ElevenLabs injoignable") from exc
        finally:
            for fh in handles:
                fh.close()
        if resp.status_code != 200:
            log.warning("Clonage HTTP %s : %s", resp.status_code, resp.text[:500])
            raise ProviderError("Clonage", clone_error_message(resp), resp.status_code)
        voice_id = (resp.json() or {}).get("voice_id")
        if not voice_id:
            raise ProviderError("Clonage", "Clonage : réponse ElevenLabs sans voice_id")
        return str(voice_id)


def clone_error_message(resp: httpx.Response) -> str:
    text = resp.text.lower()
    if "voice_limit" in text or "limit_reached" in text or "maximum amount" in text:
        return "quota"
    if resp.status_code in (401, 403):
        return "Clonage : clé API refusée ou plan insuffisant"
    if resp.status_code in (400, 422):
        return "sample"
    return http_error_message("Clonage", resp.status_code)
