"""Same-origin standalone/HA-ingress API, including the explicit hardware control switch."""

from __future__ import annotations

import asyncio
import gzip
import logging
from collections.abc import AsyncIterator, Callable
from importlib.resources import files
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import aiohttp
from aiohttp import web
from aiohttp.abc import AbstractAccessLogger
from aiohttp.http_exceptions import HttpProcessingError

from .adapters import HAServiceError
from .domain import instant, json_data
from .service import Application
from .referee_calendar import DETAIL_ROLES
from .settings import ConfigurationConflict, ConfigurationFile, LIVE_PLANNING_FIELDS, SettingsValidationError
from .hardware import HardwareControl
from .control import GuardedActuator
from . import __version__
from .dashboard import dashboard_manifest
from .graph_history import graph_history
from .ev_faults import incident_report
from .google_calendar import CalendarError
from .diagnostics import Diagnostics
from .market_view import market_view, meter_evidence, save_tariff
from .store import StorageUnavailable


logger = logging.getLogger(__name__)
server_logger = logging.getLogger(f"{__name__}.server")


class RequestAccessLogger(AbstractAccessLogger):
    @property
    def enabled(self) -> bool:
        return self.logger.isEnabledFor(logging.INFO)

    def log(self, request: web.BaseRequest, response: web.StreamResponse, time: float) -> None:
        # OAuth credentials can be in the request target or Referer. Log the path and metadata only.
        self.logger.info(
            '%s "%s %s" %s %.3fs', request.remote, request.method, request.rel_url.raw_path, response.status, time
        )


class RequestParseErrorFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if record.exc_info and isinstance(record.exc_info[1], HttpProcessingError):
            # Parser exceptions can include excerpts from malformed targets and headers.
            record.msg = f"{record.msg} ({type(record.exc_info[1]).__name__})"
            record.exc_info = None
        return True


server_logger.addFilter(RequestParseErrorFilter())


async def dashboard_response(request: web.Request, response: web.Response) -> web.Response:
    """Compress substantial dashboard reads off the control loop when the client accepts gzip."""
    response.headers["Vary"] = "Accept-Encoding"
    body = response.body
    if isinstance(body, bytes) and len(body) >= 2048:
        encodings = request.headers.get("Accept-Encoding", "").lower().split(",")
        if any(value.strip() == "gzip" for value in encodings):
            response.body = await asyncio.to_thread(gzip.compress, body, compresslevel=3, mtime=0)
            response.headers["Content-Encoding"] = "gzip"
    return response


def require_access(request: web.Request) -> None:
    peer = request.transport.get_extra_info("peername") if request.transport else None
    ingress = (
        peer
        and peer[0] == "172.30.32.2"
        and request.headers.get("X-Ingress-Path", "").startswith("/api/hassio_ingress/")
    )
    local = peer and peer[0] in ("127.0.0.1", "::1")
    if not local and not ingress:
        raise web.HTTPForbidden(text="Use local access or authenticated Supervisor ingress")
    if local and urlsplit("http://" + request.host).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise web.HTTPForbidden(text="Local hostname required")
    if request.method not in ("GET", "HEAD"):
        if request.content_type != "application/json" or request.headers.get("X-EnergyManager") != "1":
            raise web.HTTPForbidden(text="Same-origin JSON required")
        origin = request.headers.get("Origin")
        if origin and urlsplit(origin).netloc != request.host:
            raise web.HTTPForbidden(text="Origin mismatch")


async def settings_response(request: web.Request, configuration: ConfigurationFile | None,
                            application: Application | None = None) -> web.Response:
    if configuration is None:
        return web.json_response({"error": "Start EnergyManager with a configuration file to edit settings"},
                                 status=503)
    try:
        if request.method == "GET":
            result = await asyncio.to_thread(configuration.read)
        else:
            body = await request.json()
            if (not isinstance(body, dict) or not isinstance(body.get("revision"), str)
                    or not isinstance(body.get("values"), dict)):
                raise ValueError("A settings revision and field values are required")
            result = await asyncio.to_thread(configuration.save, body["revision"], body["values"])
            if application is None:
                return web.json_response(result, headers={"Cache-Control": "no-store"})
            if not application.demo and not application.configuration_error:
                if configuration.mode == "configured" and body["values"].keys() & set(LIVE_PLANNING_FIELDS):
                    values = result["values"]
                    application.configure_planning(values["policy.planning_budget_seconds"],
                                                   values["policy.worker_processes"])
                key = configuration.routing_settings().get("api_key", "")
                if key != application.trips.maps_key:
                    application.trips.maps_key = key
                    application.trips.force_routes = True
                    application.trips.wake.set()
            application.store.event("configuration_saved", {
                "revision": result["revision"], "fields": sorted(body["values"]),
                "restart_required": result["restart_required"],
            })
    except ConfigurationConflict as exc:
        return web.json_response({"error": str(exc)}, status=409)
    except SettingsValidationError as exc:
        return web.json_response({"error": str(exc), "errors": exc.errors}, status=400)
    except OSError as exc:
        return web.json_response({"error": f"Cannot access configuration file: {exc.strerror}"}, status=500)
    return web.json_response(result, headers={"Cache-Control": "no-store"})


async def asset(request: web.Request, default: str = "index.html") -> web.Response:
    if "version" in request.match_info and request.match_info["version"] != __version__:
        raise web.HTTPConflict(text="EnergyManager was updated. Reload the dashboard.")
    name = request.match_info.get("name", default)
    if name not in ("market.js", "diagnostics.js", "trip-calendar.js", "fullcalendar.global.min.js", "fullcalendar-luxon.global.min.js", "luxon.min.js",
                    "index.html", "recovery.html", "recovery.js", "app.js", "settings.js", "display.js", "date-time.js",
                    "datetime-picker.js", "ev-schedule.js", "style.css", "ha-card.js",
                    "application-view.js", "peak-display.js", "ha-history.js", "view.html", "native-dashboard.js", "native-dashboard.css",
                    "native-live.js", "ess-timeline.js", "graph-history.js", "graph-cursor.js", "dashboard-client.js", "planning-activity.js",
                    "text-selection.js", "ev-status.js", "session-details.js", "appliance-profiles.js", "profile-chart.js", "appliance-deadline.js"):
        raise web.HTTPNotFound()
    content_type = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[
        name.rsplit(".", 1)[1]
    ]
    response = web.Response(
        body=files("energymanager").joinpath("assets", name).read_bytes(), content_type=content_type
    )
    response.headers.update(
        {
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-cache",
            "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'self'",
        }
    )
    return await dashboard_response(request, response)


async def database_ready(request: web.Request) -> web.Response:
    return web.json_response({"available": True, "backend": "PostgreSQL"}, headers={"Cache-Control": "no-store"})


def create_web(application: Application, *, configuration: ConfigurationFile | None = None) -> web.Application:
    if configuration:
        application.hardware = HardwareControl(application, configuration)
        if not application.demo and not application.configuration_error:
            application.trips.maps_key = configuration.routing_settings().get("api_key", "")
    @web.middleware
    async def boundary(request: web.Request, handler: Any) -> web.StreamResponse:
        # These two exact endpoints are the only proxy-exposed exceptions. OAuth
        # validates one-time state; push validates its channel/resource/token tuple.
        if request.path == "/api/ev/calendar/push" and request.method == "POST":
            sync = application.trips.sync
            try:
                accepted = sync is not None and sync.webhook(dict(request.headers))
            except Exception as exc:
                # Handler exceptions may contain provider data or request credentials.
                logger.error("Calendar push failed (%s)", type(exc).__name__)
                raise web.HTTPInternalServerError() from None
            if not accepted:
                raise web.HTTPForbidden()
            return web.Response(status=204)
        if request.path == "/api/ev/calendar/callback" and request.method == "GET":
            oauth = application.trips.oauth
            if oauth is None:
                raise web.HTTPServiceUnavailable()
            try:
                await oauth.callback(request.query.get("state", ""), request.query.get("code", ""))
            except (ValueError, CalendarError, aiohttp.ClientError, TimeoutError):
                return web.Response(text="Authorization failed or expired. Return to EnergyManager and try again.", status=400)
            except Exception as exc:
                logger.error("Calendar OAuth callback failed (%s)", type(exc).__name__)
                raise web.HTTPInternalServerError() from None
            application.trips.referee_selection_changed()
            return web.Response(text="Calendar authorized. Return to EnergyManager to select your calendars.")
        require_access(request)
        try:
            return await handler(request)
        except (ValueError, TypeError, KeyError, StopIteration) as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except (CalendarError, HAServiceError, StorageUnavailable) as exc:
            return web.json_response({"error": str(exc)}, status=503)

    app = web.Application(
        middlewares=[boundary],
        client_max_size=64 * 1024,
        handler_args={"access_log_class": RequestAccessLogger, "logger": server_logger},
    )
    archive_readers = asyncio.Semaphore(2)

    async def archive_read(reader: Callable[..., Any], *args: Any) -> Any:
        async with archive_readers:
            return await asyncio.to_thread(reader, *args)
    diagnostics = Diagnostics(application.store, application.policy.timezone)

    async def market_prices(request: web.Request) -> web.Response:
        async with archive_readers:
            try:
                result = await asyncio.to_thread(market_view, application.store, application.now(), request.query.get("day"))
            except TimeoutError:
                raise StorageUnavailable("Market history took too long to load.") from None
        return await dashboard_response(request, web.json_response(result, headers={"Cache-Control": "no-store"}))

    async def market_tariff(request: web.Request) -> web.Response:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("Provide tariff settings.")
        result = await asyncio.to_thread(save_tariff, application.store, body, application.now())
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def archived_meters(request: web.Request) -> web.Response:
        if not application.ha:
            raise web.HTTPNotFound()
        mappings = {**application.ha.entities, **application.archive_meters}
        try:
            result = await archive_read(meter_evidence, application.store, mappings)
        except TimeoutError:
            raise StorageUnavailable("Meter history took too long to load.") from None
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def diagnostics_status(request: web.Request) -> web.Response:
        status = diagnostics.status()
        if application.ev_learning:
            status["ev_learning"] = application.ev_learning.status
        elif not application.demo:
            status["ev_learning"] = {"message": "Waiting for a FordConnect Query SoC or charging mapping"}
        return web.json_response(status, headers={"Cache-Control": "no-store"})

    async def reset_ev_learning(request: web.Request) -> web.Response:
        body = await request.json()
        if not application.ev_learning or not isinstance(body, dict) or body.get("confirm") is not True:
            raise ValueError("Confirm the reset of EV consumption learning.")
        try:
            await application.ev_learning.reset(application.now().timestamp())
        except (OSError, TimeoutError, StorageUnavailable):
            raise StorageUnavailable("Could not confirm the learning reset. Check Diagnostics.") from None
        return await diagnostics_status(request)

    async def diagnostics_dates(request: web.Request) -> web.Response:
        async with archive_readers:
            dates = await asyncio.to_thread(diagnostics.available)
        return web.json_response(dates, headers={"Cache-Control": "no-store"})

    async def diagnostics_recent(request: web.Request) -> web.Response:
        async with archive_readers:
            payload = await asyncio.to_thread(diagnostics.recent)
        return web.Response(body=payload, content_type="application/json", headers={
            "Cache-Control": "no-store",
            "Content-Disposition": 'attachment; filename="energymanager-recent-diagnostics.json"',
        })

    async def diagnostics_start(request: web.Request) -> web.Response:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("A JSON object is required")
        return web.json_response(diagnostics.start(request.match_info["kind"], body), headers={"Cache-Control": "no-store"})

    async def diagnostics_action(request: web.Request) -> web.Response:
        result = await asyncio.to_thread(diagnostics.action, request.match_info["id"], request.match_info["action"])
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def diagnostics_download(request: web.Request) -> web.StreamResponse:
        identity, member = request.match_info["id"], request.match_info["member"]
        path = diagnostics.acquire(identity, member)
        response = web.StreamResponse(headers={
            "Cache-Control": "no-store", "Content-Type": "application/zip" if member == "dataset" else "application/json",
            "Content-Disposition": f'attachment; filename="energymanager-{member}.{ "zip" if member == "dataset" else "json"}"',
            "X-Content-Type-Options": "nosniff"})
        try:
            async with archive_readers:
                stream = await asyncio.to_thread(path.open, 'rb')
                try:
                    response.content_length = await asyncio.to_thread(lambda: path.stat().st_size)
                    await response.prepare(request)
                    while chunk := await asyncio.to_thread(stream.read, 256 * 1024):
                        await response.write(chunk)
                    await response.write_eof()
                finally:
                    await asyncio.to_thread(stream.close)
        finally:
            diagnostics.release(identity)
        return response

    async def trip_calendar(request: web.Request) -> web.Response:
        owner = application.trips
        if request.method == "GET":
            start, end = instant(request.query["start"]), instant(request.query["end"])
            owner.expand(start, end)
            owner.wake.set()
            context: list[dict[str, Any]] = []
            sync = owner.sync
            if sync and sync.state["connected"]:
                generation = sync.generation
                selected = owner.data["selected"]
                referee_selected = owner.data.get("referee_selected", [])
                labels = owner.data.get("calendar_labels", {})
                bound = owner.trips.state["binding"]
                relevant = {bound, *selected, *referee_selected} - {None}

                def current_context() -> bool:
                    return sync.current(generation) and owner.data["selected"] == selected

                if not relevant <= labels.keys():
                    try:
                        calendars = await sync.client.calendars()
                        if current_context() and owner.data.get("referee_selected", []) == referee_selected:
                            owner.data["calendar_labels"] = {
                                item["id"]: (item.get("summaryOverride") or "").strip() or item.get("summary")
                                for item in calendars if item["id"] in relevant
                            }
                            owner.save()
                    except (CalendarError, aiohttp.ClientError, TimeoutError):
                        pass  # The calendar IDs still identify each display preference.
                try:
                    for calendar in selected:
                        if calendar == owner.trips.state["binding"]:
                            continue
                        events = await sync.client.window(calendar, start.isoformat(), end.isoformat())
                        if not current_context():
                            context.clear()
                            break
                        context.extend({"id": calendar + ":" + item["id"], "calendar_id": calendar,
                                        "title": item.get("summary", "Appointment"),
                                        "start": item["start"].get("dateTime", item["start"].get("date")),
                                        "end": item["end"].get("dateTime", item["end"].get("date")), "editable": False}
                                       for item in events if item.get("status") != "cancelled")
                    if current_context():
                        owner.data["context"] = {"start": start.isoformat(), "end": end.isoformat(), "events": context}
                        owner.save()
                except (CalendarError, aiohttp.ClientError, TimeoutError):
                    context.clear()
                    if current_context():
                        sync.status = "unavailable"
                        cached = owner.data.get("context", {})
                        context = cached.get("events", []) if isinstance(cached, dict) else []
            return web.json_response({**owner.status(), "context": context}, headers={"Cache-Control": "no-store"})
        data = await request.json()
        if not isinstance(data,dict):
            raise ValueError("Use a JSON object for calendar actions")
        action = data.get("action")
        if action == "setup":
            if not owner.oauth:
                raise ValueError("Calendar service is starting")
            owner.oauth.configure(data)
            owner.referee_selection_changed()
        elif action == "authorize":
            if not owner.oauth:
                raise ValueError("Calendar service is starting")
            return web.json_response({"url": owner.oauth.begin()})
        elif action == "calendars":
            if not owner.sync:
                raise ValueError("Calendar service is starting")
            calendars = await owner.sync.client.calendars()
            fields = ("id", "summary", "summaryOverride", "accessRole")
            return web.json_response({"calendars": [{key: item.get(key) for key in fields} for item in calendars]})
        elif action == "connect":
            if not owner.sync:
                raise ValueError("Calendar service is starting")
            calendars = await owner.sync.client.calendars()
            if not any(item["id"] == data["calendar"] and item["accessRole"] in ("owner", "writer") for item in calendars):
                raise ValueError("Select a writable dedicated EV calendar")
            selected = data.get("selected", owner.data["selected"])
            if (not isinstance(selected, list) or len(selected) > 20 or
                    any(not any(item["id"] == key for item in calendars) for key in selected)):
                raise ValueError("Choose visible Google calendars")
            roles = {item["id"]: item["accessRole"] for item in calendars}
            referee = data.get(
                "referee_selected", [key for key in owner.data.get("referee_selected", []) if key != data["calendar"]]
            )
            if not isinstance(referee, list) or len(referee) > 20 or any(
                not isinstance(key, str) or key == data["calendar"] or roles.get(key) not in DETAIL_ROLES
                for key in referee
            ):
                raise ValueError("Choose referee calendars with access to event details, excluding the dedicated EV calendar")
            calendar_data = {
                **owner.data, "selected": selected, "referee_selected": sorted(set(referee)), "enabled": True,
                "calendar_labels": {
                    item["id"]: (item.get("summaryOverride") or "").strip() or item.get("summary")
                    for item in calendars if item["id"] in {data["calendar"], *selected, *referee}
                },
            }
            if data["calendar"] != owner.trips.state["binding"] or selected != owner.data["selected"]:
                calendar_data["context"] = []
            owner.sync.connect(data["calendar"], application.now(), calendar_data=calendar_data)
            owner.data = calendar_data
            owner.referee_selection_changed()
        elif action == "disconnect":
            if owner.sync:
                owner.sync.disconnect()
                owner.referee_selection_changed()
        elif action == "sync":
            owner.force_routes = True
            owner.referee_selection_changed()
        elif action == "match":
            owner.match_action(data["id"], data["operation"])
        elif action == "dismiss":
            owner.trips.state["notices"][data["key"]]["dismissed"] = True
            owner.trips.save()
        else:
            raise ValueError("Unknown trip calendar action")
        return web.json_response(owner.status())

    async def drives(request: web.Request) -> web.Response:
        identity = request.match_info.get("id")
        data = await request.json()
        if not isinstance(data,dict):
            raise ValueError("Use a JSON object for a drive")
        owner = application.trips
        if request.method == "DELETE":
            owner.delete(identity or "", data.get("scope", "occurrence"))
            return web.json_response({"deleted": True})
        if request.path.endswith("/reverse"):
            result = owner.reverse(identity or "", bool(data.get("before")), bool(data.get("recurring")))
        else:
            result = owner.upsert(data, identity)
        return web.json_response(result, status=201)

    async def places(request: web.Request) -> web.Response:
        data = await request.json()
        if not isinstance(data,dict):
            raise ValueError("Use a JSON object for place search")
        client = application.trips.places()
        try:
            result = (await client.select(data["id"], data["token"]) if "id" in data
                      else await client.search(data["text"], data["token"]))
        except (RuntimeError, aiohttp.ClientError, TimeoutError) as exc:
            return web.json_response({"error": str(exc) if isinstance(exc, RuntimeError) else "Place search unavailable"}, status=503)
        return web.json_response({"result": result})

    settings_lock = asyncio.Lock()

    async def settings(request: web.Request) -> web.Response:
        # Keep file revisions and their in-memory planning settings in the same order.
        async with settings_lock:
            return await settings_response(request, configuration, application)

    async def entities(request: web.Request) -> web.Response:
        if configuration is None:
            return web.json_response({"error": "No configuration file selected"}, status=503)
        try:
            result = await configuration.entities()
        except (RuntimeError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=503)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def state(request: web.Request) -> web.Response:
        result = application.state()
        if request.query.get("compact") == "1":
            # Archive graphs own older samples; publication/replay evidence stays in decisions.
            result["observed"] = result["observed"][-120:]
            plan = result["accepted"]
            result["accepted_plan_id"] = plan["id"] if plan else None
            result["accepted_unchanged"] = bool(plan and request.query.get("plan_id") == plan["id"])
            if result["accepted_unchanged"]:
                del result["accepted"]
            elif plan:
                display_fields = ("id", "revision", "valid", "status", "seconds", "intervals", "flows",
                                  "goals", "sessions", "summary", "reasons", "stages", "input_digest", "forecast_at")
                result["accepted"] = {key: plan[key] for key in display_fields if key in plan}
        return await dashboard_response(request, web.json_response(result, headers={"Cache-Control": "no-store"}))

    async def energy(request: web.Request) -> web.Response:
        now = application.now()
        try:
            result = await application.daily_estimates.recorded(now)
        except TimeoutError as exc:
            return web.json_response({"error": f"Daily energy unavailable: {exc}"}, status=503)
        estimate = application.daily_estimates.view(now)
        result["estimate"] = estimate
        result["predicted_kwh"] = estimate["kwh"] if estimate else None
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def history(request: web.Request) -> web.Response:
        start = instant(request.query["start"])
        end = instant(request.query["end"])
        points = int(request.query.get("points", "1200"))
        async with archive_readers:
            try:
                result = await asyncio.to_thread(
                    graph_history, application.store, start, end, application.now(), points,
                    application.policy.measurement_max_age_seconds,
                    application.snapshot.capabilities.ev_capacity_kwh,
                    application.snapshot.capabilities.ess_capacity_kwh, application.demo)
            except (TimeoutError, StorageUnavailable) as exc:
                return web.json_response({"error": f"Archive history unavailable: {exc}"}, status=503)
        return await dashboard_response(request, web.json_response(result, headers={"Cache-Control": "no-store"}))

    async def dashboard(request: web.Request) -> web.Response:
        return web.json_response(dashboard_manifest(application), headers={"Cache-Control": "no-store"})

    async def control(request: web.Request) -> web.Response:
        if application.hardware is None:
            return web.json_response({"error": "No installation settings are available"}, status=503)
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"enabled"} or type(body["enabled"]) is not bool:
            raise ValueError("A hardware control state is required")
        try:
            return web.json_response(await application.hardware.set_requested(body["enabled"]))
        except (RuntimeError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=503)

    async def ev_control(request: web.Request) -> web.Response:
        if application.hardware is None:
            raise ValueError("Hardware control is not configured")
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"enabled"} or type(body["enabled"]) is not bool:
            raise ValueError("An EV control state is required")
        try:
            return web.json_response(await application.hardware.set_ev_requested(body["enabled"]))
        except (RuntimeError, OSError) as exc:
            return web.json_response({"error": str(exc)}, status=503)

    async def ev_phase(request: web.Request) -> web.Response:
        hardware = application.hardware
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"option"} or body["option"] not in ("0", "1", "2"):
            raise ValueError("A charger phase option is required")
        if hardware is None or not hardware.ev_state()["enabled"] or hardware.readiness_reason():
            raise ValueError("EV hardware control is unavailable")
        actuator = application.actuator
        if not isinstance(actuator, GuardedActuator):
            raise ValueError("EV hardware adapter is unavailable")
        if body["option"] == "0":
            raise ValueError("Auto phase mode is outside guarded fixed-phase control; choose 1 or 3 phases")
        await application.request_ev_phase(3 if body["option"] == "2" else 1)
        return web.json_response({"requested": body["option"]})

    async def goals(request: web.Request) -> web.Response:
        data = await request.json()
        if not isinstance(data, dict):
            raise ValueError("Use a JSON object for a SoC goal")
        if data.get("kind", "manual") != "manual" or any(
            goal.id == data.get("id") and goal.kind == "trip" for goal in application.goals
        ):
            raise ValueError("Use the Drive editor for trips")
        return web.json_response(json_data(application.upsert_goal(data)), status=201)

    async def delete(request: web.Request) -> web.Response:
        identity = request.match_info["id"]
        if any(goal.id == identity and goal.kind == "trip" for goal in application.goals):
            raise ValueError("Use the Drive editor for trips")
        application.delete_goal(identity)
        return web.json_response({"deleted": True})

    async def approve(request: web.Request) -> web.Response:
        body = await request.json()
        return web.json_response(
            json_data(
                application.approve(
                    request.match_info["id"], body["state"], body.get("peak_kw"), body["revision"]
                )
            )
        )

    async def replan(request: web.Request) -> web.Response:
        return web.json_response(application.request_plan("manual", restart=True), status=202)

    async def decisions(request: web.Request) -> web.Response:
        return web.json_response(await archive_read(application.store.decisions),
                                 headers={"Cache-Control": "no-store"})

    async def decision(request: web.Request) -> web.Response:
        value = await archive_read(application.store.decision, request.match_info["id"])
        if value is None:
            raise web.HTTPNotFound()
        headers = {"Cache-Control": "no-store"}
        recorded = value.pop("at")
        if request.query.get("download") == "1":
            stamp = instant(recorded).astimezone(ZoneInfo(application.policy.timezone))
            kind = {"accepted": "schedule", "adoption_candidate": "candidate",
                    "expired_candidate": "candidate"}.get(value["disposition"], "attempt")
            filename = f"energymanager-{kind}-{stamp:%Y-%m-%d-%H%M%S%z}.json"
            headers["Content-Disposition"] = f'attachment; filename="{filename}"'
        details=application.store.get("v6.details."+request.match_info["id"])
        if details:
            value=dict(value,strategic=details)
        return web.json_response(value, headers=headers)

    async def events(request: web.Request) -> web.Response:
        return web.json_response(await archive_read(application.store.events))

    async def ev_incidents(request: web.Request) -> web.Response:
        return web.json_response(await archive_read(application.store.ev_incidents),
                                 headers={"Cache-Control": "no-store"})

    async def ev_report(request: web.Request) -> web.Response:
        incident = await archive_read(application.store.ev_incident, request.match_info["id"])
        if incident is None:
            raise web.HTTPNotFound()
        try:
            async with archive_readers:
                report = await asyncio.to_thread(incident_report, application.store, incident, application.now())
        except (TimeoutError, StorageUnavailable) as exc:
            return web.json_response({"error": str(exc)}, status=503)
        return web.json_response(report, headers={"Cache-Control": "no-store"})

    async def ev_acknowledge(request: web.Request) -> web.Response:
        if application.ev_faults is None:
            raise ValueError("EV incident recovery is not configured")
        application.ev_faults.acknowledge(request.match_info["id"])
        return web.json_response({"acknowledged": True})

    async def profiles(request: web.Request) -> web.Response:
        library = application.appliance_profiles
        action = request.match_info.get("action")
        if request.method == "GET":
            result = library.library()
        else:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("A JSON object is required")
            if action == "configure":
                result = library.configure(body)
            elif action == "arm":
                result = library.arm(body)
            elif action in ("program-create", "program-rename"):
                result = library.save_program(body, create=action == "program-create")
            elif action == "bosch-configure":
                result = library.configure_bosch(body)
            elif action in ("run-preview","run-ready","run-cancel","run-edit","run-choose"):
                result = await application.appliance_runs.action(action[4:],body)
            elif action == "bosch-command":
                result = await library.bosch.command(body)
            else:
                raise web.HTTPNotFound()
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def averaged_profile(request: web.Request) -> web.Response:
        try:
            result = await application.appliance_profiles.profile_detail(
                request.match_info["machine"], request.match_info["program"])
        except TimeoutError as exc:
            return web.json_response({"error": f"Profile unavailable: {exc}"}, status=503)
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    async def recording(request: web.Request) -> web.Response:
        library = application.appliance_profiles
        identity = request.match_info["id"]
        if request.method == "GET":
            result = library.detail(identity)
        else:
            body = await request.json()
            if not isinstance(body, dict):
                raise ValueError("A JSON object is required")
            action = request.match_info["action"]
            if action == "finish":
                result = library.finish(identity)
            elif action == "preview":
                result = library.preview(identity, body)
            elif action == "accept":
                result = {**library.accept(identity, body), "library_revision": library.settings["revision"]}
            elif action == "revise":
                result = {**library.revise(identity, body), "library_revision": library.settings["revision"]}
            elif action == "select":
                library.select(identity, body)
                result = {"selected": True, "library_revision": library.settings["revision"]}
            elif action == "delete":
                library.delete(identity, body)
                result = {"deleted": True, "library_revision": library.settings["revision"]}
            elif action == "discard":
                library.discard(identity)
                result = {"discarded": True}
            else:
                raise web.HTTPNotFound()
        return web.json_response(result, headers={"Cache-Control": "no-store"})

    app.add_routes(
        [
            web.post("/api/ev/calendar/push", trip_calendar),
            web.get("/api/ev/calendar/callback", trip_calendar),
            web.get("/api/ev/calendar", trip_calendar),
            web.post("/api/ev/calendar", trip_calendar),
            web.post("/api/ev/drives", drives),
            web.post("/api/ev/drives/{id}", drives),
            web.delete("/api/ev/drives/{id}", drives),
            web.post("/api/ev/drives/{id}/reverse", drives),
            web.post("/api/ev/places", places),
            web.get("/api/profiles", profiles),
            web.get("/api/profiles/{machine}/{program}", averaged_profile),
            web.post("/api/profiles/{action}", profiles),
            web.get("/api/profile-recordings/{id}", recording),
            web.post("/api/profile-recordings/{id}/{action}", recording),
            web.get("/api/market", market_prices),
            web.post("/api/market/tariff", market_tariff),
            web.get("/api/diagnostics/meters", archived_meters),
            web.get("/api/diagnostics", diagnostics_status),
            web.post("/api/diagnostics/ev-learning/reset", reset_ev_learning),
            web.get("/api/diagnostics/dates", diagnostics_dates),
            web.get("/api/diagnostics/recent", diagnostics_recent),
            web.post("/api/diagnostics/{kind}", diagnostics_start),
            web.post("/api/diagnostics/{id}/{action}", diagnostics_action),
            web.get("/api/diagnostics/{id}/download/{member}", diagnostics_download),
            web.get("/api/state", state),
            web.get("/api/database", database_ready),
            web.get("/api/daily-energy", energy),
            web.get("/api/history", history),
            web.get("/api/dashboard", dashboard),
            web.post("/api/control", control),
            web.post("/api/ev/control", ev_control),
            web.post("/api/ev/control/phase", ev_phase),
            web.get("/api/settings", settings),
            web.post("/api/settings", settings),
            web.get("/api/settings/entities", entities),
            web.post("/api/goals", goals),
            web.delete("/api/goals/{id}", delete),
            web.post("/api/goals/{id}/approval", approve),
            web.post("/api/replan", replan),
            web.get("/api/decisions", decisions),
            web.get("/api/decisions/{id}", decision),
            web.get("/api/events", events),
            web.get("/api/ev-incidents", ev_incidents),
            web.get("/api/ev-incidents/{id}", ev_report),
            web.post("/api/ev-incidents/{id}/acknowledge", ev_acknowledge),
            web.get("/", asset),
            web.get("/frontend/{version}/{name}", asset),
            web.get("/{name}", asset),
        ]
    )

    async def clean_diagnostics() -> None:
        while True:
            await asyncio.sleep(30)
            await asyncio.to_thread(diagnostics.expire)

    async def lifetime(app: web.Application) -> AsyncIterator[None]:
        await asyncio.to_thread(diagnostics.initialize)
        cleanup_task = asyncio.create_task(clean_diagnostics())
        try:
            await application.start()
            if application.store.market:
                application.store.market.start()
            yield
        finally:
            cleanup_task.cancel()
            await asyncio.gather(cleanup_task, return_exceptions=True)
            try:
                await diagnostics.close()
                await application.close()
            finally:
                application.store.close()

    app.cleanup_ctx.append(lifetime)
    return app
