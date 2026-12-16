"""Synthetic ESS timeline evidence through the offline measurement archive."""

from datetime import UTC, datetime, timedelta

from energymanager.domain import encode
from energymanager.graph_history import graph_history
from energymanager.store import Store
from energymanager.v6.activities import Intervention
from energymanager.v6.archive import pack


def test_controller_intent_needs_a_later_read_and_never_extends_through_a_gap(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    origin = datetime(2026, 12, 16, 10, tzinfo=UTC)

    def at(seconds):
        return origin + timedelta(seconds=seconds)

    def command(second, power, override=True, kind="command_intent", **peak):
        body = dict(at=at(second), plan_id="past", ess_kw=power, valid_until=at(second+10),
                    peak_protection=dict(plan_id="past", ess_peak_override=override, **peak))
        store.connection.execute("INSERT INTO events(at,kind,body) VALUES(?,?,?)",
                                 (at(second).isoformat(), kind, encode(body)))
        store.connection.commit()

    def sample(second, power, received=None):
        source = dict(entity_id="sensor.test_ess", received_at=at(received if received is not None else second))
        store.event("measurement", dict(at=at(second), quality="measured", source_readings={"ess_kw": source},
                                        ess_power_kw=power))

    store.put("v6.details.past", pack(dict(status="complete", rows=[
        dict(visible=True, intervention=Intervention("store", ((at(0), at(15)),), 1.2),
             purposes=("quarter_protection", "tariff_shift"), comparison=dict(private="unused")),
        dict(visible=False, unresolved="not verified"),
    ])))
    command(0, -1, False)
    sample(0, -1)  # Simultaneous evidence predates the new command.
    sample(1, -1)
    command(3, -1, False)
    sample(4, -1)
    sample(6, None)
    sample(8, -1)
    command(14, 2)
    sample(14.5, 2, received=13)
    sample(15, -1)
    sample(16, 2)
    command(18, 0)
    sample(19, 0)
    command(21, 0, False, unavailable="Inputs unavailable")
    command(23, 2, kind="commanded_dry_run")
    sample(24, 2)
    command(25, 2)
    sample(25, 2)
    command(26, 2, kind="protective_command")
    sample(27, 2)
    command(28, 2)
    sample(29, 2)
    result = graph_history(store.path, at(0), at(50), at(50), 100, 5, 60, 14, False)
    history = result["ess_history"]
    assert [(s["start"] / 1000 - origin.timestamp(), s["end"] / 1000 - origin.timestamp(),
             s["evidence"]["mode"]) for s in history["spans"]] == [
        (1, 6, "tracking"), (15, 16, "unconfirmed"), (16, 18, "protection"),
        (19, 21, "paused"), (21, 23, "restricted"), (29, 33, "protection")]
    review = history["reviews"]["past"]
    assert review["status"] == "complete"
    assert len(review["rows"]) == 1
    assert review["rows"][0]["purposes"] == ("quarter_protection", "tariff_shift")
    assert "private" not in str(history)
    assert graph_history(store.path, at(0), at(50), at(50), 100, 5, 60, 14, True)["ess_history"] == {}
    store.close()


def test_expiry_and_incomplete_reviews_do_not_create_normal_coverage(tmp_path):
    store = Store(tmp_path / "synthetic.sqlite")
    at = datetime.now(UTC)
    store.put("v6.details.past", pack(dict(status="incomplete", rows=[])))
    store.event("command_intent", dict(at=at, plan_id="past", ess_kw=0, valid_until=at+timedelta(seconds=5),
                                      peak_protection=dict(plan_id="past", ess_peak_override=False)))
    for second in (1, 6):
        store.event("measurement", dict(at=at+timedelta(seconds=second), quality="measured",
                                        source_readings={}, ess_power_kw=0))
    end = at + timedelta(minutes=1)
    history = graph_history(store, at, end, end, 100, 30, 60, 14, False)["ess_history"]
    assert len(history["spans"]) == 1
    assert history["spans"][0]["end"] == (at+timedelta(seconds=5)).timestamp()*1000
    assert history["reviews"]["past"] == dict(status="incomplete", rows=[])
    coverage = [(at, at+timedelta(seconds=2)), (at+timedelta(seconds=3), end)]
    store.put("v6.details.past", pack(dict(status="incomplete", rows=[], coverage=coverage)))
    history = graph_history(store, at, end, end, 100, 30, 60, 14, False)["ess_history"]
    assert history["reviews"]["past"]["coverage"] == [[a.isoformat(), b.isoformat()] for a, b in coverage]
    store.close()
