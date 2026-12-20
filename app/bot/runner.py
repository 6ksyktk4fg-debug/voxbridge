"""Démarrage du bot en long polling (jamais de webhook)."""

from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.types import BotCommand

from ..pipeline import Services
from .handlers import AccessMiddleware, BotService, router

log = logging.getLogger(__name__)

COMMANDS = [
    BotCommand(command="start", description="Accueil et réglages"),
    BotCommand(command="langue", description="Langue cible"),
    BotCommand(command="source", description="Langue source"),
    BotCommand(command="mode", description="Vérification ou express"),
    BotCommand(command="voix", description="Ma voix ou voix neutre"),
    BotCommand(command="vitesse", description="Vitesse de prononciation"),
    BotCommand(command="conversation", description="Mode bilingue"),
    BotCommand(command="cloner", description="Créer ma voix"),
    BotCommand(command="anon", description="🎭 Vocal anonymisé vers Signal/WhatsApp"),
    BotCommand(command="dernier", description="Dernier audio"),
    BotCommand(command="historique", description="5 derniers échanges"),
    BotCommand(command="credits", description="Crédits ElevenLabs"),
    BotCommand(command="stats", description="Latences et consommation"),
    BotCommand(command="aide", description="Aide"),
]


def build_dispatcher(services: Services) -> Dispatcher:
    dp = Dispatcher()
    access = AccessMiddleware(services.settings.allowed_ids)
    dp.message.outer_middleware(access)
    dp.callback_query.outer_middleware(access)
    service = BotService(services)
    dp["service"] = service
    services.bot_service = service
    dp.include_router(router)
    return dp


async def run_bot(services: Services) -> None:
    """Boucle de polling ; ne lève jamais (l'API HTTP doit survivre au bot)."""
    s = services.settings
    if not s.telegram_bot_token:
        log.info("TELEGRAM_BOT_TOKEN vide : bot non démarré.")
        return
    if s.telegram_mode != "polling":
        log.warning(
            "TELEGRAM_MODE=%s non supporté : seul le long polling est utilisé.", s.telegram_mode
        )
    if not s.allowed_ids:
        log.warning("ALLOWED_TELEGRAM_IDS vide : tous les messages seront refusés.")
    dp = build_dispatcher(services)
    delay = 5
    while True:
        bot: Bot | None = None
        try:
            bot = Bot(token=s.telegram_bot_token)
            me = await bot.get_me()
            log.info("Bot @%s démarré en long polling.", me.username)
            await bot.delete_webhook(drop_pending_updates=False)
            try:
                await bot.set_my_commands(COMMANDS)
            except Exception:  # noqa: BLE001
                log.warning("Impossible d'enregistrer les commandes du bot.")
            services.bot_running = True
            await dp.start_polling(
                bot,
                handle_signals=False,
                close_bot_session=False,
                allowed_updates=dp.resolve_used_update_types(),
            )
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            services.bot_running = False
            log.error(
                "Bot Telegram arrêté (%s). Nouvelle tentative dans %s s.", type(exc).__name__, delay
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 300)
        finally:
            services.bot_running = False
            if bot is not None:
                await bot.session.close()
