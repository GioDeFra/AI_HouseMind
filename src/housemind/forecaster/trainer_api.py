"""The small HTTP API a paired PC uses to train (D-54). Only on the home network, only with a token.

    POST /pair              {"code", "name"}                       -> {"token"}
    GET  /data?quantity=q                                          -> observations and weather forecasts
    POST /hyperparameters   {"quantity", "params", "pinball", "trials"}

The data never leave the home network: the PC is in the same home. What comes back is checked: only known
hyperparameters, inside their bounds (model.clean_params), and they are only a candidate the next training
tries against the fixed ones.
"""

import json
import logging
import sqlite3
import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from housemind.common import metrics
from housemind.common.times import utc_text
from housemind.forecaster.model import clean_params
from housemind.forecaster.pairing import known_token, pair

log = logging.getLogger(__name__)
QUANTITIES = {"consumption", "pv", "non_controllable"}
MAX_BODY = 64 * 1024


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    return db


def handler_for(db_path, timezone, clock):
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

        def body(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ValueError("body too large")
            return json.loads(self.rfile.read(length) or b"{}")

        def token_ok(self, db):
            auth = self.headers.get("Authorization", "")
            return auth.startswith("Bearer ") and known_token(db, auth[7:], clock())

        def do_POST(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            db = connect(db_path)
            try:
                path = urlparse(self.path).path
                try:
                    body = self.body()
                except (ValueError, json.JSONDecodeError):
                    return self.reply(400, {"error": "bad request"})
                if path == "/pair":
                    token = pair(db, body.get("code", ""), body.get("name", "pc"), clock())
                    return self.reply(200, {"token": token}) if token else self.reply(403, {"error": "wrong code"})
                if not self.token_ok(db):
                    return self.reply(401, {"error": "not paired"})
                if path == "/hyperparameters":
                    return self.hyperparameters(db, body)
                return self.reply(404)
            finally:
                db.close()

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

        def do_GET(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            db = connect(db_path)
            try:
                url = urlparse(self.path)
                if url.path != "/data":
                    return self.reply(404)
                if not self.token_ok(db):
                    return self.reply(401, {"error": "not paired"})
                quantity = parse_qs(url.query).get("quantity", [""])[0]
                if quantity not in QUANTITIES:
                    return self.reply(400, {"error": "unknown quantity"})
                observations = [
                    [r["start"], r["kw"]]
                    for r in db.execute(
                        "SELECT start, kw FROM observations WHERE quantity = ? ORDER BY start", (quantity,)
                    )
                ]
                weather = [
                    [r["valid_at"], r["issued_at"], r["irradiance_w_m2"], r["temperature_c"], r["cloud_cover"]]
                    for r in db.execute("SELECT * FROM weather ORDER BY issued_at")
                ]
                return self.reply(
                    200,
                    {
                        "quantity": quantity,
                        "timezone": timezone,
                        "now": utc_text(clock()),
                        "observations": observations,
                        "weather": weather,
                    },
                )
            finally:
                db.close()

    return Handler


def serve(port, db_path, timezone, clock=lambda: datetime.now(UTC), host="0.0.0.0"):  # noqa: S104 - home network
    """Start the API in a background thread; return the server (port 0 picks a free one, for tests)."""
    server = ThreadingHTTPServer((host, port), handler_for(str(db_path), timezone, clock))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
