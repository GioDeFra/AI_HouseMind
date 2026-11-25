import importlib

import pytest

from housemind.common.store import migrate, open_store

SERVICES = ["connector", "forecaster", "planner", "assistant", "web"]


def test_migrations_run_once(tmp_path):
    migrations = ["CREATE TABLE a (x INTEGER);", "CREATE TABLE b (y INTEGER);"]
    path = tmp_path / "s.sqlite"
    db = open_store(path, migrations)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    db.close()
    # opening again must not try to create the tables a second time
    db = open_store(path, migrations)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2


def test_a_new_migration_is_applied_on_top(tmp_path):
    path = tmp_path / "s.sqlite"
    open_store(path, ["CREATE TABLE a (x INTEGER);"]).close()
    db = open_store(path, ["CREATE TABLE a (x INTEGER);", "ALTER TABLE a ADD COLUMN z TEXT;"])
    columns = [row["name"] for row in db.execute("PRAGMA table_info(a)")]
    assert columns == ["x", "z"]


def test_a_newer_database_is_refused(tmp_path):
    path = tmp_path / "s.sqlite"
    open_store(path, ["CREATE TABLE a (x INTEGER);", "CREATE TABLE b (y INTEGER);"]).close()
    db = open_store(path, ["CREATE TABLE a (x INTEGER);", "CREATE TABLE b (y INTEGER);"])
    with pytest.raises(RuntimeError, match="newer than this code"):
        migrate(db, ["CREATE TABLE a (x INTEGER);"])


def test_a_failed_migration_leaves_the_version_unchanged(tmp_path):
    db = open_store(tmp_path / "s.sqlite", ["CREATE TABLE a (x INTEGER);"])
    with pytest.raises(Exception):
        migrate(db, ["CREATE TABLE a (x INTEGER);", "CREATE TABLE broken ("])
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1


@pytest.mark.parametrize("service", SERVICES)
def test_service_schema_applies(service, tmp_path):
    migrations = importlib.import_module(f"housemind.{service}.schema").MIGRATIONS
    db = open_store(tmp_path / f"{service}.sqlite", migrations)
    assert db.execute("PRAGMA user_version").fetchone()[0] == len(migrations)


def test_readings_follow_the_data_contract(tmp_path):
    from housemind.connector.schema import MIGRATIONS

    db = open_store(tmp_path / "connector.sqlite", MIGRATIONS)
    db.execute(
        "INSERT INTO readings (sensor, ts, value, unit, source) VALUES ('sensor.grid', '2026-01-01T00:00:00+00:00', 120.0, 'W', 'ha_statistics_5min')"
    )
    # one value per sensor and timestamp (T1)
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO readings (sensor, ts, value, unit, source) VALUES ('sensor.grid', '2026-01-01T00:00:00+00:00', 130.0, 'W', 'ha_state')"
        )
    # coverage is a share between 0 and 1 (A4)
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO intervals VALUES ('sensor.grid', '1h', '2026-01-01T00:00:00+00:00', 'consumption',"
            " 'power', 120.0, 1.5, NULL)"
        )
