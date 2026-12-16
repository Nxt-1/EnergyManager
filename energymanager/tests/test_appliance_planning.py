"""Synthetic M2 physics and measured-background eligibility; no installation access."""

from datetime import timedelta

import pytest

from energymanager.background import constant_estimate
from energymanager.store import Store
from test_first_slice import tiny


def task(snapshot, **changes):
    return {"id":"SYNTHETIC-cycle", "revision":1,"program":"synthetic_eco", "idle_w":5,
            "ready_at":snapshot.intervals[0].start.isoformat(),"deadline":snapshot.intervals[-1].end.isoformat(),
            "mean_duration_seconds":1500,"curve_seconds":1800,"approved_peak_kw":None,
            "points":[{"seconds":0,"power_w":2000},{"seconds":900,"power_w":300},{"seconds":1800,"power_w":0}],**changes}


def test_background_requires_real_coverage_and_does_not_treat_unmatched_history_as_zero(tmp_path):
    store=Store(tmp_path/'SYNTHETIC-background.sqlite')
    now=tiny().observation.at
    for index in range(13):
        at=(now-timedelta(minutes=5*(12-index))).timestamp()
        store.connection.execute("INSERT INTO load_samples VALUES (?,?)",(at,2400))
    store.connection.commit()
    estimate=constant_estimate(store.path,now,None)
    assert estimate["power_w"]==2400 and estimate["covered_seconds"]==3600
    with pytest.raises(ValueError,match="Insufficient"):
        constant_estimate(store.path,now,"sensor.synthetic_dishwasher")
    for index in range(13):
        at=(now-timedelta(minutes=5*(12-index))).timestamp()
        store.connection.execute("INSERT INTO background_samples VALUES (?,?,?,?,?,?)",(at,2400,2000,400,"sensor.synthetic_dishwasher","SYNTHETIC matched"))
    store.connection.commit()
    assert constant_estimate(store.path,now,"sensor.synthetic_dishwasher")["power_w"]==400
    store.connection.execute("DELETE FROM background_samples WHERE at=?",((now-timedelta(minutes=30)).timestamp(),))
    store.connection.commit()
    with pytest.raises(ValueError,match="Insufficient"):
        constant_estimate(store.path,now,"sensor.synthetic_dishwasher")
    store.close()
