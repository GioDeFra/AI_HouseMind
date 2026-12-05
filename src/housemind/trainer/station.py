"""The page of the PC (HOUSE-151): http://localhost:8770, on the PC itself only.

What the trainer is doing and has done, in the look of HouseMind: whether the home server answers, the studies of
this PC and the weekly retraining of the server, the one-year replay of the first study, the drift reports, the
links to Grafana and Prometheus when they run here, the resources the trainer takes and the last lines of its log
in plain words. "Study now" wakes the trainer instead of waiting for the night; the cores the studies use are
chosen here too (HOUSE-162).

The port is published on 127.0.0.1 only (housemind-pc.yaml). The requests that change something, "study now" and
the cores, must carry a header a page of another site cannot send without the browser asking this server first, and
this server never says yes: no other site can press them.
"""

import json
import logging
import math
import os
import re
import shutil
import threading
import time
from collections import deque
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
PAGES = {
    "/": ("station.html", "text/html; charset=utf-8"),
    "/station.css": ("station.css", "text/css; charset=utf-8"),
    "/station.js": ("station.js", "text/javascript; charset=utf-8"),
}
REPORT = re.compile(r"^\d+-drift-[a-z_]+-(24h|2h)\.html$")
SUMMARY_FOR_S = 30  # the server is asked again at most this often
LINES = 200
PRESS_HEADER = "X-HouseMind-Station"
TAKING_IN = "Waiting for the home server to take in the history"
NAMES = {"consumption": "Consumption", "pv": "Solar", "heat_pump": "Heat pump", "non_controllable": "Other consumption"}
CORES_FILE = "cores.json"
chosen = {"cores": None}  # the cores chosen on the page, read again by every study


def readable(quantity):
    """The name the setup and the pages give a forecast: "Heat pump", not heat_pump (HOUSE-162)."""
    return NAMES.get(quantity, quantity.replace("_", " ").capitalize())


def now_text():
    return datetime.now(UTC).isoformat(timespec="seconds")


def available():
    """The cores the container may use (its CPU quota), at most those of the PC."""
    try:
        quota, period = Path("/sys/fs/cgroup/cpu.max").read_text().split()
        if quota != "max":
            return max(1, min(math.ceil(int(quota) / int(period)), os.cpu_count() or 1))
    except (OSError, ValueError):
        pass
    return os.cpu_count() or 2


def processors():
    """The cores a study uses: those chosen on the page, else half of the PC's, within what the container may use.
    XGBoost with more threads than the container's quota only waits for its turn (HOUSE-160)."""
    limit = available()
    return max(1, min(chosen["cores"] or max(2, (os.cpu_count() or 2) // 2), limit))


def load_cores(state):
    """The choice kept in the state folder, after a restart."""
    try:
        chosen["cores"] = int(json.loads((Path(state) / CORES_FILE).read_text())["cores"])
    except (OSError, ValueError, KeyError, TypeError):
        chosen["cores"] = None


def choose_cores(state, cores):
    """Keep the cores chosen on the page; the next study uses them. ValueError outside 1 and those available."""
    cores = int(cores)
    if not 1 <= cores <= available():
        raise ValueError(f"between 1 and {available()} cores")
    (Path(state) / CORES_FILE).write_text(json.dumps({"cores": cores}))
    chosen["cores"] = cores
    log.info("the studies use %d of the %d cores from now on", cores, available())
    return cores


class Station:
    """What the trainer tells the page: kept in memory, read by the page every few seconds."""

    def __init__(self, server, state, links=None):
        self.server, self.state, self.links = server, Path(state), links or {}
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.lines = deque(maxlen=LINES)
        self.doing = {"what": "Starting", "since": now_text()}
        self.contact = {"ok": None, "at": None, "error": None}
        self.problem = None  # what stops the trainer, in plain words (a code expired, no address)
        self.next_night = None
        self.why_waiting = None  # why the last study found too few data, in plain words (HOUSE-158)
        self.summary, self.summary_at = None, 0.0

    # --- what the trainer tells ---------------------------------------------------------------------------------
    def now_doing(self, what, **details):
        with self.lock:
            self.doing = {"what": what, "since": now_text(), **details}

    def answered(self, ok, error=None):
        with self.lock:
            self.contact = {"ok": ok, "at": now_text(), "error": error}

    def waiting(self, why):
        with self.lock:
            self.why_waiting = why

    def stopped(self, problem):
        with self.lock:
            self.problem = problem

    def sleeping_until(self, wake):
        with self.lock:
            self.next_night = wake.isoformat(timespec="minutes")
            if self.doing.get("what") != TAKING_IN:  # what it waits for is the history, not the night (HOUSE-161)
                self.doing = {"what": "Waiting for the night", "since": now_text()}

    def wait(self, seconds):
        """Sleep until the night or until "study now"; True when woken by the page."""
        woken = self.wake.wait(max(0.0, seconds))
        self.wake.clear()
        return woken

    # --- what the page reads ------------------------------------------------------------------------------------
    def server_summary(self):
        if self.server is None or not self.server.token:
            return None
        if time.monotonic() - self.summary_at > SUMMARY_FOR_S:
            self.summary_at = time.monotonic()
            try:
                self.summary = self.server.summary()
                self.answered(True)
            except (URLError, OSError, ValueError) as e:
                self.answered(False, str(getattr(e, "reason", e)))
        return self.summary

    def reports(self):
        """The studies this PC made: one report each, newest first, with its drift report if kept."""
        folder = self.state / "reports"
        found = []
        for path in sorted(folder.glob("*-report-*.json"), reverse=True) if folder.is_dir() else []:
            try:
                report = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
            study_id, _, name = path.name.partition("-report-")
            drift = f"{study_id}-drift-{name.removesuffix('.json')}.html"
            cv = report.get("cv") or {}
            found.append(
                {
                    "id": study_id,
                    "name": name.removesuffix(".json"),
                    "at": datetime.fromtimestamp(path.stat().st_mtime, UTC).isoformat(timespec="seconds"),
                    "window": report.get("window"),
                    "pinball": (cv.get("model") or {}).get("pinball"),
                    "baseline_pinball": (cv.get("baseline") or {}).get("pinball"),
                    "coverage": (report.get("coverage") or {}).get("calibrated"),
                    "drift": drift if (folder / drift).exists() else None,
                    "drift_verdict": report.get("drift"),  # whether the data changed, in plain words (HOUSE-159)
                }
            )
        return found

    def replay(self):
        path = self.state / "replay.json"
        try:
            return json.loads(path.read_text()) if path.exists() else None
        except (OSError, ValueError):
            return None

    def resources(self):
        """Cores, memory and disk the trainer takes, as the container sees them."""
        found = {"cpus": os.cpu_count(), "cpu_available": available(), "cpu_limit": processors()}  # HOUSE-160, 162
        try:
            found["load"] = round(os.getloadavg()[0], 2)
        except (AttributeError, OSError):
            found["load"] = None
        for name, key in (("memory.current", "memory_used"), ("memory.max", "memory_limit")):
            try:
                value = Path("/sys/fs/cgroup", name).read_text().strip()
                found[key] = None if value == "max" else int(value)
            except (OSError, ValueError):
                found[key] = None
        try:
            disk = shutil.disk_usage(self.state)
            found["disk_free"], found["disk_total"] = disk.free, disk.total
        except OSError:
            found["disk_free"] = found["disk_total"] = None
        return found

    def view(self):
        summary = self.server_summary()
        with self.lock:
            return {
                "now": now_text(),
                "server": self.server.url if self.server else None,
                "paired": bool(self.server and self.server.token),
                "problem": self.problem,
                "contact": dict(self.contact),
                "doing": dict(self.doing),
                "next_night": self.next_night,
                "why_waiting": self.why_waiting,
                "summary": summary,
                "reports": self.reports(),
                "replay": self.replay(),
                "resources": self.resources(),
                "links": self.links,
                "log": list(self.lines),
            }


class LogLines(logging.Handler):
    """The last lines of the trainer's log, for the page."""

    def __init__(self, station):
        super().__init__(logging.INFO)
        self.station = station

    def emit(self, record):
        try:
            self.station.lines.append(
                {
                    "at": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds"),
                    "level": record.levelname.lower(),
                    "text": record.getMessage(),
                }  # fmt: skip
            )
        except Exception:  # noqa: BLE001 - the log must never break the trainer
            self.handleError(record)


def handler_for(station):
    class Handler(BaseHTTPRequestHandler):
        server_version = "HouseMind"
        sys_version = ""

        def log_message(self, fmt, *args):
            log.debug("station %s", self.path)

        def send(self, status, data, kind="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            path = self.path.split("?", 1)[0]
            if path in PAGES:
                name, kind = PAGES[path]
                return self.send(200, (STATIC / name).read_bytes(), kind)
            if path == "/api/state":
                return self.send(200, json.dumps(station.view()).encode())
            name = path.removeprefix("/reports/")
            if path.startswith("/reports/") and REPORT.match(name) and (station.state / "reports" / name).is_file():
                return self.send(200, (station.state / "reports" / name).read_bytes(), "text/html; charset=utf-8")
            return self.send(404, b'{"error": "not found"}')

        def do_POST(self):  # noqa: N802 - name required by BaseHTTPRequestHandler
            if self.path not in ("/api/study-now", "/api/cores") or self.headers.get(PRESS_HEADER) != "1":
                return self.send(403, b'{"error": "not allowed"}')
            if self.path == "/api/cores":
                try:
                    body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                    cores = choose_cores(station.state, body.get("cores"))
                except (ValueError, TypeError, AttributeError) as e:
                    return self.send(400, json.dumps({"error": str(e)}).encode())
                return self.send(200, json.dumps({"cores": cores}).encode())
            station.wake.set()
            log.info("study now: asked on the page of the PC")
            return self.send(202, b'{"woken": true}')

    return Handler


def serve(port, station, host="0.0.0.0"):  # noqa: S104 - inside the container; published on 127.0.0.1 only
    """Start the page in a background thread; return the HTTP server (port 0 picks a free one, for tests)."""
    page = ThreadingHTTPServer((host, port), handler_for(station))
    threading.Thread(target=page.serve_forever, daemon=True).start()
    log.info("the page of this PC is on http://localhost:%d", page.server_port)
    return page
