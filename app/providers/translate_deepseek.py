"""Traduction DeepSeek (API compatible OpenAI), avec modèle de secours."""

from __future__ import annotations

import httpx

from .translate_openai import ChatCompletionTranslator


class DeepSeekTranslator(ChatCompletionTranslator):
    name = "deepseek"

    def __init__(
        self,
        client: httpx.AsyncClient,
        api_key: str,
        base_url: str = "https://api.deepseek.com/v1",
        model: str = "deepseek-flash",
        fallback_model: str | None = "deepseek-v4-pro",
    ):
        super().__init__(client, api_key, base_url, model, fallback_model)
