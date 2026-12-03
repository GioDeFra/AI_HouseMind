"""The small HTTP API a paired PC uses to train (D-54). Only on the home network, only with a token.

    POST /pair              {"code", "name"}                       -> {"token"}
    GET  /study                                                    -> the studies due (HOUSE-93)
    GET  /data?quantity=q&horizon=h                                -> observations and weather forecasts
    POST /study             {"id", "model", "report", "reference", "settings", "drift_html"}
    POST /hyperparameters   {"quantity", "params", "pinball", "trials"}
    GET  /metrics/<service>                                        -> the Prometheus metrics of that service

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
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen

from housemind.common.store import BUSY_S
from housemind.common import metrics
from housemind.common.times import utc_text
from housemind.common.times import utc_text as text
from housemind.forecaster.data import Home, exceptional, presence_declared, presence_periods, since_change
from housemind.forecaster.model import clean_params
from housemind.forecaster.pairing import known_token, pair
from housemind.forecaster.studies import accept, due

log = logging.getLogger(__name__)
QUANTITIES = {"consumption", "pv", "non_controllable", "heat_pump"}
HORIZONS = {"24h", "2h"}
MAX_BODY = 64 * 1024
MAX_STUDY_BODY = 64 * 1024 * 1024  # a model of a few hundred trees per group of leads
MAX_REPORT = 24 * 1024 * 1024  # an Evidently report carries its own scripts
METRICS_TIMEOUT_S = 5


def report_path(report_dir, quantity, horizon):
    return Path(report_dir) / f"drift-{quantity}-{horizon}.html"


def connect(path):
    db = sqlite3.connect(path, timeout=BUSY_S)
    db.row_factory = sqlite3.Row
    return db


def series(db, quantity, horizon):
    """[[start, value], ...] of a quantity: hourly, or every 15 minutes for the 2-hour models."""
    name = "observations" if horizon == "24h" else "observations_fine"
    query = f"SELECT start, kw FROM {name} WHERE quantity = ? ORDER BY start"  # noqa: S608 - one of two names
    return [[r["start"], r["kw"]] for r in db.execute(query, (quantity,))]


def handler_for(db_path, home, clock, model_dir=None, report_dir=None, metrics_urls=None, opener=urlopen):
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
                    body = self.body(MAX_STUDY_BODY if path == "/study" else MAX_BODY)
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
                if url.path not in ("/data", "/study") and service is None:
                    return self.reply(404)
                if not self.token_ok(db):
                    return self.reply(401, {"error": "not paired"})
                if service is not None:
                    return self.metrics(service)
                if url.path == "/study":
                    return self.reply(200, {"due": due(db)})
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
                observations = series(db, quantity, horizon)
                weather = [
                    [
                        r["valid_at"],
                        r["issued_at"],
                        r["irradiance_w_m2"],
                        r["temperature_c"],
                        r["cloud_cover"],
                        r["archive"],
                    ]
                    for r in db.execute("SELECT * FROM weather ORDER BY issued_at")
                ]
                return self.reply(
                    200,
                    {
                        "quantity": quantity,
                        "horizon": horizon,
                        "timezone": str(home.tz),
                        "latitude": home.latitude,
                        "longitude": home.longitude,
                        "holidays": home.country,
                        "now": utc_text(clock()),
                        "observations": observations,
                        "weather": weather,
                        "extra": {
                            **{role: series(db, role, horizon) for role in home.indoor},
                            # every extra sensor of the home: the study decides which help (HOUSE-109)
                            **{f"extra:{name}": series(db, f"extra:{name}", horizon) for name in home.extras},
                        },
                        "since_change": text(changed) if (changed := since_change(db, quantity)) else None,
                        "excluded": [[text(a), text(b)] for a, b in exceptional(db, quantity)],
                        # the periods the home was empty, when the people chose a source of it (HOUSE-104)
                        "presence": [[text(a), text(b)] for a, b in presence_periods(db)]
                        if presence_declared(db)
                        else None,
                    },
                )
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
):
    """Start the API in a background thread; return the server (port 0 picks a free one, for tests).

    ``home`` is the home configuration (or a bare time zone): the study needs its clock, place and holidays.
    """
    model_dir = model_dir or str(db_path) + "-models"
    handler = handler_for(str(db_path), Home.of(home), clock, model_dir, report_dir, metrics_urls)
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
