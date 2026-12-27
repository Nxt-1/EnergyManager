"""Budgeted joint LP comparisons. The lead solver alone owns selection and fallback."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import timedelta
from time import monotonic
from typing import TYPE_CHECKING

from ..worker import WorkerPipe
from .arrangements import arrangements, ranked_starts, revisit, spans_visits
from .assessment import allocation_rank
from .chronology import Order
from .continuity import Continuity
from .evaluation import Verified
from .linear import Miss
from .proposals import compress
from .recovery import earlier
from .replay import Command
from .retiming import Move, Offer, Retiming, Setting
from .scheduling import idle_application

if TYPE_CHECKING:
    from .planning import Search


@dataclass(frozen=True, slots=True)
class Result:
    key: str
    number: int
    seconds: float
    verified: Verified | None
    miss: str = ""
    peak: int | None = None


@dataclass(frozen=True, slots=True)
class Pending:
    number: int
    offer: Offer
    cutoff: float
    channel: WorkerPipe | None


class Comparisons:
    """One lane follows ordinary search while the others try different arrangements.

    Service the private pipes between native solves. At the end the lead can also
    evaluate offers, including the sequential case with no helpers. Never run two
    LPs in threads or let a comparison own authority, publication or a new clock.
    """

    def __init__(self, search: Search):
        self.search = search
        self.req = search.request
        self.channels = list(search.channels)
        self.initialized: set[WorkerPipe] = set()
        self.pending: deque[Pending] = deque()
        self.queue: deque[Offer] = deque()
        self.service: Iterator[Offer] | None = None
        self.tried_visits: set[Setting] = set()
        self.winning_visit: Setting | None = None
        self.generator: Iterator[Offer] | None = None
        self.placements: Iterator[Offer] | None = None
        self.ranked: set[Order] = set()
        self.edits: Retiming | None = None
        self.singles: dict[int, tuple[Move, Verified]] = {}
        self.combined: set[tuple[Move, ...]] = set()
        self.longest = 0.0
        self.first: Verified | None = None
        self.idle = False
        self.winner: tuple[Verified, Order] | None = None
        self.round_start = 0
        self.active = False
        self.recent = False
        self.score = 0.0
        self.exhausted = False
        self.stats = search.exploration
        self.stats.update(requested=self.req.policy.worker_processes, workers=1 + len(self.channels),
                          attempts=0, completed=0, verified=0,
                          improvements=0, failures=0, families={}, peak_bytes={}, stop="inactive")

    def limit(self) -> float:
        parent = self.search.best
        return self.search.limit(parent.candidate.starts) if parent else self.search.cutoff

    def available(self) -> bool:
        reserve = self.search.longest if self.search.export_trial else 0.0
        return monotonic() + self.longest + reserve < self.limit()

    def retain_parent(self, verified: Verified, order: Order) -> None:
        if self.first is not None:
            return
        self.first = verified
        self.idle = idle_application(self.req)
        self.round_start = self.stats["completed"]
        self.score = self.search.rating(verified).total
        self.longest = max(self.longest, self.search.longest)
        self.stats["stop"] = "time guard"
        self.generator = self.broader(verified, order)

    def timely(self, commands: tuple[Command, ...]) -> bool:
        """Do not replace an executable plan with a new start that has already elapsed."""
        kept = self.search.best
        if not self.idle or not kept:
            return True
        now = self.req.start + timedelta(seconds=monotonic() - self.req.started)

        def missed(steps: tuple[Command, ...]) -> bool:
            return any(c.amps and c.at <= now for c in steps)

        return not missed(commands) or missed(kept.candidate.commands)

    def try_faster(self, phase: int) -> bool:
        """Stop stepping up the current after two completed, unproductive settings on this phase."""
        outstanding = {t.offer.visit for t in self.pending}
        return sum(1 for setting in self.tried_visits if setting[0] == phase and setting not in outstanding) < 2

    def broader(self, parent: Verified, order: Order) -> Iterator[Offer]:
        try:
            self.edits = Retiming(self.req, parent, order.windows, self.available)
            self.ranked.add(replace(self.edits.original, starts=()))
            jobs = ranked_starts(self.req, self.edits.original, self.available, limits=self.search.limits)
            # A single lane can only try one initial arrangement. Alternate
            # the remaining trip choices with edits of the checked schedule.
            changes = self.edits.proposals(jobs)
            if self.service is None and spans_visits(self.req):
                # When a trip schedule already meets all goals, give each
                # fragmented group a chance to consolidate before cycling
                # through variations on whole-week precharging.
                interrupted = {i for i, work in enumerate(self.edits.work) if work.group.runs > 1}
                while interrupted and (edit := next(changes, None)):
                    interrupted.difference_update(m.index for m in edit.moves)
                    yield edit
                if self.req.appliances:
                    self.service = arrangements(self.req, self.available, limits=self.search.limits,
                                                retained=lambda: True)
                else:
                    self.service = revisit(self.req, self.available, self.try_faster)
            sources = [changes]
            if self.service is not None:
                sources.insert(0, self.service)
            while sources and self.available():
                for source in sources.copy():
                    if offer := next(source, None):
                        # The best checked placement may beat the estimate
                        # for a different trip pattern too, especially when
                        # the ESS is recovering. Try the combination itself.
                        kept = self.search.best
                        if source is self.service and kept and kept.candidate.starts != offer.order.starts:
                            yield Offer("retained placement", replace(offer.order, starts=kept.candidate.starts))
                        yield offer
                    else:
                        sources.remove(source)
        except (ValueError, Miss) as err:
            self.search.misses.append(str(err))

    def follow(self, winner: Verified) -> None:
        if not self.available():
            return
        if winner.audit.preferences.interruptions:
            try:
                proposals = Continuity(self.req, winner, self.available)
                for label, order in proposals.proposals(False, self.search.continuity_notes.append):
                    self.queue.append(Offer("follow " + label, order))
            except (ValueError, Miss) as err:
                self.search.misses.append(str(err))
        if self.available() and (export := self.search.export_order(winner)):
            self.queue.append(Offer("follow export", export))

    def changed(self, old: Verified, new: Verified) -> bool:
        """Only search effort uses the cumulative 0.01 checkpoint. Retain every real win."""
        a, b = new.audit.priority, old.audit.priority
        limits = self.search.limits
        headroom, score = allocation_rank(self.req, new.audit, limits)
        if ((a and b and earlier(a, b, self.req.start) > 0) or not self.search.dominates(old, new)
                or headroom < allocation_rank(self.req, old.audit, limits)[0] or self.score - score >= 0.01):
            self.score = score
            return True
        return False

    def improved(self, old: Verified, new: Verified, order: Order) -> None:
        progress = self.changed(old, new)
        if progress:
            self.recent = True
            self.round_start = self.stats["completed"]
            self.exhausted = False
        if not self.req.appliances or not self.available():
            return
        if not progress and [(c.phases, c.amps) for c in new.candidate.commands] == [
            (c.phases, c.amps) for c in old.candidate.commands
        ]:
            return  # A tiny stop correction should not restart the placement list.
        # A different winning EV timing changes the competition for supply.
        # Re-order the appliance choices on that timing, even if the original
        # appliance proposal is already optimal for the previous EV schedule.
        commands = new.candidate.commands
        actual = {c.identity: c.at for c in commands if not c.amps}
        windows = {actual[w.identity]: (w.earliest, w.latest) for w in order.windows if w.identity in actual}
        ev = compress({c.at: (c.phases, c.amps) for c in commands}, (), windows)
        if ev not in self.ranked:
            self.ranked.add(ev)
            selection = replace(ev, starts=new.candidate.starts)
            self.placements = (
                Offer("follow appliance", replace(selection, starts=starts))
                for starts in ranked_starts(self.req, selection, self.available, limits=self.search.limits)
            )

    def reviewed(self) -> bool:
        review = (self.req.started + self.limit()) / 2
        completed = self.stats["completed"] - self.round_start
        return (monotonic() >= review and (completed >= self.stats["workers"] or self.exhausted)
                and not self.recent and not self.queue)

    def consider(self, task: Pending, result: Result) -> None:
        search = self.search
        if result.number != task.number or result.key != self.req.digest:
            raise ValueError("Stale comparison result")
        self.stats["completed"] += 1
        visit = task.offer.visit
        if visit and visit != self.winning_visit:
            self.tried_visits.add(visit)
        if result.peak and task.channel is not None and task.channel in search.channels:
            self.stats["peak_bytes"][str(search.channels.index(task.channel) + 1)] = result.peak
        if result.miss:
            search.misses.append(result.miss)
        candidate = result.verified
        if not candidate or monotonic() >= min(self.limit(), task.cutoff) or not self.timely(candidate.candidate.commands):
            return
        self.longest = max(self.longest, result.seconds)
        self.stats["verified"] += 1
        incumbent = search.best
        if incumbent and not search.dominates(candidate, incumbent):
            return
        if self.first and len(task.offer.moves) == 1:
            move = task.offer.moves[0]
            current = self.singles.get(move.index, (move, self.first))[1]
            if search.prefers(candidate, current, search.limits):
                self.singles[move.index] = move, candidate
        search.record(candidate)
        if search.best is candidate:
            if visit:
                self.winning_visit = visit
                self.tried_visits.clear()
            self.winner = candidate, task.offer.order
            self.stats["improvements"] += 1
            self.stats["winner"] = task.offer.kind
            if self.first and incumbent:
                self.improved(incumbent, candidate, task.offer.order)

    def lost(self, task: Pending) -> None:
        self.stats["failures"] += 1
        if task.channel is not None and task.channel in self.channels:
            self.channels.remove(task.channel)
        # A transport failure is never an infeasibility result.
        self.search.seen.discard(self.search.fingerprint(task.offer.order))
        self.queue.appendleft(task.offer)

    def collect(self, *, wait: bool, until: float | None = None) -> bool:
        # Submission order breaks ties independently of OS process scheduling.
        while self.pending:
            task = self.pending[0]
            if task.channel is None:
                # The lead reserves the first choice, sends the other orders,
                # then solves and retains its own before waiting on any pipe.
                result = self.search.compare(task.number, task.offer.order, task.cutoff)
            else:
                end = min(self.limit(), task.cutoff, until if until is not None else task.cutoff)
                timeout = max(0.0, end - monotonic()) if wait else 0.0
                try:
                    if not task.channel.poll(timeout):
                        if not wait:
                            return False
                        self.lost(task)
                        self.pending.popleft()
                        continue
                    result = task.channel.recv()
                except (EOFError, OSError):
                    self.lost(task)
                    self.pending.popleft()
                    continue
            self.pending.popleft()
            if isinstance(result, str):
                raise RuntimeError("Comparison worker failed:\n" + result)
            if not isinstance(result, Result):
                raise ValueError("Invalid comparison result")
            self.consider(task, result)
        if self.winner:
            winner, source = self.winner
            if not self.first:
                self.retain_parent(winner, source)
            self.follow(winner)
            self.winner = None
        if self.edits and len(self.singles) > 1:
            changes = tuple(self.singles[i][0] for i in sorted(self.singles))
            if changes not in self.combined:
                self.combined.add(changes)
                if combined := self.edits.build(changes, "combined winners"):
                    self.queue.append(combined)
        return True

    def submit(self, offer: Offer, channel: WorkerPipe | None) -> bool:
        search = self.search
        cutoff = min(self.limit(), search.limit(offer.order.starts))
        if monotonic() + self.longest >= cutoff or not self.timely(offer.order.commands):
            return False
        key = search.fingerprint(offer.order)
        if key in search.seen:
            return False
        search.seen.add(key)
        if not self.pending:
            search.progress("candidate comparison" if search.best else "joint service")
        self.stats["attempts"] += 1
        counts = self.stats["families"]
        counts[offer.kind] = counts.get(offer.kind, 0) + 1
        task = Pending(self.stats["attempts"], offer, cutoff, channel)
        if channel is not None:
            try:
                if channel not in self.initialized:
                    channel.send((self.req.canonical, self.req.digest, search.cutoff))
                    self.initialized.add(channel)
                channel.send((task.number, offer.order, cutoff))
            except (EOFError, OSError):
                self.lost(task)
                return False
        self.pending.append(task)
        return True

    def initial(self) -> None:
        """Give split service and joint placements a turn before enumerating native placements."""
        until = (monotonic() + self.search.cutoff) / 2
        try:
            if self.service is None:
                self.service = arrangements(
                    self.req, lambda: self.available() if self.first else monotonic() < until,
                    limits=self.search.limits, retained=lambda: self.first is not None,
                )
            for channel in [None, *self.channels]:
                offer = None
                while monotonic() < until:
                    offer = next(self.service, None)
                    if offer is None or self.submit(offer, channel) or (channel and channel not in self.channels):
                        break
                if offer is None:
                    break
        except (ValueError, Miss) as err:
            self.search.misses.append(str(err))
        self.collect(wait=True, until=until)
        self.search.longest = max(self.search.longest, self.longest)

    def advance(self, *, finish: bool = False) -> None:
        """Fill available lanes, then give control back to ordinary LP guidance."""
        if not self.generator or self.exhausted:
            return
        while self.collect(wait=finish):
            if not self.available():
                self.stats["stop"] = "time guard"
                return
            if self.reviewed():
                self.stats["stop"] = "quiet review"
                self.exhausted = True
                return
            self.recent = False
            slots: list[WorkerPipe | None] = list(self.channels)
            if finish or not slots:
                slots.insert(0, None)
            for channel in slots:
                while self.available():
                    offer = self.queue.popleft() if self.queue else None
                    if not offer and self.placements:
                        offer = next(self.placements, None)
                        if not offer:
                            self.placements = None
                    if not offer:
                        offer = next(self.generator, None)
                    if not offer:
                        break
                    if self.submit(offer, channel) or (channel is not None and channel not in self.channels):
                        break
                if not self.available():
                    break
            if not self.pending:
                if self.queue and self.available():
                    continue
                self.stats["stop"] = "exhausted" if self.available() else "time guard"
                self.exhausted = True
                return
            if not finish:
                if not self.channels:
                    self.collect(wait=False)
                return
