"""Schémas Pydantic d'entrée/sortie de l'API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class HealthOut(BaseModel):
    status: str = "ok"
    version: str
    uptime_s: int


class AudioOut(BaseModel):
    id: str
    url: str
    format: str = "mp3"
    duration_s: float


class TimingsOut(BaseModel):
    stt: int = 0
    translate: int = 0
    tts: int = 0
    total: int = 0


class TranslateOut(BaseModel):
    job_id: str
    transcript: str
    detected_source_lang: str | None
    target_lang: str
    translation: str
    audio: AudioOut | None
    timings_ms: TimingsOut
    characters_used: int
    state: str


class SynthesizeIn(BaseModel):
    text: str = Field(min_length=1)
    target_lang: str = "es"
    voice: Literal["own", "other"] = "own"
    fast: bool = False
    job_id: str | None = None


class SynthesizeOut(BaseModel):
    job_id: str
    audio: AudioOut | None
    timings_ms: TimingsOut
    characters_used: int


class SettingsIn(BaseModel):
    default_source_lang: str | None = None
    default_target_lang: str | None = None
    mode: Literal["verify", "express"] | None = None
    voice: Literal["own", "other"] | None = None
    conversation_mode: bool | None = None
    conv_lang_a: str | None = None
    conv_lang_b: str | None = None
    tts_speed: float | None = Field(default=None, ge=0.7, le=1.2)


class SettingsOut(BaseModel):
    default_source_lang: str
    default_target_lang: str
    mode: str
    voice: str
    conversation_mode: bool
    conv_lang_a: str
    conv_lang_b: str
    conv_turn: str
    tts_speed: float
    tts_speed_mode: str


class LanguageOut(BaseModel):
    code: str
    label: str
    tts_supported: bool
    variant: str | None = None


class HistoryItem(BaseModel):
    job_id: str
    kind: str | None
    state: str | None
    source_lang: str | None
    target_lang: str | None
    transcript: str | None
    translation: str | None
    timings_ms: dict[str, int]
    audio_id: str | None
    created_at: str


class CloneOut(BaseModel):
    voice_id: str
    name: str
