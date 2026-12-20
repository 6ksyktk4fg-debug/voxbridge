"""STT ElevenLabs Scribe (/v1/speech-to-text)."""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from ..constants import ISO3_TO_CODE
from .base import ProviderError, ProviderNotConfigured, STTProvider, STTResult, http_error_message

log = logging.getLogger(__name__)
ELEVEN_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"


class ElevenLabsSTT(STTProvider):
    name = "elevenlabs"

    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = "scribe_v2"):
        self.client = client
        self.api_key = api_key
        self.model = model

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def transcribe(self, path: Path, language: str | None = None) -> STTResult:
        if not self.configured:
            raise ProviderNotConfigured("STT", "STT : ELEVENLABS_API_KEY manquante")
        data = {"model_id": self.model}
        if language:
            data["language_code"] = language
        try:
            with path.open("rb") as fh:
                resp = await self.client.post(
                    ELEVEN_STT_URL,
                    headers={"xi-api-key": self.api_key},
                    data=data,
                    files={"file": (path.name, fh, "audio/mpeg")},
                )
        except httpx.HTTPError as exc:
            log.warning("STT ElevenLabs réseau : %s", type(exc).__name__)
            raise ProviderError("STT", "STT : fournisseur injoignable") from exc
        if resp.status_code != 200:
            log.warning("STT ElevenLabs HTTP %s : %s", resp.status_code, resp.text[:300])
            raise ProviderError(
                "STT", http_error_message("STT", resp.status_code), resp.status_code
            )
        body = resp.json()
        raw = (body.get("language_code") or "").lower()
        lang = ISO3_TO_CODE.get(raw) or (raw if len(raw) == 2 else None)
        return STTResult(
            text=(body.get("text") or "").strip(), language=lang or language, model=self.model
        )
