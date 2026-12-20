from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.constants import build_translation_prompt
from app.pipeline import PipelineError
from tests.conftest import TRANSCRIPT, TRANSLATION, VOICE_OWN, make_settings

pytestmark = pytest.mark.anyio


async def test_full_chain_timings_and_characters(services, providers, speech_wav: Path) -> None:
    uid = await services.db.get_or_create_user(111)
    res = await services.pipeline.run(
        user_id=uid, target_lang="es", audio_path=speech_wav, voice="own", generate_audio=True
    )
    assert res.transcript == TRANSCRIPT
    assert res.detected_source_lang == "fr"
    assert res.translation == TRANSLATION
    assert res.characters_used == len(TRANSLATION)
    t = res.timings_ms
    assert set(t) == {"stt", "translate", "tts", "total"}
    assert all(isinstance(v, int) for v in t.values())
    assert t["stt"] >= 10 and t["translate"] >= 10 and t["tts"] >= 10
    assert t["total"] >= t["stt"] + t["translate"] + t["tts"]
    assert res.audio is not None
    assert res.audio.path_mp3.exists() and res.audio.path_ogg and res.audio.path_ogg.exists()
    assert res.audio.duration_s > 1.0
    assert not list(services.settings.audio_dir.glob("*.raw.mp3"))  # brut supprimé
    job = await services.db.get_job(res.job_id)
    assert job["state"] == "generated" and job["chars_tts"] == len(TRANSLATION)
    assert json.loads(job["timings_json"]) == t
    # ordre des appels et voix utilisée
    assert providers.stt.call_count == 1 and providers.translate.call_count == 1
    tts_req = providers.tts.calls.last.request
    assert tts_req.url.path.endswith(f"/text-to-speech/{VOICE_OWN}")
    assert tts_req.url.params["output_format"] == "mp3_44100_128"
    body = json.loads(tts_req.content)
    assert body["model_id"] == "eleven_v4"  # défaut figé (§3 ter)
    assert body["language_code"] == "es"
    assert "speed" not in body["voice_settings"]  # mode post : jamais de speed natif
    # traduction : prompt es-DO, température 0.2
    tr_body = json.loads(providers.translate.calls.last.request.content)
    assert tr_body["temperature"] == 0.2
    assert "République dominicaine" in tr_body["messages"][0]["content"]
    assert tr_body["max_tokens"] >= 64
    assert await services.db.usage_sum("tts") == len(TRANSLATION)
    assert await services.db.usage_sum("translate") == 140


async def test_tts_failure_marks_job_failed(services, providers) -> None:
    providers.tts.mock(side_effect=None, return_value=httpx.Response(502, text="upstream boom"))
    uid = await services.db.get_or_create_user(111)
    with pytest.raises(PipelineError) as err:
        await services.pipeline.run(
            user_id=uid, target_lang="es", text="Bonjour", generate_audio=True
        )
    exc = err.value
    assert exc.status_code == 502
    assert "indisponible" in exc.message
    assert "test-key" not in exc.message and "boom" not in exc.message
    job = await services.db.get_job(exc.job_id)
    assert job["state"] == "failed"
    assert job["translation"] == TRANSLATION  # la traduction reste récupérable


async def test_verify_then_generate_once(services, providers) -> None:
    uid = await services.db.get_or_create_user(111)
    res = await services.pipeline.run(user_id=uid, target_lang="es", text="Bonjour")
    assert res.audio is None and res.state == "pending" and res.characters_used == 0
    assert providers.tts.call_count == 0
    gen = await services.pipeline.synthesize_job(res.job_id)
    assert gen.audio is not None and providers.tts.call_count == 1
    again = await services.pipeline.synthesize_job(res.job_id)
    assert again.audio.id == gen.audio.id and providers.tts.call_count == 1


async def test_cancelled_job_never_synthesized(services, providers) -> None:
    uid = await services.db.get_or_create_user(111)
    res = await services.pipeline.run(user_id=uid, target_lang="es", text="Bonjour")
    assert await services.pipeline.cancel_job(res.job_id)
    with pytest.raises(PipelineError):
        await services.pipeline.synthesize_job(res.job_id)
    assert providers.tts.call_count == 0


async def test_own_voice_missing_clear_error(tmp_path, providers) -> None:
    from app.pipeline import build_services, close_services

    svc = await build_services(make_settings(tmp_path, eleven_voice_id_own=""))
    try:
        uid = await svc.db.get_or_create_user(111)
        with pytest.raises(PipelineError) as err:
            await svc.pipeline.run(user_id=uid, target_lang="es", text="Hola", generate_audio=True)
        assert err.value.status_code == 409 and "/cloner" in err.value.message
        assert providers.tts.call_count == 0
        # la voix « other » reste utilisable
        res = await svc.pipeline.run(
            user_id=uid, target_lang="es", text="Hola", voice="other", generate_audio=True
        )
        assert res.audio is not None
    finally:
        await close_services(svc)


async def test_db_voice_has_priority_over_env(services, providers) -> None:
    uid = await services.db.get_or_create_user(111)
    await services.db.add_voice_profile(uid, "db-voice", "VoxBridge")
    assert await services.pipeline.own_voice_id() == "db-voice"
    await services.pipeline.run(user_id=uid, target_lang="es", text="Bonjour", generate_audio=True)
    assert providers.tts.calls.last.request.url.path.endswith("/text-to-speech/db-voice")


async def test_fast_model_sends_language_code(services, providers) -> None:
    uid = await services.db.get_or_create_user(111)
    await services.pipeline.run(
        user_id=uid, target_lang="en", text="Bonjour", generate_audio=True, fast=True
    )
    body = json.loads(providers.tts.calls.last.request.content)
    assert body["model_id"] == "eleven_flash_v2_5" and body["language_code"] == "en"


async def test_deepseek_fallback_model(services, providers) -> None:
    responses = iter(
        [
            httpx.Response(503, text="overloaded"),
            httpx.Response(
                200,
                json={"choices": [{"message": {"content": "Hello"}}], "model": "deepseek-v4-pro"},
            ),
        ]
    )
    providers.translate.mock(side_effect=lambda req: next(responses))
    uid = await services.db.get_or_create_user(111)
    res = await services.pipeline.run(user_id=uid, target_lang="en", text="Bonjour")
    assert res.translation == "Hello"
    models = [json.loads(c.request.content)["model"] for c in providers.translate.calls]
    assert models == ["deepseek-flash", "deepseek-v4-pro"]


async def test_text_truncated_in_db(services, providers) -> None:
    uid = await services.db.get_or_create_user(111)
    res = await services.pipeline.run(user_id=uid, target_lang="es", text="a" * 7000)
    job = await services.db.get_job(res.job_id)
    assert len(job["transcript"]) == 5000


async def test_purge_removes_files_and_rows(services, providers) -> None:
    uid = await services.db.get_or_create_user(111)
    res = await services.pipeline.run(
        user_id=uid, target_lang="es", text="Bonjour", generate_audio=True
    )
    assert await services.pipeline.purge_expired() == 0
    assert await services.pipeline.purge_expired(ttl_hours=-1) == 1
    assert not res.audio.path_mp3.exists()
    assert await services.db.get_audio(res.audio.id) is None


def test_prompt_variant_only_for_spanish() -> None:
    es = build_translation_prompt("fr", "es", "es-DO")
    assert "vosotros" in es and "carro" in es and "ustedes" in es
    en = build_translation_prompt("fr", "en", "es-DO")
    assert "vosotros" not in en
    assert "ne réponds QUE par la traduction" in en


# ---- vitesse (§3 ter) ---------------------------------------------------------------
async def _tts_run(svc, **kw):
    uid = await svc.db.get_or_create_user(111)
    return await svc.pipeline.run(
        user_id=uid, target_lang="es", text="Bonjour", generate_audio=True, **kw
    )


async def _baseline_duration(tmp_path, providers) -> float:
    from app.pipeline import build_services, close_services

    svc = await build_services(make_settings(tmp_path / "base", tts_speed=1.0))
    try:
        return (await _tts_run(svc)).audio.duration_s
    finally:
        await close_services(svc)


async def test_post_mode_default_slows_with_atempo(tmp_path, services, providers) -> None:
    base = await _baseline_duration(tmp_path, providers)
    res = await _tts_run(services)
    body = json.loads(providers.tts.calls.last.request.content)
    assert "speed" not in body["voice_settings"]
    assert res.audio.duration_s == pytest.approx(base / 0.92, rel=0.04)


async def test_speed_one_means_no_processing(tmp_path, providers) -> None:
    from app.pipeline import build_services, close_services

    svc = await build_services(make_settings(tmp_path, tts_speed=1.0))
    try:
        plan = svc.pipeline.speed_plan("eleven_v4", None)
        assert plan.native is None and plan.atempo is None
    finally:
        await close_services(svc)


async def test_native_mode_multilingual_sends_speed_without_atempo(tmp_path, providers) -> None:
    from app.pipeline import build_services, close_services

    base = await _baseline_duration(tmp_path, providers)
    svc = await build_services(
        make_settings(
            tmp_path / "n", tts_speed_mode="native", eleven_tts_model="eleven_multilingual_v2"
        )
    )
    try:
        res = await _tts_run(svc)
        body = json.loads(providers.tts.calls.last.request.content)
        assert body["voice_settings"]["speed"] == 0.85
        assert "language_code" not in body
        assert res.audio.duration_s == pytest.approx(base, rel=0.04)  # pas de cumul
    finally:
        await close_services(svc)


async def test_native_mode_v4_falls_back_to_atempo(tmp_path, providers) -> None:
    from app.pipeline import build_services, close_services

    base = await _baseline_duration(tmp_path, providers)
    svc = await build_services(make_settings(tmp_path / "v4", tts_speed_mode="native"))
    try:
        plan = svc.pipeline.speed_plan("eleven_v4", None)
        assert plan.native == 0.85 and plan.atempo == 0.85
        res = await _tts_run(svc)
        assert res.audio.duration_s == pytest.approx(base / 0.85, rel=0.04)
    finally:
        await close_services(svc)


async def test_user_speed_overrides_default(tmp_path, services, providers) -> None:
    base = await _baseline_duration(tmp_path, providers)
    uid = await services.db.get_or_create_user(111)
    await services.db.update_settings(uid, tts_speed=1.08)
    assert services.pipeline.effective_speed(1.08) == (1.08, "post")
    res = await _tts_run(services)
    assert res.audio.duration_s == pytest.approx(base / 1.08, rel=0.04)


async def test_tts_falls_back_to_stable_model(services, providers, tts_mp3_bytes) -> None:
    responses = iter(
        [
            httpx.Response(422, json={"detail": "model not available"}),
            httpx.Response(200, content=tts_mp3_bytes),
        ]
    )
    providers.tts.mock(side_effect=lambda req: next(responses))
    res = await _tts_run(services)
    assert res.audio is not None
    bodies = [json.loads(c.request.content) for c in providers.tts.calls]
    assert [b["model_id"] for b in bodies] == ["eleven_v4", "eleven_multilingual_v2"]
    assert "language_code" not in bodies[1]


async def test_tts_no_fallback_on_quota(services, providers) -> None:
    providers.tts.mock(side_effect=None, return_value=httpx.Response(429, text="quota"))
    with pytest.raises(PipelineError) as err:
        await _tts_run(services)
    assert err.value.status_code == 502 and providers.tts.call_count == 1


async def test_settings_migration_adds_speed_column(tmp_path) -> None:
    import aiosqlite

    from app.db import Database

    path = tmp_path / "old.db"
    async with aiosqlite.connect(path) as conn:
        await conn.execute(
            "CREATE TABLE settings(user_id INTEGER PRIMARY KEY, source_lang TEXT, target_lang TEXT,"
            " mode TEXT, voice TEXT, conversation_mode INTEGER, conv_lang_a TEXT, conv_lang_b TEXT,"
            " conv_turn TEXT, updated_at TEXT)"
        )
        await conn.commit()
    db = Database(
        path,
        defaults={
            "source_lang": "auto",
            "target_lang": "es",
            "mode": "verify",
            "voice": "own",
            "conversation_mode": False,
            "conv_lang_a": "fr",
            "conv_lang_b": "es",
            "conv_turn": "a",
            "tts_speed": None,
        },
    )
    await db.connect()
    try:
        st = await db.update_settings(1, tts_speed=0.85)
        assert st["tts_speed"] == 0.85
    finally:
        await db.close()
