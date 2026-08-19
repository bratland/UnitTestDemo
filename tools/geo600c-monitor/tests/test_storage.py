"""Tests for the SQLite store."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from geo600c.plot import DEFAULT_PANELS, Panel, PlotError, _check_single_unit
from geo600c.rules import Status, evaluate
from geo600c.storage import Store


@pytest.fixture()
def store(tmp_path):
    with Store(tmp_path / "test.sqlite") as s:
        yield s


def test_readings_roundtrip(store):
    moment = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    store.record_readings({"outdoor_temp": -4.0, "flow_temp": 36.5}, {"outdoor_temp": "C"}, moment)
    points = store.series("outdoor_temp")
    assert [p.value for p in points] == [-4.0]
    assert points[0].ts == moment


def test_repeat_poll_in_same_second_overwrites(store):
    moment = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
    store.record_readings({"outdoor_temp": -4.0}, moment=moment)
    store.record_readings({"outdoor_temp": -4.5}, moment=moment)
    assert [p.value for p in store.series("outdoor_temp")] == [-4.5]


def test_series_respects_the_window(store):
    base = datetime(2026, 1, 5, tzinfo=timezone.utc)
    for hour in range(6):
        store.record_readings({"flow_temp": 30.0 + hour}, moment=base + timedelta(hours=hour))
    points = store.series("flow_temp", since=base + timedelta(hours=2), until=base + timedelta(hours=4))
    assert [p.value for p in points] == [32.0, 33.0, 34.0]


def test_series_is_ordered_even_when_written_out_of_order(store):
    base = datetime(2026, 1, 5, tzinfo=timezone.utc)
    for hour in (3, 1, 2):
        store.record_readings({"flow_temp": float(hour)}, moment=base + timedelta(hours=hour))
    assert [p.value for p in store.series("flow_temp")] == [1.0, 2.0, 3.0]


def test_latest_readings_takes_the_newest_per_metric(store):
    base = datetime(2026, 1, 5, tzinfo=timezone.utc)
    store.record_readings({"outdoor_temp": -1.0, "flow_temp": 30.0}, moment=base)
    store.record_readings({"outdoor_temp": -6.0}, moment=base + timedelta(hours=1))
    assert store.latest_readings() == {"outdoor_temp": -6.0, "flow_temp": 30.0}


def test_snapshot_roundtrip(store):
    moment = datetime(2026, 1, 5, tzinfo=timezone.utc)
    store.save_snapshot([{"path": "/system/systemPressure", "value": 1.9}], moment)
    stored_at, payload = store.latest_snapshot()
    assert stored_at == moment
    assert payload[0]["value"] == 1.9


def test_validation_results_are_persisted(store):
    findings = evaluate({"heating_pressure": 0.4})
    written = store.save_validation(findings)
    assert written == len(findings)


def test_validation_records_the_failure(store):
    findings = evaluate({"heating_pressure": 0.4})
    store.save_validation(findings)
    row = store._conn.execute("SELECT status FROM validation WHERE rule_id = 'R01'").fetchone()
    assert row["status"] == Status.FAIL.value


def test_store_reopens_without_losing_data(tmp_path):
    path = tmp_path / "reopen.sqlite"
    moment = datetime(2026, 1, 5, tzinfo=timezone.utc)
    with Store(path) as first:
        first.record_readings({"flow_temp": 33.0}, moment=moment)
    with Store(path) as second:
        assert [p.value for p in second.series("flow_temp")] == [33.0]


# --- chart contract ---------------------------------------------------------


def test_default_panels_never_mix_units():
    for panel in DEFAULT_PANELS:
        _check_single_unit(panel)


def test_mixed_unit_panel_is_refused_rather_than_given_a_second_axis():
    panel = Panel("Blandat", ("flow_temp", "heating_pressure"))
    with pytest.raises(PlotError, match="andra y-axel"):
        _check_single_unit(panel)
