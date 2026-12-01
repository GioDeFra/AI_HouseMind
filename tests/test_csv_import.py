import json
from datetime import UTC, datetime, timedelta

import pytest
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.connector.csv_import import CsvMapping, import_csv, interval_of, preview, remove_import, times_of
from housemind.connector.intervals import build_intervals
from housemind.connector.readings import Reading, ingest
from housemind.connector.schema import MIGRATIONS

# Local time, ';' and a decimal comma, as a distributor portal exports a 15-minute curve.
PORTAL = """Data e ora;Consumo (kW);Note
26/10/2025 01:45;0,412;
26/10/2025 02:00;0,380;
26/10/2025 02:15;0,355;
26/10/2025 02:00;0,301;ora ripetuta
26/10/2025 02:15;0,298;
26/10/2025 02:30;;
non valida;0,250;
"""

MAPPING = CsvMapping(
    time_column="Data e ora",
    timezone="Europe/Rome",
    columns={"Consumo (kW)": "sensor.home_power"},
    units={"Consumo (kW)": "kW"},
    time_format="%d/%m/%Y %H:%M",
    decimal=",",
)


@pytest.fixture
def config():
    return load_config(EXAMPLE)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "connector.sqlite", MIGRATIONS)


@pytest.fixture
def portal_file(tmp_path):
    path = tmp_path / "curva.csv"
    path.write_text(PORTAL, encoding="utf-8")
    return path


def test_preview_finds_the_layout(portal_file):
    shown = preview(portal_file, rows=2)
    assert shown["delimiter"] == ";"
    assert shown["header"] == ["Data e ora", "Consumo (kW)", "Note"]
    assert len(shown["rows"]) == 2


def test_portal_export_is_imported_in_utc(db, config, portal_file):
    import_id, report, interval = import_csv(db, portal_file, MAPPING, config)
    stored = db.execute("SELECT ts, value, unit, source, import_id FROM readings ORDER BY ts").fetchall()
    assert [r["ts"] for r in stored] == [
        "2025-10-25T23:45:00+00:00",
        "2025-10-26T00:00:00+00:00",  # 02:00 summer time
        "2025-10-26T00:15:00+00:00",
        "2025-10-26T01:00:00+00:00",  # 02:00 again, after the clock went back
        "2025-10-26T01:15:00+00:00",
    ]
    assert stored[0]["value"] == pytest.approx(0.412)
    assert {r["unit"] for r in stored} == {"kW"}
    assert {r["source"] for r in stored} == {"dataset"}
    assert {r["import_id"] for r in stored} == {import_id}
    # the empty cell is no reading; the unreadable time is refused (T1)
    assert report.accepted == 5
    assert dict(report.rejected) == {"T1": 1}
    saved = db.execute("SELECT accepted, rejected, problems FROM imports WHERE id = ?", (import_id,)).fetchone()
    assert (saved["accepted"], saved["rejected"], json.loads(saved["problems"])) == (5, 1, {"T1": 1})
    # a reading missing around the change of the clock is a gap, not an irregular file
    assert (interval["step_s"], interval["regular"], interval["models"]) == (900, True, ["24h", "2h"])


def test_a_time_that_does_not_exist_is_refused(db, config, tmp_path):
    path = tmp_path / "spring.csv"
    path.write_text("ts;p\n29/03/2026 01:45;0,2\n29/03/2026 02:30;0,2\n29/03/2026 03:00;0,2\n", encoding="utf-8")
    mapping = CsvMapping("ts", "Europe/Rome", {"p": "sensor.home_power"}, {"p": "kW"}, "%d/%m/%Y %H:%M", ",")
    _, report, _ = import_csv(db, path, mapping, config)
    assert (report.accepted, report.rejected["T1"]) == (2, 1)


def test_iso_times_with_an_offset_and_default_units(db, config, tmp_path):
    path = tmp_path / "inverter.csv"
    path.write_text("time,energy\n2026-03-01T12:00:00+01:00,1520.5\n", encoding="utf-8")
    mapping = CsvMapping("time", "Europe/Rome", {"energy": "sensor.inverter_energy"}, interval_s=900)
    import_csv(db, path, mapping, config)
    row = db.execute("SELECT ts, unit FROM readings").fetchone()
    assert (row["ts"], row["unit"]) == ("2026-03-01T11:00:00+00:00", "kWh")


def test_mapping_must_match_file_and_configuration(db, config, portal_file):
    wrong_column = CsvMapping("Data", "Europe/Rome", {"Consumo (kW)": "sensor.home_power"})
    with pytest.raises(ValueError, match="columns not in the file"):
        import_csv(db, portal_file, wrong_column, config)
    wrong_sensor = CsvMapping("Data e ora", "Europe/Rome", {"Consumo (kW)": "sensor.boiler"})
    with pytest.raises(ValueError, match="not declared"):
        import_csv(db, portal_file, wrong_sensor, config)


def test_an_import_can_be_removed(db, config, portal_file):
    import_id, _, _ = import_csv(db, portal_file, MAPPING, config)
    assert remove_import(db, import_id) == 5
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


# The interval of a file's readings (HOUSE-126) --------------------------------------------------------------------
START = datetime(2026, 3, 1, tzinfo=UTC)


def csv_every(tmp_path, minutes, values, column="p"):
    path = tmp_path / f"every_{minutes}.csv"
    rows = [f"{(START + i * timedelta(minutes=minutes)).isoformat()},{v}" for i, v in enumerate(values)]
    path.write_text(f"time,{column}\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return path


def intervals(db, sensor, resolution):
    return db.execute(
        "SELECT start, value FROM intervals WHERE sensor = ? AND resolution = ? ORDER BY start", (sensor, resolution)
    ).fetchall()


def build(db, config, hours=2):
    for resolution in ("15min", "1h"):
        build_intervals(db, config, resolution, START, START + timedelta(hours=hours))


def test_a_15_minute_file_serves_both_models(db, config, tmp_path):
    path = csv_every(tmp_path, 15, [400, 800] * 4)
    shown = interval_of(times_of(path, CsvMapping("time", "UTC", {})))
    assert shown["text"].startswith("Readings every 15 minutes, from 2026-03-01 00:00 to 2026-03-01 01:45 UTC.")
    assert shown["models"] == ["24h", "2h"]
    import_csv(db, path, CsvMapping("time", "UTC", {"p": "sensor.home_power"}), config)
    build(db, config)
    assert [r["value"] for r in intervals(db, "sensor.home_power", "15min")] == [400, 800] * 4
    assert [r["value"] for r in intervals(db, "sensor.home_power", "1h")] == [600, 600]


def test_a_finer_file_is_added_up_to_15_minutes(db, config, tmp_path):
    # power: the mean of the quarter; a cumulative meter: the differences of its readings
    power = csv_every(tmp_path, 5, [300, 600, 900] * 8)
    shown = interval_of(times_of(power, CsvMapping("time", "UTC", {})))
    assert "every 5 minutes" in shown["text"] and "added up to 15 minutes" in shown["text"]
    import_csv(db, power, CsvMapping("time", "UTC", {"p": "sensor.home_power"}), config)
    meter = csv_every(tmp_path, 5, [10 + 0.05 * i for i in range(25)], column="kwh")
    import_csv(db, meter, CsvMapping("time", "UTC", {"kwh": "sensor.grid_import_energy"}), config)
    build(db, config)
    assert [r["value"] for r in intervals(db, "sensor.home_power", "15min")] == [600] * 8
    quarters = [r["value"] for r in intervals(db, "sensor.grid_import_energy", "15min")]
    assert quarters == pytest.approx([0.15] * 8)


def test_an_hourly_file_is_never_split_into_quarters(db, config, tmp_path):
    # Home Assistant's states a minute apart, a day earlier, must not make the hourly file look finer than it is
    states = [
        Reading("sensor.home_power", START - timedelta(days=1) + timedelta(minutes=i), 500, "W") for i in range(60)
    ]
    ingest(db, states, config, "ha_state")
    path = csv_every(tmp_path, 60, [1200, 400, 900])
    _, _, interval = import_csv(db, path, CsvMapping("time", "UTC", {"p": "sensor.home_power"}), config)
    assert interval["models"] == ["24h"]
    assert "not split into 15-minute values" in interval["text"] and "waits for" in interval["text"]
    build(db, config, hours=3)
    assert [r["value"] for r in intervals(db, "sensor.home_power", "1h")] == [1200, 400, 900]
    assert [r["value"] for r in intervals(db, "sensor.home_power", "15min")] == [None] * 12


def test_a_file_coarser_than_an_hour_is_refused(db, config, tmp_path):
    path = csv_every(tmp_path, 24 * 60, [10, 12, 11])
    with pytest.raises(ValueError, match="readings every 24 hours: HouseMind needs readings every hour or finer"):
        import_csv(db, path, CsvMapping("time", "UTC", {"p": "sensor.home_power"}), config)
    assert db.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0


def test_irregular_steps_wait_for_the_user_to_choose_the_interval(db, config, tmp_path):
    path = tmp_path / "irregular.csv"
    minutes = [0, 7, 15, 19, 31, 38, 45, 52, 60]
    rows = [f"{(START + timedelta(minutes=m)).isoformat()},500" for m in minutes]
    path.write_text("time,p\n" + "\n".join(rows) + "\n", encoding="utf-8")
    shown = interval_of(times_of(path, CsvMapping("time", "UTC", {})))
    assert not shown["regular"] and shown["text"].startswith("The steps between the readings are irregular")
    with pytest.raises(ValueError, match="choose the interval"):
        import_csv(db, path, CsvMapping("time", "UTC", {"p": "sensor.home_power"}), config)
    _, _, chosen = import_csv(db, path, CsvMapping("time", "UTC", {"p": "sensor.home_power"}, interval_s=900), config)
    assert chosen["step_s"] == 900 and chosen["models"] == ["24h", "2h"]
    assert db.execute("SELECT step_s FROM imports").fetchone()[0] == 900
