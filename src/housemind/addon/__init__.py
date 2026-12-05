"""The Home Assistant add-on: Mosquitto and the five services in one container (HOUSE-124).

The Supervisor starts the container with the add-on's options in ``/data/options.json`` and its own token in
``SUPERVISOR_TOKEN``, so no long-lived token is needed. This launcher, the container's only command, creates the
MQTT users and the key of the internal API the first time, starts the broker on 127.0.0.1 and then each service as
its own process and user, with everything it keeps under ``/data``. A service that stops is started again: after a
new setup each service stops on purpose (``Service.config_changed``), after a crash it waits a little longer each
time. SIGTERM from the Supervisor stops them all.

Only the connector gets the Supervisor's token: it is the one service that talks to Home Assistant (D-28). The
internal APIs listen on 127.0.0.1; the pages listen on the Ingress port, where only the Supervisor's proxy is
answered (``web.server``).

Started with ``python -m housemind.addon`` (``__main__.py``); the parts below are the ones the tests check.
"""

import json
import logging
import os
import secrets
import subprocess
import sys
from pathlib import Path

from housemind.common.settings import SERVICES

log = logging.getLogger("housemind.addon")
DATA = Path("/data")
USER = "housemind"
WEB_PORT = 8099  # ingress_port in housemind/config.yaml
API_PORTS = {"connector": 8081, "forecaster": 8082, "planner": 8083, "assistant": 8084}
TRAINER_PORT = 8765  # the add-on's one port on the home network, for a PC that trains (D-54)
METRICS_PORTS = {"connector": 9101, "forecaster": 9102, "planner": 9103, "assistant": 9104, "web": 9105}
MQTT_PORT = 1883
RESTART_S, MAX_RESTART_S = 2, 300
OPTIONS = {"log_level": "info", "notify_service": "notify.notify", "trainer": False, "history_days": 365}


def read_options(path):
    """The add-on's options, with the defaults of config.yaml for any that is missing."""
    found = json.loads(Path(path).read_text()) if Path(path).exists() else {}
    return {**OPTIONS, **{k: v for k, v in found.items() if k in OPTIONS}}


def ensure_secrets(folder, uid=None):
    """One MQTT password per service and the key of the internal API, created once and kept across upgrades."""
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in (*SERVICES, "api"):
        path = folder / name
        if not path.exists() or not path.read_text().strip():
            path.write_text(secrets.token_hex(32))
        path.chmod(0o400)
        if uid is not None:
            os.chown(path, uid, -1)
    if uid is not None:
        os.chown(folder, uid, -1)
    return {name: (folder / name).read_text().strip() for name in SERVICES}


def mosquitto_config(data, acl):
    """The broker of the add-on: on 127.0.0.1 only, a user per service, the topics of deploy/mosquitto/acl."""
    return "\n".join(
        [
            f"listener {MQTT_PORT} 127.0.0.1",
            "allow_anonymous false",
            f"password_file {data / 'mosquitto' / 'passwd'}",
            f"acl_file {acl}",
            "persistence true",
            f"persistence_location {data / 'mosquitto'}/",
            "log_dest stdout",
            "",
        ]
    )


def service_env(name, options, base, data=DATA):
    """Environment of one service: the parts it needs and nothing else; the token goes to the connector only."""
    env = {k: v for k, v in base.items() if k in ("PATH", "LANG", "TZ")}
    env |= {
        "HOUSE_CONFIG": str(data / "home.yaml"),
        "HOUSEMIND_DATA": str(data),
        "MQTT_HOST": "127.0.0.1",
        "MQTT_PORT": str(MQTT_PORT),
        "MQTT_SECRETS": str(data / "secrets"),
        "LOG_LEVEL": str(options["log_level"]).upper(),
        "API_HOST": "127.0.0.1",  # the metrics too: only inside the container
        "METRICS_PORT": str(METRICS_PORTS[name]),
        "PYTHONUNBUFFERED": "1",
    }
    if name in API_PORTS:
        env["API_PORT"] = str(API_PORTS[name])
    if name == "web":
        env["WEB_PORT"] = str(WEB_PORT)
        if base.get("HOSTNAME"):  # the Supervisor names the container after the slug, with dashes
            env["ADDON_SLUG"] = base["HOSTNAME"].replace("-", "_")
    env |= {f"{s.upper()}_API": f"http://127.0.0.1:{port}" for s, port in API_PORTS.items() if s != name}
    if name == "connector":
        env["NOTIFY_SERVICE"] = str(options["notify_service"])
        env["HISTORY_DAYS"] = str(options["history_days"])
        if base.get("SUPERVISOR_TOKEN"):
            env["SUPERVISOR_TOKEN"] = base["SUPERVISOR_TOKEN"]
    if name in ("forecaster", "web") and options["trainer"]:  # the web service only tells the pages it is on
        env["TRAINER_PORT"] = str(TRAINER_PORT)
    if name == "forecaster" and options["trainer"]:  # passed on to the paired PC, behind its token (HOUSE-142)
        env |= {f"{s.upper()}_METRICS": f"http://127.0.0.1:{port}/metrics" for s, port in METRICS_PORTS.items()}
    return env


class Process:
    """One program the add-on keeps running."""

    def __init__(self, name, command, env, user=None, start=subprocess.Popen):
        self.name, self.command, self.env, self.user = name, command, env, user
        self.start = start
        self.child = None
        self.failures = 0
        self.due = 0.0

    def launch(self, now):
        self.child = self.start(self.command, env=self.env, user=self.user)
        self.started = now
        log.info("%s started", self.name)

    def check(self, now):
        """Start the program again when it has stopped, after a pause that grows with each crash."""
        if self.child is None:
            if now >= self.due:
                self.launch(now)
            return
        code = self.child.poll()
        if code is None:
            if now - self.started > MAX_RESTART_S:
                self.failures = 0  # it has been running for a while: the next crash starts from a short pause
            return
        self.child = None
        if code == 0:  # stopped on purpose, after a new setup
            self.failures, self.due = 0, now
            log.info("%s stopped: starting it again", self.name)
            return self.launch(now)
        self.failures += 1
        wait = min(RESTART_S * 2 ** (self.failures - 1), MAX_RESTART_S)
        self.due = now + wait
        log.warning("%s exited with code %s: starting it again in %d s", self.name, code, wait)

    def stop(self):
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()

    def wait(self, timeout):
        if self.child is not None:
            try:
                self.child.wait(timeout)
            except subprocess.TimeoutExpired:
                self.child.kill()


def processes(options, base, data=DATA, user=USER, start=subprocess.Popen):
    broker = ["/usr/sbin/mosquitto", "-c", str(data / "mosquitto.conf")]
    found = [Process("mosquitto", broker, {"PATH": base.get("PATH", "/usr/bin:/bin")}, start=start)]
    for name in SERVICES:
        command = [sys.executable, "-m", f"housemind.{name}"]
        found.append(Process(name, command, service_env(name, options, base, data), user=user, start=start))
    return found
