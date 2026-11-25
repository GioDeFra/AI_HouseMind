from datetime import UTC, datetime, timedelta, timezone

import pytest
from conftest import EXAMPLE

from housemind.common.config import Kind, load_config
from housemind.common.store import open_store
from housemind.connector.readings import Reading, ingest
from housemind.connector.rules import broken_rule
from housemind.connector.schema import MIGRATIONS

T0 = datetime(2026, 3, 1, 10, tzinfo=UTC)


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "connector.sqlite", MIGRATIONS)


def rows(db):
    return [dict(r) for r in db.execute("SELECT sensor, ts, value, unit, source FROM readings ORDER BY ts")]


def test_readings_are_stored_in_utc(db, config):
    rome = timezone(timedelta(hours=1))
    report = ingest(
        db, [Reading("sensor.home_power", datetime(2026, 3, 1, 11, tzinfo=rome), 420, "W")], config, "ha_state"
    )
    assert report.accepted == 1
    assert rows(db)[0]["ts"] == "2026-03-01T10:00:00+00:00"


def test_non_numeric_states_become_missing(db, config):
    ingest(db, [Reading("sensor.home_power", T0, "unavailable", "W")], config, "ha_state")
    assert rows(db)[0]["value"] is None


def test_structural_problems_are_refused(db, config):
    readings = [
        Reading("sensor.not_declared", T0, 1, "W"),
        Reading("sensor.home_power", datetime(2026, 3, 1, 10), 1, "W"),  # no time zone (T1)
        Reading("sensor.home_power", T0, 1, "kWh"),  # an energy unit on a power sensor
        Reading("sensor.home_power", T0 + timedelta(minutes=5), 1, "kW"),
        Reading("sensor.home_power", T0 + timedelta(minutes=5), 2, "kW"),  # same time twice (T1)
    ]
    report = ingest(db, readings, config, "ha_statistics_5min")
    assert report.accepted == 1
    assert dict(report.rejected) == {"undeclared_sensor": 1, "T1": 2, "unit": 1}


def test_reading_again_changes_nothing(db, config):
    reading = Reading("sensor.home_power", T0, 420, "W")
    ingest(db, [reading], config, "ha_statistics_5min")
    report = ingest(db, [reading], config, "ha_statistics_5min")
    assert (report.accepted, report.unchanged) == (0, 1)


def test_home_assistant_wins_over_a_file(db, config):
    ingest(db, [Reading("sensor.home_power", T0, 400, "W")], config, "dataset")
    report = ingest(db, [Reading("sensor.home_power", T0, 420, "W")], config, "ha_statistics_5min")
    assert report.replaced == 1
    assert rows(db)[0]["source"] == "ha_statistics_5min"
    # a file loaded later does not touch what Home Assistant measured
    report = ingest(db, [Reading("sensor.home_power", T0, 380, "W")], config, "dataset")
    assert report.covered_by_home_assistant == 1
    assert rows(db)[0]["value"] == 420


def test_a_different_value_never_overwrites_silently(db, config):
    ingest(db, [Reading("sensor.home_power", T0, 420, "W")], config, "ha_statistics_5min")
    report = ingest(db, [Reading("sensor.home_power", T0, 999, "W")], config, "ha_statistics_5min")
    assert report.rejected["T1"] == 1
    assert rows(db)[0]["value"] == 420


@pytest.mark.parametrize(
    ("kind", "role", "value", "rule"),
    [
        (Kind.POWER, "submeter", -5, "Q3"),
        (Kind.POWER, "consumption", -0.1, "Q3"),
        (Kind.POWER, "pv", -3, None),  # an inverter draws a little at night
        (Kind.POWER, "grid_export", -200, None),
        (Kind.POWER, "submeter", 9000, None),  # rare is not impossible (Q4)
        (Kind.TEMPERATURE, "indoor_temperature", 85, "Q3"),
        (Kind.TEMPERATURE, "indoor_temperature", -12, None),
        (Kind.HUMIDITY, "indoor_humidity", 104, "Q3"),
        (Kind.COUNTER, "pv", 12345.6, None),
        (Kind.POWER, "submeter", float("nan"), "Q1"),
        (Kind.POWER, "submeter", None, None),
    ],
)
def test_value_rules(kind, role, value, rule):
    assert broken_rule(kind, role, value) == rule
