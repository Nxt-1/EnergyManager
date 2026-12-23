"""Synthetic, independently sized proposal and joint allocation checks."""

from dataclasses import replace
from datetime import timedelta

import pytest
from test_v6_replay import SEC, WEEK, MIN
from test_v6_service import short

from energymanager.domain import Goal
from energymanager.v6.chronology import Order, Window
from energymanager.v6.planning import Search
from energymanager.v6.replay import Candidate, Command
from energymanager.v6.request import Period, Request
from energymanager.v6.transfers import Delivery, defer_opening, peak_order

US = timedelta(microseconds=1)


def guided(offset):
    args = short()
    at = args["start"]
    args["goals"] = (
        Goal("early", "First 207 Wh", at + 700 * SEC, 100 * 10.207 / 60),
        Goal("last", "Last", at + 1800 * SEC, 100 * 10.41975 / 60),
    )
    req = Request.capture(**args)
    commands = tuple(
        Command(str(i), at + t * SEC + (offset if i == 1 else 0 * US), int(bool(a)), a)
        for i, (t, a) in enumerate(
            ((0, 6), (635, 0), (900, 7), (985, 6), (1050, 7), (1100, 6), (1200, 7), (1300, 6), (1535, 0))
        )
    )
    return (
        req,
        Order(commands, (), (Window("1", at + 600 * SEC, at + 650 * SEC),)),
        Candidate(req.digest, req.digest, commands, (), ()),
    )


def test_required_only_tail_and_exact_earlier_stop():
    req, order, candidate = guided(-US)
    fixed = peak_order(req, order, candidate, 0.41975)
    assert fixed and not fixed.windows
    assert [(c.at - req.start, c.amps) for c in fixed.commands] == [
        (t * SEC, a) for t, a in ((0, 6), (635, 0), (900, 7), (1035, 6), (1535, 0))
    ]
    assert Delivery(req, fixed.commands).total == (6 * 1200 + 100) * 1_000_000
    restricted = replace(order, windows=(replace(order.windows[0], latest=candidate.commands[1].at),))
    assert not peak_order(req, restricted, candidate, 0.41975)
    assert not peak_order(req, order, candidate, 0.419749999)
    assert peak_order(req, order, candidate, 0.41975 - 1e-11).commands[-2].at == req.start + 1035 * SEC - US


@pytest.mark.parametrize("offset", [0, 1, -3])
def test_no_peak_offer_for_satisfied_or_larger_deficit(offset):
    req, order, candidate = guided(offset * US)
    assert not peak_order(req, order, candidate, 0.41975)


def export_case():
    args = short()
    at = args["start"]
    args["goals"] = ()
    args["series"] = tuple(
        replace(source, periods=(Period(at, at + 15 * MIN, 0.0), Period(at + 15 * MIN, at + WEEK, 1.8)))
        if source.kind == "pv_ac"
        else source
        for source in args["series"]
    )
    req = Request.capture(**args)
    order = Order(
        tuple(
            Command(str(i), at + t * SEC, int(bool(a)), a)
            for i, (t, a) in enumerate(((0, 6), (635, 0), (900, 6), (1200, 0)))
        )
    )
    retained = []
    s = Search(req, req.deadline, retained.append, lambda _: None)
    s.trial(order, "synthetic")
    assert s.best and retained == [s.best]
    return s


def test_transfer_removes_opening_and_reopens_joint_dispatch():
    s = export_case()
    original, alternative = s.export_trial
    assert original is s.best
    assert tuple(c.amps for c in alternative.commands) == (0, 6, 0)
    assert alternative.commands[-1].at == s.request.start + 1800 * SEC
    s.trial(alternative, "synthetic transfer")
    assert s.best is not original
    assert s.best.audit.charged == pytest.approx(original.audit.charged)
    assert s.best.audit.bill.cash < original.audit.bill.cash


def test_transfer_respects_earned_surplus_and_cutoff():
    s = export_case()
    original = s.best
    req = s.request
    at = req.start
    from energymanager.domain import encode

    for target, seconds in [(0.207, 0), (0.25, 0), (0.1725, 100)]:
        work = dict(
            earned_kwh=0.0,
            tranches=[
                dict(
                    released_at=at,
                    deadline=at + 30 * MIN,
                    reference_deadline=at + 30 * MIN,
                    through_kwh=target,
                )
            ],
        )
        option = defer_opening(replace(req, work_bytes=encode(work)), original.candidate)
        if seconds:
            assert option.commands[1].at == at + seconds * SEC
            assert option.commands[-1].at == at + (1200 + seconds) * SEC
            assert Delivery(req, option.commands).area(at + 15 * MIN) == 500 * 6 * 1_000_000
        else:
            assert not option
    s.cutoff = 0
    s.run()
    assert s.best is original and not s.export_trial
