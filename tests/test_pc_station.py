"""The PC of the home made simple (HOUSE-151): a starter for each system, the page of the PC, the one-year replay."""

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import yaml
from conftest import EXAMPLE
from synthetic import START, home
from test_forecaster import receive
from test_setup import web_settings

from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.forecaster.pairing import new_code
from housemind.forecaster.schema import MIGRATIONS
from housemind.forecaster.studies import request
from housemind.forecaster.trainer_api import serve
from housemind.trainer import station
from housemind.trainer.__main__ import Server, replay_once
from housemind.trainer.replay import HOUR, play, quiet, ready_by, run_replay, sessions
from housemind.web.server import Web

NOW = START + timedelta(days=70)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


def test_the_pc_gets_a_zip_with_a_starter_for_each_system(tmp_path):
    web = Web(web_settings(tmp_path), clients={})
    body = {"server": "http://192.168.1.20:8765", "code": "123456", "zone": "Europe/Rome", "history": True}
    found = web.pc_file(SimpleNamespace(body=body))
    archive = zipfile.ZipFile(io.BytesIO(__import__("base64").b64decode(found["zip"])))
    names = {i.filename.removeprefix("HouseMind/"): i for i in archive.infolist()}
    assert set(names) >= {"housemind-pc.yaml", "Start HouseMind (Windows).bat", "Start HouseMind (Mac).command",
                          "start-housemind.sh", "README.txt"}  # fmt: skip
    assert archive.read("HouseMind/housemind-pc.yaml").decode() == found["yaml"]
    assert names["Start HouseMind (Mac).command"].external_attr >> 16 & 0o111  # it may run with a double click
    assert names["start-housemind.sh"].external_attr >> 16 & 0o111
    assert b"\r\n" in archive.read("HouseMind/Start HouseMind (Windows).bat")
    for name in ("Start HouseMind (Windows).bat", "Start HouseMind (Mac).command", "start-housemind.sh"):
        text = archive.read(f"HouseMind/{name}").decode()
        assert "docker info" in text and "up -d" in text and "localhost:8770" in text  # Docker checked, page opened
    trainer = yaml.safe_load(found["yaml"])["services"]["trainer"]
    assert trainer["ports"] == ["127.0.0.1:8770:8770"] and trainer["environment"]["HOUSEMIND_STATION_PORT"] == "8770"


# --- the page of the PC ------------------------------------------------------------------------------------------------
def ask(url, method="GET", headers=None):
    with urlopen(Request(url, method=method, headers=headers or {}), timeout=10) as answer:  # noqa: S310 - local
        return answer.status, answer.read()


def test_the_page_of_the_pc_shows_what_the_trainer_does_and_only_it_can_press_study_now(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    report = {
        "cv": {"model": {"pinball": 0.08}, "baseline": {"pinball": 0.1}},
        "window": "all",
        "coverage": {"calibrated": 0.8},
    }
    (reports / "7-report-consumption-24h.json").write_text(json.dumps(report))
    (reports / "7-drift-consumption-24h.html").write_text("<html>drift</html>")
    (tmp_path / "replay.json").write_text(json.dumps({"days": 300, "conservative": {"with_eur": 1.0}}))
    page = station.Station(None, tmp_path, {"grafana": "http://localhost:3000"})
    page.now_doing("Studying consumption 24h", study=7)
    page.lines.append({"at": "2026-01-01T00:00:00+00:00", "level": "info", "text": "study 7 sent"})
    server = station.serve(0, page, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        assert b"HouseMind" in ask(f"{url}/")[1]
        state = json.loads(ask(f"{url}/api/state")[1])
        assert state["doing"]["what"] == "Studying consumption 24h" and state["replay"]["days"] == 300
        (made,) = state["reports"]
        assert (
            made["name"] == "consumption-24h"
            and made["pinball"] == 0.08
            and made["drift"] == "7-drift-consumption-24h.html"
        )
        assert state["links"]["grafana"] and state["log"][0]["text"] == "study 7 sent"
        assert ask(f"{url}/reports/7-drift-consumption-24h.html")[1] == b"<html>drift</html>"
        for wrong in ("/reports/../token", "/reports/token", "/reports/7-drift-x-24h.html"):
            with pytest.raises(HTTPError) as refused:
                ask(f"{url}{wrong}")
            assert refused.value.code == 404
        with pytest.raises(HTTPError) as refused:  # another site cannot send the header without asking first
            ask(f"{url}/api/study-now", "POST")
        assert refused.value.code == 403 and not page.wake.is_set()
        assert ask(f"{url}/api/study-now", "POST", {station.PRESS_HEADER: "1"})[0] == 202
        assert page.wait(0) is True  # the trainer wakes up instead of waiting for the night
    finally:
        server.shutdown()


def test_the_pc_reads_the_summary_and_sends_the_replay_to_the_server(db, tmp_path):
    load_kw, _, weather = home(70, seed=1)
    receive(db, "consumption", load_kw, weather)
    request(db, "consumption", "first study", NOW)
    config = load_config(EXAMPLE)
    api = serve(0, tmp_path / "forecaster.sqlite", config, clock=lambda: NOW, host="127.0.0.1", rules=lambda: None)
    try:
        server = Server(f"http://127.0.0.1:{api.server_address[1]}")
        server.pair(new_code(db, NOW), "studio")
        summary = server.summary()
        assert [f["quantity"] for f in summary["forecasts"]] == ["consumption"]
        assert summary["studies"][0]["reason"] == "first study" and summary["replay"] is None
        data = server.replay_data()
        assert data["consumption"]["observations"] and data["config"]["devices"]
        assert data["consumption"]["presence"] is None and data["consumption"]["extra"] == {}  # the conservative one
        assert set(data["devices"]) == {"washing_machine", "dishwasher"}  # only what the replay moves
        assert data["home_models"] == {}  # no model of the home yet: the default settings (HOUSE-168)
        report = {"days": 300, "conservative": {"with_eur": 10.0}}
        server.send_replay(report)
        assert server.summary()["replay"]["conservative"]["with_eur"] == 10.0
        # a battery tried in the replay only, from the control page: in the data of the replay, and in its bounds
        from housemind.forecaster.status_api import StatusApi

        status = StatusApi(SimpleNamespace(database=lambda name: str(tmp_path / "forecaster.sqlite")), ["consumption"])
        asked = SimpleNamespace(body={"capacity_kwh": 10, "power_kw": 5})
        assert status.replay_battery(asked)["tried_battery"] == {"capacity_kwh": 10.0, "power_kw": 5.0}
        assert server.replay_data()["tried_battery"] == {"capacity_kwh": 10.0, "power_kw": 5.0}
        assert server.summary()["tried_battery"]["capacity_kwh"] == 10.0
        from housemind.common.api import ApiError

        with pytest.raises(ApiError):
            status.replay_battery(SimpleNamespace(body={"capacity_kwh": 1000, "power_kw": 5}))
        assert status.replay_battery(SimpleNamespace(body={"capacity_kwh": None}))["tried_battery"] is None
        with pytest.raises(HTTPError):
            server.call("POST", "/replay", {"report": "not figures"})
    finally:
        api.shutdown()


def test_the_replay_is_made_once_and_kept(tmp_path, monkeypatch):
    made = []

    class Fake:
        battery = None

        def replay_data(self):
            return {}

        def summary(self):
            return {"tried_battery": self.battery}

        def send_replay(self, report):
            made.append(report)

    monkeypatch.setattr("housemind.trainer.__main__.run_replay", lambda payload: None)
    assert replay_once(Fake(), tmp_path) is None and not made  # too little history: tried again another night
    figures = {"conservative": {"saving_share": 0.2}, "days": 365, "tried": None, "coverage": 1.0}
    monkeypatch.setattr("housemind.trainer.__main__.run_replay", lambda payload: dict(figures))
    server = Fake()
    assert replay_once(server, tmp_path)["days"] == 365 and len(made) == 1
    assert (tmp_path / "replay.json").exists()
    assert replay_once(server, tmp_path) is None and len(made) == 1  # once only
    server.battery = {"capacity_kwh": 10.0, "power_kw": 5.0}  # a battery to try, asked on the control page
    assert replay_once(server, tmp_path) is not None and len(made) == 2  # played again
    # a replay made on a history with holes, before HOUSE-158, is played again
    (tmp_path / "replay.json").write_text(json.dumps({**figures, "tried": server.battery, "coverage": 0.3}))
    assert replay_once(server, tmp_path) is not None and len(made) == 3
    # and while the history is not whole yet, the partial one leaves the page
    (tmp_path / "replay.json").write_text(json.dumps({**figures, "coverage": 0.3}))
    monkeypatch.setattr("housemind.trainer.__main__.run_replay", lambda payload: None)
    assert replay_once(server, tmp_path) is None and not (tmp_path / "replay.json").exists()


def test_the_replay_is_made_again_every_month(tmp_path, monkeypatch):
    # HOUSE-168: once a month the year is played again, so the months with the model in use join it
    made = []

    class Fake:
        def replay_data(self):
            return {}

        def summary(self):
            return {"tried_battery": None}

        def send_replay(self, report):
            made.append(report)

    figures = {"conservative": {"saving_share": 0.2}, "days": 365, "tried": None, "coverage": 1.0}
    monkeypatch.setattr("housemind.trainer.__main__.run_replay", lambda payload: dict(figures))
    now = datetime(2026, 12, 6, 12, tzinfo=UTC)
    path = tmp_path / "replay.json"
    path.write_text(json.dumps({**figures, "made_at": (now - timedelta(days=5)).isoformat()}))
    assert replay_once(Fake(), tmp_path, now=now) is None and not made  # made this month
    path.write_text(json.dumps({**figures, "made_at": (now - timedelta(days=31)).isoformat()}))
    assert replay_once(Fake(), tmp_path, now=now) is not None and len(made) == 1  # a month old: made again


def test_the_server_says_when_the_model_of_the_home_entered_service(db):
    from housemind.common.times import utc_text
    from housemind.forecaster.model import promote
    from housemind.forecaster.trainer_api import home_model

    def version(n, params_from, status):
        with db:
            return db.execute(
                "INSERT INTO models (quantity, horizon, version, trained_at, file, status, params_from)"
                " VALUES ('consumption', '24h', ?, ?, 'x.json', ?, ?)",
                (n, START.isoformat(), status, params_from),
            ).lastrowid

    first = version(1, "fixed", "retired")
    promote(db, first, START + timedelta(days=30))
    assert home_model(db, "consumption") is None  # the default settings in use
    studied = version(2, "study", "challenger")
    settings = {"params": {"max_depth": 5}, "trees": None, "window_days": 180}
    with db:
        db.execute(
            "INSERT INTO studies (quantity, reason, status, requested_at, settings, model_id)"
            " VALUES ('consumption', 'first study', 'done', ?, ?, ?)",
            (START.isoformat(), json.dumps(settings), studied),
        )
    promote(db, studied, START + timedelta(days=40))
    found = home_model(db, "consumption")
    assert found["since"] == utc_text(START + timedelta(days=40))
    assert found["params"] == {"max_depth": 5} and found["window_days"] == 180


def test_the_weeks_after_the_model_of_the_home_are_played_with_its_settings(monkeypatch):
    # HOUSE-168: before the day the model of the home entered service the default settings, after it the study's,
    # which saw only the data before that day
    from housemind.trainer import replay

    load_kw, _, _ = home(70, seed=4)
    config = replay_home().model_dump(mode="json", by_alias=True, exclude_none=True)
    data = {"quantity": "consumption", "horizon": "24h", "timezone": "Europe/Rome", "latitude": 45.0,
            "longitude": 9.0, "holidays": None, "now": (START + timedelta(days=70)).isoformat(),
            "observations": [[t.isoformat(), v] for t, v in sorted(load_kw.items())], "weather": [],
            "extra": {}, "since_change": None, "excluded": [], "presence": None}  # fmt: skip
    since = START + timedelta(days=49)
    home_models = {"consumption": {"since": since.isoformat(), "params": {"max_depth": 4}, "trees": None,
                                   "window_days": 30}}  # fmt: skip
    payload = {"now": (START + timedelta(days=70)).isoformat(), "consumption": data, "pv": None, "devices": {},
               "config": config, "rules": None, "home_models": home_models}  # fmt: skip
    seen, week = [], {}
    real_train, real_fit = replay.WeeklyForecasts.train, replay.fit_parts

    def train(self, until):
        week["until"] = until
        return real_train(self, until)

    def fit(rows, spec, params=None, *args, **kwargs):
        seen.append((week["until"], params))
        return real_fit(rows, spec, params, *args, **kwargs)

    monkeypatch.setattr(replay.WeeklyForecasts, "train", train)
    monkeypatch.setattr(replay, "fit_parts", fit)
    found = run_replay(payload)
    assert found["home_model_since"] == since.isoformat()
    before = [p for until, p in seen if until < since]
    after = [p for until, p in seen if until >= since]
    assert before and all(p is None for p in before)  # the default settings
    assert after and all(p["max_depth"] == 4 for p in after)  # the settings studied on the home


# --- the one-year replay ---------------------------------------------------------------------------------------------
T0 = datetime(2026, 3, 2, 0, tzinfo=UTC)  # a Monday


def replay_home(**devices):
    raw = load_config(EXAMPLE).model_dump(mode="json", by_alias=True, exclude_none=True)
    raw["devices"] = [d for d in raw["devices"] if d["kind"] != "battery"]
    raw["devices"] += [dict(id=k, **v) for k, v in devices.items()]
    raw["tariff"] = {"type": "single", "buy_eur_kwh": 0.3, "sell_eur_kwh": 0.0, "contracted_kw": 10}
    from housemind.common.config import HouseConfig

    return HouseConfig.model_validate(raw)


def test_sessions_rules_and_ready_times():
    t = T0
    series = {t: 0.0, t + HOUR: 1.0, t + 2 * HOUR: 0.5, t + 3 * HOUR: 0.0, t + 5 * HOUR: 2.0}
    assert sessions(series, "shiftable_cycle") == [(t + HOUR, [1.0, 0.5]), (t + 5 * HOUR, [2.0])]
    quiet_hours = {"from": "23:00", "to": "07:00"}
    assert quiet(datetime(2026, 3, 2, 23, 30), quiet_hours) and not quiet(datetime(2026, 3, 2, 12), quiet_hours)
    friday = datetime(2026, 3, 6, 20)
    assert ready_by(friday, {"weekday": "07:30", "weekend": "09:00"}) == datetime(2026, 3, 7, 9)  # Saturday


def test_a_cycle_moves_to_the_sun_and_the_bill_counts_what_really_happened():
    # a washing machine loaded at 08:00 UTC that may wait 6 hours: the sun of 12:00 runs it for free
    config = replay_home()
    hours = [T0 + k * HOUR for k in range(48)]
    washer = {t: 0.0 for t in hours}
    washer[T0 + 8 * HOUR] = 2.0
    load = {t: 0.5 + washer[t] for t in hours}
    pv = {t: 3.0 if t.hour == 12 else 0.0 for t in hours}
    perfect = lambda series: lambda issue: [series.get(issue + k * HOUR) for k in range(24)]  # noqa: E731
    rules = [{"type": "max_delay", "device": "washing_machine", "params": {"hours": 6}}]
    played = play(config, rules, load, pv, {"washing_machine": washer}, T0, T0 + 24 * HOUR,
                  perfect(load), perfect(pv), "perfect")  # fmt: skip
    assert played.moved == 1
    # 0.5 kW every hour but at 12:00, when the sun covers it; the washer at 08:00 from the grid, at 12:00 from the sun
    assert played.without_eur == pytest.approx(0.3 * (23 * 0.5 + 2.0))
    assert played.with_eur == pytest.approx(0.3 * 23 * 0.5)
    assert played.import_kwh == pytest.approx(played.import_without_kwh - 2.0)  # the same energy, moved


def test_a_session_is_known_only_from_the_hour_it_begins():
    # the plan of 06:00 cannot move the cycle loaded at 08:00: only the plan of 08:00 knows it (no leakage)
    config = replay_home()
    hours = [T0 + k * HOUR for k in range(48)]
    washer = {t: 0.0 for t in hours}
    washer[T0 + 8 * HOUR] = 2.0
    load = {t: 0.5 + washer[t] for t in hours}
    pv = {t: 3.0 if t.hour == 7 else 0.0 for t in hours}  # sun only at 07:00, before it was loaded
    perfect = lambda series: lambda issue: [series.get(issue + k * HOUR) for k in range(24)]  # noqa: E731
    rules = [{"type": "max_delay", "device": "washing_machine", "params": {"hours": 6}}]
    played = play(config, rules, load, pv, {"washing_machine": washer}, T0, T0 + 24 * HOUR,
                  perfect(load), perfect(pv), "perfect")  # fmt: skip
    assert played.with_eur == pytest.approx(played.without_eur)  # it could not go back to 07:00


def test_too_little_history_gives_no_replay():
    config = replay_home().model_dump(mode="json", by_alias=True, exclude_none=True)
    short = [[(T0 + k * HOUR).isoformat(), 0.5] for k in range(24 * 20)]
    payload = {"now": (T0 + 20 * 24 * HOUR).isoformat(), "consumption": {"observations": short}, "pv": None,
               "devices": {}, "config": config}  # fmt: skip
    assert run_replay(payload) is None


def test_a_history_with_holes_gives_no_replay():
    # HOUSE-158: an import not all in left months empty, and the replay played a few weeks as if a year
    config = replay_home().model_dump(mode="json", by_alias=True, exclude_none=True)
    hours = [T0 + k * HOUR for k in range(24 * 200) if not 24 * 40 <= k < 24 * 170]  # four months missing
    payload = {"now": (T0 + 200 * 24 * HOUR).isoformat(), "pv": None, "devices": {}, "config": config,
               "consumption": {"observations": [[t.isoformat(), 0.5] for t in hours]}}  # fmt: skip
    assert run_replay(payload) is None


def test_the_replay_of_a_synthetic_home_saves_and_perfect_forecasts_bound_it():
    # the whole replay on 70 days of a synthetic home with solar panels: forecasts trained week by week
    load_kw, pv_kw, weather = home(70, seed=3)
    del weather
    config = replay_home().model_dump(mode="json", by_alias=True, exclude_none=True)
    config["sensors"]["pv"] = [{"source": "sensor.pv", "kind": "power", "unit": "kW"}]

    def data(quantity, series):
        return {"quantity": quantity, "horizon": "24h", "timezone": "Europe/Rome", "latitude": 45.0, "longitude": 9.0,
                "holidays": None, "now": (START + timedelta(days=70)).isoformat(),
                "observations": [[t.isoformat(), v] for t, v in sorted(series.items())], "weather": [],
                "extra": {}, "since_change": None, "excluded": [], "presence": None}  # fmt: skip

    payload = {"now": (START + timedelta(days=70)).isoformat(), "consumption": data("consumption", load_kw),
               "pv": data("pv", pv_kw), "devices": {}, "config": config, "rules": None,
               "tried_battery": {"capacity_kwh": 5.0, "power_kw": 2.5}}  # fmt: skip
    found = run_replay(payload)
    battery = found["tried_battery"]  # a battery tried in the replay only: it lowers the bill of the home
    assert battery["with_eur"] < battery["without_battery_eur"] == found["conservative"]["without_eur"]
    assert battery["with_eur"] <= battery["without_eur"] + 1e-6  # never worse than the same battery on its own
    assert found["days"] >= 14 and found["currency"] == "EUR"
    assert found["conservative"]["with_eur"] <= found["conservative"]["without_eur"] + 1e-6
    assert found["perfect"]["with_eur"] <= found["conservative"]["with_eur"] + 1e-6


def test_the_battery_of_the_replay_follows_the_real_hour_not_the_forecast():
    # HOUSE-162: the plan charged on a forecast surplus that did not come, and bought it from the grid
    from housemind.trainer.replay import run_battery

    battery = SimpleNamespace(capacity_kwh=10.0, max_charge_kw=5.0, max_discharge_kw=5.0)
    charge, discharge, soc = run_battery(battery, 5.0, 1.0, 2.0, 0.0)  # a real deficit of 2 kW: covered
    assert charge == 0.0 and discharge == 2.0 and soc < 5.0
    charge, discharge, _ = run_battery(battery, 5.0, 1.0, -3.0, 0.0)  # a real surplus of 3 kW: stored
    assert charge == 3.0 and discharge == 0.0
    charge, discharge, _ = run_battery(battery, 5.0, 1.0, 1.0, 2.0)  # a charge from the grid the plan meant
    assert charge == 2.0 and discharge == 0.0
    assert run_battery(None, 0.0, 0.0, 2.0, 0.0) == (0.0, 0.0, 0.0)


def test_the_pc_gives_docker_every_core_and_the_page_chooses_how_many(tmp_path, monkeypatch):
    # HOUSE-160: 2 cores of a PC with 20 made the studies as slow as on the home server; HOUSE-162: chosen on the page
    from housemind.web.pc_file import LINUX, WINDOWS, pc_file

    text = pc_file("http://100.113.252.35:8765", "123456", "Europe/Rome", "img:1", False)
    assert "cpus: ${HOUSEMIND_CPUS:-2}" in text
    assert "docker info --format '{{.NCPU}}'" in LINUX and "HOUSEMIND_CPUS=${cores:-2}" in LINUX
    assert 'docker info --format "{{.NCPU}}"' in WINDOWS and "HOUSEMIND_CPUS=%CORES%" in WINDOWS
    monkeypatch.setattr(station, "available", lambda: 8)
    monkeypatch.setattr(station.os, "cpu_count", lambda: 8)
    monkeypatch.setitem(station.chosen, "cores", None)
    assert station.processors() == 4  # half by default
    page = station.Station(None, tmp_path)
    server = station.serve(0, page, host="127.0.0.1")
    url = f"http://127.0.0.1:{server.server_port}/api/cores"
    try:
        with pytest.raises(HTTPError) as refused:  # another site cannot choose them
            urlopen(Request(url, data=b'{"cores": 6}', method="POST"), timeout=10)  # noqa: S310 - local
        assert refused.value.code == 403
        headers = {station.PRESS_HEADER: "1", "Content-Type": "application/json"}
        with pytest.raises(HTTPError) as refused:
            urlopen(Request(url, data=b'{"cores": 9}', method="POST", headers=headers), timeout=10)  # noqa: S310
        assert refused.value.code == 400
        with urlopen(Request(url, data=b'{"cores": 6}', method="POST", headers=headers), timeout=10) as answer:  # noqa: S310
            assert json.loads(answer.read()) == {"cores": 6}
    finally:
        server.shutdown()
    assert station.processors() == 6 and page.resources()["cpu_limit"] == 6
    station.chosen["cores"] = None
    station.load_cores(tmp_path)  # kept after a restart
    assert station.chosen["cores"] == 6


def test_a_heat_pump_without_indoor_sensor_nor_weather_has_its_inputs():
    # HOUSE-160: no indoor sensor and the weather left out (the Pecan home): the study of the PC was refused
    from housemind.forecaster.features import present

    names = present("heat_pump", "24h", {"target", "calendar"})
    assert names and "sun_now" not in names and "humidity_now" not in names
