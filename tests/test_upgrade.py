"""Upgrades (HOUSE-125): a database of 0.11.0 opened by this version keeps its data, gets the new migrations, and a
copy of the old file stays next to it. The schema of 0.11.0 is its list of migrations, which later versions only
extend."""

import sqlite3

import pytest

import housemind
from housemind.assistant.schema import MIGRATIONS as ASSISTANT
from housemind.common.store import migrate, open_store
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.planner.schema import MIGRATIONS as PLANNER
from housemind.web.schema import MIGRATIONS as WEB

# how many migrations each service had in 0.11.0, and a row it kept
RELEASED = {
    "connector": (
        CONNECTOR,
        10,
        "INSERT INTO readings (sensor, ts, value, unit, source) VALUES ('sensor.home', '2026-11-01T10:00:00+00:00', "
        "1.5, 'kW', 'ha_state')",
        "SELECT value FROM readings",
    ),
    "forecaster": (
        FORECASTER,
        12,
        "INSERT INTO forecasts (issued_at, valid_at, quantity, horizon, p10, p50, p90, source) VALUES "
        "('2026-11-01T10:00:00+00:00', '2026-11-01T11:00:00+00:00', 'pv', '24h', 0.5, 1.5, 2.0, 'baseline')",
        "SELECT p50 FROM forecasts",
    ),
    "planner": (
        PLANNER,
        8,
        "INSERT INTO advice (created_at, device, text, at) VALUES ('2026-11-01T10:00:00+00:00', 'washer', 'Alle 13', "
        "'2026-11-01T13:00:00+00:00')",
        "SELECT 1.5 FROM advice WHERE text = 'Alle 13'",
    ),
    "assistant": (
        ASSISTANT,
        1,
        "INSERT INTO llm_spend (month, requests, tokens, cost_eur) VALUES ('2026-11', 3, 900, 1.5)",
        "SELECT cost_eur FROM llm_spend",
    ),
    "web": (WEB, 0, None, None),
}


def version(path):
    db = sqlite3.connect(path)
    try:
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


@pytest.mark.parametrize("service", list(RELEASED))
def test_a_database_of_0_11_0_is_upgraded_and_keeps_its_data(tmp_path, service):
    migrations, released, insert, select = RELEASED[service]
    path = tmp_path / f"{service}.sqlite"
    old = open_store(path, migrations[:released])
    if insert:
        with old:
            old.execute(insert)
    old.close()

    db = open_store(path, migrations)
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(migrations) > released
    if select:
        assert db.execute(select).fetchone()[0] == 1.5
    history = [tuple(r) for r in db.execute("SELECT number, version FROM schema_history ORDER BY number")]
    assert history == [(k, None) for k in range(1, released + 1)] + [
        (k, housemind.__version__) for k in range(released + 1, len(migrations) + 1)
    ]
    db.close()
    copies = list(tmp_path.glob(f"{service}.sqlite.v*.bak"))
    if released:  # the file as it was, to go back to 0.11.0 by hand
        assert copies == [tmp_path / f"{service}.sqlite.v{released}.bak"] and version(copies[0]) == released
    else:
        assert copies == []  # an empty file has nothing to keep
    open_store(path, migrations).close()  # opened again: nothing to do
    assert list(tmp_path.glob(f"{service}.sqlite.v*.bak")) == copies


def test_a_fresh_install_records_every_migration_with_its_version(tmp_path):
    db = open_store(tmp_path / "planner.sqlite", PLANNER)
    versions = {r[0] for r in db.execute("SELECT version FROM schema_history")}
    assert versions == {housemind.__version__} and not list(tmp_path.glob("*.bak"))


def test_only_the_latest_copy_is_kept(tmp_path):
    path = tmp_path / "assistant.sqlite"
    first = ["CREATE TABLE a (x)", "CREATE TABLE b (x)", "CREATE TABLE c (x)"]
    open_store(path, first[:1]).close()
    open_store(path, first[:2]).close()
    open_store(path, first).close()
    assert [p.name for p in tmp_path.glob("*.bak")] == ["assistant.sqlite.v2.bak"]


def test_a_database_newer_than_the_code_is_refused_and_left_as_it_is(tmp_path):
    path = tmp_path / "planner.sqlite"
    open_store(path, PLANNER).close()
    with pytest.raises(RuntimeError, match="newer than this code"):
        open_store(path, PLANNER[:-1])
    assert version(path) == len(PLANNER)


def test_a_migration_that_fails_leaves_the_database_at_the_last_good_one(tmp_path):
    db = open_store(tmp_path / "x.sqlite", ["CREATE TABLE a (x)"])
    with pytest.raises(sqlite3.OperationalError):
        migrate(db, ["CREATE TABLE a (x)", "CREATE TABLE b (x)", "CREATE TABLE b (x)"])
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2
