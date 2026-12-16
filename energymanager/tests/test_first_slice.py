from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from energymanager.domain import Capabilities, Interval, Observation, Policy, Snapshot, time_grid


def tiny(*, hours=1, ev=24, ess=2.8, house=0.4, pv=0, dc=0, goals=(), **policy):
    start = datetime(2026, 10, 23, 0, tzinfo=UTC)
    grid = time_grid(start, hours)
    intervals = tuple(Interval(a, b, house, pv, dc) for a, b in zip(grid, grid[1:]))
    return Snapshot(
        "tiny",
        1,
        Observation(start, ev, ess, True, house, pv, dc),
        start,
        "synthetic",
        intervals,
        goals,
        Capabilities(),
        Policy(**policy),
    )


@pytest.mark.parametrize("field", ["ev_kwh", "ess_kwh", "ess_grid_kwh"])
def test_invalid_observation_stocks_name_the_field_and_value(field):
    with pytest.raises(ValueError, match=f"Invalid negative observation {field}=-0.1"):
        replace(tiny().observation, **{field: -.1})


def test_time_grid_full_horizon_partial_and_dst():
    start = datetime(2026, 10, 23, 0, tzinfo=UTC)
    assert len(time_grid(start)) == 2018
    partial = time_grid(start + timedelta(seconds=31))
    assert len(partial) == 2019
    assert (partial[-1] - partial[0]).total_seconds() == 168 * 3600
    assert max((b - a).total_seconds() for a, b in zip(partial, partial[1:])) <= 300


def week(s):
    """Preserve native edges and supply a flat tail for the full request."""
    return replace(s,intervals=(*s.intervals,replace(s.intervals[-1], start=s.intervals[-1].end,
                   end=s.observation.at+timedelta(days=7))))
