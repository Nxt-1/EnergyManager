"""Single application and CLI planning entry point."""

import asyncio
from collections.abc import Callable
from time import monotonic
from typing import Any
from uuid import uuid4

from .domain import Snapshot
from .publication import publish
from .v6.capture import capture, continuation
from .v6.planning import Planner as Runtime
from .v6.request import Request


class Planner:
    def __init__(self) -> None:
        self.runtime = Runtime()
        self.request: Request | None = None

    async def calculate(
        self, snapshot: Snapshot, request_id: str, deadline: float, progress: Callable[[str], None]
    ) -> dict[str, Any]:
        budget = snapshot.policy.planning_budget_seconds
        req = await asyncio.to_thread(capture, snapshot, request_id, deadline - budget)
        self.request = req
        result = await self.runtime.plan(
            req, prior=continuation(req), finalization_seconds=budget / 6, progress=progress
        )
        return await asyncio.to_thread(publish, snapshot, req, result)

    def plan(self, snapshot: Snapshot) -> dict[str, Any]:
        return asyncio.run(
            self.calculate(
                snapshot, uuid4().hex, monotonic() + snapshot.policy.planning_budget_seconds, lambda _: None
            )
        )
