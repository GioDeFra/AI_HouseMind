"""Training on a PC of the home (D-54): pairing, the trainer API, and hyperparameters used only if better."""

import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pytest
import yaml
from conftest import ROOT
from synthetic import START, home
from test_forecaster import receive

from test_setup import web_settings

from housemind.common.api import ApiError
from housemind.forecaster.status_api import StatusApi
from housemind.web.server import Web

from housemind.common.store import open_store
from housemind.forecaster.model import ROUNDS, SEARCH_SPACE, clean_params, train
from housemind.forecaster.pairing import MAX_ATTEMPTS, digest, known_token, new_code, pair
from housemind.forecaster.schema import MIGRATIONS
from housemind.forecaster.trainer_api import serve
from housemind.trainer import relay
from housemind.trainer import station
from housemind.trainer.__main__ import REPAIR, Server, daemon, next_night, refused, run_due

TZ = ZoneInfo("Europe/Rome")
NOW = START + timedelta(days=70)


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


def test_a_code_works_once_and_only_in_time(db):
    code = new_code(db, NOW)
    assert len(code) == 6 and code.isdigit()
    assert db.execute("SELECT code_hash FROM pairing_codes").fetchone()[0] == digest(code)  # only the hash
    assert pair(db, code, "pc", NOW + timedelta(minutes=11)) is None  # expired
    code = new_code(db, NOW)
    token = pair(db, code, "pc", NOW)
    assert token and len(token) > 30
    assert pair(db, code, "pc", NOW) is None  # used


def test_wrong_codes_lock_the_pairing(db):
    code = new_code(db, NOW)
    for _ in range(MAX_ATTEMPTS):
        assert pair(db, "000000" if code != "000000" else "111111", "pc", NOW) is None
    assert pair(db, code, "pc", NOW) is None  # even the right one, after too many attempts


def test_hyperparameters_from_outside_are_bounded():
    params, rounds = clean_params({"max_depth": 500, "learning_rate": -1, "rounds": 10, "booster": "dart"})
    assert params["max_depth"] == SEARCH_SPACE["max_depth"][1]
    assert params["learning_rate"] == SEARCH_SPACE["learning_rate"][0]
    assert rounds == SEARCH_SPACE["rounds"][0] and "booster" not in params
    with pytest.raises(ValueError):
        clean_params({"subsample": float("nan")})
    assert clean_params({})[1] == ROUNDS


@pytest.fixture
def api(db, tmp_path):
    load_kw, _, weather = home(70, seed=1)
    receive(db, "consumption", load_kw, weather)
    server = serve(0, tmp_path / "forecaster.sqlite", "Europe/Rome", clock=lambda: NOW, host="127.0.0.1")
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def call(url, method="GET", body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers, method=method)
    with urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read())


@pytest.mark.requirement("RNF-01")
def test_the_api_answers_only_to_a_paired_pc(db, api):
    with pytest.raises(HTTPError) as refused:
        call(f"{api}/data?quantity=consumption")
    assert refused.value.code == 401
    with pytest.raises(HTTPError) as wrong:
        call(f"{api}/pair", "POST", {"code": "12", "name": "pc"})
    assert wrong.value.code == 403
    server = Server(api)
    server.pair(new_code(db, NOW), "studio")
    data = server.data("consumption")
    assert data["timezone"] == "Europe/Rome" and len(data["observations"]) == 70 * 24
    with pytest.raises(HTTPError) as bad:
        server.send("consumption", {"max_depth": "deep"}, 0.1, 3)
    assert bad.value.code == 400


def test_hyperparameters_from_a_pc_are_used_only_if_they_do_better(db, api, tmp_path):
    server = Server(api)
    server.pair(new_code(db, NOW), "studio")
    params = {"max_depth": 4, "learning_rate": 0.1, "min_child_weight": 20, "rounds": 150}
    server.send("consumption", params, 0.1, 12)
    stored = db.execute("SELECT params FROM hyperparameters").fetchone()
    assert set(json.loads(stored["params"])) <= set(SEARCH_SPACE)
    train(db, "consumption", TZ, NOW, tmp_path / "models")
    row = db.execute("SELECT params_from FROM models ORDER BY id DESC LIMIT 1").fetchone()
    # both were tried on the same validation days; the version records which won
    assert row["params_from"] in ("fixed", "home PC")


def test_the_token_is_kept_only_as_a_hash(db, api):
    token = Server(api).pair(new_code(db, NOW), "studio")
    stored = [r[0] for r in db.execute("SELECT token_hash FROM trainer_tokens")]
    assert stored == [digest(token)] and token not in stored


def test_trainer_needs_an_http_address():
    with pytest.raises(ValueError, match="http"):
        Server("file:///etc/passwd").data("consumption")


def test_datetime_round_trip_of_the_data(db, api):
    server = Server(api)
    server.pair(new_code(db, NOW), "studio")
    data = server.data("consumption")
    assert datetime.fromisoformat(data["now"]) == NOW.astimezone(UTC)


# --- the trainer in the background on a PC (HOUSE-94) ------------------------------------------------------------


@pytest.fixture(autouse=True)
def no_replay(monkeypatch):
    """The one-year replay is tested in test_pc_station.py: here the home has too little history for it."""
    monkeypatch.setattr("housemind.trainer.__main__.run_replay", lambda payload: None)


class FakeServer:
    """The home server as the PC sees it: due studies, their data, what was sent."""

    def __init__(self, studies, payload):
        self.studies, self.payload, self.downloads, self.sent = studies, payload, 0, []

    def due(self):
        return self.studies

    def data(self, quantity, horizon="24h"):
        self.downloads += 1
        return self.payload

    def send_study(self, study_id, result):
        self.sent.append(study_id)
        self.studies = [s for s in self.studies if s["id"] != study_id]

    def skip_study(self, study_id):
        self.skipped = [*getattr(self, "skipped", []), study_id]

    def summary(self):
        return getattr(self, "pending", None) and {"taking_in": self.pending}  # an import on its way (HOUSE-158)

    def replay_data(self):
        return {"too": "little"}  # the replay (HOUSE-151) finds too little history in it

    def send_replay(self, report):
        self.replayed = report


def test_the_next_night_is_today_or_tomorrow():
    assert next_night(datetime(2026, 3, 1, 0, 10), "01:30") == datetime(2026, 3, 1, 1, 30)
    assert next_night(datetime(2026, 3, 1, 1, 30), "01:30") == datetime(2026, 3, 2, 1, 30)
    assert next_night(datetime(2026, 3, 1, 23, 0), "01:30") == datetime(2026, 3, 2, 1, 30)


def test_an_interrupted_study_starts_again_from_the_same_data_and_then_forgets_them(tmp_path, monkeypatch):
    calls = []

    def stopped(payload, folder, minutes, trials, seed):
        calls.append(payload)
        if len(calls) == 1:
            raise KeyboardInterrupt  # the PC is switched off in the middle of the study
        (folder / "report-consumption-24h.json").write_text("{}")
        return {
            "model": {},
            "report": {
                "cv": {"model": {"pinball": 0.1}, "baseline": None},
                "window": "all",
                "tuning": {"chosen": "fixed"},
            },
            "reference": {},
            "settings": {},
        }

    monkeypatch.setattr("housemind.trainer.__main__.run_study", stopped)
    server = FakeServer([{"id": 7, "quantity": "consumption", "horizon": "24h", "reason": "first study"}], {"n": 1})
    with pytest.raises(KeyboardInterrupt):
        run_due(server, tmp_path, minutes=1)
    assert json.loads((tmp_path / "studies" / "7" / "data.json").read_text()) == {"n": 1}
    server.payload = {"n": 2}  # the next night the server has one more day: the study goes on with its own data
    assert run_due(server, tmp_path, minutes=1) == 1
    assert server.downloads == 1 and calls[1] == {"n": 1} and server.sent == [7]
    assert not (tmp_path / "studies" / "7").exists()  # data and trials deleted once sent
    assert (tmp_path / "reports" / "7-report-consumption-24h.json").exists()


def test_the_data_of_a_study_the_server_dropped_are_deleted(tmp_path):
    (tmp_path / "studies" / "3").mkdir(parents=True)
    (tmp_path / "studies" / "3" / "data.json").write_text("{}")
    assert run_due(FakeServer([], {}), tmp_path, minutes=1) == 0
    assert not (tmp_path / "studies" / "3").exists()


def test_the_daemon_asks_every_night_and_survives_a_server_that_is_off(tmp_path):
    class Off(FakeServer):
        def due(self):
            if not self.sent and self.downloads == 0 and not hasattr(self, "tried"):
                self.tried = True
                raise URLError("connection refused")
            return []

    slept = []
    now = datetime(2026, 3, 1, 22, 0)
    args = SimpleNamespace(minutes=1, trials=1, hours=5, at="01:30")
    daemon(Off([], {}), tmp_path, args, clock=lambda: now, sleep=slept.append, nights=2)
    assert slept == [3.5 * 3600]  # one night failed, the next one asked again


def test_a_failed_study_is_not_a_server_that_is_off_and_a_lost_token_asks_for_a_new_file(tmp_path):
    class Failing(FakeServer):
        def due(self):
            raise ValueError("min() iterable argument is empty")

    class Forgotten(FakeServer):
        def due(self):
            raise HTTPError("http://server/due", 401, "Unauthorized", {}, None)

    now = datetime(2026, 3, 1, 22, 0)
    args = SimpleNamespace(minutes=1, trials=1, hours=5, at="01:30")
    page = station.Station(None, tmp_path)
    page.answered(True)
    daemon(Failing([], {}), tmp_path, args, clock=lambda: now, nights=1, page=page)
    assert page.contact["ok"] is True and page.problem is None  # the server answered: the study failed (HOUSE-155)
    daemon(Forgotten([], {}), tmp_path, args, clock=lambda: now, nights=1, page=page)
    assert page.contact["ok"] is False and page.problem == REPAIR
    assert refused(Forgotten([], {})) and not refused(FakeServer([], {})) and not refused(Failing([], {}))


def test_the_trainer_runs_in_the_background_with_limits():
    compose = yaml.safe_load((ROOT / "deploy" / "trainer.compose.yaml").read_text())
    trainer = compose["services"]["trainer"]
    assert trainer["restart"] == "unless-stopped" and trainer["cpu_shares"] < 1024
    assert "mem_limit" in trainer and "cpus" in trainer and trainer["read_only"]
    dockerfile = (ROOT / "deploy" / "trainer" / "Dockerfile").read_text()
    assert '".[trainer]"' in dockerfile and "USER housemind" in dockerfile and "--daemon" in dockerfile


def test_the_control_page_says_when_no_pc_is_studying(db, tmp_path):
    settings = SimpleNamespace(database=lambda name: str(tmp_path / "forecaster.sqlite"))
    with db:
        db.execute(
            "INSERT INTO studies (quantity, reason, requested_at) VALUES ('consumption', 'first study', ?)",
            ((NOW - timedelta(days=20)).isoformat(),),
        )
    status = StatusApi(settings, ["consumption"], clock=lambda: NOW).status(None)
    assert status["studies"]["waiting_for_pc"] and status["studies"]["pcs"] == []
    assert status["studies"]["due"][0]["reason"] == "first study"


def test_the_control_page_pairs_a_pc_and_opens_the_drift_report_in_a_sandbox(db, tmp_path):
    settings = SimpleNamespace(
        database=lambda name: str(tmp_path / "forecaster.sqlite"), data_dir=tmp_path, trainer_port=8765
    )
    status = StatusApi(settings, ["consumption"], clock=lambda: NOW)
    found = status.pairing(None)
    assert found["port"] == 8765 and found["valid_minutes"] == 10
    assert pair(db, found["code"], "studio", NOW)  # the code of the page pairs the PC
    asked = SimpleNamespace(params={"quantity": "consumption", "horizon": "24h"})
    with pytest.raises(ApiError, match="next study"):
        status.drift_report(asked)
    report = tmp_path / "study-reports" / "drift-consumption-24h.html"
    report.parent.mkdir()
    report.write_text("<html><script>alert(1)</script></html>")
    assert status.drift_report(asked).data.startswith(b"<html>")
    assert status.status(None)["studies"]["trainer_port"] == 8765
    with pytest.raises(ApiError):
        status.drift_report(SimpleNamespace(params={"quantity": "../../etc", "horizon": "24h"}))

    class Forecaster:
        def get(self, path):
            assert path == "/studies/consumption/24h/drift"
            return status.drift_report(asked)

    web = Web(web_settings(tmp_path), clients={"forecaster": Forecaster()})
    shown = web.drift_report(asked)
    # made on a PC: its scripts run apart from the pages, never as the administrator who opens it
    assert shown.headers == {"Content-Security-Policy": "sandbox allow-scripts"}


def test_the_control_page_disconnects_a_pc(db, tmp_path):
    # HOUSE-162: a PC no longer wanted stops studying for the home, until it is paired again
    settings = SimpleNamespace(database=lambda name: str(tmp_path / "forecaster.sqlite"), data_dir=tmp_path)
    status = StatusApi(settings, ["consumption"], clock=lambda: NOW)
    token = pair(db, status.pairing(None)["code"], "studio", NOW)
    assert known_token(db, token, NOW)
    assert status.disconnect(SimpleNamespace(body={"name": "studio"})) == {"disconnected": "studio"}
    assert not known_token(db, token, NOW)
    with pytest.raises(ApiError, match="no paired PC"):
        status.disconnect(SimpleNamespace(body={"name": "studio"}))


class Metrics(BaseHTTPRequestHandler):
    """A service exposing its metrics, as prometheus_client does."""

    def do_GET(self):  # noqa: N802
        data = b'housemind_up{service="planner"} 1.0\n'
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.mark.requirement("RNF-01")
def test_the_metrics_reach_the_pc_only_through_the_token(db, tmp_path):
    # HOUSE-142: the forecaster passes on the metrics of each service; the trainer relays them to Prometheus
    planner = ThreadingHTTPServer(("127.0.0.1", 0), Metrics)
    threading.Thread(target=planner.serve_forever, daemon=True).start()
    urls = {"planner": f"http://127.0.0.1:{planner.server_port}/metrics", "web": "http://127.0.0.1:9/metrics"}
    api = serve(
        0, tmp_path / "forecaster.sqlite", "Europe/Rome", clock=lambda: NOW, host="127.0.0.1", metrics_urls=urls
    )
    url = f"http://127.0.0.1:{api.server_address[1]}"
    try:
        with pytest.raises(HTTPError) as refused:
            urlopen(f"{url}/metrics/planner", timeout=10)
        assert refused.value.code == 401
        server = Server(url)
        server.pair(new_code(db, NOW), "studio")
        text, kind = server.metrics("planner")
        assert b'housemind_up{service="planner"} 1.0' in text and kind.startswith("text/plain")
        relayed = relay.serve(0, server, host="127.0.0.1")
        here = f"http://127.0.0.1:{relayed.server_port}"
        with urlopen(f"{here}/metrics/planner", timeout=10) as answer:  # Prometheus asks the relay, no token
            assert b"housemind_up" in answer.read()
        for path, code in (("/metrics/web", 502), ("/metrics/mosquitto", 404), ("/token", 404)):
            with pytest.raises(HTTPError) as failed:
                urlopen(f"{here}{path}", timeout=10)
            assert failed.value.code == code, path  # a service down shows as down in Prometheus
        relayed.shutdown()
    finally:
        api.shutdown()
        planner.shutdown()


def test_prometheus_on_the_pc_reads_the_same_jobs_as_on_the_server():
    # the alerts and the dashboard select by job: on the PC the jobs keep the names of the services
    on_server = yaml.safe_load((ROOT / "deploy/monitoring/prometheus.yml").read_text())
    on_pc = yaml.safe_load((ROOT / "deploy/monitoring/prometheus-pc.yml").read_text())
    names = [job["job_name"] for job in on_pc["scrape_configs"]]
    assert names == [job["job_name"] for job in on_server["scrape_configs"]]
    assert all(job["metrics_path"] == f"/metrics/{job['job_name']}" for job in on_pc["scrape_configs"])
    compose = yaml.safe_load((ROOT / "deploy/trainer.compose.yaml").read_text())
    assert compose["services"]["trainer"]["environment"]["HOUSEMIND_METRICS_PORT"] == "9100"
    for name in ("prometheus", "grafana"):  # optional, and only on the PC itself
        assert compose["services"][name]["profiles"] == ["monitoring"]
        assert all(port.startswith("127.0.0.1:") for port in compose["services"][name]["ports"])
    assert compose["services"]["trainer"]["ports"] == ["127.0.0.1:8770:8770"]  # the page of the PC only (HOUSE-151)


def test_the_control_page_sees_the_pc_at_work(db, api, tmp_path):
    # HOUSE-147: a PC that takes the data of a study due is at work on it, until it sends the study back
    from housemind.forecaster.studies import request

    request(db, "consumption", "first study", NOW)
    server = Server(api)
    server.pair(new_code(db, NOW), "studio")
    status = StatusApi(
        SimpleNamespace(database=lambda name: str(tmp_path / "forecaster.sqlite")), ["consumption"], clock=lambda: NOW
    )
    assert status.studies(db)["studying"] == []
    server.data("consumption")
    (at_work,) = status.studies(db)["studying"]
    assert at_work["quantity"] == "consumption" and at_work["horizon"] == "24h" and at_work["started_at"]
    server.data("consumption")  # asking again keeps the first time
    assert status.studies(db)["studying"][0]["started_at"] == at_work["started_at"]


def test_a_study_without_recent_data_is_not_shown_at_work(db, api, tmp_path):
    # HOUSE-150: the PC takes the data, finds too little of it up to today and says so; the control page then shows
    # it waiting for data, not studying, and a PC switched off mid-study stops showing at work after a few hours
    from housemind.forecaster.studies import request

    request(db, "consumption", "first study", NOW)
    server = Server(api)
    server.pair(new_code(db, NOW), "studio")
    study_id = server.due()[0]["id"]
    database = SimpleNamespace(database=lambda name: str(tmp_path / "forecaster.sqlite"))
    status = StatusApi(database, ["consumption"], clock=lambda: NOW)
    server.data("consumption")
    assert len(status.studies(db)["studying"]) == 1
    server.skip_study(study_id)
    found = status.studies(db)
    assert found["studying"] == [] and found["skipped"][0]["quantity"] == "consumption"
    assert [s["id"] for s in found["due"]] == [study_id]  # still due: it is tried again on another night
    server.data("consumption")  # another night: at work again
    assert len(status.studies(db)["studying"]) == 1 and status.studies(db)["skipped"] == []
    later = StatusApi(database, ["consumption"], clock=lambda: NOW + timedelta(hours=4))
    assert later.studies(db)["studying"] == []


def test_the_pc_tells_the_server_when_a_study_has_too_little_data(tmp_path, monkeypatch):
    # HOUSE-150: nothing to study up to today (old data only): the PC says so and goes on, sending nothing
    monkeypatch.setattr("housemind.trainer.__main__.run_study", lambda *args: None)
    server = FakeServer([{"id": 7, "quantity": "consumption", "horizon": "24h", "reason": "first study"}], {})
    assert run_due(server, tmp_path, 1) == 0
    assert server.skipped == [7] and server.sent == []


def test_data_kept_for_more_than_a_night_are_downloaded_again(tmp_path):
    # HOUSE-158: a CSV imported (or the data deleted) on the home server since then makes them stale
    import os

    from housemind.trainer.__main__ import KEEP_DATA_S, study_data

    folder = tmp_path / "studies" / "3"
    folder.mkdir(parents=True)
    (folder / "data.json").write_text('{"n": 1}')
    server = FakeServer([], {"n": 2})
    assert study_data(server, {"id": 3, "quantity": "pv", "horizon": "24h"}, folder) == {"n": 1}
    old = (folder / "data.json").stat().st_mtime - KEEP_DATA_S - 60
    os.utime(folder / "data.json", (old, old))
    assert study_data(server, {"id": 3, "quantity": "pv", "horizon": "24h"}, folder) == {"n": 2}


def test_a_waiting_study_says_which_months_have_no_readings():
    # HOUSE-158: after a CSV import the home server takes the history in two weeks at a time
    from housemind.trainer.__main__ import gaps

    payload = {
        "now": "2026-12-04T09:00:00+00:00",
        "observations": [
            ["2025-12-01T06:00:00+00:00", 1.0],
            ["2026-01-10T06:00:00+00:00", 1.0],
            ["2026-12-03T06:00:00+00:00", None],
            ["2026-12-04T06:00:00+00:00", 1.0],
        ],
    }
    assert gaps(payload).startswith("no readings from Feb 2026 to Nov 2026")
    assert gaps({"now": payload["now"], "observations": []}) == "the home server has no readings yet"


def test_the_pc_waits_while_the_home_server_takes_in_an_imported_history(tmp_path):
    # HOUSE-158: a study, and the replay of the year, on a part of the history would be wrong
    server = FakeServer([{"id": 5, "quantity": "pv", "horizon": "24h", "reason": "first study"}], {"n": 1})
    server.pending = {"days_left": 200, "minutes_left": 75, "percent": 40}
    assert run_due(server, tmp_path, minutes=1) is None and server.downloads == 0
    # the daemon asks again in a few minutes, not the next night (HOUSE-161)
    slept = []
    now = datetime(2026, 3, 1, 20, 0)
    args = SimpleNamespace(minutes=1, trials=1, hours=5, at="01:30")
    daemon(server, tmp_path, args, clock=lambda: now, sleep=slept.append, nights=2)
    assert slept == [600.0]


def test_the_reports_of_an_earlier_installation_leave_the_page(tmp_path):
    # HOUSE-161: the home server installed again knows nothing of them, and its studies get the same numbers
    from housemind.trainer.__main__ import set_aside

    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "1-report-pv-24h.json").write_text("{}")
    (tmp_path / "replay.json").write_text("{}")
    kept = set_aside(tmp_path)
    assert not (tmp_path / "reports").exists() and not (tmp_path / "replay.json").exists()
    assert (kept / "reports" / "1-report-pv-24h.json").exists() and set_aside(tmp_path) is None
