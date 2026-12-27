"""One cancellable planning request with isolated, parent-owned solver processes."""

from __future__ import annotations

import os
import asyncio
from collections.abc import Callable
from multiprocessing import parent_process, get_context
from multiprocessing.process import BaseProcess
from threading import Thread
from time import monotonic, sleep
from traceback import format_exc
from typing import Any, Protocol


class Calculation(Protocol):
    def __call__(
        self, data: dict[str, Any], progress: Callable[[str], None], *,
        wall_deadline: float | None = None,
        on_checked: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]: ...


class PlanningOverrun(RuntimeError):
    """A planning request did not finish within its whole-request budget."""


class WorkerExited(RuntimeError):
    """The isolated process died before returning a result."""


class WorkerPipe(Protocol):
    """The shared interface of Windows named pipes and POSIX pipe connections."""

    def send(self, value: Any) -> None: ...
    def recv(self) -> Any: ...
    def poll(self, timeout: float = 0.0) -> bool: ...
    def close(self) -> None: ...


def calculate_in_process(data: dict[str, Any], sender: WorkerPipe, calculate: Calculation,
                         deadline: float | None) -> None:
    """Send real stage changes and the result over the private parent pipe."""
    watch_parent()
    try:
        result = calculate(data, lambda stage: sender.send(("stage", stage)), wall_deadline=deadline,
                           on_checked=lambda witness: sender.send(("checked", witness)))
        sender.send(("result", result))
    except Exception:
        sender.send(("error", format_exc()[-8000:]))
    finally:
        sender.close()


def stop_process(process: BaseProcess, receiver: WorkerPipe) -> None:
    """Reap this worker before another can start; never wait under the control lock."""
    try:
        if process.pid is not None:
            if process.is_alive():
                process.terminate()
            process.join(2)
            if process.is_alive():
                process.kill()
                process.join(2)
            if process.is_alive():
                raise RuntimeError("The cancelled planning worker could not be stopped")
        process.close()
    finally:
        receiver.close()


class PlanningWorker:
    """Own the whole process group. Only the lead solver can report a result."""

    def __init__(self, calculate: Calculation, compare: Callable[[WorkerPipe], None] | None = None) -> None:
        self.calculate = calculate
        self.compare = compare
        self.helpers: list[tuple[BaseProcess, WorkerPipe]] = []
        self.process: BaseProcess | None = None
        self.receiver: WorkerPipe | None = None
        self.launch: asyncio.Task[None] | None = None
        self.cleanup: asyncio.Task[None] | None = None
        self.checked_candidate: dict[str, Any] | None = None

    async def run(self, data: dict[str, Any], progress: Callable[[str], None], *,
                  deadline: float | None = None) -> dict[str, Any]:
        if self.process is not None:
            raise RuntimeError("A planning worker is already active")
        context = get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        self.checked_candidate = None
        channels: list[WorkerPipe] = []
        if self.compare and data.get("workers", 1) > 1:
            data = dict(data, channels=channels)
        process = context.Process(target=calculate_in_process, args=(data, sender, self.calculate, deadline), daemon=True)
        self.process, self.receiver = process, receiver

        def start() -> None:
            try:
                # All solvers are siblings. Killing a lead solver (even mid-solve)
                # cannot orphan a pool or leave a grandson with an open parent pipe.
                if self.compare:
                    count = min(data.get("workers", 1), os.cpu_count() or 1)
                    for _ in range(count - 1):
                        if deadline is not None and monotonic() >= deadline:
                            break
                        try:
                            lead, peer = context.Pipe()
                        except OSError:
                            break  # The lead can run comparisons sequentially.
                        helper = context.Process(target=self.compare, args=(peer,), daemon=True)
                        self.helpers.append((helper, peer))
                        try:
                            helper.start()
                        except OSError:
                            lead.close()
                            break
                        finally:
                            peer.close()
                        channels.append(lead)
                process.start()
            finally:
                # The spawn thread alone owns this end until serialization finishes.
                sender.close()
                for channel in channels:
                    channel.close()

        self.launch = asyncio.create_task(asyncio.to_thread(start))
        try:
            await asyncio.shield(self.launch)
            while True:
                try:
                    kind, body = await asyncio.to_thread(receiver.recv)
                except EOFError as exc:
                    raise WorkerExited("The planning worker exited without a result") from exc
                if kind == "stage":
                    progress(body)
                elif kind == "checked":
                    if deadline is None or monotonic() < deadline:
                        self.checked_candidate = body
                elif kind == "result":
                    return body
                else:
                    raise RuntimeError("Planning worker failed:\n" + body)
        finally:
            if self.process is process:
                await self.close()

    async def _reap(self, launch: asyncio.Task[None], process: BaseProcess, receiver: WorkerPipe) -> None:
        # run() propagates a startup failure. Even if that caller was cancelled,
        # collect the launch result before releasing any handles.
        await asyncio.gather(launch, return_exceptions=True)
        results = await asyncio.gather(
            *(asyncio.to_thread(stop_process, child, pipe) for child, pipe in [(process, receiver), *self.helpers]),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        self.helpers.clear()

    async def close(self) -> None:
        if self.process is None:
            return
        if self.cleanup is None:
            assert self.launch is not None and self.receiver is not None
            self.cleanup = asyncio.create_task(self._reap(self.launch, self.process, self.receiver))
        cleanup = self.cleanup
        # Supersession, timeout and shutdown may cancel the owner in succession.
        # Keep the worker occupied until its exact child and pipe are both closed.
        cancelled = False
        while not cleanup.done():
            try:
                await asyncio.wait({cleanup})
            except asyncio.CancelledError:
                cancelled = True
        cleanup.result()  # A failed reap must keep blocking a replacement.
        if self.cleanup is cleanup:
            self.process = self.receiver = self.launch = self.cleanup = None
        if cancelled:
            raise asyncio.CancelledError


def watch_parent() -> None:
    parent = parent_process()
    if parent is None:
        return

    def monitor() -> None:
        while parent.is_alive():
            sleep(1)
        os._exit(0)  # Only this isolated worker; no actuator or database exists here.

    Thread(target=monitor, daemon=True, name="solver-parent-watch").start()
