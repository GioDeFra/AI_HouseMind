"""The log of the commands (HOUSE-120): time, device, value, plan and what was read back, kept three months."""

from datetime import timedelta
from types import SimpleNamespace

from test_automatic import NOW, automatic, plan_once  # noqa: F401 - the fixture of a battery in automatic mode

from housemind.common.events import CommandResult
from housemind.common.store import open_store
from housemind.planner.api import PlannerApi
from housemind.planner.schema import MIGRATIONS


def test_each_command_is_logged_with_its_plan_and_what_was_read_back(automatic, tmp_path):  # noqa: F811
    planner, service = automatic
    (command,) = plan_once(planner, service)
    planner.on_result(
        service, CommandResult(source="connector", command_id=command.command_id, device="battery", result="sent")
    )
    planner.on_result(
        service, CommandResult(source="connector", command_id=command.command_id, device="battery", result="confirmed")
    )
    row = dict(service.db.execute("SELECT * FROM commands").fetchone())
    assert row["device"] == "battery" and row["plan_id"] == 1 and row["value"] == command.data["value"]
    assert (
        row["result"] == "confirmed"
        and row["confirmed_at"] == NOW.isoformat()
        and row["entity"] == "number.battery_power"
    )
    settings = SimpleNamespace(database=lambda name: tmp_path / "planner.sqlite")
    shown = PlannerApi(settings, service.config, planner, clock=lambda: NOW).modes(None)["commands"]
    assert [c["result"] for c in shown] == ["confirmed"] and shown[0]["plan_id"] == 1


def test_the_log_keeps_three_months(automatic):  # noqa: F811
    planner, service = automatic
    with service.db:
        service.db.execute(
            "INSERT INTO commands (sent_at, device, reason, origin, result) VALUES (?, 'battery', 'x', 'plan', 'confirmed')",
            ((NOW - timedelta(days=91)).isoformat(),),
        )
        service.db.execute(
            "INSERT INTO commands (sent_at, device, reason, origin, result) VALUES (?, 'battery', 'x', 'plan', 'overridden')",
            ((NOW - timedelta(days=30)).isoformat(),),
        )
    plan_once(planner, service)
    results = [r[0] for r in service.db.execute("SELECT result FROM commands ORDER BY id")]
    assert results == ["overridden", "pending"]  # the old one is gone, the new command is there


def test_the_migration_keeps_the_old_commands(tmp_path):
    path = tmp_path / "planner.sqlite"
    old = open_store(path, MIGRATIONS[:7])  # 0.11.0 without its last migration
    with old:
        old.execute(
            "INSERT INTO commands (sent_at, device, value, reason, origin, result) VALUES (?, 'battery', 1, 'x', 'plan', 'ok')",
            (NOW.isoformat(),),
        )
    old.close()
    db = open_store(path, MIGRATIONS)
    assert db.execute("SELECT result FROM commands").fetchone()[0] == "confirmed"
    assert "resume_mode" in {r[1] for r in db.execute("PRAGMA table_info(device_modes)")}
