from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import FAKE_KEY, TRANSLATION, make_settings

WEB = {"Authorization": "Bearer web-token-test"}
ADMIN = {"Authorization": "Bearer admin-token-test"}


@pytest.fixture
def client(tmp_path: Path, providers) -> Iterator[TestClient]:
    with TestClient(create_app(make_settings(tmp_path))) as c:
        yield c


def test_health_without_any_secret(tmp_path: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path, configured=False))) as c:
        r = c.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok" and body["version"] == "1.0.0"
        assert isinstance(body["uptime_s"], int)
        st = c.get("/api/config/status").json()
        assert st["providers"]["tts"]["configured"] is False
        assert st["voices"] == {"own_defined": False, "own_source": None, "other_defined": False}
        assert st["telegram"]["configured"] is False
        # sans jeton web configuré : refus explicite
        assert c.post("/api/translate", data={"text": "a", "target_lang": "es"}).status_code == 503
        assert (Path(tmp_path) / "data" / "audio").is_dir()


def test_config_status_reveals_no_values(client: TestClient) -> None:
    r = client.get("/api/config/status")
    assert r.status_code == 200
    st = r.json()
    assert st["providers"]["stt"]["configured"] is True
    assert st["voices"]["own_defined"] is True and st["voices"]["other_defined"] is True
    for secret in (FAKE_KEY, "voice-own-test", "voice-other-test", "web-token-test"):
        assert secret not in r.text


def test_languages(client: TestClient) -> None:
    langs = {lang["code"]: lang for lang in client.get("/api/languages").json()}
    for code in ("fr", "en", "es", "it", "de", "pt", "ar", "zh", "ru", "ja"):
        assert code in langs
    assert langs["es"]["label"] == "Espagnol (République dominicaine)"
    assert langs["es"]["variant"] == "es-DO"


def test_translate_verify_has_no_audio(client: TestClient, providers) -> None:
    r = client.post(
        "/api/translate",
        headers=WEB,
        data={"text": "Bonjour", "target_lang": "Espagnol", "mode": "verify"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["audio"] is None and body["translation"] == TRANSLATION
    assert body["target_lang"] == "es" and body["characters_used"] == 0
    assert providers.tts.call_count == 0


def test_translate_express_audio_then_purge_404(
    client: TestClient, providers, speech_wav: Path
) -> None:
    with speech_wav.open("rb") as fh:
        r = client.post(
            "/api/translate",
            headers=WEB,
            files={"audio": ("voice.wav", fh, "audio/wav")},
            data={"target_lang": "es", "mode": "express"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["detected_source_lang"] == "fr"
    audio = body["audio"]
    assert audio and audio["format"] == "mp3" and audio["url"] == f"/api/audio/{audio['id']}"
    assert body["characters_used"] == len(body["translation"])
    assert body["timings_ms"]["total"] >= body["timings_ms"]["tts"] > 0

    got = client.get(audio["url"], headers=WEB)
    assert got.status_code == 200
    assert got.headers["content-type"] == "audio/mpeg"
    assert got.headers["content-disposition"].startswith("attachment")
    assert client.get(audio["url"]).status_code == 401  # jeton requis

    services = client.app.state.services
    client.portal.call(
        services.db.conn.execute, "UPDATE audios SET created_at = '2000-01-01T00:00:00Z'"
    )
    client.portal.call(services.db.conn.commit)
    purged = client.post("/admin/purge", headers=ADMIN)
    assert purged.json() == {"deleted": 1}
    assert client.get(audio["url"], headers=WEB).status_code == 404


def test_translate_requires_exactly_one_input(client: TestClient, speech_wav: Path) -> None:
    assert client.post("/api/translate", headers=WEB, data={"target_lang": "es"}).status_code == 400
    with speech_wav.open("rb") as fh:
        r = client.post(
            "/api/translate",
            headers=WEB,
            files={"audio": ("v.wav", fh)},
            data={"text": "x", "target_lang": "es"},
        )
    assert r.status_code == 400


def test_audio_too_long_rejected(tmp_path: Path, providers, long_wav: Path) -> None:
    with TestClient(create_app(make_settings(tmp_path, max_audio_seconds=1))) as c:
        with long_wav.open("rb") as fh:
            r = c.post(
                "/api/translate",
                headers=WEB,
                files={"audio": ("v.wav", fh)},
                data={"target_lang": "es"},
            )
        assert r.status_code == 422
        assert providers.stt.call_count == 0


def test_synthesize_limit_and_ok(client: TestClient, providers) -> None:
    r = client.post("/api/synthesize", headers=WEB, json={"text": "x" * 2001, "target_lang": "en"})
    assert r.status_code == 413
    r = client.post(
        "/api/synthesize",
        headers=WEB,
        json={"text": "Hello there", "target_lang": "en", "voice": "other"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["audio"]["format"] == "mp3" and body["timings_ms"]["tts"] > 0
    assert body["characters_used"] == len("Hello there")
    assert providers.tts.calls.last.request.url.path.endswith("/voice-other-test")


def test_synthesize_attaches_to_verify_job(client: TestClient, providers) -> None:
    job = client.post(
        "/api/translate", headers=WEB, data={"text": "Bonjour", "target_lang": "es"}
    ).json()
    r = client.post(
        "/api/synthesize",
        headers=WEB,
        json={"text": job["translation"], "target_lang": "es", "job_id": job["job_id"]},
    )
    assert r.status_code == 200 and r.json()["job_id"] == job["job_id"]
    hist = client.get("/api/history?limit=5", headers=WEB).json()
    assert hist[0]["job_id"] == job["job_id"] and hist[0]["state"] == "generated"


def test_history_stats_settings(client: TestClient, providers) -> None:
    for text in ("Un", "Deux"):
        client.post("/api/translate", headers=WEB, data={"text": text, "target_lang": "es"})
    hist = client.get("/api/history?limit=20", headers=WEB).json()
    assert [h["transcript"] for h in hist][:2] == ["Deux", "Un"]
    assert hist[0]["created_at"].endswith("Z")
    stats = client.get("/api/stats", headers=WEB).json()
    assert stats["stages"]["translate"]["count"] >= 2
    assert stats["stages"]["translate"]["median_ms"] > 0
    assert "tts_characters_total" in stats
    r = client.post(
        "/api/settings",
        headers=WEB,
        json={
            "default_source_lang": "fr",
            "default_target_lang": "en",
            "mode": "express",
            "voice": "other",
        },
    )
    assert r.status_code == 200
    assert r.json()["default_target_lang"] == "en" and r.json()["mode"] == "express"
    assert client.get("/api/settings", headers=WEB).json()["voice"] == "other"
    assert (
        client.post(
            "/api/settings", headers=WEB, json={"default_target_lang": "klingon"}
        ).status_code
        == 422
    )


def test_admin_routes(client: TestClient, providers, speech_wav: Path) -> None:
    assert client.get("/admin/voices").status_code == 401
    assert client.get("/admin/voices", headers=WEB).status_code == 401
    voices = client.get("/admin/voices", headers=ADMIN).json()
    assert voices[0]["name"] == "Roger"
    models = client.get("/admin/models/tts", headers=ADMIN).json()
    assert [m["model_id"] for m in models] == ["eleven_multilingual_v2"]
    with speech_wav.open("rb") as fh:
        r = client.post(
            "/admin/voices/clone",
            headers=ADMIN,
            files=[("files[]", ("s.wav", fh, "audio/wav"))],
            data={"name": "Test"},
        )
    assert r.status_code == 409  # clone actif : remplacement à confirmer
    with speech_wav.open("rb") as fh:
        r = client.post(
            "/admin/voices/clone",
            headers=ADMIN,
            files=[("files[]", ("s.wav", fh, "audio/wav"))],
            data={"name": "Test", "replace": "true"},
        )
    assert r.status_code == 422  # 2 s < 60 s minimum
    assert providers.clone.call_count == 0


def test_pwa_served(client: TestClient) -> None:
    r = client.get("/")
    assert r.status_code == 200 and "VoxBridge" in r.text
    sw = client.get("/sw.js")
    assert sw.headers["service-worker-allowed"] == "/"
    assert client.get("/manifest.webmanifest").status_code == 200
    assert client.get("/app.js").status_code == 200


def test_speed_setting_and_status(client: TestClient) -> None:
    st = client.get("/api/config/status").json()["providers"]["tts"]
    assert st["model"] == "eleven_v4" and st["model_stable"] == "eleven_multilingual_v2"
    assert st["speed_mode"] == "post" and st["speed"] == 0.92
    cur = client.get("/api/settings", headers=WEB).json()
    assert cur["tts_speed"] == 0.92 and cur["tts_speed_mode"] == "post"
    r = client.post("/api/settings", headers=WEB, json={"tts_speed": 1.08})
    assert r.status_code == 200 and r.json()["tts_speed"] == 1.08
    assert client.post("/api/settings", headers=WEB, json={"tts_speed": 2.0}).status_code == 422
