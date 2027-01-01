"""Settings and connection diagnostics without a controller or a database."""

from __future__ import annotations

import asyncio
from typing import Any

from aiohttp import web

from . import __version__
from .settings import ConfigurationFile
from .web import RequestAccessLogger, asset, credential_response, require_access, server_logger, settings_response


def recovery_web(configuration: ConfigurationFile, error: str, retry: asyncio.Event) -> web.Application:
    @web.middleware
    async def boundary(request: web.Request, handler: Any) -> web.StreamResponse:
        require_access(request)
        try:
            return await handler(request)
        except (ValueError, KeyError, TypeError):
            return web.json_response({"error": "Check the settings and try again."}, status=400)

    app = web.Application(
        middlewares=[boundary], client_max_size=64 * 1024,
        handler_args={"access_log_class": RequestAccessLogger, "logger": server_logger},
    )
    private = {"Cache-Control": "no-store"}
    demo = configuration.mode == "demo"
    locked = configuration.credentials.locked

    async def index(request: web.Request) -> web.Response:
        return await asset(request, "recovery.html")

    async def dashboard(request: web.Request) -> web.Response:
        return web.json_response({"protocol": 1, "version": __version__, "demo": demo, "diagnostic": True,
                                  "entities": {}, "history_sources": {}, "phase_selector": None}, headers=private)

    async def database(request: web.Request) -> web.Response:
        return web.json_response({"available": False, "backend": "PostgreSQL", "error": error, "demo": demo,
                                  "addon": configuration.addon, "retrying": retry.is_set(),
                                  "credentials_locked": locked, "control_enabled": False}, headers=private)

    async def credentials(request: web.Request) -> web.Response:
        response = await credential_response(request, configuration)
        if locked and not configuration.credentials.locked and response.status == 200:
            retry.set()
        return response

    async def reconnect(request: web.Request) -> web.Response:
        if locked:
            raise web.HTTPConflict()
        retry.set()
        return web.json_response({"retrying": True}, status=202, headers=private)

    async def settings(request: web.Request) -> web.Response:
        if locked:
            return await unavailable(request)
        return await settings_response(request, configuration)

    async def unavailable(request: web.Request) -> web.Response:
        return web.json_response({"diagnostic": True, "control_enabled": False,
                                  "error": "PostgreSQL unavailable. Hardware is off. Reload to diagnose and retry."},
                                 status=503, headers=private)

    app.add_routes([
        web.get("/", index), web.get("/api/dashboard", dashboard),
        web.get("/api/database", database), web.post("/api/database/retry", reconnect),
        web.get("/api/settings", settings), web.post("/api/settings", settings),
        web.post("/api/settings/credentials", credentials),
        web.route("*", "/api/{path:.*}", unavailable),
        web.get("/frontend/{version}/{name}", asset), web.get("/{name}", asset),
    ])
    return app
