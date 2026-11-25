from datetime import UTC, datetime, timedelta

import pytest
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.connector.intervals import build_intervals
from housemind.connector.readings import Reading, ingest
from housemind.connector.schema import MIGRATIONS
from housemind.connector.series import consumption, non_controllable

T0 = datetime(2026, 3, 1, 10, tzinfo=UTC)
T1 = T0 + timedelta(hours=1)
FIVE = timedelta(minutes=5)


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "connector.sqlite", MIGRATIONS)


def every_5_min(sensor, values, unit="W", start=T0):
    return [Reading(sensor, start + i * FIVE, v, unit) for i, v in enumerate(values)]


def interval(db, sensor, resolution="1h", start=T0):
    return db.execute(
        "SELECT value, coverage, invalidated_by FROM intervals WHERE sensor = ? AND resolution = ? AND start = ?",
        (sensor, resolution, start.isoformat()),
    ).fetchone()


def test_power_is_the_mean_over_the_interval(db, config):
    ingest(db, every_5_min("sensor.home_power", [800] * 6 + [1200] * 6), config, "ha_statistics_5min")
    build_intervals(db, config, "1h", T0, T1)
    build_intervals(db, config, "15min", T0, T1)
    assert dict(interval(db, "sensor.home_power")) == {"value": 1000, "coverage": 1, "invalidated_by": None}
    assert interval(db, "sensor.home_power", "15min")["value"] == 800
    assert interval(db, "sensor.home_power", "15min", T0 + timedelta(minutes=45))["value"] == 1200


def test_units_are_normalised(db, config):
    ingest(db, every_5_min("sensor.home_power", [1.5] * 12, "kW"), config, "ha_statistics_5min")
    build_intervals(db, config, "1h", T0, T1)
    assert interval(db, "sensor.home_power")["value"] == 1500


def test_poorly_covered_interval_is_missing(db, config):
    ingest(db, every_5_min("sensor.home_power", [1000] * 9), config, "ha_statistics_5min")
    build_intervals(db, config, "1h", T0, T1)
    row = interval(db, "sensor.home_power")
    assert (row["value"], row["coverage"], row["invalidated_by"]) == (None, 0.75, "A2")


def test_one_invalid_reading_does_not_spoil_the_interval(db, config):
    ingest(db, every_5_min("sensor.home_power", [1000] * 11 + [-50]), config, "ha_statistics_5min")
    report = build_intervals(db, config, "1h", T0, T1)
    row = interval(db, "sensor.home_power")
    assert row["value"] == 1000 and row["coverage"] == pytest.approx(11 / 12)
    assert report.invalid_readings["sensor.home_power"]["Q3"] == 1


def test_impossible_values_are_named_in_the_report(db, config):
    ingest(db, every_5_min("sensor.living_room_temperature", [85] * 12, "°C"), config, "ha_statistics_5min")
    report = build_intervals(db, config, "1h", T0, T1)
    assert interval(db, "sensor.living_room_temperature")["invalidated_by"] == "Q3"
    assert report.invalid_intervals["sensor.living_room_temperature"]["Q3"] == 1


def test_every_interval_has_a_row_even_without_data(db, config):
    build_intervals(db, config, "15min", T0, T1)
    rows = db.execute("SELECT value, coverage, invalidated_by FROM intervals WHERE sensor = 'sensor.home_power'")
    assert [tuple(r) for r in rows] == [(None, 0, "A2")] * 4


def test_only_ended_intervals_are_built(db, config):
    build_intervals(db, config, "15min", T0, T0 + timedelta(minutes=40))
    count = db.execute("SELECT COUNT(*) FROM intervals WHERE sensor = 'sensor.home_power'").fetchone()[0]
    assert count == 2


def test_counter_energy_is_the_difference(db, config):
    values = [100 + 0.1 * i for i in range(13)]  # 10:00 to 11:00
    ingest(db, every_5_min("sensor.grid_import_energy", values, "kWh"), config, "dataset")
    build_intervals(db, config, "1h", T0, T1)
    row = interval(db, "sensor.grid_import_energy")
    assert row["value"] == pytest.approx(1.2) and row["coverage"] == 1


def test_counter_reset_counts_the_new_value(db, config):
    values = [5.0, 5.1, 5.2, 0.05] + [0.05 + 0.1 * i for i in range(1, 10)]
    ingest(db, every_5_min("sensor.grid_import_energy", values, "kWh"), config, "dataset")
    build_intervals(db, config, "1h", T0, T1)
    assert interval(db, "sensor.grid_import_energy")["value"] == pytest.approx(0.2 + 0.05 + 0.9)


def test_counter_jump_after_a_gap_is_invalidated(db, config):
    times = [0, 5, 10, 15, 20, 50, 55, 60]
    values = [1.0, 1.1, 1.2, 1.3, 1.4, 2.4, 2.5, 2.6]
    readings = [
        Reading("sensor.grid_import_energy", T0 + timedelta(minutes=m), v, "kWh") for m, v in zip(times, values)
    ]
    ingest(db, readings, config, "dataset")
    build_intervals(db, config, "1h", T0, T1)
    row = interval(db, "sensor.grid_import_energy")
    assert (row["value"], row["invalidated_by"]) == (None, "A3")


def test_consumption_and_non_controllable(db, config):
    ingest(db, every_5_min("sensor.home_power", [1000] * 12), config, "ha_statistics_5min")
    ingest(db, every_5_min("sensor.washing_machine_power", [300] * 12), config, "ha_statistics_5min")
    ingest(db, every_5_min("sensor.dishwasher_power", [200] * 12), config, "ha_statistics_5min")
    build_intervals(db, config, "1h", T0, T1)
    since, until = T0.isoformat(), T1.isoformat()
    assert consumption(db, config, "1h", since, until)[0].kw == pytest.approx(1.0)
    assert non_controllable(db, config, "1h", since, until)[0].kw == pytest.approx(0.5)


def test_consumption_from_submeters_keeps_partial_sums(db, home_raw, write_config):
    home_raw["sensors"]["consumption"] = {"from": "submeters"}
    config = load_config(write_config(home_raw))
    ingest(db, every_5_min("sensor.washing_machine_power", [500] * 12), config, "ha_statistics_5min")
    build_intervals(db, config, "1h", T0, T1)
    point = consumption(db, config, "1h", T0.isoformat(), T1.isoformat())[0]
    assert point.kw == pytest.approx(0.5) and not point.complete


def test_consumption_from_the_balance(db, home_raw, write_config):
    home_raw["sensors"]["consumption"] = {"from": "balance"}
    config = load_config(write_config(home_raw))
    for sensor, per_step in [
        ("sensor.grid_import_energy", 0.8 / 12),
        ("sensor.inverter_energy", 1.0 / 12),
        ("sensor.grid_export_energy", 0.3 / 12),
    ]:
        ingest(db, every_5_min(sensor, [10 + per_step * i for i in range(13)], "kWh"), config, "dataset")
    build_intervals(db, config, "1h", T0, T1)
    assert consumption(db, config, "1h", T0.isoformat(), T1.isoformat())[0].kw == pytest.approx(1.5)
    # without the export the balance cannot be closed: missing, not a guess (Q1)
    db.execute("DELETE FROM readings WHERE sensor = 'sensor.grid_export_energy'")
    build_intervals(db, config, "1h", T0, T1)
    assert consumption(db, config, "1h", T0.isoformat(), T1.isoformat())[0].kw is None
