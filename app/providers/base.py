"""Interfaces des fournisseurs STT / traduction / TTS."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class ProviderError(Exception):
    """Erreur renvoyée par un fournisseur distant (message sûr, sans secret)."""

    def __init__(self, stage: str, message: str, status: int | None = None):
        super().__init__(message)
        self.stage = stage
        self.status = status
        self.message = message


class ProviderNotConfigured(ProviderError):
    def __init__(self, stage: str, message: str = "fournisseur non configuré"):
        super().__init__(stage, message, None)


@dataclass
class STTResult:
    text: str
    language: str | None = None
    duration_s: float | None = None
    model: str = ""


@dataclass
class TranslationResult:
    text: str
    model: str = ""
    tokens_in: int | None = None
    tokens_out: int | None = None

    @property
    def tokens_total(self) -> int | None:
        if self.tokens_in is None and self.tokens_out is None:
            return None
        return (self.tokens_in or 0) + (self.tokens_out or 0)


@dataclass
class TTSResult:
    audio: bytes
    model: str
    characters: int
    extra: dict[str, Any] = field(default_factory=dict)


def http_error_message(stage: str, status: int) -> str:
    if status in (401, 403):
        return f"{stage} : clé API refusée"
    if status == 429:
        return f"{stage} : quota ou limite de débit atteint"
    if status >= 500:
        return f"{stage} : fournisseur indisponible"
    return f"{stage} : requête refusée ({status})"


class STTProvider(ABC):
    name: str = "stt"

    @property
    @abstractmethod
    def configured(self) -> bool: ...

    @abstractmethod
    async def transcribe(self, path: Path, language: str | None = None) -> STTResult: ...


class TranslateProvider(ABC):
    name: str = "translate"

    @property
    @abstractmethod
    def configured(self) -> bool: ...

    @abstractmethod
    async def translate(
        self, text: str, source: str, target: str, target_variant: str | None = None
    ) -> TranslationResult: ...


class TTSProvider(ABC):
    name: str = "tts"

    @property
    @abstractmethod
    def configured(self) -> bool: ...

    @abstractmethod
    async def synthesize(
        self,
        text: str,
        voice_id: str,
        model_id: str,
        language_code: str | None = None,
        speed: float | None = None,
    ) -> TTSResult: ...
