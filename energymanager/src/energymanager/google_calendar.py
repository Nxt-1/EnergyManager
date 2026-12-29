"""Google Calendar transport for trips and read-only source calendars."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any
from urllib.parse import quote

import aiohttp


calendar_request_guard: ContextVar[Callable[[], bool] | None] = ContextVar("calendar_request_guard", default=None)


class SupersededCalendarRequest(RuntimeError):
    """The dedicated calendar changed before the request was sent."""


def check_calendar() -> None:
    if (guard := calendar_request_guard.get()) is not None and not guard():
        raise SupersededCalendarRequest("The selected calendar changed. Reopen it before editing.")


class CalendarError(RuntimeError):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"Calendar request failed (HTTP {status})")


class GoogleCalendarClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        base_url: str = "https://www.googleapis.com/calendar/v3",
    ) -> None:
        self.session = session
        self.token = token
        self.base_url = base_url.rstrip("/")

    async def request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
        etag: str | None = None,
    ) -> dict[str, Any]:
        # Authorization may have awaited an access token after the sync operation began.
        check_calendar()
        headers = {"Authorization": f"Bearer {self.token}"}
        if etag:
            headers["If-Match"] = etag
        async with (
            asyncio.timeout(25),
            self.session.request(
                method, self.base_url + path, json=body, params=params, headers=headers, allow_redirects=False
            ) as response,
        ):
            check_calendar()
            if response.status >= 300:
                # Never expose provider responses, tokens or private appointment details as errors.
                raise CalendarError(response.status)
            if response.status == 204:
                return {}
            content = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                content.extend(chunk)
                if len(content) > 8 * 1024 * 1024:
                    raise ValueError("Calendar page exceeds the response size limit")
            check_calendar()
            document = json.loads(content)
            if not isinstance(document, dict):
                raise ValueError("Invalid Calendar response")
            return document

    @staticmethod
    def events_path(calendar: str) -> str:
        return "/calendars/" + quote(calendar, safe="") + "/events"

    async def pages(self, path: str, **params: str) -> list[dict[str, Any]]:
        """Only return a complete result. An invalid page must never look like an empty calendar."""
        result: list[dict[str, Any]] = []
        seen: set[str] = set()
        while True:
            page = await self.request("GET", path, params={"maxResults": "250", **params})
            items = page.get("items")
            if items is None and page.get("kind") in ("calendar#events", "calendar#calendarList"):
                items = []
            if not isinstance(items, list) or any(
                not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"]
                for item in items
            ):
                raise ValueError("Invalid Google Calendar page")
            result.extend(items)
            token = page.get("nextPageToken")
            if token is None:
                return result
            if not isinstance(token, str) or not token or token in seen:
                raise ValueError("Invalid Google Calendar page token")
            seen.add(token)
            params["pageToken"] = token

    async def calendars(self) -> list[dict[str, Any]]:
        return await self.pages("/users/me/calendarList")

    async def get(self, calendar: str, identity: str) -> dict[str, Any]:
        return await self.request("GET", self.events_path(calendar) + "/" + quote(identity, safe=""))

    async def window(self, calendar: str, start: str, end: str) -> list[dict[str, Any]]:
        return await self.pages(
            self.events_path(calendar), timeMin=start, timeMax=end, singleEvents="true", showDeleted="false"
        )

    async def referee_instances(
        self, calendar: str, master: str, start: str, end: str | None
    ) -> list[dict[str, Any]]:
        path = self.events_path(calendar) + "/" + quote(master, safe="") + "/instances"
        return await self.pages(path, timeMin=start, **({"timeMax": end} if end else {}))

    async def write(self, calendar: str, event: dict[str, Any], etag: str | None = None) -> dict[str, Any]:
        if etag:
            return await self.request(
                "PATCH", self.events_path(calendar) + "/" + quote(event["id"], safe=""), body=event, etag=etag
            )
        return await self.request("POST", self.events_path(calendar), body=event)

    async def delete(self, calendar: str, identity: str, etag: str) -> None:
        await self.request("DELETE", self.events_path(calendar) + "/" + quote(identity, safe=""), etag=etag)

    async def watch(self, calendar: str, channel: dict[str, Any]) -> dict[str, Any]:
        return await self.request("POST", self.events_path(calendar) + "/watch", body=channel)

    async def stop(self, identity: str, resource: str) -> None:
        await self.request("POST", "/channels/stop", body={"id": identity, "resourceId": resource})
