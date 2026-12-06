"""The small HTTP API a paired PC uses to train (D-54). Only on the home network, only with a token.

    POST /pair              {"code", "name"}                       -> {"token"}
    GET  /study                                                    -> the studies due (HOUSE-93)
    GET  /data?quantity=q&horizon=h                                -> observations and weather forecasts
    POST /study             {"id", "model", "report", "reference", "settings", "drift_html"}
    POST /hyperparameters   {"quantity", "params", "pinball", "trials"}
    GET  /metrics/<service>                                        -> the Prometheus metrics of that service
    POST /study/skipped     {"id"}                                 -> too little recent data for a study (HOUSE-150)
    GET  /summary                                                  -> what the PC's own page shows (HOUSE-151)
    GET  /replay                                                   -> the data of the one-year replay (HOUSE-151)
    POST /replay            {"report"}                             -> the replay's result, for the control page

The metrics (HOUSE-142) are read from each service on 127.0.0.1 and passed on as they are, so Prometheus and
Grafana run on the PC with the history of the home, while the decisions stay on the server.

The data never leave the home's machines: the PC is in the same home, or the user's own machine reached
through Tailscale (D-54). What comes back is checked: a model must read exactly the inputs this home has, and
enters only as challenger; hyperparameters are kept inside their bounds (model.clean_params). The drift report
of the study (Evidently, D-56) is kept beside the models, only the last one of each forecast, for the control page.
"""

import json
import logging
import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

from housemind.common.store import BUSY_S
from housemind.common import metrics
from housemind.common.times import utc_text
from housemind.common.times import utc_text as text
from housemind.forecaster.data import (
    Home,
    device_quantity,
    exceptional,
    presence_declared,
    presence_periods,
    since_change,
)
from housemind.forecaster.model import champion, clean_params
from housemind.forecaster.monitor import (
    BASELINE,
    CHALLENGE_DAYS,
    RETRAIN_EVERY,
    active_source,
    challenger,
    model_source,
)
from housemind.forecaster.pairing import known_token, pair
from housemind.forecaster.studies import accept, due, settings_of

log = logging.getLogger(__name__)
REPLAY_DEVICES = {"ev_charger", "shiftable_cycle"}  # the devices the replay moves (HOUSE-151)
MAX_REPLAY_REPORT = 1024 * 1024
QUANTITIES = {"consumption", "pv", "non_controllable", "heat_pump"}
HORIZONS = {"24h", "2h"}
MAX_BODY = 64 * 1024
MAX_STUDY_BODY = 64 * 1024 * 1024  # a model of a few hundred trees per group of leads
MAX_REPORT = 24 * 1024 * 1024  # an Evidently report carries its own scripts
METRICS_TIMEOUT_S = 5


def report_path(report_dir, quantity, horizon):
    return Path(report_dir) / f"drift-{quantity}-{horizon}.html"


def weather_rows(db):
    """Every weather forecast with the hour it was issued: the models read only what was issued before (T3)."""
    return [
        [r["valid_at"], r["issued_at"], r["irradiance_w_m2"], r["temperature_c"], r["cloud_cover"], r["archive"]]
        for r in db.execute("SELECT * FROM weather ORDER BY issued_at")
    ]


def data_payload(db, home, quantity, horizon, now, weather=None, extras=True):
    """The data of a study of ``quantity``, as the PC reads them; ``extras`` false leaves out the indoor and extra
    sensors and the presence, as the replay does."""
    return {
        "quantity": quantity,
        "horizon": horizon,
        "timezone": str(home.tz),
        "latitude": home.latitude,
        "longitude": home.longitude,
        "holidays": home.country,
        "now": utc_text(now),
        "observations": series(db, quantity, horizon),
        "weather": [] if not home.weather else weather if weather is not None else weather_rows(db),
        "use_weather": home.weather,  # off on the control page: the study reads no weather either (HOUSE-157)
        "extra": {
            **{role: series(db, role, horizon) for role in home.indoor},
            # every extra sensor of the home: the study decides which help (HOUSE-109)
            **{f"extra:{name}": series(db, f"extra:{name}", horizon) for name in home.extras},
        }
        if extras
        else {},
        "since_change": text(changed) if (changed := since_change(db, quantity)) else None,
        "excluded": [[text(a), text(b)] for a, b in exceptional(db, quantity)],
        # the periods the home was empty, when the people chose a source of it (HOUSE-104)
        "presence": [[text(a), text(b)] for a, b in presence_periods(db)] if extras and presence_declared(db) else None,
    }


TRIED_KWH = (1.0, 100.0)  # the battery tried in the replay: a home battery, from 1 to 100 kWh
TRIED_KW = (0.5, 50.0)


def tried_battery(db):
    """{"capacity_kwh", "power_kw"} of the battery tried in the replay only (HOUSE-151), or None."""
    row = db.execute("SELECT capacity_kwh, power_kw FROM replay_battery WHERE id = 1").fetchone()
    return {"capacity_kwh": row[0], "power_kw": row[1]} if row else None


def try_battery(db, capacity_kwh, power_kw, now):
    """Keep the battery to try in the replay, or none with ``capacity_kwh`` None; ValueError when out of range."""
    with db:
        if capacity_kwh is None:
            db.execute("DELETE FROM replay_battery")
            return None
        capacity_kwh, power_kw = float(capacity_kwh), float(power_kw)
        if not (TRIED_KWH[0] <= capacity_kwh <= TRIED_KWH[1] and TRIED_KW[0] <= power_kw <= TRIED_KW[1]):
            raise ValueError("a home battery: 1 to 100 kWh, 0.5 to 50 kW")
        db.execute(
            "INSERT OR REPLACE INTO replay_battery (id, capacity_kwh, power_kw, changed_at) VALUES (1, ?, ?, ?)",
            (capacity_kwh, power_kw, utc_text(now)),
        )
    return tried_battery(db)


def replay_payload(db, home, config, rules, now):
    """The data of the one-year replay (HOUSE-151): consumption and solar production with the weather forecasts,
    the own power of the devices the plan moves, the devices, the contract and the rules. No presence, no
    annotations of the family beyond the exceptional days: the replay is the conservative estimate."""
    weather = weather_rows(db) if home.weather else []
    has_pv = db.execute("SELECT 1 FROM observations WHERE quantity = 'pv' LIMIT 1").fetchone() is not None
    devices = [d for d in config.devices if str(d.kind) in REPLAY_DEVICES] if config is not None else []
    return {
        "now": utc_text(now),
        "consumption": data_payload(db, home, "consumption", "24h", now, weather, extras=False),
        "pv": data_payload(db, home, "pv", "24h", now, weather, extras=False) if has_pv else None,
        "devices": {d.id: series(db, device_quantity(d.id), "24h") for d in devices},
        "config": config.model_dump(mode="json", by_alias=True, exclude_none=True) if config is not None else None,
        "rules": rules,
        "tried_battery": tried_battery(db),  # played as well, only in the replay (HOUSE-151)
        "home_models": {q: m for q in ("consumption", "pv") if (m := home_model(db, q))},
    }


def home_model(db, quantity):
    """When the first model studied on the home entered service, and the settings of the last study: the replay
    plays the weeks after it with them (HOUSE-168). None while the forecast is on the default settings."""
    current = champion(db, quantity)
    settings = settings_of(db, quantity)
    if current is None or current["params_from"] == "fixed" or not settings:
        return None
    first = db.execute(
        "SELECT MIN(promoted_at) FROM models WHERE quantity = ? AND horizon = '24h' AND params_from != 'fixed'",
        (quantity,),
    ).fetchone()[0]
    if first is None:
        return None
    keep = ("params", "trees", "window_days")
    return {"since": first, **{k: settings.get(k) for k in keep}}


def summary(db, now):
    """What the PC's own page shows (HOUSE-151): the studies, and for each forecast the model in use, when the home
    server trained it and when it trains it again, and how it did in the last week against the base rule."""
    quantities = [r[0] for r in db.execute("SELECT DISTINCT quantity FROM observations") if r[0] in QUANTITIES]
    found = []
    for quantity in sorted(quantities):
        best, trial = champion(db, quantity), challenger(db, quantity)
        days = db.execute(
            "SELECT source, AVG(pinball) FROM evaluations WHERE quantity = ? AND day >= ? GROUP BY source",
            (quantity, (now - timedelta(days=7)).date().isoformat()),
        ).fetchall()
        scores = {r[0]: r[1] for r in days}
        found.append(
            {
                "quantity": quantity,
                "in_use": active_source(db, quantity),
                "trained_at": best["trained_at"] if best is not None else None,
                "next_training": text(datetime.fromisoformat(best["trained_at"]) + RETRAIN_EVERY) if best else None,
                "pinball": scores.get(model_source(best)) if best is not None else None,
                "baseline_pinball": scores.get(BASELINE),
                # a model of a study in shadow against the one in use, until it beats it or its week ends (HOUSE-162)
                "trial_until": text(datetime.fromisoformat(trial["trained_at"]) + timedelta(days=CHALLENGE_DAYS))
                if trial is not None
                else None,
            }
        )
    studies = [
        dict(r)
        for r in db.execute(
            "SELECT id, quantity, horizon, reason, status, requested_at, started_at, skipped_at, finished_at"
            " FROM studies ORDER BY id DESC LIMIT 20"
        )
    ]
    replay = db.execute("SELECT received_at, report FROM replays ORDER BY id DESC LIMIT 1").fetchone()
    return {
        "now": utc_text(now),
        "forecasts": found,
        "studies": studies,
        "replay": {"received_at": replay["received_at"], **json.loads(replay["report"])} if replay else None,
        "tried_battery": tried_battery(db),  # the PC plays the year again when it changes
    }


def connect(path):
    db = sqlite3.connect(path, timeout=BUSY_S)
    db.row_factory = sqlite3.Row
    return db


def series(db, quantity, horizon):
    """[[start, value], ...] of a quantity: hourly, or every 15 minutes for the 2-hour models."""
    name = "observations" if horizon == "24h" else "observations_fine"
    query = f"SELECT start, kw FROM {name} WHERE quantity = ? ORDER BY start"  # noqa: S608 - one of two names
    return [[r["start"], r["kw"]] for r in db.execute(query, (quantity,))]


def taking_in_of(event):
    """The import still on its way, as the page of the PC shows it; None when the history is all in (HOUSE-158)."""
    if event is None or event.days_left <= 0:
        return None
    return {"days_left": event.days_left, "minutes_left": event.minutes_left, "percent": event.percent}


def handler_for(  # noqa: PLR0913 - the parts of the forecaster the API reads
    db_path,
    home,
    clock,
    model_dir=None,
    report_dir=None,
    metrics_urls=None,
    opener=urlopen,
    config=None,
    rules=None,
    progress=None,
):
    class Handler(BaseHTTPRequestHandler):
        server_version = "HouseMind"
        sys_version = ""

        def log_message(self, fmt, *args):  # the default handler prints the token-bearing request line
            log.debug("trainer API %s %s", self.command, urlparse(self.path).path)

        def reply(self, status, body=None):
            data = json.dumps(body or {}).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            metrics.TRAINER_REQUESTS.labels(urlparse(self.path).path, str(status)).inc()

        def body(self, limit=MAX_BODY):
            length = int(self.headers.get("Content-Length") or 0)
            if length > limit:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(length) or b"{}")

        def token_ok(self, db):
            auth = self.headers.get("Authorization", "")
            return auth.startswith("Bearer ") and known_token(db, auth[7:], clock())

        def do_POST(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            db = connect(db_path)
            try:
                path = urlparse(self.path).path
                if path != "/pair" and not self.token_ok(db):
                    return self.reply(401, {"error": "not paired"})
                try:
                    body = self.body(
                        MAX_STUDY_BODY if path == "/study" else MAX_REPLAY_REPORT if path == "/replay" else MAX_BODY
                    )
                except (ValueError, json.JSONDecodeError):
                    return self.reply(400, {"error": "bad request"})
                if path == "/pair":
                    token = pair(db, body.get("code", ""), body.get("name", "pc"), clock())
                    return self.reply(200, {"token": token}) if token else self.reply(403, {"error": "wrong code"})
                if path == "/hyperparameters":
                    return self.hyperparameters(db, body)
                if path == "/study":
                    return self.study(db, body)
                if path == "/study/skipped":
                    return self.skipped(db, body)
                if path == "/replay":
                    return self.replayed(db, body)
                return self.reply(404)
            finally:
                db.close()

        def study(self, db, body):
            try:
                model_id = accept(db, body, replace(home, presence=presence_declared(db)), model_dir, clock())
            except (KeyError, TypeError, ValueError) as e:
                log.warning("a study was refused: %s", e)
                return self.reply(400, {"error": str(e)})
            log.info("study %s received from a home PC: version %s enters as challenger", body.get("id"), model_id)
            html = body.get("drift_html")
            if report_dir and isinstance(html, str) and html and len(html) <= MAX_REPORT:
                study = db.execute("SELECT quantity, horizon FROM studies WHERE id = ?", (int(body["id"]),)).fetchone()
                path = report_path(report_dir, study["quantity"], study["horizon"])
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(html)
            return self.reply(202, {"accepted": True, "model": model_id})

        def skipped(self, db, body):
            """The PC found too little recent data for a study (HOUSE-150): no longer at work on it, it tries again
            on another night."""
            try:
                study_id = int(body["id"])
            except (KeyError, TypeError, ValueError):
                return self.reply(400, {"error": "bad request"})
            with db:
                db.execute(
                    "UPDATE studies SET started_at = NULL, skipped_at = ? WHERE id = ? AND status = 'due'",
                    (utc_text(clock()), study_id),
                )
            log.info("study %s: not enough recent data on the home server, the PC tries again later", study_id)
            return self.reply(200, {"skipped": True})

        def replayed(self, db, body):
            """The result of the one-year replay (HOUSE-151): only its figures, kept for the control page."""
            report = body.get("report")
            figures = report.get("conservative") if isinstance(report, dict) else None
            if not isinstance(figures, dict) or not isinstance(figures.get("with_eur"), (int, float)):
                return self.reply(400, {"error": "bad request"})
            with db:
                db.execute(
                    "INSERT INTO replays (received_at, report) VALUES (?, ?)", (utc_text(clock()), json.dumps(report))
                )
            log.info("one-year replay received from a home PC")
            return self.reply(202, {"accepted": True})

        def hyperparameters(self, db, body):
            quantity = body.get("quantity")
            try:
                if quantity not in QUANTITIES:
                    raise ValueError("unknown quantity")
                params, rounds = clean_params(body.get("params") or {})
                pinball, trials = float(body["pinball"]), int(body["trials"])
            except (KeyError, TypeError, ValueError) as e:
                return self.reply(400, {"error": str(e)})
            kept = {
                k: params[k]
                for k in (
                    "learning_rate",
                    "max_depth",
                    "min_child_weight",
                    "subsample",
                    "colsample_bytree",
                    "reg_lambda",
                )
                if k in params
            }
            with db:
                db.execute(
                    "INSERT INTO hyperparameters (quantity, params, pinball, trials, received_at) VALUES (?, ?, ?, ?, ?)",
                    (quantity, json.dumps({**kept, "rounds": rounds}), pinball, trials, utc_text(clock())),
                )
            log.info("hyperparameters for %s received from a home PC (%d trials)", quantity, trials)
            return self.reply(202, {"accepted": True})

        def metrics(self, service):
            """The metrics of one service, as it exposes them; 502 when it does not answer, so Prometheus sees it down."""
            if service not in (metrics_urls or {}):
                return self.reply(404)
            try:
                with opener(metrics_urls[service], timeout=METRICS_TIMEOUT_S) as answer:
                    data, kind = answer.read(), answer.headers.get("Content-Type", "text/plain")
            except (URLError, OSError):
                return self.reply(502, {"error": f"{service} does not answer"})
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            metrics.TRAINER_REQUESTS.labels(f"/metrics/{service}", "200").inc()

        def do_GET(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            db = connect(db_path)
            try:
                url = urlparse(self.path)
                service = url.path.removeprefix("/metrics/") if url.path.startswith("/metrics/") else None
                if url.path not in ("/data", "/study", "/summary", "/replay") and service is None:
                    return self.reply(404)
                if not self.token_ok(db):
                    return self.reply(401, {"error": "not paired"})
                if service is not None:
                    return self.metrics(service)
                if url.path == "/study":
                    return self.reply(200, {"due": due(db)})
                if url.path == "/summary":
                    return self.reply(200, {**summary(db, clock()), "taking_in": progress() if progress else None})
                if url.path == "/replay":
                    return self.reply(200, replay_payload(db, home, config, rules() if rules else None, clock()))
                query = parse_qs(url.query)
                quantity = query.get("quantity", [""])[0]
                horizon = query.get("horizon", ["24h"])[0]
                if quantity not in QUANTITIES or horizon not in HORIZONS:
                    return self.reply(400, {"error": "unknown quantity"})
                with db:  # the PC takes the data of a study due: it is at work on it (HOUSE-147)
                    db.execute(
                        "UPDATE studies SET started_at = ?, skipped_at = NULL"
                        " WHERE status = 'due' AND quantity = ? AND horizon = ? AND started_at IS NULL",
                        (utc_text(clock()), quantity, horizon),
                    )
                return self.reply(200, data_payload(db, home, quantity, horizon, clock()))
            finally:
                db.close()

    return Handler


def serve(  # noqa: PLR0913 - the parts of the forecaster the API reads
    port,
    db_path,
    home,
    clock=lambda: datetime.now(UTC),
    host="0.0.0.0",  # noqa: S104 - home network
    model_dir=None,
    report_dir=None,
    metrics_urls=None,
    rules=None,
    progress=None,
):
    """Start the API in a background thread; return the server (port 0 picks a free one, for tests).

    ``home`` is the home configuration (or a bare time zone): the study needs its clock, place and holidays, the
    replay its devices and contract. ``rules`` gives the rules of the home as the pages last sent them, or None.
    """
    model_dir = model_dir or str(db_path) + "-models"
    config = home if hasattr(home, "devices") else None
    handler = handler_for(
        str(db_path),
        Home.of(home),
        clock,
        model_dir,
        report_dir,
        metrics_urls,
        config=config,
        rules=rules,
        progress=progress,
    )
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
