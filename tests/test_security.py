from __future__ import annotations

import hmac
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.types import Chat, Message, Update
from fastapi.testclient import TestClient

from app import security
from app.bot import texts as T
from app.bot.handlers import AccessMiddleware
from app.bot.runner import build_dispatcher
from app.main import create_app
from tests.conftest import OWNER_ID, make_settings, total_provider_calls

pytestmark = pytest.mark.anyio
INTRUDER = 999


class RecordingSession(BaseSession):
    """Session aiogram factice : aucune requête réseau vers Telegram."""

    def __init__(self) -> None:
        super().__init__()
        self.requests: list[Any] = []

    async def make_request(self, bot: Bot, method: Any, timeout: int | None = None) -> Any:
        self.requests.append(method)
        if getattr(method, "__returning__", None) is Message:
            return Message(
                message_id=len(self.requests),
                date=datetime.now(UTC),
                chat=Chat(id=getattr(method, "chat_id", 1), type="private"),
                text=getattr(method, "text", None),
            )
        return True

    async def stream_content(self, *args: Any, **kwargs: Any):  # pragma: no cover
        yield b""

    async def close(self) -> None:
        return None


def _update(user_id: int, **message: Any) -> dict:
    return {
        "update_id": 1,
        "message": {
            "message_id": 10,
            "date": 0,
            "chat": {"id": user_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "X"},
            **message,
        },
    }


async def test_unauthorized_telegram_user_triggers_no_provider_call(services, providers) -> None:
    session = RecordingSession()
    bot = Bot(token="123456:TEST-not-a-real-token", session=session)
    dp = build_dispatcher(services)
    for payload in (
        _update(INTRUDER, text="Bonjour, traduis ceci"),
        _update(
            INTRUDER,
            voice={"file_id": "f", "file_unique_id": "u", "duration": 3, "file_size": 1000},
        ),
        _update(INTRUDER, text="/cloner"),
    ):
        await dp.feed_update(bot, Update.model_validate(payload, context={"bot": bot}))
    assert total_provider_calls(providers) == 0
    texts = [getattr(m, "text", None) for m in session.requests]
    assert texts == [T.UNAUTHORIZED] * 3
    assert not any(type(m).__name__ in {"GetFile", "SendVoice"} for m in session.requests)
    assert await services.db.list_jobs(None, 10) == []

    # contrôle : l'utilisateur autorisé, lui, déclenche bien la chaîne
    await dp.feed_update(
        bot, Update.model_validate(_update(OWNER_ID, text="Bonjour"), context={"bot": bot})
    )
    assert providers.translate.call_count == 1 and providers.tts.call_count == 0


async def test_middleware_blocks_handler() -> None:
    mw = AccessMiddleware({OWNER_ID})
    handler = AsyncMock()
    event = SimpleNamespace(from_user=SimpleNamespace(id=INTRUDER), answer=AsyncMock())
    assert await mw(handler, event, {}) is None
    handler.assert_not_awaited()
    event.answer.assert_awaited_once_with(T.UNAUTHORIZED)
    ok = SimpleNamespace(from_user=SimpleNamespace(id=OWNER_ID), answer=AsyncMock())
    await mw(handler, ok, {})
    handler.assert_awaited_once()


def test_web_requires_bearer(tmp_path: Path, providers) -> None:
    with TestClient(create_app(make_settings(tmp_path))) as c:
        data = {"text": "Bonjour", "target_lang": "es"}
        assert c.post("/api/translate", data=data).status_code == 401
        assert (
            c.post(
                "/api/translate", data=data, headers={"Authorization": "Bearer wrong"}
            ).status_code
            == 401
        )
        assert (
            c.post(
                "/api/translate", data=data, headers={"Authorization": "Basic web-token-test"}
            ).status_code
            == 401
        )
        assert c.get("/api/history").status_code == 401
        assert total_provider_calls(providers) == 0
        assert (
            c.post(
                "/api/translate", data=data, headers={"Authorization": "Bearer web-token-test"}
            ).status_code
            == 200
        )


def test_upload_over_max_mb_rejected(tmp_path: Path, providers) -> None:
    with TestClient(create_app(make_settings(tmp_path, max_audio_mb=1))) as c:
        big = b"\0" * (1024 * 1024 + 10)
        r = c.post(
            "/api/translate",
            headers={"Authorization": "Bearer web-token-test"},
            files={"audio": ("big.ogg", big, "audio/ogg")},
            data={"target_lang": "es"},
        )
        assert r.status_code == 413
        assert total_provider_calls(providers) == 0
        assert not any((tmp_path / "data" / "tmp").iterdir())


async def test_bot_rejects_big_file(services, providers) -> None:
    from app.bot.handlers import on_audio

    answers: list[str] = []
    message = SimpleNamespace(
        voice=SimpleNamespace(file_size=services.settings.max_audio_bytes + 1, duration=5),
        audio=None,
        video_note=None,
        document=None,
        from_user=SimpleNamespace(id=OWNER_ID),
        chat=SimpleNamespace(id=OWNER_ID),
        bot=None,
        answer=AsyncMock(side_effect=lambda t, **k: answers.append(t)),
    )
    from app.bot.handlers import BotService

    await on_audio(message, BotService(services))
    assert answers == [T.TOO_BIG.format(mb=services.settings.max_audio_mb)]
    assert total_provider_calls(providers) == 0


def test_timing_safe_compare(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(security.hmac, "compare_digest", spy)
    assert security.tokens_equal("abc", "abc") is True
    assert security.tokens_equal("abd", "abc") is False
    assert len(calls) == 2
    assert security.tokens_equal("", "abc") is False
    assert security.tokens_equal("abc", "") is False  # jeton non configuré : jamais valide


def test_allowed_ids_parsing(tmp_path: Path) -> None:
    s = make_settings(tmp_path, allowed_telegram_ids=" 123456789, 42 ,abc,")
    assert s.allowed_ids == {123456789, 42}
    assert security.is_allowed_telegram(42, s)
    assert not security.is_allowed_telegram(7, s)
    assert not security.is_allowed_telegram(None, s)
