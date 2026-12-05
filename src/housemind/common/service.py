"""The loop every service runs: load settings and home configuration, open its store, join the bus, work.

Each service passes its own schema and, if it has one, a periodic job. While running it publishes its health on
``housemind/health/<service>`` so the web service can show it in Home Assistant (RNF-11).

Before the first setup there is no home file: the services wait for it, while the web service runs the setup
and the connector shows it what Home Assistant has. When the setup saves a new version, each service stops
and is started again by the add-on (or by Docker Compose) with the new file.
"""

import logging
import os
import queue
import signal
import threading
import time
from pathlib import Path

from paho.mqtt.client import topic_matches_sub

from housemind.common import metrics
from housemind.common.bus import Bus
from housemind.common.config import ConfigError, load_config
from housemind.common.events import Health, health_topic, now
from housemind.common.settings import Settings
from housemind.common.store import open_store

log = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 1_000_000  # a week of hourly series is about 20 kB; anything far larger is refused
WAIT_FOR_SETUP_S = 10


class Redact(logging.Filter):
    """Hides secrets (tokens, passwords, API keys) in every log line, wherever they come from."""

    def __init__(self, secrets):
        super().__init__()
        self.secrets = []
        for secret in secrets:
            self.add(secret)

    def add(self, secret):
        """Hide one more secret from now on, such as the LLM key saved from the setup."""
        if secret and len(secret) >= 8 and secret not in self.secrets:
            self.secrets.append(secret)

    def hide(self, text):
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text

    def filter(self, record):
        message = record.getMessage()
        hidden = self.hide(message)
        if hidden != message:
            record.msg, record.args = hidden, None
        return True


def config_stamp(path):
    try:
        return Path(path).stat().st_mtime_ns
    except FileNotFoundError:
        return None


class Service:
    def __init__(self, name, migrations, settings=None, wait_for_setup=True, restart_on_change=True):
        self.name = name
        self.settings = settings or Settings.from_env()
        logging.basicConfig(level=self.settings.log_level, format=f"%(asctime)s {name} %(levelname)s %(message)s")
        password = self.settings.mqtt_password(name)
        self.redact = Redact([self.settings.ha_token, password, os.environ.get("LLM_API_KEY")])
        for handler in logging.getLogger().handlers:
            handler.addFilter(self.redact)
        self.restart_on_change = restart_on_change
        self.stopping = threading.Event()
        self.config = self.wait_for_config() if wait_for_setup else self.read_config()
        self.config_stamp = config_stamp(self.settings.house_config)
        self.db = open_store(self.settings.database(name), migrations)
        self.bus = Bus(name, self.settings.mqtt_host, self.settings.mqtt_port, password)
        self.last_work_at = None
        self.activity = None  # what it is doing now, told to the control page with its health (HOUSE-149)
        # messages arrive on the MQTT thread; they are queued and handled on the service's own thread, the
        # only one that touches the database
        self.inbox = queue.Queue()
        self.handlers = {}

    def read_config(self):
        """The home file, or None while the setup has not written it yet."""
        try:
            return load_config(self.settings.house_config)
        except ConfigError:
            if Path(self.settings.house_config).exists():
                raise
            return None

    def wait_for_config(self):
        while (config := self.read_config()) is None:
            log.info("waiting for the setup to write %s", self.settings.house_config)
            if self.stopping.wait(WAIT_FOR_SETUP_S):
                raise SystemExit(0)
        return config

    def config_changed(self):
        """True when the setup has saved a new home file: the service then stops and is started again."""
        return self.restart_on_change and config_stamp(self.settings.house_config) != self.config_stamp

    def serve_api(self, api):
        """Offer ``api`` to the web service if a port is set (D-47); return the server or None."""
        if not self.settings.api_port:
            return None
        return api.serve(self.settings.api_port, self.settings.api_host)

    def on(self, topic, event_type, handler):
        """Call ``handler(service, event)`` for every ``event_type`` published on ``topic``."""
        self.handlers[topic] = (event_type, handler)
        self.bus.subscribe(topic, self.receive)

    def receive(self, topic, payload):
        """Called on the MQTT thread: only checks the size and queues the message."""
        if len(payload) > MAX_MESSAGE_BYTES:
            log.warning("dropped a message of %d bytes on %s", len(payload), topic)
            metrics.EVENTS.labels(self.name, topic, "too_large").inc()
            return
        self.inbox.put((topic, payload))

    def handle(self, topic, payload):
        pattern = next(p for p in self.handlers if topic_matches_sub(p, topic))
        event_type, handler = self.handlers[pattern]
        handler(self, event_type.from_json(payload))

    def health(self, status, error=None):
        error = self.redact.hide(error) if error else error
        event = Health(
            source=self.name, status=status, last_work_at=self.last_work_at, error=error, activity=self.activity
        )
        self.bus.publish(health_topic(self.name), event, retain=True)

    def run(self, job=None, every_s=None):
        """Run ``job(service)`` every ``every_s`` seconds until SIGTERM or SIGINT."""
        signal.signal(signal.SIGTERM, lambda *_: self.stopping.set())
        signal.signal(signal.SIGINT, lambda *_: self.stopping.set())
        metrics.serve(self.settings.metrics_port, self.settings.api_host)
        metrics.UP.labels(self.name).set(1)
        self.bus.start()
        self.health("starting")
        log.info("%s started for %s", self.name, self.config.home.name if self.config else "a home not set up yet")

        tick = min(x for x in (every_s, self.settings.health_every_s) if x)  # a service may only react to events
        start = time.monotonic()
        next_job = next_health = 0.0
        while not self.stopping.is_set():
            if self.config_changed():
                log.info("the home file changed: %s stops to start again with it", self.name)
                break
            clock = time.monotonic() - start
            error = None
            if job is not None and every_s and clock >= next_job:
                with metrics.JOB_SECONDS.labels(self.name).time():
                    error = self.attempt(job, self)
                metrics.JOBS.labels(self.name, "error" if error else "ok").inc()
                next_job = clock + every_s
            if error or clock >= next_health:
                self.health("error" if error else "ok", error)
                next_health = clock + self.settings.health_every_s
            self.wait(min(next_job if job is not None and every_s else next_health, next_health) - clock, tick)

        self.health("stopping")
        metrics.UP.labels(self.name).set(0)
        self.bus.stop()
        self.db.close()
        log.info("%s stopped", self.name)

    def attempt(self, work, *args):
        """Run one piece of work; return the error text instead of stopping the service."""
        try:
            work(*args)
            self.last_work_at = now()
            metrics.LAST_WORK.labels(self.name).set(self.last_work_at.timestamp())
        except Exception as e:
            log.exception("work failed")
            return str(e)
        return None

    def wait(self, seconds, tick):
        """Handle incoming events until it is time for the next job or health message."""
        deadline = time.monotonic() + max(min(seconds, tick), 0.0)
        while not self.stopping.is_set():
            left = deadline - time.monotonic()
            if left <= 0:
                return
            try:
                topic, payload = self.inbox.get(timeout=left)
            except queue.Empty:
                return
            error = self.attempt(self.handle, topic, payload)
            metrics.EVENTS.labels(self.name, topic, "error" if error else "ok").inc()
            if error:
                self.health("error", error)
