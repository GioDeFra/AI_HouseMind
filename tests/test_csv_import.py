import json

import pytest
from conftest import EXAMPLE

from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.connector.csv_import import CsvMapping, import_csv, preview, remove_import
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
    import_id, report = import_csv(db, portal_file, MAPPING, config)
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


def test_a_time_that_does_not_exist_is_refused(db, config, tmp_path):
    path = tmp_path / "spring.csv"
    path.write_text("ts;p\n29/03/2026 01:45;0,2\n29/03/2026 02:30;0,2\n29/03/2026 03:00;0,2\n", encoding="utf-8")
    mapping = CsvMapping("ts", "Europe/Rome", {"p": "sensor.home_power"}, {"p": "kW"}, "%d/%m/%Y %H:%M", ",")
    _, report = import_csv(db, path, mapping, config)
    assert (report.accepted, report.rejected["T1"]) == (2, 1)


def test_iso_times_with_an_offset_and_default_units(db, config, tmp_path):
    path = tmp_path / "inverter.csv"
    path.write_text("time,energy\n2026-03-01T12:00:00+01:00,1520.5\n", encoding="utf-8")
    mapping = CsvMapping("time", "Europe/Rome", {"energy": "sensor.inverter_energy"})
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
    import_id, _ = import_csv(db, portal_file, MAPPING, config)
    assert remove_import(db, import_id) == 5
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM imports").fetchone()[0] == 0
