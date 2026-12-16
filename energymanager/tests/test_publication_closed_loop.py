"""Frozen-plan admission and adaptive execution with deterministic synthetic measurements."""

from energymanager.domain import json_data


def scheduled_flows(snapshot, grid_rates):
    n = len(grid_rates)
    f = {
        key: [0.0] * n
        for key in ("ess_kw", "export_kw", "grid_store", "dc_store", "three", "amps_three", "ac_in", "ac_out")
    }
    f.update(
        ev_kw=grid_rates,
        ev_import_kw=grid_rates,
        import_kw=[x.house_kw + kw for x, kw in zip(snapshot.intervals, grid_rates)],
        one=[int(kw > 0) for kw in grid_rates],
        amps_one=[round(kw * 1000 / snapshot.capabilities.voltage) for kw in grid_rates],
        ev_energy=[snapshot.observation.ev_kwh],
    )
    for row, kw in zip(snapshot.intervals, grid_rates):
        f["ev_energy"].append(
            f["ev_energy"][-1] + kw * row.hours * snapshot.capabilities.ev_efficiency - row.withdrawal_kwh
        )
    return f


def result_for(snapshot, flows):
    from energymanager.ess_delivery import windows

    goals = [
        dict(json_data(g), target_kwh=g.target(snapshot.capabilities, snapshot.policy))
        for g in snapshot.goals
    ]
    return dict(
        id="synthetic",
        format=6,
        execution_id="synthetic",
        revision=snapshot.revision,
        execution={"protocol": 6},
        goals=goals,
        grants=[],
        valid=True,
        forecast_at=snapshot.forecast_at.isoformat(),
        flows=flows,
        sessions=[],
        intervals=json_data(snapshot.intervals),
        windows=windows(json_data(snapshot.intervals), flows),
        adopted_at=snapshot.intervals[0].start.isoformat(),
    )
