"""STT OpenAI : whisper-1 (verbose_json, langue détectée) ou gpt-4o-mini-transcribe."""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from ..constants import WHISPER_NAME_TO_CODE
from .base import ProviderError, ProviderNotConfigured, STTProvider, STTResult, http_error_message

log = logging.getLogger(__name__)
OPENAI_STT_URL = "https://api.openai.com/v1/audio/transcriptions"


class OpenAISTT(STTProvider):
    name = "openai"

    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = "whisper-1"):
        self.client = client
        self.api_key = api_key
        self.model = model

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def transcribe(self, path: Path, language: str | None = None) -> STTResult:
        if not self.configured:
            raise ProviderNotConfigured("STT", "STT : OPENAI_API_KEY manquante")
        verbose = self.model.startswith("whisper")
        data = {"model": self.model, "response_format": "verbose_json" if verbose else "json"}
        if language:
            data["language"] = language
        try:
            with path.open("rb") as fh:
                resp = await self.client.post(
                    OPENAI_STT_URL,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    data=data,
                    files={"file": (path.name, fh, "audio/mpeg")},
                )
        except httpx.HTTPError as exc:
            log.warning("STT OpenAI réseau : %s", type(exc).__name__)
            raise ProviderError("STT", "STT : fournisseur injoignable") from exc
        if resp.status_code != 200:
            log.warning("STT OpenAI HTTP %s : %s", resp.status_code, resp.text[:300])
            raise ProviderError(
                "STT", http_error_message("STT", resp.status_code), resp.status_code
            )
        body = resp.json()
        lang_raw = (body.get("language") or "").lower()
        lang = WHISPER_NAME_TO_CODE.get(lang_raw) or (lang_raw if len(lang_raw) == 2 else None)
        return STTResult(
            text=(body.get("text") or "").strip(),
            language=lang or language,
            duration_s=body.get("duration"),
            model=self.model,
        )
