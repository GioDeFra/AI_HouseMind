"""The study on a paired PC (HOUSE-93): due on the server, run on the PC, back as a challenger."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from conftest import EXAMPLE
from synthetic import HOUR, START, home
from test_forecaster import FakeBus, receive

from housemind.common.config import load_config
from housemind.common.events import WeatherUpdated
from housemind.common.settings import Settings
from housemind.common.store import open_store
from housemind.connector.job import Connector
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.connector.weather import (
    ARCHIVE_URL,
    archive_days_missing,
    archive_rows,
    archive_url,
    coverage,
    hours_before_archive,
)
from housemind.forecaster.data import Home, store_weather, weather_table
from housemind.forecaster.job import Forecaster
from housemind.forecaster.model import champion, promote, train
from housemind.forecaster.monitor import challenger, judge_challenger
from housemind.forecaster.pairing import new_code
from housemind.forecaster.schema import MIGRATIONS
from housemind.forecaster.studies import accept, due, due_reason, lasting_drift, request, settings_of
from housemind.forecaster.trainer_api import serve
from housemind.trainer import study
from housemind.trainer.__main__ import Server, run_due

TZ = ZoneInfo("Europe/Rome")
DAYS = 84
NOW = START + timedelta(days=DAYS)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


@pytest.fixture
def quick(monkeypatch):
    """A study small enough for CI: fewer trees, fewer folds."""
    monkeypatch.setattr(study, "MAX_TREES", 300)
    monkeypatch.setattr(study, "FOLDS", 3)
    monkeypatch.setattr(study, "ISSUE_EVERY", {"24h": 4 * HOUR, "2h": HOUR})


@pytest.fixture
def api(db, tmp_path):
    load_kw, pv_kw, weather = home(DAYS, seed=3)
    receive(db, "consumption", load_kw, weather)
    receive(db, "pv", pv_kw)
    server = serve(
        0,
        tmp_path / "forecaster.sqlite",
        load_config(EXAMPLE),
        clock=lambda: NOW,
        host="127.0.0.1",
        model_dir=str(tmp_path / "models"),
        report_dir=tmp_path / "study-reports",
    )
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def evidently_works():
    try:
        from evidently import Report  # noqa: F401
    except Exception:  # noqa: BLE001 - not installed, or not working with this pandas
        return False
    return True


def paired(db, api):
    server = Server(api)
    server.pair(new_code(db, NOW), "studio")
    return server


def test_a_study_is_due_the_first_time_then_when_the_data_double_or_after_three_months(db):
    load_kw, _, _ = home(20)
    receive(db, "consumption", load_kw)
    assert due_reason(db, "consumption", START + timedelta(days=20)) is None  # under four weeks
    load_kw, _, _ = home(40)
    receive(db, "consumption", load_kw)
    now = START + timedelta(days=40)
    assert due_reason(db, "consumption", now) == "first study"
    first = request(db, "consumption", "first study", now)
    assert first and request(db, "consumption", "first study", now) is None  # one at a time
    assert due(db) == [
        {
            "id": first,
            "quantity": "consumption",
            "horizon": "24h",
            "reason": "first study",
            "requested_at": now.isoformat(),
        }
    ]
    with db:
        db.execute("UPDATE studies SET status = 'done', finished_at = ? WHERE id = ?", (now.isoformat(), first))
    assert due_reason(db, "consumption", now + timedelta(days=1)) is None
    load_kw, _, _ = home(80)
    receive(db, "consumption", load_kw)
    assert due_reason(db, "consumption", now + timedelta(days=40)) == "the data have doubled"
    with db:
        db.execute("UPDATE studies SET data_days = 79")
    assert due_reason(db, "consumption", now + timedelta(days=91)) == "three months since the last study"


def test_a_lasting_drift_asks_for_a_study(db):
    for day in range(7):
        with db:
            db.execute(
                "INSERT INTO drift VALUES (?, 'consumption', 'scale', ?)",
                ((START + timedelta(days=day)).isoformat(), 0.6 if day < 5 else 0.05),
            )
    assert lasting_drift(db, "consumption")
    with db:
        db.execute("UPDATE drift SET psi = 0.05 WHERE checked_at < ?", ((START + timedelta(days=1)).isoformat(),))
    assert not lasting_drift(db, "consumption")


def test_the_windows_and_folds_never_read_after_the_fold_start(db, tmp_path):
    load_kw, _, weather = home(DAYS, seed=4)
    receive(db, "consumption", load_kw, weather)
    payload = {
        "quantity": "consumption",
        "timezone": "Europe/Rome",
        "now": NOW.isoformat(),
        "observations": [[t.isoformat(), v] for t, v in sorted(load_kw.items())],
        "weather": [],
    }
    inputs, _, now, _ = study.unpack(payload)
    rows = study.table("consumption", "24h", inputs, np.arange(7 * 24, inputs.position(NOW - 24 * HOUR), 2))
    folds = study.make_folds(inputs, rows, now)
    assert len(folds) >= 2 and all(a < b for a, b in folds)
    for cut, _ in folds:
        known = study.train_rows(rows, study.spec_for("consumption", "24h", inputs.sources()), cut, 0)
        assert (known["target"] + 1 <= cut).all()
    # the same data always give the same fingerprint
    assert study.data_hash(payload) == study.data_hash(json.loads(json.dumps(payload)))


def test_a_history_that_ends_years_ago_waits_for_recent_data(tmp_path):
    load_kw, _, _ = home(DAYS, seed=4)
    later = NOW + timedelta(days=8 * 365)  # an old CSV and one day of live readings (HOUSE-155)
    live = {later - timedelta(hours=h): 1.0 for h in range(1, 25)}
    payload = {
        "quantity": "consumption",
        "timezone": "Europe/Rome",
        "now": later.isoformat(),
        "observations": [[t.isoformat(), v] for t, v in sorted({**load_kw, **live}.items())],
        "weather": [],
    }
    assert study.run_study(payload, tmp_path, minutes=1, trials=1) is None


@pytest.mark.requirement("RF-07")
def test_the_study_runs_on_the_pc_and_its_model_enters_as_challenger(db, api, tmp_path, quick):
    server = paired(db, api)
    request(db, "consumption", "first study", NOW)
    sent = run_due(server, tmp_path / "pc", minutes=5, trials=3)
    assert sent == 1
    row = db.execute("SELECT * FROM studies").fetchone()
    report = json.loads(row["report"])
    assert row["status"] == "done" and row["model_id"]
    assert report["cv"]["model"]["pinball"] < report["cv"]["baseline"]["pinball"]
    assert report["window"] == "all" and report["tuning"]["trials"] == 3
    assert report["seed"] == 0 and len(report["data_hash"]) == 64 and report["features_version"] >= 2
    assert report["days_with_weather"] > 0 and len(report["folds"]) >= 2
    # once sent, the data and the trials leave the PC; the report stays (HOUSE-94)
    assert not (tmp_path / "pc" / "studies" / str(row["id"])).exists()
    assert (tmp_path / "pc" / "reports" / f"{row['id']}-report-consumption-24h.json").exists()
    if evidently_works():  # the drift report of every feature, as HTML next to the report (D-56)
        assert report["drift_report"] == "drift-consumption-24h.html"
        assert (tmp_path / "pc" / "reports" / f"{row['id']}-drift-consumption-24h.html").stat().st_size > 10_000
        # and it reached the home server, for the control page
        assert (tmp_path / "study-reports" / "drift-consumption-24h.html").stat().st_size > 10_000
    # nothing to beat but the rule: it becomes champion and the shadow days against the rule decide
    assert champion(db, "consumption")["id"] == row["model_id"]
    assert settings_of(db, "consumption")["window"] == "all"


def test_a_challenger_must_beat_the_champion_in_shadow(db, tmp_path):
    load_kw, _, weather = home(60, seed=5)
    receive(db, "consumption", load_kw, weather)
    now = START + timedelta(days=60)
    first, _ = train(db, "consumption", TZ, now, tmp_path / "models")
    second, _ = train(db, "consumption", TZ, now, tmp_path / "models")
    promote(db, first)
    with db:
        db.execute("UPDATE models SET status = 'challenger' WHERE id = ?", (second,))
    versions = dict(db.execute("SELECT id, version FROM models").fetchall())
    v1, v2 = f"model-v{versions[first]}", f"model-v{versions[second]}"

    def score(day, source, value):
        with db:
            db.execute(
                "INSERT INTO evaluations VALUES (?, 'consumption', ?, ?, 0, 0.8, 24)",
                ((now + timedelta(days=day)).isoformat(), source, value),
            )

    for day in range(2):
        score(day, v1, 0.10)
        score(day, v2, 0.08)
    assert judge_challenger(db, "consumption") is None  # two days are not enough
    score(2, v1, 0.10)
    score(2, v2, 0.08)
    assert judge_challenger(db, "consumption") == "champion"
    assert champion(db, "consumption")["id"] == second and challenger(db, "consumption") is None


def test_a_study_model_with_other_inputs_is_refused(db, api, tmp_path, quick):
    server = paired(db, api)
    study_id = request(db, "consumption", "first study", NOW)
    result = study.run_study(server.data("consumption"), tmp_path / "pc", minutes=2, trials=1)
    result["model"]["signature"]["names"] = result["model"]["signature"]["names"][:-1]
    with pytest.raises(HTTPError) as refused:
        server.send_study(study_id, {"quantity": "consumption", **result})
    assert refused.value.code == 400
    assert db.execute("SELECT status FROM studies").fetchone()[0] == "due"
    with pytest.raises(ValueError, match="no such study"):
        accept(db, {"id": 99, "model": result["model"]}, Home(TZ), str(tmp_path), NOW)


def test_the_weekly_retraining_keeps_the_study_settings(db, tmp_path):
    load_kw, _, weather = home(60, seed=6)
    receive(db, "consumption", load_kw, weather)
    now = START + timedelta(days=60)
    with db:
        db.execute(
            "INSERT INTO studies (quantity, reason, status, requested_at, finished_at, settings)"
            " VALUES ('consumption', 'first study', 'done', ?, ?, ?)",
            (
                now.isoformat(),
                now.isoformat(),
                json.dumps(
                    {"params": {"max_depth": 4}, "trees": [{"power": 80}], "window": "all", "window_days": None}
                ),
            ),
        )
    config = load_config(EXAMPLE)
    service = SimpleNamespace(name="forecaster", db=db, config=config, bus=FakeBus())
    Forecaster(tmp_path / "models", clock=lambda: now).retrain(service, "consumption", Home(TZ), now, "weekly")
    assert db.execute("SELECT params_from FROM models").fetchone()[0] == "study"


def test_the_trainer_api_lists_the_due_studies_only_to_a_paired_pc(db, api):
    with pytest.raises(HTTPError) as refused:
        Server(api).due()
    assert refused.value.code == 401
    request(db, "pv", "first study", NOW)
    server = paired(db, api)
    assert [s["quantity"] for s in server.due()] == ["pv"]
    data = server.data("pv")
    assert data["latitude"] == 41.9 and data["holidays"] == "IT" and data["horizon"] == "24h"


# --- past weather from the archive (D-62) -----------------------------------------------------------------------


def archive_payload(first_day, days):
    times = [
        int((datetime.combine(first_day, datetime.min.time(), UTC) + k * HOUR).timestamp()) for k in range(days * 24)
    ]
    n = len(times)
    return {
        "hourly": {
            "time": times,
            "shortwave_radiation": [100.0] * n,
            "shortwave_radiation_previous_day1": [90.0] * n,
            "temperature_2m": [10.0] * n,
            "temperature_2m_previous_day1": [None] * (n // 2) + [9.0] * (n - n // 2),
        }
    }


def test_the_archive_is_the_previous_runs_one_with_the_day_before():
    url = archive_url(41.902782, 12.496366, datetime(2025, 1, 1).date(), datetime(2025, 1, 31).date())
    query = parse_qs(urlparse(url).query)
    assert url.startswith(ARCHIVE_URL) and "historical" not in url
    assert "shortwave_radiation_previous_day1" in query["hourly"][0] and query["latitude"] == ["41.9"]
    rows = archive_rows(archive_payload(datetime(2025, 1, 1).date(), 1))
    by_issue = {(r[0], r[1]): r for r in rows}
    valid = "2025-01-01T05:00:00+00:00"
    assert by_issue[("2024-12-31T05:00:00+00:00", valid)][2] == 90.0  # issued one day before
    assert by_issue[(valid, valid)][2] == 100.0


def test_the_connector_fills_the_history_with_past_forecasts_once(tmp_path):
    config = load_config(EXAMPLE)
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    first = datetime(2025, 1, 1, tzinfo=UTC)
    with db:
        db.execute(
            "INSERT INTO intervals (sensor, resolution, start, role, kind, value, coverage)"
            " VALUES ('sensor.home_power', '1h', ?, 'consumption', 'power', 1.0, 1)",
            (first.isoformat(),),
        )
    asked = []

    def archive(latitude, longitude, first_day, last_day):
        asked.append((first_day, last_day))
        return archive_payload(first_day, (last_day - first_day).days + 1)

    now = first + timedelta(days=40)
    service = SimpleNamespace(name="connector", db=db, config=config, bus=FakeBus())
    connector = Connector(Settings.from_env(), archive=archive, clock=lambda: now)
    connector.past_weather(service, now)
    connector.past_weather(service, now)
    connector.past_weather(service, now)
    assert len(asked) == 2 and asked[0][0] == first.date() and asked[1][1] == (now - timedelta(days=1)).date()
    assert db.execute("SELECT COUNT(*) FROM weather WHERE archive = 0").fetchone()[0] == 0
    events = [e for _, e in service.bus.sent]
    assert all(isinstance(e, WeatherUpdated) and e.archive for e in events)
    # the forecaster keeps them in its own table, each with its issue time, never over a live forecast
    forecaster = open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)
    for event in events:
        store_weather(forecaster, event)
    stored = weather_table(forecaster)
    assert len(stored["valid"]) == db.execute("SELECT COUNT(*) FROM weather").fetchone()[0]
    assert forecaster.execute("SELECT COUNT(*) FROM weather WHERE archive = 1").fetchone()[0] == len(stored["valid"])


def test_the_study_is_logged_to_mlflow_when_a_server_is_set(tmp_path, monkeypatch):
    pytest.importorskip("mlflow")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", f"sqlite:///{tmp_path / 'mlflow.db'}")
    monkeypatch.setenv("MLFLOW_DISABLE_AGENT_HINT", "1")
    report_file = tmp_path / "report.json"
    report_file.write_text("{}")
    report = {
        "quantity": "consumption",
        "horizon": "24h",
        "data_hash": "a" * 64,
        "code_version": "0.8.0",
        "window": "all",
        "features_version": 2,
        "features": ["lead"],
        "seed": 0,
        "tuning": {"trials": 3, "chosen": "fixed"},
        "params": {"max_depth": 8},
        "cv": {"model": {"pinball": 0.1, "mae": 0.2}, "baseline": {"pinball": 0.2}},
        "coverage": {"raw": 0.7, "calibrated": 0.8},
        "days_with_weather": 30,
    }
    assert study.log_to_mlflow(report, [report_file])


def test_the_user_is_told_how_much_of_the_history_has_weather(tmp_path):
    # HOUSE-144: hours before the archive (2021) are learned without weather, and the page says how many
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    old = [datetime(2018, 6, 1, tzinfo=UTC) + timedelta(hours=h) for h in range(10)]
    new = [datetime(2025, 6, 1, tzinfo=UTC) + timedelta(hours=h) for h in range(6)]
    with db:
        db.executemany(
            "INSERT INTO intervals (sensor, resolution, start, role, kind, value, coverage)"
            " VALUES ('sensor.home_power', '1h', ?, 'consumption', 'power', 1.0, 1)",
            [(t.isoformat(),) for t in old + new],
        )
        db.executemany(  # weather for four of the recent hours only, from the archive
            "INSERT INTO weather (issued_at, valid_at, temperature_c, archive) VALUES (?, ?, 20, 1)",
            [((t - timedelta(days=1)).isoformat(), t.isoformat()) for t in new[:4]],
        )
    now = datetime(2025, 6, 2, tzinfo=UTC)
    found = coverage(db, now)
    assert (found["hours"], found["with_weather"], found["before_archive"]) == (16, 4, 10)
    assert found["newest_issued"] is None and not found["stale"]  # no live forecast yet: not stale
    with db:
        db.execute(
            "INSERT INTO weather (issued_at, valid_at, temperature_c) VALUES (?, ?, 20)",
            ((now - timedelta(hours=4)).isoformat(), now.isoformat()),
        )
    assert coverage(db, now)["stale"] and not coverage(db, now - timedelta(hours=2))["stale"]
    # at the CSV import: the hours of a file that the archive does not reach
    assert hours_before_archive("2018-01-01T00:00:00+00:00", "2018-01-01T23:00:00+00:00") == 24
    assert hours_before_archive("2020-12-31T22:00:00+00:00", "2021-01-05T00:00:00+00:00") == 2
    assert hours_before_archive("2022-01-01T00:00:00+00:00", "2022-02-01T00:00:00+00:00") == 0

    # HOUSE-147: the readings of a sensor the home no longer has (an earlier home) neither count nor ask for weather
    with db:
        db.executemany(
            "INSERT INTO intervals (sensor, resolution, start, role, kind, value, coverage)"
            " VALUES ('sensor.old_power', '1h', ?, 'consumption', 'power', 1.0, 1)",
            [((datetime(2024, 1, 1, tzinfo=UTC) + timedelta(hours=h)).isoformat(),) for h in range(30)],
        )
    assert coverage(db, now)["hours"] == 46  # every sensor
    assert coverage(db, now, ["sensor.home_power"])["hours"] == 16  # the home's own
    assert archive_days_missing(db, now, ["sensor.old_power"])[0].isoformat() == "2024-01-01"  # its own days only
    assert archive_days_missing(db, now, ["sensor.not_there"]) == []  # no data of the home: no weather to ask


def test_the_drift_compares_two_weeks_with_the_same_weeks_a_year_ago():
    # HOUSE-159: against the rest of the history it found drift every time, from the season alone
    from types import SimpleNamespace

    from housemind.trainer.study import CALENDAR, drift_periods

    start = datetime(2025, 1, 1, tzinfo=UTC)
    inputs = SimpleNamespace(position=lambda t: int((t - start) / HOUR))
    now = start + timedelta(days=400)
    rows = {"issue": np.arange(0, 400 * 24, 2)}
    recent, base, against = drift_periods(rows, inputs, now)
    assert against == "the same two weeks a year ago" and recent.sum() == base.sum() == 14 * 12
    short = {"issue": np.arange(0, 100 * 24, 2)}
    recent, base, against = drift_periods(short, inputs, start + timedelta(days=100))
    assert against == "the two weeks before" and not (recent & base).any()
    assert {"hour", "dow", "month", "holiday"} <= CALENDAR and "lag_24h" not in CALENDAR
