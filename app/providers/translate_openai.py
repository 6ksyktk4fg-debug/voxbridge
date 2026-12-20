"""Traduction via une API de chat compatible OpenAI (OpenAI ou DeepSeek)."""

from __future__ import annotations

import logging

import httpx

from ..constants import build_translation_prompt
from .base import (
    ProviderError,
    ProviderNotConfigured,
    TranslateProvider,
    TranslationResult,
    http_error_message,
)

log = logging.getLogger(__name__)


def max_tokens_for(text: str, multiplier: float = 1.0) -> int:
    """Budget de sortie large : les modèles de raisonnement (deepseek-flash) comptent
    leurs tokens de réflexion dans `max_tokens` ; un budget trop juste renvoie un
    `content` vide alors que la réponse a bien été produite (finish_reason = stop)."""
    base = max(1024, min(8192, int(len(text) * 3 + 512)))
    return max(1024, min(8192, int(base * multiplier)))


def clean_output(text: str) -> str:
    out = text.strip()
    for q in ('"', "«", "»", "“", "”"):
        if len(out) >= 2 and out.startswith(q) and out.endswith(q if q != "«" else "»"):
            out = out[1:-1].strip()
    return out


class ChatCompletionTranslator(TranslateProvider):
    name = "openai"
    stage = "Traduction"

    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        base_url: str,
        model: str,
        fallback_model: str | None = None,
    ):
        self.client = client
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.fallback_model = fallback_model or None

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def _call(
        self, model: str, system: str, text: str, budget_multiplier: float = 1.0
    ) -> TranslationResult:
        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": max_tokens_for(text, budget_multiplier),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": text}],
        }
        try:
            resp = await self.client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
        except httpx.HTTPError as exc:
            log.warning("Traduction %s réseau : %s", self.name, type(exc).__name__)
            raise ProviderError(self.stage, "Traduction : fournisseur injoignable") from exc
        if resp.status_code != 200:
            log.warning("Traduction %s HTTP %s : %s", self.name, resp.status_code, resp.text[:300])
            raise ProviderError(
                self.stage, http_error_message(self.stage, resp.status_code), resp.status_code
            )
        body = resp.json()
        try:
            content = body["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(self.stage, "Traduction : réponse inattendue") from exc
        if not content.strip() and budget_multiplier < 4.0:
            log.warning(
                "Traduction %s/%s : réponse vide, nouvelle tentative avec un budget élargi",
                self.name,
                model,
            )
            return await self._call(model, system, text, budget_multiplier * 2)
        if not content.strip():
            raise ProviderError(self.stage, "Traduction : réponse vide du modèle")
        usage = body.get("usage") or {}
        result = TranslationResult(
            text=clean_output(content),
            model=body.get("model") or model,
            tokens_in=usage.get("prompt_tokens"),
            tokens_out=usage.get("completion_tokens"),
        )
        if result.tokens_total is not None:
            log.info(
                "Traduction %s/%s : %s tokens (in=%s, out=%s)",
                self.name,
                result.model,
                result.tokens_total,
                result.tokens_in,
                result.tokens_out,
            )
        return result

    async def translate(
        self, text: str, source: str, target: str, target_variant: str | None = None
    ) -> TranslationResult:
        if not self.configured:
            raise ProviderNotConfigured(self.stage, f"Traduction : clé {self.name} manquante")
        system = build_translation_prompt(source, target, target_variant)
        try:
            return await self._call(self.model, system, text)
        except ProviderError as exc:
            retryable = exc.status is None or exc.status >= 500 or exc.status in (400, 404)
            if self.fallback_model and self.fallback_model != self.model and retryable:
                log.warning("Traduction : bascule sur le modèle de secours %s", self.fallback_model)
                return await self._call(self.fallback_model, system, text)
            raise


class OpenAITranslator(ChatCompletionTranslator):
    name = "openai"

    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = "gpt-4o-mini"):
        super().__init__(client, api_key, "https://api.openai.com/v1", model)
