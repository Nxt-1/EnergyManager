"""Synthetic M2 physics and measured-background eligibility; no installation access."""

from datetime import timedelta

import pytest

from energymanager.background import constant_estimate
from pg_fixture import open_store
from test_first_slice import tiny


def task(snapshot, **changes):
    return {"id":"SYNTHETIC-cycle", "revision":1,"program":"synthetic_eco", "idle_w":5,
            "ready_at":snapshot.intervals[0].start.isoformat(),"deadline":snapshot.intervals[-1].end.isoformat(),
            "mean_duration_seconds":1500,"curve_seconds":1800,"approved_peak_kw":None,
            "points":[{"seconds":0,"power_w":2000},{"seconds":900,"power_w":300},{"seconds":1800,"power_w":0}],**changes}


def test_background_requires_real_coverage_and_does_not_treat_unmatched_history_as_zero(tmp_path):
    store=open_store(tmp_path/'SYNTHETIC-background')
    now=tiny().observation.at
    for index in range(13):
        at=(now-timedelta(minutes=5*(12-index))).timestamp()
        store.connection.execute("INSERT INTO load_samples VALUES (%s,%s)",(at,2400))

    estimate=constant_estimate(store,now,None)
    assert estimate["power_w"]==2400 and estimate["covered_seconds"]==3600
    with pytest.raises(ValueError,match="Insufficient"):
        constant_estimate(store,now,"sensor.synthetic_dishwasher")
    for index in range(13):
        at=(now-timedelta(minutes=5*(12-index))).timestamp()
        store.connection.execute("INSERT INTO background_samples VALUES (%s,%s,%s,%s,%s,%s)",(at,2400,2000,400,"sensor.synthetic_dishwasher","SYNTHETIC matched"))

    assert constant_estimate(store,now,"sensor.synthetic_dishwasher")["power_w"]==400
    store.connection.execute("DELETE FROM background_samples WHERE at=%s",((now-timedelta(minutes=30)).timestamp(),))

    with pytest.raises(ValueError,match="Insufficient"):
        constant_estimate(store,now,"sensor.synthetic_dishwasher")
    store.close()
