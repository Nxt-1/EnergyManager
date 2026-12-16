"""Synthetic routing replies only; no paid Google requests."""

from datetime import UTC, datetime

import pytest

from energymanager.routing import GoogleRoutesClient, RouteLeg, RoutingUnavailable, route_leg, waypoint
from energymanager.routing import home_coordinates


@pytest.mark.parametrize("state", [None, [], {}, {"attributes": {"latitude": None, "longitude": 4}},
                                   {"attributes": {"latitude": 50, "longitude": float("nan")}},
                                   {"entity_id": "zone.work", "attributes": {"latitude": 50, "longitude": 4}}])
def test_referee_origin_never_substitutes_missing_or_invalid_home(state):
    with pytest.raises(ValueError):
        home_coordinates(state)


def test_response_units_and_unknown_route_are_explicit():
    assert route_leg({"routes": [{"distanceMeters": 42345, "duration": "1234.5s"}]}) == RouteLeg(42.345, 1234.5)
    assert route_leg({"routes": [{"distanceMeters": 0, "duration": "0s"}]}) == RouteLeg(0, 0)
    for document in ({}, {"routes": []}, {"routes": [{"distanceMeters": 100}]},
                     {"routes": [{"distanceMeters": -1, "duration": "12s"}]},
                     {"routes": [{"distanceMeters": True, "duration": "12s"}]},
                     {"routes": [{"distanceMeters": 1, "duration": "NaNs"}]}):
        with pytest.raises(RoutingUnavailable):
            route_leg(document)
    with pytest.raises(ValueError):
        waypoint((float("nan"), 4))
    with pytest.raises(ValueError):
        waypoint("")
    assert waypoint((50, 4)) == {"location": {"latLng": {"latitude": 50, "longitude": 4}}}


async def test_requests_are_disabled_without_explicit_enabling(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("No Google connection is allowed in this test")

    monkeypatch.setattr("energymanager.routing.aiohttp.ClientSession", forbidden)
    with pytest.raises(RoutingUnavailable, match="not been enabled"):
        await GoogleRoutesClient("synthetic-key").leg((50, 4), "SYNTHETIC venue", datetime(2030, 1, 1, tzinfo=UTC),
                                                     traffic_aware=True)


@pytest.mark.parametrize("status", [200, 403, 429, 302])
async def test_synthetic_transport_field_mask_key_and_no_retry_or_redirect(monkeypatch, status):
    from energymanager.routing import FIELD_MASK, ROUTES_URL

    calls = []

    class Content:
        async def iter_chunked(self, size):
            yield b'{"routes":[{"distanceMeters":51234,"duration":"3600.5s"}]}'

    class Response:
        content = Content()

        async def __aenter__(self):
            self.status = status
            return self

        async def __aexit__(self, *args):
            pass

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

    monkeypatch.setattr("energymanager.routing.aiohttp.ClientSession", Session)
    client = GoogleRoutesClient("synthetic-key", allow_requests=True)
    request = client.leg((50, 4), "SYNTHETIC venue", datetime(2030, 1, 1, tzinfo=UTC), traffic_aware=True)
    if status == 200:
        assert await request == RouteLeg(51.234, 3600.5)
    else:
        with pytest.raises(RoutingUnavailable, match=f"HTTP {status}"):
            await request
    assert len(calls) == 1 and calls[0][0] == ROUTES_URL
    payload = calls[0][1]
    assert payload["headers"] == {"X-Goog-Api-Key": "synthetic-key", "X-Goog-FieldMask": FIELD_MASK}
    assert payload["allow_redirects"] is False
    assert payload["json"]["departureTime"] == "2030-01-01T00:00:00Z"
    assert payload["json"]["routingPreference"] == "TRAFFIC_AWARE"


async def test_real_transport_against_local_synthetic_google_endpoint(monkeypatch):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from energymanager import routing
    calls = []
    async def fake_google(request):
        calls.append({"key": request.headers.get("X-Goog-Api-Key"), "body": await request.json()})
        return web.json_response({"routes": [{"distanceMeters": 42345, "duration": "1800s"}]})
    server_app = web.Application()
    server_app.router.add_post("/synthetic-routes", fake_google)
    async with TestServer(server_app) as server:
        monkeypatch.setattr(routing, "ROUTES_URL", str(server.make_url("/synthetic-routes")))
        result = await GoogleRoutesClient("synthetic-key", allow_requests=True).leg(
            (50, 4), "SYNTHETIC venue", datetime(2030, 1, 1, tzinfo=UTC), traffic_aware=True)
    assert result == RouteLeg(42.345, 1800)
    assert len(calls) == 1 and calls[0]["key"] == "synthetic-key"
    assert calls[0]["body"]["routingPreference"] == "TRAFFIC_AWARE"
    assert calls[0]["body"]["departureTime"] == "2030-01-01T00:00:00Z"


@pytest.mark.parametrize(
    "status,code",
    [
        (400, "request_rejected"),
        (401, "access_denied"),
        (403, "access_denied"),
        (429, "quota"),
        (500, "provider"),
        (503, "provider"),
        (302, "request_rejected"),
    ],
)
async def test_provider_failures_have_safe_categories_without_reading_the_error_body(
    monkeypatch, status, code
):
    class Content:
        async def iter_chunked(self, size):
            raise AssertionError("Private Google error body must never be read")
            yield b""

    class Response:
        content = Content()

        async def __aenter__(self):
            self.status = status
            return self

        async def __aexit__(self, *args):
            pass

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def post(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr("energymanager.routing.aiohttp.ClientSession", Session)
    with pytest.raises(RoutingUnavailable) as failure:
        await GoogleRoutesClient("synthetic-key", allow_requests=True).leg(
            (50, 4), "SYNTHETIC venue", datetime(2030, 1, 1, tzinfo=UTC), traffic_aware=True
        )
    assert failure.value.code == code
    assert failure.value.http_status == status
    assert f"HTTP {status}" in failure.value.public_message
    assert "synthetic-key" not in failure.value.public_message


@pytest.mark.parametrize(
    "problem,code",
    [
        ("timeout", "timeout"),
        ("connection", "connection"),
        ("json", "invalid_response"),
        ("no_route", "no_route"),
    ],
)
async def test_transport_and_route_errors_remain_distinct_and_sanitized(monkeypatch, problem, code):
    import aiohttp

    class Content:
        async def iter_chunked(self, size):
            yield b"private-provider-text" if problem == "json" else b'{"routes":[]}'

    class Response:
        status = 200
        content = Content()

        async def __aenter__(self):
            if problem == "timeout":
                raise TimeoutError("private-provider-text")
            if problem == "connection":
                raise aiohttp.ClientConnectionError("private-provider-text")
            return self

        async def __aexit__(self, *args):
            pass

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def post(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr("energymanager.routing.aiohttp.ClientSession", Session)
    with pytest.raises(RoutingUnavailable) as failure:
        await GoogleRoutesClient("synthetic-key", allow_requests=True).leg(
            (50, 4), "SYNTHETIC venue", datetime(2030, 1, 1, tzinfo=UTC), traffic_aware=True
        )
    assert failure.value.code == code
    assert "private-provider-text" not in failure.value.public_message
    assert "synthetic-key" not in failure.value.public_message


def test_unknown_failure_code_and_invalid_http_status_cannot_inject_public_details():
    failure = RoutingUnavailable(
        "private-provider-text", code="private-provider-text", http_status="private-provider-text"
    )
    assert failure.code == "unavailable" and failure.http_status is None
    assert "private-provider-text" not in failure.public_message
