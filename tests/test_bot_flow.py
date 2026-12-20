from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.bot import texts as T
from app.bot.handlers import BotService
from tests.conftest import OWNER_ID, TRANSLATION, VOICE_OTHER, VOICE_OWN, ffmpeg_tone

pytestmark = pytest.mark.anyio
CHAT = OWNER_ID


def _last_keyboard_job(bot) -> str:
    _, kwargs = bot.named("edit_message_text")[-1]
    data = kwargs["reply_markup"].inline_keyboard[0][0].callback_data
    assert data.startswith("gen:")
    return data.split(":", 2)[2]


async def test_generate_button_triggers_tts(services, providers, fake_bot) -> None:
    bot_service = BotService(services)
    await bot_service.process_input(fake_bot, CHAT, OWNER_ID, text="Bonjour")
    assert providers.tts.call_count == 0  # vérification : rien sans action explicite
    card = fake_bot.named("edit_message_text")[-1][1]["text"]
    assert "Traduit (es)" in card and TRANSLATION in card and "🇩🇴" in card
    labels = [
        b.text
        for row in fake_bot.named("edit_message_text")[-1][1]["reply_markup"].inline_keyboard
        for b in row
    ]
    assert labels == [
        "🔊 Générer l'audio",
        "✏️ Corriger le texte",
        "🌐 Changer la langue",
        "❌ Annuler",
    ]
    job_id = _last_keyboard_job(fake_bot)
    job = await services.db.get_job(job_id)
    assert job["state"] == "pending"  # contexte persistant (survit à un redémarrage)

    # « nouveau » service = redémarrage du bot : le bouton fonctionne toujours
    await BotService(services).generate(fake_bot, CHAT, OWNER_ID, job_id, "own", 101)
    assert providers.tts.call_count == 1
    assert len(fake_bot.named("send_voice")) == 1
    assert len(fake_bot.named("send_document")) == 1
    assert (await services.db.get_job(job_id))["state"] == "generated"


async def test_cancel_button_does_not_trigger_tts(services, providers, fake_bot) -> None:
    bot_service = BotService(services)
    await bot_service.process_input(fake_bot, CHAT, OWNER_ID, text="Bonjour")
    job_id = _last_keyboard_job(fake_bot)
    await bot_service.cancel(fake_bot, CHAT, OWNER_ID, job_id, 101)
    assert (await services.db.get_job(job_id))["state"] == "cancelled"
    assert T.CANCELLED in fake_bot.texts()
    await bot_service.generate(fake_bot, CHAT, OWNER_ID, job_id, "own", None)  # appui tardif
    assert providers.tts.call_count == 0
    assert not fake_bot.named("send_voice")


async def test_edit_text_then_regenerate(services, providers, fake_bot) -> None:
    bot_service = BotService(services)
    await bot_service.process_input(fake_bot, CHAT, OWNER_ID, text="Bonjour")
    job_id = _last_keyboard_job(fake_bot)
    await bot_service.request_edit(fake_bot, CHAT, OWNER_ID, job_id, "own")
    await bot_service.handle_text(fake_bot, CHAT, OWNER_ID, "Hola, texto corregido.")
    assert providers.translate.call_count == 1  # pas de nouvelle traduction
    assert b"texto corregido" in providers.tts.calls.last.request.content
    assert (await services.db.get_job(job_id))["translation"] == "Hola, texto corregido."


async def test_express_single_message(
    services, providers, fake_bot, speech_wav: Path, tmp_path: Path
) -> None:
    bot_service = BotService(services)
    uid = await services.db.get_or_create_user(OWNER_ID)
    await services.db.update_settings(uid, mode="express")
    src = services.settings.tmp_dir / "voice.wav"
    src.write_bytes(speech_wav.read_bytes())
    await bot_service.handle_audio_file(fake_bot, CHAT, OWNER_ID, src)
    voices = fake_bot.named("send_voice")
    assert len(voices) == 1 and "caption" in voices[0][1]
    assert TRANSLATION[:20] in voices[0][1]["caption"]
    assert not fake_bot.named("send_document")
    assert not any(
        "reply_markup" in k and k["reply_markup"] for _, k in fake_bot.named("edit_message_text")
    )
    assert not src.exists()  # fichier entrant supprimé


async def test_conversation_alternates_own_then_other(services, providers, fake_bot) -> None:
    bot_service = BotService(services)
    uid = await services.db.get_or_create_user(OWNER_ID)
    await services.db.update_settings(uid, mode="express", source_lang="fr")
    text, ask_b = await bot_service.conversation(OWNER_ID, None)
    assert ask_b
    await bot_service.set_conversation_b(OWNER_ID, "es")

    await bot_service.process_input(fake_bot, CHAT, OWNER_ID, text="Bonjour")
    st = await services.db.get_settings(uid)
    assert st["conv_turn"] == "b"
    await bot_service.process_input(fake_bot, CHAT, OWNER_ID, text="Hola, ¿qué tal?")
    assert (await services.db.get_settings(uid))["conv_turn"] == "a"

    paths = [c.request.url.path for c in providers.tts.calls]
    assert paths[0].endswith(f"/{VOICE_OWN}") and paths[1].endswith(f"/{VOICE_OTHER}")
    targets = [
        json.loads(c.request.content)["messages"][0]["content"] for c in providers.translate.calls
    ]
    assert "vers espagnol" in targets[0] and "vers français" in targets[1]
    captions = [k["caption"] for _, k in fake_bot.named("send_voice")]
    assert "Tour : vous" in captions[0] and "Tour : interlocuteur" in captions[1]

    text, _ = await bot_service.conversation(OWNER_ID, "reset")
    assert T.CONVERSATION_RESET in text


async def test_clone_flow(services, providers, fake_bot, tmp_path: Path) -> None:
    bot_service = BotService(services)
    await bot_service.start_clone(fake_bot, CHAT, OWNER_ID)
    assert OWNER_ID in bot_service.clone_sessions
    samples = []
    for i in range(2):
        p = bot_service.clone_sample_path(OWNER_ID, ".wav")
        ffmpeg_tone(p, 35, 300 + i * 50)
        samples.append(p)
        await bot_service.handle_audio_file(fake_bot, CHAT, OWNER_ID, p)
    texts = fake_bot.texts()
    assert any("35 s / 60 s minimum" in t for t in texts)
    assert any("70 s / 60 s minimum" in t for t in texts)
    last_kb = fake_bot.named("send_message")[-1][1]["reply_markup"]
    assert last_kb.inline_keyboard[0][0].text == "✅ Créer ma voix"

    # un clone actif existe (ELEVEN_VOICE_ID_OWN) : confirmation explicite d'abord
    await bot_service.create_clone(fake_bot, CHAT, OWNER_ID)
    assert providers.clone.call_count == 0
    confirm = fake_bot.named("send_message")[-1][1]
    assert confirm["reply_markup"].inline_keyboard[0][0].callback_data == "clone:replace"
    assert T.CLONE_CONFIRM in fake_bot.texts()

    await bot_service.create_clone(fake_bot, CHAT, OWNER_ID, confirmed=True)
    assert providers.clone.call_count == 1
    req = providers.clone.calls.last.request
    assert b'name="name"' in req.content and b"VoxBridge" in req.content
    assert b"Clone personnel VoxBridge" in req.content and b'"use_case": "personal"' in req.content
    assert req.content.count(b'name="files"') == 2
    assert await services.pipeline.own_voice_id() == "cloned-voice-test"
    assert all(not p.exists() for p in samples)  # échantillons supprimés immédiatement
    done = fake_bot.named("edit_message_text")[-1][1]["text"]
    assert "cloned-voice-test" in done and "37472" in done and "3 slots" in done


async def test_clone_too_short_message(services, providers, fake_bot) -> None:
    bot_service = BotService(services)
    await bot_service.start_clone(fake_bot, CHAT, OWNER_ID)
    p = bot_service.clone_sample_path(OWNER_ID, ".wav")
    ffmpeg_tone(p, 5)
    await bot_service.handle_audio_file(fake_bot, CHAT, OWNER_ID, p)
    await bot_service.create_clone(fake_bot, CHAT, OWNER_ID, confirmed=True)
    assert providers.clone.call_count == 0
    assert fake_bot.named("edit_message_text")[-1][1]["text"] == T.CLONE_ERRORS["too_short"]


async def test_commands_texts(services, providers) -> None:
    bot_service = BotService(services)
    welcome = await bot_service.cmd_start(OWNER_ID)
    assert "VoxBridge" in welcome and "vérification" in welcome
    assert "express" in await bot_service.toggle_mode(OWNER_ID)
    assert "voix neutre" in await bot_service.toggle_voice(OWNER_ID)
    assert "Anglais" in await bot_service.set_target(OWNER_ID, "en")
    credits = await bot_service.credits()
    assert "37472" in credits
    assert "demandes récentes" in await bot_service.stats_text()
    assert await bot_service.history_text(OWNER_ID) == T.NO_HISTORY
    for line in T.HELP.splitlines() + welcome.splitlines():
        assert sum(1 for ch in line if ord(ch) > 0x2600) <= 2  # ≈ 1 emoji/ligne


async def test_clone_without_existing_voice_needs_no_confirmation(
    tmp_path, providers, fake_bot
) -> None:
    from app.pipeline import build_services, close_services
    from tests.conftest import make_settings

    svc = await build_services(make_settings(tmp_path, eleven_voice_id_own=""))
    try:
        bot_service = BotService(svc)
        await bot_service.start_clone(fake_bot, CHAT, OWNER_ID)
        p = bot_service.clone_sample_path(OWNER_ID, ".wav")
        ffmpeg_tone(p, 61)
        await bot_service.handle_audio_file(fake_bot, CHAT, OWNER_ID, p)
        await bot_service.create_clone(fake_bot, CHAT, OWNER_ID)
        assert providers.clone.call_count == 1
        assert T.CLONE_CONFIRM not in fake_bot.texts()
    finally:
        await close_services(svc)


async def test_vitesse_command(services, providers) -> None:
    bot_service = BotService(services)
    text, current = await bot_service.speed_menu(OWNER_ID)
    assert current == 0.92 and "0,92" in text and "après génération" in text
    assert "0,85" in await bot_service.set_speed(OWNER_ID, 0.85)
    assert "Vitesse : 0,85" in await bot_service.cmd_start(OWNER_ID)
    assert await bot_service.set_speed(OWNER_ID, 0.5) == T.SPEED_INVALID
    uid = await services.db.get_or_create_user(OWNER_ID)
    assert (await services.db.get_settings(uid))["tts_speed"] == 0.85
    from app.bot.keyboards import speed_keyboard

    labels = [b.text for row in speed_keyboard(0.85).inline_keyboard for b in row]
    assert labels[0].startswith("● 0,85") and len(labels) == 4
