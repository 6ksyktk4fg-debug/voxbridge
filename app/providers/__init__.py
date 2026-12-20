"""Fabrique des fournisseurs, choisis par variables d'environnement."""

from __future__ import annotations

import httpx

from ..config import Settings
from .base import STTProvider, TranslateProvider
from .stt_elevenlabs import ElevenLabsSTT
from .stt_openai import OpenAISTT
from .translate_deepseek import DeepSeekTranslator
from .translate_openai import OpenAITranslator
from .tts_elevenlabs import ElevenLabsTTS


def make_stt(settings: Settings, client: httpx.AsyncClient) -> STTProvider:
    if settings.stt_provider == "elevenlabs":
        return ElevenLabsSTT(client, settings.elevenlabs_api_key, settings.eleven_stt_model)
    return OpenAISTT(client, settings.openai_api_key, settings.stt_model)


def make_translator(settings: Settings, client: httpx.AsyncClient) -> TranslateProvider:
    if settings.translate_provider == "openai":
        model = settings.translate_model
        if model.startswith("deepseek"):
            model = settings.openai_translate_model
        return OpenAITranslator(client, settings.openai_api_key, model)
    return DeepSeekTranslator(
        client,
        settings.deepseek_api_key,
        settings.deepseek_base_url,
        settings.translate_model,
        settings.translate_model_fallback,
    )


def make_tts(settings: Settings, client: httpx.AsyncClient) -> ElevenLabsTTS:
    return ElevenLabsTTS(client, settings.elevenlabs_api_key)
