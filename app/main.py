"""Point d'entrée : FastAPI + bot Telegram dans le même processus (asyncio.gather)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import Settings, get_settings
from .constants import APP_VERSION
from .pipeline import PipelineError, Services, build_services, close_services
from .providers.base import ProviderError
from .routers import admin, api, health

log = logging.getLogger("voxbridge")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
PURGE_INTERVAL_S = 3600


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s level=%(levelname)s logger=%(name)s msg=%(message)s",
        stream=sys.stdout,
        force=True,
    )
    # httpx journalise les URL complètes en INFO : on le fait taire.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("aiogram.event").setLevel(logging.WARNING)


async def purge_loop(services: Services) -> None:
    while True:
        try:
            await services.pipeline.purge_expired()
        except Exception:  # noqa: BLE001
            log.exception("Purge en échec")
        await asyncio.sleep(PURGE_INTERVAL_S)


async def log_available_models(services: Services) -> None:
    if not services.tts.configured:
        return
    try:
        models = await services.tts.list_models()
        ids = [m.get("model_id") for m in models if m.get("can_do_text_to_speech")]
        log.info(
            "Modèles TTS ElevenLabs disponibles : %s (configuré : %s)",
            ids,
            services.settings.eleven_tts_model,
        )
        if ids and services.settings.eleven_tts_model not in ids:
            log.warning(
                "ELEVEN_TTS_MODEL=%s absent de la liste du compte",
                services.settings.eleven_tts_model,
            )
    except ProviderError as exc:
        log.warning("Liste des modèles ElevenLabs indisponible : %s", exc.message)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services = await build_services(settings)
        app.state.services = services
        services.background.append(asyncio.create_task(purge_loop(services)))
        services.background.append(asyncio.create_task(log_available_models(services)))
        log.info(
            "VoxBridge %s prêt (STT=%s:%s, traduction=%s:%s, TTS=%s)",
            APP_VERSION,
            settings.stt_provider,
            settings.stt_configured,
            settings.translate_provider,
            settings.translate_configured,
            settings.tts_configured,
        )
        try:
            yield
        finally:
            await close_services(services)

    app = FastAPI(
        title="VoxBridge AI",
        version=APP_VERSION,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.exception_handler(PipelineError)
    async def pipeline_error_handler(_: Request, exc: PipelineError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=api.pipeline_error_payload(exc))

    @app.exception_handler(Exception)
    async def unhandled_handler(_: Request, exc: Exception) -> JSONResponse:
        log.exception("Erreur non gérée : %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": "Erreur interne."})

    app.include_router(health.router)
    app.include_router(api.router)
    app.include_router(api.quick_router)
    app.include_router(api.link_router)
    app.include_router(admin.router)

    @app.get("/sw.js", include_in_schema=False)
    async def service_worker() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="application/javascript",
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
        )

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    if STATIC_DIR.is_dir():
        app.mount("/", StaticFiles(directory=STATIC_DIR), name="static")
    return app


app = create_app()


async def serve() -> None:
    import uvicorn

    from .bot.runner import run_bot

    settings = get_settings()
    config = uvicorn.Config(
        app,
        host="0.0.0.0",  # noqa: S104 - conteneur, port publié en 127.0.0.1 côté hôte
        port=settings.port,
        log_level=settings.log_level.lower(),
        access_log=False,
        proxy_headers=True,
        timeout_graceful_shutdown=5,
    )
    server = uvicorn.Server(config)

    async def bot_when_ready() -> None:
        while not server.started and not server.should_exit:
            await asyncio.sleep(0.2)
        if server.should_exit:
            return
        try:
            await run_bot(app.state.services)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Le bot s'est arrêté ; l'API continue.")

    bot_task = asyncio.create_task(bot_when_ready())

    async def run_server() -> None:
        try:
            await server.serve()
        finally:
            bot_task.cancel()

    await asyncio.gather(run_server(), bot_task, return_exceptions=True)


def main() -> None:
    setup_logging(get_settings().log_level)
    asyncio.run(serve())


if __name__ == "__main__":
    main()
