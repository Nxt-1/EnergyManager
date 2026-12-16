"""A user response limits a new proof. A response alone never conveys power."""

from dataclasses import replace
from hashlib import sha256
import json
from time import monotonic
from typing import Any
from ..domain import encode, instant, json_data
from .authority import Certificate, Decision, required_limit
from .request import Request
from .service import Scope
from .transport import _request
from .assessment import assess
from .scheduling import conflict


def scope_key(req: Request) -> str:
    manual = Scope.capture(req).manual
    return sha256(
        encode(
            (
                req.revision,
                req.goals,
                tuple(
                    (
                        a.identity,
                        a.deadline,
                        a.mean_seconds,
                        a.points,
                        a.standby_w,
                        a.actual_start,
                        a.asap,
                        None if a.asap else a.ready,
                    )
                    for a in req.appliances
                ),
                json.loads(req.context_bytes).get("appliance_reference"),
                manual.identity if manual else None,
                req.caps,
                req.policy,
            )
        ).encode()
    ).hexdigest()


def offer(req: Request, cert: Certificate) -> dict[str, Any]:
    baseline = dict(cert.need.existing)
    raised = [(k, v) for k, v in cert.caps if v > baseline[k]]
    return json_data(
        dict(
            id=cert.identity,
            revision=req.revision,
            members=cert.support,
            expiry=cert.expires,
            scope=scope_key(req),
            caps=raised,
            limit_kw=max(v for _, v in raised) * 4,
            required=required_limit(req, Scope.capture(req)),
        )
    )


def response(req: Request, cert: Certificate | None) -> Decision | None:
    answer = json.loads(req.execution_bytes).get("capture", {}).get("answer")
    if answer and answer.get("grant"):
        original = _response(req, cert, answer["grant"])
        if original and original.accepted:
            return original
    return _response(req, cert, answer)


def _response(req: Request, cert: Certificate | None, answer: dict[str, Any] | None) -> Decision | None:
    if not cert or not cert.need.review or not answer:
        return None
    proposal = offer(req, cert)
    if (
        answer.get("state") not in ("granted", "rejected")
        or not answer.get("id")
        or any(answer[k] != proposal[k] for k in ("revision", "scope", "members"))
        or instant(answer["expiry"]) <= req.start
    ):
        return None
    accepted = answer["state"] == "granted"
    if accepted:
        limits = dict(answer["caps"])
        if (
            proposal["limit_kw"] > answer["limit_kw"]
            or proposal["required"] > answer["required"]
            or any(v > limits.get(k, 0.0) for k, v in proposal["caps"])
        ):
            return None
    return Decision(
        cert.identity, req.revision, cert.support, accepted, answer["limit_kw"], instant(answer["expiry"])
    )


def alternatives(req: Request, e: dict[str, Any]) -> list[dict[str, Any]]:
    """Only a single explicit deadline edit may differ in an alternative."""
    if not e.get("proof") or conflict(req, req.deadline) != e["proof"]:
        raise ValueError("Unverified conflict")
    results = []
    for item in e.get("options", ()):
        if monotonic() >= req.deadline:
            raise ValueError("Expired alternatives")
        key, end = item["change"], item["deadline"]
        revised = _request(item["effective"])
        goals = tuple(
            replace(g, deadline=end) if g.id == key and g.kind != "trip" and end > g.deadline else g
            for g in req.goals
        )
        tasks = tuple(
            replace(a, deadline=end)
            if a.identity == key and not a.actual_start and not a.asap and end > a.deadline
            else a
            for a in req.appliances
        )
        kind = "target" if goals != req.goals else "finish"
        events = req.revised_events(kind, key, end)
        if (
            item["original"] != req.digest
            or end > req.end
            or (tasks == req.appliances) == (goals == req.goals)
            or revised != replace(req, goals=goals, appliances=tasks, events=events)
        ):
            raise ValueError("Invalid change of scope")
        revised.validate()
        if (
            assess(revised, item["candidate"], Scope.capture(revised), item["audit"].priority)
            != item["audit"]
        ):
            raise ValueError("Unverified conflict option")
        candidate = item["candidate"]
        first_action = min(
            [end]
            + [c.at for c in candidate.commands if c.amps]
            + [t for k, t in candidate.starts if any(a.identity == k and not a.actual_start for a in tasks)]
        )
        prefix = continuation_rows(revised, candidate, first_action)
        results.append(
            json_data(
                dict(
                    id=revised.digest,
                    change=key,
                    deadline=end,
                    kind=kind,
                    starts=item["candidate"].starts,
                    cost=item["audit"].bill.cash,
                    peak_kw=max(v for _, v in item["audit"].imports) * 4,
                    consequences=item["audit"].goals,
                    opening=prefix[0],
                    continuation=prefix,
                    first_action=first_action,
                )
            )
        )
    return results


def continuation_rows(req: Request, candidate: Any, until: Any) -> list[dict[str, Any]]:
    """Only materialize the replay before the decision expires, plus the opening for diagnostics."""
    from .replay import replay

    rows: list[dict[str, Any]] = []
    for seg in replay(req, req, candidate).segments:
        if rows and seg.start >= until:
            break
        power = candidate.dispatch[seg.dispatch_index]
        cmd = next(x for x in reversed(candidate.commands) if x.at <= seg.start)
        rows.append(
            dict(
                start=seg.start,
                end=seg.end,
                phases=cmd.phases,
                amps=cmd.amps,
                ev_kw=seg.ev_kw,
                ess_kw=power.ac_out - power.ac_in,
                charge=power.charge,
                discharge=power.discharge,
                dc_store=power.dc_store,
                import_kw=power.import_kw,
                appliance_kw=seg.appliance_kw,
            )
        )
    return rows


def compatible(plan: dict[str, Any], options: list[dict[str, Any]], at: Any) -> bool:
    """Restrict an existing independent admission to the shared physical prefix."""
    if not options or not plan.get("activation") or not plan.get("admission", {}).get("passed"):
        return False
    if plan.get("grants") or plan.get("format") != 6:
        return False
    flows = plan["flows"]
    i = next(
        (i for i, row in enumerate(plan["intervals"]) if instant(row["start"]) <= at < instant(row["end"])),
        None,
    )
    if i is None:
        return False
    for opt in options:
        cursor = instant(opt["opening"]["start"])
        stop = instant(plan["intervals"][i]["end"])
        if cursor > at:
            return False
        j = next(
            (
                k
                for k, row in enumerate(plan["intervals"])
                if instant(row["start"]) <= cursor < instant(row["end"])
            ),
            None,
        )
        if j is None:
            return False
        for seg in opt.get("continuation", [opt["opening"]]):
            if instant(seg["start"]) != cursor or instant(seg["end"]) <= cursor:
                return False
            while cursor < instant(seg["end"]) and cursor < stop:
                row = plan["intervals"][j]
                if not instant(row["start"]) <= cursor < instant(row["end"]):
                    return False
                if seg["amps"] != flows["amps_one"][j] + flows["amps_three"][j] or (
                    seg["amps"] and seg["phases"] != flows["one"][j] + 3 * flows["three"][j]
                ):
                    return False
                if (
                    any(
                        seg.get(k) != flows[k][j]
                        for k in ("ev_kw", "ess_kw", "import_kw", "charge", "discharge", "dc_store")
                    )
                    or row["dishwasher_kw"] != seg["appliance_kw"]
                ):
                    return False
                cursor = min(instant(seg["end"]), instant(row["end"]))
                if cursor == instant(row["end"]):
                    j += 1
            if cursor == stop:
                break
        if cursor != stop:
            return False
    return True
