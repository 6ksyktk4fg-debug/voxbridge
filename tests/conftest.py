"""Fixtures communes : aucun réseau, aucune clé réelle (valeurs factices uniquement)."""

from __future__ import annotations

import asyncio
import subprocess
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import respx

from app.config import Settings

FAKE_KEY = "test-key-not-a-secret"
VOICE_OWN = "voice-own-test"
VOICE_OTHER = "voice-other-test"
OWNER_ID = 111
TRANSCRIPT = "Bonjour, je voudrais un jus d'orange et appeler un taxi."
TRANSLATION = "Hola, quisiera un jugo de naranja y llamar un taxi."

ENV_VARS = [
    "DATA_DIR",
    "TELEGRAM_BOT_TOKEN",
    "ALLOWED_TELEGRAM_IDS",
    "OPENAI_API_KEY",
    "DEEPSEEK_API_KEY",
    "ELEVENLABS_API_KEY",
    "ELEVEN_VOICE_ID_OWN",
    "ELEVEN_VOICE_ID_OTHER",
    "WEB_ACCESS_TOKEN",
    "ADMIN_TOKEN",
    "STT_PROVIDER",
    "TRANSLATE_PROVIDER",
    "MAX_AUDIO_MB",
    "MAX_AUDIO_SECONDS",
]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def make_settings(tmp_path: Path, configured: bool = True, **overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "data_dir": tmp_path / "data",
        "allowed_telegram_ids": str(OWNER_ID),
        "telegram_bot_token": "",
        "openai_api_key": FAKE_KEY if configured else "",
        "deepseek_api_key": FAKE_KEY if configured else "",
        "elevenlabs_api_key": FAKE_KEY if configured else "",
        "eleven_voice_id_own": VOICE_OWN if configured else "",
        "eleven_voice_id_other": VOICE_OTHER if configured else "",
        "web_access_token": "web-token-test" if configured else "",
        "admin_token": "admin-token-test" if configured else "",
    }
    base.update(overrides)
    return Settings(**base)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


# ---- fichiers audio générés par FFmpeg lui-même ----------------------------------
def ffmpeg_tone(path: Path, seconds: float, freq: int = 440) -> Path:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={freq}:duration={seconds}",
            "-ac",
            "1",
            str(path),
        ],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("media")


@pytest.fixture(scope="session")
def speech_wav(media_dir: Path) -> Path:
    return ffmpeg_tone(media_dir / "speech.wav", 2.0)


@pytest.fixture(scope="session")
def long_wav(media_dir: Path) -> Path:
    return ffmpeg_tone(media_dir / "long.wav", 3.0)


@pytest.fixture(scope="session")
def tts_mp3_bytes(media_dir: Path) -> bytes:
    return ffmpeg_tone(media_dir / "tts.mp3", 1.5, 660).read_bytes()


# ---- mocks des fournisseurs -------------------------------------------------------
async def _slow(response: httpx.Response) -> httpx.Response:
    await asyncio.sleep(0.01)  # latence simulée -> timings non nuls
    return response


@pytest.fixture
def providers(tts_mp3_bytes: bytes) -> Iterator[SimpleNamespace]:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as router:
        stt = router.post("https://api.openai.com/v1/audio/transcriptions").mock(
            side_effect=lambda req: _slow(
                httpx.Response(
                    200, json={"text": TRANSCRIPT, "language": "french", "duration": 2.0}
                )
            )
        )
        translate = router.post("https://api.deepseek.com/v1/chat/completions").mock(
            side_effect=lambda req: _slow(
                httpx.Response(
                    200,
                    json={
                        "model": "deepseek-flash",
                        "choices": [{"message": {"role": "assistant", "content": TRANSLATION}}],
                        "usage": {
                            "prompt_tokens": 120,
                            "completion_tokens": 20,
                            "total_tokens": 140,
                        },
                    },
                )
            )
        )
        tts = router.post(url__regex=r"https://api\.elevenlabs\.io/v1/text-to-speech/.+").mock(
            side_effect=lambda req: _slow(
                httpx.Response(200, content=tts_mp3_bytes, headers={"content-type": "audio/mpeg"})
            )
        )
        subscription = router.get("https://api.elevenlabs.io/v1/user/subscription").respond(
            200,
            json={
                "tier": "payg",
                "character_count": 0,
                "character_limit": 37472,
                "voice_limit": 3,
                "voice_slots_used": 0,
            },
        )
        clone = router.post("https://api.elevenlabs.io/v1/voices/add").respond(
            200, json={"voice_id": "cloned-voice-test"}
        )
        voices = router.get("https://api.elevenlabs.io/v1/voices").respond(
            200, json={"voices": [{"voice_id": "v1", "name": "Roger", "labels": {}}]}
        )
        models = router.get("https://api.elevenlabs.io/v1/models").respond(
            200,
            json=[
                {
                    "model_id": "eleven_multilingual_v2",
                    "name": "Multilingual v2",
                    "can_do_text_to_speech": True,
                    "languages": [{"language_id": "fr"}],
                },
                {"model_id": "eleven_english_sts_v2", "can_do_text_to_speech": False},
            ],
        )
        yield SimpleNamespace(
            router=router,
            stt=stt,
            translate=translate,
            tts=tts,
            subscription=subscription,
            clone=clone,
            voices=voices,
            models=models,
        )


def total_provider_calls(p: SimpleNamespace) -> int:
    return sum(r.call_count for r in (p.stt, p.translate, p.tts, p.clone, p.subscription))


@pytest.fixture
async def services(settings: Settings) -> AsyncIterator[Any]:
    from app.pipeline import build_services, close_services

    svc = await build_services(settings)
    try:
        yield svc
    finally:
        await close_services(svc)


# ---- faux bot Telegram (enregistre les appels) -------------------------------------------
class FakeBot:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []
        self._mid = 100

    def _rec(self, name: str, args: tuple, kwargs: dict) -> SimpleNamespace:
        self.calls.append((name, args, kwargs))
        self._mid += 1
        return SimpleNamespace(message_id=self._mid)

    def named(self, name: str) -> list[tuple[tuple, dict]]:
        return [(a, k) for n, a, k in self.calls if n == name]

    def texts(self) -> list[str]:
        out = []
        for n, a, k in self.calls:
            if n in {"send_message", "edit_message_text"}:
                out.append(k.get("text") or (a[1] if n == "send_message" else a[0]))
        return out

    async def send_message(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("send_message", a, k)

    async def edit_message_text(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("edit_message_text", a, k)

    async def edit_message_reply_markup(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("edit_message_reply_markup", a, k)

    async def delete_message(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("delete_message", a, k)

    async def send_voice(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("send_voice", a, k)

    async def send_audio(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("send_audio", a, k)

    async def send_document(self, *a: Any, **k: Any) -> SimpleNamespace:
        return self._rec("send_document", a, k)


@pytest.fixture
def fake_bot() -> FakeBot:
    return FakeBot()
