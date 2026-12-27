"""Offline joint planning. The parent owns time and identity, never activation."""

from __future__ import annotations

import json

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from hashlib import sha256
from math import isfinite
from time import monotonic
from traceback import format_exc
from typing import Any

from ..domain import encode
from ..worker import PlanningWorker, WorkerExited, WorkerPipe, watch_parent
from .activities import explain_worker
from .assessment import allocation_rank, assess, rating
from .authority import (
    Certificate,
    Decision,
    ExpiryMiss,
    Grant,
    Need,
    Permit,
    authorized,
    certify,
    covering,
    current_grants,
    independent_grants,
    separate,
    dispatch_audit,
    enforce,
    existing_ledger,
    fixed_excess,
    grant,
    ledger,
    peak_seed,
    required_limit,
    trial_limits,
    validate_need,
)
from .chronology import Order, Starts
from .comparisons import Comparisons, Result
from .continuity import Continuity
from .decisions import response, alternatives
from .evaluation import Verified, evaluate
from .joint import Joint
from .linear import Miss
from .preferences import Score
from .proposals import blocks, bracket, compress, follow, placements, recover, separated_stops
from .recovery import earlier, fingerprint
from .replay import Candidate, Command
from .request import Request
from .scheduling import (
    conflict,
    economic_orders,
    steady,
    service_windows,
    opening_block,
)
from .service import Proof, Scope, supply_proof
from .transfers import adjacent_tail, defer_opening, peak_order
from .transport import _candidate, _request, peak_resident_bytes


@dataclass
class Search:
    request: Request
    cutoff: float
    retain: Callable[[Verified], None]
    progress: Callable[[str], None]
    invalidate: Callable[[], None] = lambda: None
    best: Verified | None = None
    seen: set[bytes] = field(default_factory=set)
    misses: list[str] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    longest: float = 0.0
    export_trial: tuple[Verified, Order] | None = None
    peak_guide_attempted: bool = False
    scope: Scope = field(init=False)
    proof: Proof | None = None
    frontier: list[Verified] = field(default_factory=list)
    alternatives: list[Verified] = field(default_factory=list)
    summaries: list[tuple[Any, ...]] = field(default_factory=list)
    diagnostic: bool = True
    continuity_trials: int = 0
    continuity_notes: list[str] = field(default_factory=list)
    certificate: Certificate | None = None
    independent: tuple[Certificate, ...] = ()
    need: Need | None = None
    decision: Decision | None = None
    prior: Order | None = None
    mode: str = ""
    permits: tuple[Permit, ...] = ()
    retained: Permit | None = None
    seed: Verified | None = None
    rival: Verified | None = None
    limits: dict[datetime, float] = field(init=False)
    grants: tuple[Grant, ...] = field(init=False)
    allow_peak: bool = True
    resolutions: list[dict[str, Any]] = field(default_factory=list)
    channels: tuple[WorkerPipe, ...] = ()
    exploration: dict[str, Any] = field(default_factory=dict)
    comparisons: Comparisons = field(init=False, repr=False)
    ordinary_best: Verified | None = field(default=None, init=False, repr=False)
    queued: set[str] = field(init=False)

    def __post_init__(self) -> None:
        self.cutoff = min(self.cutoff, self.request.deadline)
        self.scope = Scope.capture(self.request)
        self.grants = current_grants(self.request, self.permits)
        self.limits = dict(existing_ledger(self.request, self.grants))
        self.comparisons = Comparisons(self)
        live = json.loads(self.request.execution_bytes).get("capture", {}).get("application")
        self.queued = {a.identity for a in self.request.appliances if live and not a.actual_start}

    def rating(self, result: Verified) -> Score:
        return rating(self.request, result.audit, self.limits)

    @staticmethod
    def dominates(a: Verified, b: Verified) -> bool:
        return all(
            x.identity == y.identity
            and (y.shortfall is None or x.shortfall is not None and x.shortfall <= y.shortfall + 1e-9)
            for x, y in zip(a.audit.goals, b.audit.goals, strict=True)
        )

    def prefers(self, result: Verified, old: Verified, limits: dict[datetime, float]) -> bool:
        if result.audit.priority and old.audit.priority:
            rank = earlier(result.audit.priority, old.audit.priority, self.request.start)
            if rank:
                return rank > 0
        return (
            allocation_rank(self.request, result.audit, limits) < allocation_rank(self.request, old.audit, limits)
        )

    def record(self, result: Verified) -> None:
        if self.scope.partial:
            if self.diagnostic:
                self.alternatives.append(result)
            else:
                self.summaries.append(
                    (
                        result.candidate.commands,
                        result.candidate.starts,
                        result.audit.goals,
                        result.audit.bill,
                        self.rating(result),
                    )
                )

        for old in self.frontier:
            if self.dominates(old, result):
                if not self.dominates(result, old):
                    return
                if not self.prefers(result, old, self.limits):
                    if not self.rival or self.rating(result).total < self.rating(self.rival).total:
                        self.rival = result
                    return
                self.rival = old
        self.frontier = [old for old in self.frontier if not self.dominates(result, old)]
        self.frontier.append(result)
        self.best = result if len(self.frontier) == 1 else None
        if self.best:
            self.retain(result)
        else:
            self.invalidate()

    def disposition(self) -> str:
        if self.mode and (not self.best or not self.scope.partial):
            return self.mode
        if self.proof and self.proof.kind != "connection_and_supply":
            return "conflict"
        if not self.best:
            return "unresolved"
        if self.scope.partial:
            return "partial" if self.proof or self.need else "unresolved"
        if (
            self.scope.unknown
            or self.scope.terminal_unknown
            or any(g.status == "unknown" for g in self.best.audit.goals)
        ):
            return "independent"
        return "verified"

    def limit(self, starts: Starts) -> float:
        limit = self.cutoff
        if self.queued:
            r = self.request
            for key, start in starts:
                if key in self.queued:
                    # Preserve the return allowance before any queued start.
                    limit = min(limit, r.started + (start - r.start).total_seconds() - (r.deadline - self.cutoff))
        return limit

    def open(self) -> bool:
        limit = self.limit(self.best.candidate.starts) if self.best else self.cutoff
        trials = 2 if self.export_trial else 1
        return monotonic() + (trials * self.longest if self.best else 0.0) < limit

    def export_order(self, incumbent: Verified) -> Order | None:
        if self.mode or self.grants or self.certificate or self.scope != Scope():
            return None
        try:
            return defer_opening(self.request, incumbent.candidate)
        except (Miss, ValueError) as err:
            self.misses.append(str(err))
            return None

    def unrestricted(self) -> bool:
        return (self.allow_peak and not (
            self.proof or self.certificate or self.need or self.independent or self.mode or self.grants
            or self.decision or self.scope.unknown or self.scope.partial or self.scope.terminal_unknown
            or self.permits or self.request.previous_digest or self.request.purpose != "original"
        ) and self.scope == Scope.capture(self.request))

    def fingerprint(self, order: Order) -> bytes:
        return sha256(encode((self.scope, order)).encode()).digest()

    def checked(self, order: Order, cutoff: float) -> Verified:
        model = Joint(self.request, order=order, scope=self.scope, balanced=True,
                      existing_caps=ledger(self.request, self.grants))
        result = evaluate(model, cutoff, evidence=self.rejected)
        enforce(self.request, result.candidate, result.audit, self.grants)
        return result

    def compare(self, number: int, order: Order, cutoff: float) -> Result:
        started = monotonic()
        try:
            if started >= cutoff:
                raise Miss("Comparison cutoff")
            result = self.checked(order, cutoff)
        except (Miss, ValueError) as err:
            return Result(self.request.digest, number, monotonic() - started, None, str(err), peak_resident_bytes())
        return Result(self.request.digest, number, monotonic() - started, result, peak=peak_resident_bytes())

    def trial(self, order: Order, stage: str, *, continuity: bool = False) -> None:
        if self.comparisons.first and self.unrestricted():
            self.comparisons.advance()
            if not self.comparisons.timely(order.commands):
                return
        fingerprint = self.fingerprint(order)
        if fingerprint in self.seen or not self.open():
            return
        self.seen.add(fingerprint)
        if continuity:
            self.continuity_trials += 1
        started = monotonic()
        self.progress(stage)
        try:
            result = self.checked(order, self.cutoff)
        except (Miss, ValueError) as err:
            self.misses.append(str(err))
            return
        finally:
            self.longest = max(self.longest, monotonic() - started)
        if monotonic() >= self.cutoff or not self.comparisons.timely(result.candidate.commands):
            return
        if continuity and self.best and not self.dominates(result, self.best):
            self.continuity_notes.append("Would lose required service")
            return
        first = not self.frontier
        incumbent = self.best
        # A helper can improve the incumbent while ordinary LP guidance is
        # still being refined. Keep that independent starting point so its
        # price, continuity and export alternatives are still proposed.
        if self.comparisons.active and self.unrestricted():
            previous = self.ordinary_best
            if not previous or self.prefers(result, previous, self.limits):
                self.ordinary_best = result
        self.record(result)
        if self.comparisons.first and incumbent and self.best is result and self.unrestricted():
            self.comparisons.improved(incumbent, result, order)
        # Retain the incumbent before budgeting any optional comparison.
        if first and self.best and self.open():
            option = self.export_order(self.best)
            if option:
                self.export_trial = self.best, option
            if self.comparisons.active and self.unrestricted() and self.disposition() == "verified":
                self.comparisons.retain_parent(self.best, order)
                self.comparisons.advance()

    def smooth(self, certified: Certificate | None = None, *, trial_limit: int = 3) -> None:
        kept = certified.witness if certified else self.ordinary_best or self.best
        scope = Scope.capture(self.request) if certified else self.scope
        if not kept or not kept.audit.preferences.interruptions or not self.allow_peak:
            return
        if scope.unknown or self.independent:
            self.continuity_notes.append("Restricted service or independent proof")
            return
        # A new certificate needs both the peak and the fixed excess evaluation.
        cost = 2 if certified else 1

        def available() -> bool:
            return self.continuity_trials + cost <= trial_limit and self.open()

        if not available():
            self.continuity_notes.append("No remaining comparison budget")
            return
        proposals = Continuity(self.request, kept, available)
        for label, order in proposals.proposals(
            bool(certified or self.grants), self.continuity_notes.append
        ):
            if not available():
                break
            if certified:
                self.compare_witness(certified, order)
            else:
                before = self.continuity_trials
                self.trial(order, "continuity " + label, continuity=True)
                if self.continuity_trials == before:
                    self.continuity_notes.append(label + " duplicate or cutoff")

    def compare_witness(self, previous: Certificate, order: Order) -> None:
        req = self.request
        self.continuity_trials += 2
        self.progress("continuity proof")
        try:
            peer = certify(
                req,
                Scope.capture(req),
                previous.need,
                order,
                self.cutoff,
                self.grants,
                evidence=self.rejected,
            )
            if peer.identity != previous.identity:
                raise Miss("Changed conditional support, caps or expiry")
            decision = self.decision
            if self.mode == "review":
                decision = Decision(
                    peer.identity, req.revision, peer.support, True, req.caps.grid_connection_kw, peer.expires
                )
            authorized(req, peer, peer.witness, decision, self.grants)
            if self.mode == "review":
                # A review-only peer must never enter the lower-authority frontier.
                active = self.grants + (grant(req, peer, decision, self.grants),)
                limits = dict(existing_ledger(req, active))
                if monotonic() < self.cutoff and self.prefers(peer.witness, previous.witness, limits):
                    self.certificate = peer
                return
        except (Miss, ValueError) as err:
            self.continuity_notes.append(str(err))
            return
        if monotonic() >= self.cutoff:
            return
        # The checked fallback and each candidate sent to the parent must carry
        # their own proof, even when both use the same permission.
        self.certificate = peer
        self.record(peer.witness)
        if self.best is not peer.witness:
            self.certificate = previous

    def combine(self, order: Order) -> None:
        # Keep each verified prefix as a proposal only, reopening its suffix.
        # Neither its dispatch nor its recovery evidence transfers.
        if not any(c.amps for c in order.commands):
            return
        start = next(c.at for c in order.commands if c.amps)
        for previous in tuple(self.frontier):
            if not self.open():
                return
            cmds = previous.candidate.commands
            if (
                previous.candidate.starts != order.starts
                or not any(c.amps for c in cmds)
                or not any(c.at < start and c.amps for c in cmds)
            ):
                continue
            edits = {c.at: (c.phases, c.amps) for c in cmds if c.at < start}
            edits.update({c.at: (c.phases, c.amps) for c in order.commands if c.at >= start})
            self.trial(compress(edits, order.starts, {}), "combined")

    def retained_seed(self) -> None:
        # Only the same service and unchanged physical evidence may carry a
        # retained tape. Adding a queued appliance requires a fresh allocation.
        req = self.request
        for item in self.permits:
            cert = item.certificate
            if (
                not self.open()
                or item.source.appliances != req.appliances
                or not any(g.proposal == cert.identity for g in self.grants)
            ):
                continue
            witness = cert.witness
            candidate = replace(witness.candidate, original=req.digest, effective=req.digest)
            priority = witness.audit.priority
            if priority:
                # The original priority bound was established inside the
                # minimum-excess face. Use it only on an identical envelope.
                active = dict(existing_ledger(req, self.grants))
                if any(abs(active[q] - value) > 1e-9 for q, value in cert.caps):
                    continue
                priority = replace(priority, schedule=fingerprint(req, candidate.commands, candidate.starts))
            self.progress("retained")
            try:
                audit = assess(
                    req, candidate, self.scope, priority, limits=dict(existing_ledger(req, self.grants))
                )
                enforce(req, candidate, audit, self.grants)
            except (Miss, ValueError) as err:
                self.misses.append(str(err))
                continue
            if self.open():
                self.retained = item
                self.seed = replace(witness, candidate=candidate, audit=audit)
                self.record(self.seed)
            return

    def pending(self) -> dict[str, Any] | None:
        if not self.proof or self.proof.kind == "connection_and_supply":
            return None
        # The proof and option witnesses apply to this snapshot alone.
        # Preserve physical commitments. A compatible new start needs a
        # continuation in every option and unchanged original permission.
        compatible = []
        withheld = []
        running = []
        for a in self.request.appliances:
            if a.actual_start:
                running.append((a.identity, a.actual_start))
                continue
            if len(self.resolutions) > 1 and all(
                x["change"] != a.identity and dict(x["candidate"].starts)[a.identity] == self.request.start
                for x in self.resolutions
            ):
                compatible.append(a.identity)
            else:
                withheld.append(a.identity)
        return dict(
            request=self.request.digest,
            running=tuple(running),
            compatible=tuple(compatible),
            withheld=tuple(withheld),
            hold=self.request.hold,
            latest=tuple(
                (a.identity, a.deadline - timedelta(seconds=a.mean_seconds))
                for a in self.request.appliances
                if not a.actual_start and not a.asap
            ),
        )

    def resolve(self) -> None:
        # Only explicit deadline changes. These witnesses can never leave
        # through retain(), even if the original proof is still current.
        assert self.proof
        req = self.request
        revisions = []
        release = None
        if (
            json.loads(req.execution_bytes).get("capture", {}).get("application")
            and not any(a.asap for a in req.appliances)
        ):
            now = req.start + timedelta(seconds=max(0.0, monotonic() - req.started))
            release = next((t for t in req.opportunities if t > now and t >= req.hold), None)
            if release is None:
                return
        for job in req.appliances:
            if job.actual_start or job.asap or not self.open():
                continue
            start = max(
                next((t for t in req.opportunities if t >= self.proof.at), self.proof.at),
                release or req.hold,
                job.ready,
            )
            finish = start + timedelta(seconds=job.mean_seconds)
            if finish <= job.deadline or finish > req.end:
                continue
            jobs = tuple(replace(a, deadline=finish) if a == job else a for a in req.appliances)
            events = req.revised_events("finish", job.identity, finish)
            revisions.append((job.identity, finish, replace(req, appliances=jobs, events=events)))
        if self.proof.kind == "competing_load":
            for g in req.goals:
                if g.id != self.proof.requirement or g.kind == "trip":
                    continue
                # One explicit non-travel deadline change. Keep the work
                # origin and all original opportunities. No new permission.
                finish = g.deadline + (g.deadline - req.start)
                if finish > req.end:
                    continue
                goals = tuple(replace(goal, deadline=finish) if goal == g else goal for goal in req.goals)
                events = req.revised_events("target", g.id, finish)
                revisions.append((g.id, finish, replace(req, goals=goals, events=events)))
        for identity, finish, revised in revisions:
            if not self.open():
                break
            if conflict(revised, self.cutoff):
                continue
            proposal = revised
            # A user cannot authorize a missed start. Seek an answerable
            # alternative using an existing future opportunity. This search
            # restriction cannot enter the proof or the offered work change.
            if release is not None:
                proposal = replace(
                    revised,
                    hold=release,
                    events=tuple(
                        replace(event, at=release) if event.kind == "hold" else event
                        for event in revised.events
                    ),
                )
                if conflict(proposal, self.cutoff):
                    continue
            trial = Search(proposal, self.cutoff, lambda _: None, self.progress, allow_peak=False)
            trial.run()
            if proposal is not revised and trial.best and trial.disposition() == "verified":
                c = trial.best.candidate
                trial = Search(revised, self.cutoff, lambda _: None, self.progress, allow_peak=False)
                trial.trial(Order(c.commands, c.starts), "verify change")
            if trial.best and trial.disposition() == "verified":
                self.resolutions.append(
                    dict(
                        original=req.digest,
                        change=identity,
                        deadline=finish,
                        effective=revised.canonical,
                        candidate=trial.best.candidate,
                        audit=trial.best.audit,
                    )
                )

    def prove(self) -> None:
        if not self.allow_peak or not self.open():
            return
        self.progress("necessity")
        try:
            self.need = covering(self.request, self.scope, self.cutoff, self.grants)
        except Miss as error:
            self.misses.append(str(error))

    def elevate(self, order: Order) -> None:
        assert self.need
        req = self.request
        seed = None
        if (
            not self.peak_guide_attempted and not self.grants and not self.decision
            and self.scope == Scope() and order.windows and adjacent_tail(order.commands) is not None
            and self.open()
        ):
            self.peak_guide_attempted = True
            self.progress("timing proposal")
            try:
                seed = peak_seed(req, self.scope, self.need, order, self.cutoff, evidence=self.rejected)
                alternative = peak_order(req, order, seed.candidate, required_limit(req))
                if alternative and self.open():
                    # The new fixed tape gets both solves. The guide belongs
                    # exclusively to the unchanged mobile fallback below.
                    self.elevate(alternative)
            except (Miss, ValueError) as err:
                self.misses.append(str(err))
            if self.certificate or not self.open():
                return
        self.progress("collective")
        try:
            if seed:
                cert = fixed_excess(
                    req, self.scope, self.need, seed, self.cutoff, self.grants, evidence=self.rejected
                )
            else:
                cert = certify(
                    req, self.scope, self.need, order, self.cutoff, self.grants, evidence=self.rejected
                )
            if monotonic() >= self.cutoff:
                return
            if cert.need.review:
                # A pending answer is never a worker incumbent. Check the
                # hypothetical remedy, including planned expiry, first.
                proposal = Decision(
                    cert.identity, req.revision, cert.support, True, req.caps.grid_connection_kw, cert.expires
                )
                authorized(req, cert, cert.witness, proposal, self.grants)
                self.certificate = cert
                self.mode = "review"
                self.decision = self.decision or response(req, cert)
                if not self.decision:
                    return
                if (
                    self.decision.proposal == cert.identity
                    and self.decision.revision == req.revision
                    and self.decision.members == cert.support
                    and self.decision.accepted is False
                ):
                    self.mode = "refused"
                    return
                active = self.grants + (grant(req, cert, self.decision, self.grants),)
                dispatch_audit(req, cert, cert.witness.candidate, cert.witness.audit, active)
                self.mode = "consented"
            else:
                active = self.grants + (grant(req, cert, None, self.grants),)
                try:
                    # Check the authenticated tape against the actual lifetimes
                    # before assessment folds expired quarters into the baseline.
                    enforce(req, cert.witness.candidate, cert.witness.audit, active)
                except ExpiryMiss:
                    if self.grants:
                        raise
                    # Earliest joint expiry may precede later independent work.
                    parts = separate(req, cert, self.cutoff)
                    if not parts:
                        raise
                    active = independent_grants(req, cert, parts)
                    self.independent = parts
                else:
                    dispatch_audit(req, cert, cert.witness.candidate, cert.witness.audit, active)
                self.certificate = cert
                self.mode = "automatic"
            if monotonic() < self.cutoff:
                self.limits = dict(existing_ledger(req, active))
                self.record(cert.witness)
                self.smooth(cert)
                assert self.certificate
                cert = self.certificate
                # A changes electrical allocation only. No timing windows,
                # service change or transfer of LP bounds.
                if self.open():
                    self.progress("A")
                    tape = cert.witness.candidate
                    model = Joint(
                        req,
                        order=Order(tape.commands, tape.starts),
                        scope=self.scope,
                        limits=self.limits,
                        balanced=True,
                    )
                    improved = evaluate(model, self.cutoff, evidence=self.rejected)
                    dispatch_audit(req, cert, improved.candidate, improved.audit, active)
                    if monotonic() < self.cutoff:
                        self.record(improved)
            else:
                self.mode = "unresolved"
        except (Miss, ValueError) as err:
            self.misses.append(str(err))

    def seek_witness(self) -> None:
        if not self.need:
            self.prove()
        if not self.need:
            return
        if self.prior and self.open():
            self.elevate(self.prior)
        for starts in placements(self.request, executable=True):
            if self.certificate or not self.open():
                break
            # Multiple service windows may need distinct controls.
            try:
                model = Joint(
                    self.request,
                    starts,
                    scope=self.scope,
                    limits=trial_limits(self.request, self.need),
                    existing_caps=ledger(self.request, self.grants),
                    objective="peak",
                )
                guide = model.guidance(self.cutoff)
                multi = service_windows(model, starts, guide)
                if multi and self.open():
                    self.elevate(multi)
                    if self.certificate or not self.open():
                        return
                for upper in (False, True):
                    proposed = follow(model, starts, guide, upper=upper)
                    for trial in (recover(model, proposed), proposed):
                        if self.certificate or not self.open():
                            return
                        if trial:
                            self.elevate(trial)
            except (Miss, ValueError) as err:
                self.misses.append(str(err))

            for order in steady(self.request, starts, False):
                if self.certificate or not self.open():
                    return
                self.elevate(order)

    def lower_service(self) -> None:
        # The covering proof applies under the old limits. Reuse the
        # partial comparator with *all* appliances still mandatory.
        if not self.need or self.best or not self.open():
            return
        self.scope = replace(self.scope, partial=True)
        for starts in placements(self.request, executable=True):
            if not self.open():
                return
            # Reconsider a prefix under existing limits, even when the
            # complete witness requires a decision. Transfer no dispatch.
            hint = self.prior
            if not hint and self.certificate:
                tape = self.certificate.witness.candidate
                if tape.starts == starts:
                    hint = Order(tape.commands, starts)
            if hint:
                from zoneinfo import ZoneInfo
                from .request import QUARTER, quarter

                zone = ZoneInfo(self.request.policy.timezone)
                edits = {}
                for cmd in hint.commands:
                    edits[cmd.at] = (cmd.phases, cmd.amps)
                    if cmd.amps:
                        stop = quarter(cmd.at, zone) + QUARTER
                        if stop < self.request.end:
                            self.trial(compress({**edits, stop: (0, 0)}, starts, {}), "prefix")
                        break
                self.trial(next(steady(self.request, starts, True)), "independent")
                # Also compare sustained legal currents through the first
                # deadline. The partial frontier still compares every goal.
                if self.certificate and len(self.request.goals) > 1:
                    from .service import entry

                    release, opening = entry(self.request)
                    first = min(
                        (g.deadline for g in self.request.goals if g.deadline > release), default=None
                    )
                    if first and first < self.request.end:
                        c = self.request.caps
                        for phase in c.phases:
                            for amp in range(c.minimum_current_a, c.maximum_current_a + 1):
                                if not self.open():
                                    return
                                commands = {self.request.start: opening, release: (phase, amp), first: (0, 0)}
                                self.trial(compress(commands, starts, {}), "sustained")
                if self.best:
                    return
            for order in steady(self.request, starts, True):
                if not self.open():
                    return
                self.combine(order)
                self.trial(order, "lower_service")

    def run(self) -> None:
        self.comparisons.active = True
        self.ordinary()
        if not self.best and self.unrestricted() and self.request.goals and self.open():
            self.comparisons.initial()
        if (
            not self.best
            and not self.proof
            and not self.scope.unknown
            and not self.scope.terminal_unknown
            and self.allow_peak
            and self.open()
        ):
            self.seek_witness()
            self.lower_service()
            if self.mode == "review" and self.certificate and not self.decision:
                self.smooth(self.certificate)
        if self.mode not in ("automatic", "consented"):
            self.smooth()
        if self.export_trial:
            parent, option = self.export_trial
            self.export_trial = None
            if self.best and self.open():
                guide = self.ordinary_best or self.best
                pending = option if guide is parent else self.export_order(guide)
                if pending:
                    self.trial(pending, "shift opening into export")
        if self.best and self.unrestricted():
            self.comparisons.advance(finish=True)

    def guidance_starts(self) -> Iterator[Starts]:
        # A jointly constructed schedule can already have a feasible placement
        # far down the Cartesian product. Give its LP guidance a turn first.
        initial = self.best.candidate.starts if self.comparisons.first and self.best else None
        if initial is not None:
            yield initial
        for starts in placements(self.request, executable=True):
            if starts != initial:
                yield starts

    def ordinary(self) -> None:
        self.request.validate()
        if self.request.previous_digest or self.request.purpose != "original":
            raise Miss("Unverified derived request")
        if not self.open():
            return
        self.retained_seed()
        if self.prior and not self.scope.unknown and not self.best:
            self.trial(self.prior, "prior schedule")
        if not self.open():
            return
        self.proof = conflict(self.request, self.cutoff) if not self.best else None
        if self.proof:
            self.resolve()
            return
        if not self.best and not self.scope.unknown:
            self.proof = supply_proof(self.request)
            if self.proof:
                self.scope = replace(self.scope, partial=True)
        if (not self.best and self.request.appliances and self.unrestricted() and self.open()
                and (self.request.goals or len(self.request.appliances) > 1)):
            self.comparisons.initial()
        for index, starts in enumerate(self.guidance_starts()):
            if self.comparisons.first and self.unrestricted():
                self.comparisons.advance()
                if index and self.comparisons.reviewed():
                    break
            if not self.open():
                break
            if self.scope.unknown:
                self.trial(next(steady(self.request, starts, False)), "independent")
                continue
            if self.scope.partial or self.scope.recovery:
                for order in steady(self.request, starts, self.scope.partial):
                    if not self.open():
                        break
                    if self.scope.partial:
                        self.combine(order)
                    self.trial(order, "service")
                if self.scope.partial:
                    continue
            self.progress("LP0")
            try:
                lp0 = Joint(
                    self.request, starts, scope=self.scope, existing_caps=ledger(self.request, self.grants)
                )
                initial = lp0.guidance(self.cutoff)
                del lp0
                if not self.open():
                    break
                self.progress("LP1")
                lp1 = Joint(
                    self.request,
                    starts,
                    guide=initial,
                    scope=self.scope,
                    existing_caps=ledger(self.request, self.grants),
                )
                powers = lp1.guidance(self.cutoff)
            except Miss as err:
                self.misses.append(str(err))
                if not self.best and self.prior and self.allow_peak:
                    self.prove()
                    if self.need:
                        return
                continue
            for upper in (False, True):
                if not self.open():
                    break
                proposal = follow(lp1, starts, powers, upper=upper)
                try:
                    adjusted = recover(lp1, proposal)
                except ValueError as err:
                    self.misses.append(str(err))
                    continue
                if adjusted:
                    self.trial(replace(adjusted, windows=()) if self.scope.recovery else adjusted, "recovery")
                self.trial(proposal, "LP2")
                if upper and not self.best and self.open() and not self.scope.recovery:
                    sibling = separated_stops(lp1, proposal, powers)
                    if sibling:
                        self.trial(sibling, "recovery")
                if not self.best and self.open() and not self.scope.recovery:
                    try:
                        for delayed in (True, False):
                            prefix = opening_block(self.request, proposal, after_handover=delayed)
                            if prefix:
                                self.trial(prefix, "tranche")
                                adjusted = recover(lp1, prefix)
                                if adjusted and self.open():
                                    self.trial(adjusted, "tranche")
                            if self.best or not self.open():
                                break
                    except ValueError as err:
                        self.misses.append(str(err))
            if (not self.best or self.best.candidate.starts != starts) and self.open() and self.request.goals:
                for order in steady(self.request, starts, False):
                    if not self.open():
                        break
                    self.trial(order, "service")
                    if self.best and self.best.candidate.starts == starts:
                        break
            if not self.best and self.open():
                # Keep independent household work available on a missed EV
                # proposal. The full-service checker still applies.
                self.trial(Order((Command("idle", self.request.start, 0, 0),), starts), "idle")
            if self.best and self.best.candidate.starts == starts:
                if not self.request.goals and not self.scope.recovery and self.open():
                    # Financial guidance can give both stores a zero EV
                    # proposal at a near tie. Retain the incumbent first,
                    # then let the same allocation term propose an alternative.
                    try:
                        balanced = Joint(
                            self.request,
                            starts,
                            scope=self.scope,
                            balanced=True,
                            existing_caps=ledger(self.request, self.grants),
                        )
                        guided = balanced.guidance(self.cutoff)
                        peer = follow(balanced, starts, guided)
                        self.trial(peer, "allocation")
                        if self.open() and any(guided):
                            adjusted = recover(balanced, peer)
                            if adjusted:
                                self.trial(adjusted, "allocation")
                            # A degenerate continuous optimum can alternate
                            # between full and zero every quarter. Compare
                            # the same suggested work in a continuous run.
                            from .service import entry
                            from .scheduling import endpoint

                            req = self.request
                            release, opening = entry(req)
                            amount = sum(
                                power * part.span.interval.hours * req.caps.ev_efficiency
                                for power, part in zip(guided, balanced.pieces, strict=True)
                            )
                            for phase in req.caps.phases:
                                if not self.open():
                                    break
                                proposal_block = endpoint(
                                    req,
                                    {req.start: opening, release: (phase, req.caps.minimum_current_a)},
                                    starts,
                                    req.end,
                                    amount,
                                    capped=True,
                                )
                                if proposal_block:
                                    self.trial(proposal_block, "allocation")
                    except (Miss, ValueError) as err:
                        self.misses.append(str(err))
                # Measured levels often bracket more blocks. Use one of the
                # existing continuity trials before single-block refinements
                # can consume the time needed to remove repeated starts.
                if self.request.caps.ev_power_profile and not self.continuity_trials:
                    self.smooth(trial_limit=1)
                for left, right, power in blocks(lp1, powers):
                    if not self.open():
                        break
                    guide = self.ordinary_best or self.best
                    for sibling in bracket(self.request, guide.candidate, left, right, power):
                        self.trial(sibling, "block")
                if self.open() and not self.scope.recovery:
                    try:
                        for peer in economic_orders(self.request, starts, self.ordinary_best or self.best):
                            if not self.open():
                                break
                            self.trial(peer, "comparison")
                    except ValueError as err:
                        self.misses.append(str(err))


def compare_orders(pipe: WorkerPipe) -> None:
    """Receive one immutable request, then only ordinary LP2 orders on its private pipe."""
    watch_parent()
    try:
        payload, key, cutoff = pipe.recv()
        request = _request(payload)
        if request.digest != key or not request.started <= cutoff < request.deadline:
            raise ValueError("Invalid comparison request")
        search = Search(request, cutoff, lambda _: None, lambda _: None, diagnostic=False)
        if not search.unrestricted():
            raise ValueError("Restricted comparison request")
        while True:
            number, order, end = pipe.recv()
            if not end <= min(cutoff, search.limit(order.starts)):
                raise ValueError("Invalid comparison cutoff")
            search.rejected.clear()
            pipe.send(search.compare(number, order, end))
    except (EOFError, BrokenPipeError):
        return
    except Exception:
        pipe.send(format_exc()[-8000:])
    finally:
        pipe.close()


def calculate(
    data: dict[str, Any],
    progress: Callable[[str], None],
    *,
    wall_deadline: float | None = None,
    on_checked: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    req = _request(data["request"])
    cutoff = data["cutoff"]
    if wall_deadline != req.deadline or data["key"] != req.digest or not req.started <= cutoff < req.deadline:
        raise ValueError("Invalid request or cutoff")
    latest: dict[str, Any] = {
        "key": data["key"],
        "decision": data.get("decision"),
        "candidate": None,
        "deadline": req.deadline,
    }
    stages: list[tuple[str, float]] = []
    improvements: list[tuple[float, float]] = []

    def stage(name: str) -> None:
        stages.append((name, monotonic() - req.started))
        progress(f"{data['key']}/{name}")

    def retain(result: Verified) -> None:
        latest.pop("frontier", None)
        improvements.append((monotonic() - req.started, result.audit.bill.score))
        latest.update(
            candidate=encode(result.candidate).encode(),
            score=result.audit.bill.score,
            selection=search.rating(result),
            rival=search.rival,
            bound_scope="prior_conditional"
            if search.seed is result
            else "conditional"
            if search.certificate and result is search.certificate.witness
            else "restricted_financial_headroom_allocation",
            prior_proof=search.retained.certificate.identity if search.retained else None,
            outer=result.outer_bound,
            original=result.original_exact,
            attained=result.attained_bound,
            deltas=(result.objective_delta, result.max_energy_delta, result.max_quarter_delta),
            elapsed=monotonic() - req.started,
            bill=result.audit.bill,
            audit=result.audit,
            proof=search.proof,
            status=search.disposition(),
            decision=search.decision,
            grants=search.grants,
            certificate=search.certificate,
            independent=search.independent,
            need=search.need,
            peak_status=search.mode,
            rejected=result.rejected,
            projection_changes=result.projection_changes,
            residuals=result.residuals,
            replay_seconds=result.replay_seconds,
        )
        if on_checked:
            on_checked(latest.copy())

    def withdraw() -> None:
        # Overwrite the parent's timeout fallback as soon as the choice
        # becomes disputed. The witnesses remain available for review.
        latest.clear()
        latest.update(
            key=req.digest,
            decision=search.decision,
            deadline=req.deadline,
            candidate=None,
            status="unresolved",
            proof=search.proof,
            frontier=tuple((a.candidate, a.audit) for a in search.frontier),
        )
        if on_checked:
            on_checked(latest.copy())

    try:
        search = Search(
            req,
            cutoff,
            retain,
            stage,
            invalidate=withdraw,
            diagnostic=False,
            prior=data.get("prior"),
            channels=tuple(data.get("channels", ())),
            permits=data.get("permits", ()),
            decision=data.get("decision"),
        )
    except Miss as err:
        return dict(latest, status="unresolved", misses=[str(err)])
    try:
        search.run()
    except Miss as err:
        search.misses.append(str(err))
    if not search.best:
        latest["candidate"] = None
    return dict(
        latest,
        decision=search.decision,
        grants=search.grants,
        certificate=search.certificate,
        independent=search.independent,
        need=search.need,
        peak_status=search.mode,
        attempts=len(search.seen),
        exploration=search.exploration,
        continuity=search.continuity_notes,
        rival=search.rival,
        status=search.disposition(),
        proof=search.proof,
        options=search.resolutions,
        pending=search.pending(),
        alternatives=tuple(search.summaries),
        misses=search.misses,
        rejected=search.rejected,
        resident=peak_resident_bytes(),
        stages=stages,
        improvements=improvements,
    )


@dataclass(frozen=True)
class Outcome:
    status: str
    candidate: Candidate | None
    evidence: dict[str, Any]


class Planner:
    def __init__(self) -> None:
        self.worker = PlanningWorker(calculate, compare_orders)
        self.active: asyncio.Task[Any] | None = None

        self.explaining: asyncio.Task[Any] | None = None
        self.latest: Outcome | None = None
        self.diagnostics = PlanningWorker(explain_worker)

    async def explain(
        self, request: Request, result: Outcome, *, seconds: float, maximum: int
    ) -> dict[str, Any]:
        """Only explicit post-return work. A new request preempts this worker."""
        if (
            result is not self.latest
            or self.active
            or self.explaining
            or not result.candidate
            or request.digest != result.candidate.original
        ):
            raise ValueError("No current plan for explanation")
        if not isfinite(seconds) or seconds <= 0 or type(maximum) is not int or maximum < 0:
            raise ValueError("Invalid diagnostic budget")
        finish = monotonic() + seconds
        self.explaining = asyncio.current_task()
        try:
            async with asyncio.timeout(seconds):
                reply = await self.diagnostics.run(
                    dict(
                        req=request,
                        c=result.candidate,
                        **result.evidence["diagnostic_inputs"],
                        maximum=maximum,
                    ),
                    lambda _: None,
                    deadline=finish,
                )
                if (
                    self.latest is not result
                    or reply["key"] != request.digest
                    or reply["plan"] != sha256(encode(result.candidate).encode()).hexdigest()
                ):
                    raise ValueError("Stale explanation")
                if monotonic() < finish:
                    return reply
        except (WorkerExited, TimeoutError, RuntimeError) as err:
            return dict(status="incomplete", key=request.digest, reason=str(err) or "cutoff")
        finally:
            self.explaining = None
        return dict(status="incomplete", key=request.digest, reason="cutoff")

    def supersede(self) -> None:
        self.latest = None
        if self.explaining and not self.explaining.cancelling():
            self.explaining.cancel()
        if self.active:
            self.active.cancel()

    async def plan(
        self,
        request: Request,
        *,
        finalization_seconds: float,
        prior: Order | None = None,
        permits: tuple[Permit, ...] = (),
        decision: Decision | None = None,
        progress: Callable[[str], None] = lambda _: None,
    ) -> Outcome:
        if self.active:
            raise RuntimeError("Wait for cancellation cleanup")
        if not 0 < finalization_seconds < request.policy.planning_budget_seconds:
            raise ValueError("Invalid finalization reserve")
        self.latest = None
        if self.explaining:
            # Own the request while waiting for diagnostic cleanup so a
            # second request cannot race this one or escape supersession.
            self.active = asyncio.current_task()
            task = self.explaining
            if not task.cancelling():
                task.cancel()
            try:
                await asyncio.shield(asyncio.gather(task, return_exceptions=True))
            finally:
                self.active = None
            if self.active or self.explaining:
                raise RuntimeError("Wait for cancellation cleanup")
        key = request.digest
        finish = request.deadline - finalization_seconds
        remaining = finish - monotonic()
        if remaining <= 0:
            return Outcome("cutoff", None, {})
        # Budget the return pipe, child reaping and independent parent replay
        # separately from application finalization. No stage resets the clock.
        data = dict(
            request=request.canonical,
            key=key,
            workers=request.policy.worker_processes if not permits and not decision else 1,
            prior=prior,
            permits=permits,
            decision=decision,
            cutoff=finish - min(finalization_seconds, remaining / 2),
        )

        def receive(stage: str) -> None:
            prefix, name = stage.split("/", 1)
            if prefix != key:
                raise ValueError("Stale progress")
            progress(name)

        self.active = asyncio.current_task()
        try:
            result = await self._receive(request, key, finish, data, receive)
            self.latest = result
            return result
        finally:
            self.active = None

    async def _receive(
        self, request: Request, key: str, finish: float, data: dict[str, Any], receive: Callable[[str], None]
    ) -> Outcome:
        self.worker.checked_candidate = None
        try:
            async with asyncio.timeout(max(0.0, (finish + data["cutoff"]) / 2 - monotonic())):
                reply = await self.worker.run(data, receive, deadline=request.deadline)
        except (TimeoutError, WorkerExited):
            reply = self.worker.checked_candidate or {}
        if not reply or monotonic() >= request.deadline:
            return Outcome("cutoff", None, reply)
        if reply["key"] != key or reply["deadline"] != request.deadline:
            raise ValueError("Stale result")

        began = monotonic()
        candidate = await asyncio.to_thread(inspect_reply, request, data, reply)
        completed = monotonic()
        reply["inspection_seconds"] = completed - began
        if completed >= request.deadline:
            return Outcome("expired", None, reply)
        if completed >= finish:
            return Outcome("return_allowance_missed", None, dict(reply, finish=finish, inspected=completed))
        return Outcome(reply["status"], candidate, reply)


def inspect_reply(request: Request, data: dict[str, Any], reply: dict[str, Any]) -> Candidate | None:
    """Shared parent and restart verification of persisted worker evidence."""
    cert_reply = reply.get("certificate")
    decision_authority = data.get("decision") or response(
        request, cert_reply if isinstance(cert_reply, Certificate) else None
    )
    if reply.get("decision") != decision_authority:
        raise ValueError("Stale result")
    data = dict(data, decision=decision_authority)
    status = reply.get("status", "unresolved")
    if status == "conflict":
        reply["verified_options"] = alternatives(request, reply)
    peak = reply.get("peak_status")
    review = peak in ("review", "refused")
    if peak in ("automatic", "consented") and (peak != status or reply["candidate"] is None):
        raise ValueError("Inconsistent authorized result")
    if status in ("review", "refused") or review:
        if (
            not review
            or (reply["candidate"] is None and status != peak)
            or (reply["candidate"] is not None and status not in ("partial", "independent"))
        ):
            raise ValueError("Inconsistent review disposition")
    elif reply["candidate"] is None:
        return None

    def verify_review(grants: tuple[Grant, ...]) -> None:
        cert = reply.get("certificate")
        if not review:
            return
        if not isinstance(cert, Certificate) or cert.need != reply.get("need") or not cert.need.review:
            raise ValueError("Invalid review evidence")
        decision = data.get("decision")
        refused = bool(
            decision
            and decision.accepted is False
            and decision.proposal == cert.identity
            and decision.revision == request.revision
            and decision.members == cert.support
        )
        if (peak == "refused") != refused:
            raise ValueError("Inconsistent refusal evidence")
        hypothetical = Decision(
            cert.identity,
            request.revision,
            cert.support,
            True,
            request.caps.grid_connection_kw,
            cert.expires,
        )
        authorized(request, cert, cert.witness, hypothetical, grants)

    # Review-only evidence and executable candidates share the same
    # independent inspection and reserved return boundary.
    def inspect() -> Candidate | None:
        grants = current_grants(request, data.get("permits", ()))
        if grants != reply.get("grants", ()):
            raise ValueError("Changed prior authority")
        verify_review(grants)
        if reply["candidate"] is None:
            return None
        candidate = _candidate(reply["candidate"])
        scope = Scope.capture(request, reply["status"] == "partial")
        if scope.partial:
            if reply.get("need"):
                if not review:
                    validate_need(request, reply["need"], grants)
            elif not reply["proof"] or supply_proof(request) != reply["proof"]:
                raise ValueError("Unproved partial service")
        if reply["status"] in ("automatic", "consented"):
            cert = reply["certificate"]
            if (
                not cert
                or cert.need != reply.get("need")
                or peak != status
                or cert.need.review != (reply["status"] == "consented")
            ):
                raise ValueError("Invalid authorization witness")
            parts = reply.get("independent", ())
            if parts:
                if grants or status != "automatic" or not isinstance(parts, tuple):
                    raise ValueError("Invalid independent authority")
                grants = independent_grants(request, cert, parts)
            else:
                grants = grants + (grant(request, cert, data.get("decision"), grants),)
            audit = dispatch_audit(request, cert, candidate, reply["audit"], grants)
        elif grants:
            audit = assess(
                request,
                candidate,
                scope,
                reply["audit"].priority,
                limits=dict(existing_ledger(request, grants)),
            )
            enforce(request, candidate, audit, grants)
        elif scope == Scope():
            audit = assess(request, candidate)
        else:
            audit = assess(request, candidate, scope, reply["audit"].priority)
        if audit != reply["audit"]:
            raise ValueError("Service evidence mismatch")
        if audit.bill.score != reply["score"]:
            raise ValueError("Independent bill mismatch")
        if reply.get("selection") != rating(request, audit, dict(existing_ledger(request, grants))):
            raise ValueError("Independent selection mismatch")
        peers = [reply.get("rival")]
        if status in ("automatic", "consented"):
            if reply["certificate"].witness not in peers:
                peers.append(reply["certificate"].witness)
        reply["diagnostic_inputs"] = dict(
            audit=audit,
            scope=scope,
            grants=grants,
            peers=tuple(v for v in peers if v and v.candidate != candidate),
        )
        return candidate

    return inspect()
