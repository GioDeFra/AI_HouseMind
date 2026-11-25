"""The loop every service runs: load settings and home configuration, open its store, join the bus, work.

Each service passes its own schema and, if it has one, a periodic job. While running it publishes its health on
``housemind/health/<service>`` so the web service can show it in Home Assistant (RNF-11).
"""

import logging
import os
import queue
import signal
import threading
import time

from paho.mqtt.client import topic_matches_sub

from housemind.common import metrics
from housemind.common.bus import Bus
from housemind.common.config import load_config
from housemind.common.events import Health, health_topic, now
from housemind.common.settings import Settings
from housemind.common.store import open_store

log = logging.getLogger(__name__)
MAX_MESSAGE_BYTES = 1_000_000  # a week of hourly series is about 20 kB; anything far larger is refused


class Redact(logging.Filter):
    """Hides secrets (tokens, passwords, API keys) in every log line, wherever they come from."""

    def __init__(self, secrets):
        super().__init__()
        self.secrets = [s for s in secrets if s and len(s) >= 8]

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


class Service:
    def __init__(self, name, migrations, settings=None):
        self.name = name
        self.settings = settings or Settings.from_env()
        logging.basicConfig(level=self.settings.log_level, format=f"%(asctime)s {name} %(levelname)s %(message)s")
        password = self.settings.mqtt_password(name)
        self.redact = Redact([self.settings.ha_token, password, os.environ.get("LLM_API_KEY")])
        for handler in logging.getLogger().handlers:
            handler.addFilter(self.redact)
        self.config = load_config(self.settings.house_config)
        self.db = open_store(self.settings.database(name), migrations)
        self.bus = Bus(name, self.settings.mqtt_host, self.settings.mqtt_port, password)
        self.stopping = threading.Event()
        self.last_work_at = None
        # messages arrive on the MQTT thread; they are queued and handled on the service's own thread, the
        # only one that touches the database
        self.inbox = queue.Queue()
        self.handlers = {}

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
        event = Health(source=self.name, status=status, last_work_at=self.last_work_at, error=error)
        self.bus.publish(health_topic(self.name), event, retain=True)

    def run(self, job=None, every_s=None):
        """Run ``job(service)`` every ``every_s`` seconds until SIGTERM or SIGINT."""
        signal.signal(signal.SIGTERM, lambda *_: self.stopping.set())
        signal.signal(signal.SIGINT, lambda *_: self.stopping.set())
        metrics.serve(self.settings.metrics_port)
        metrics.UP.labels(self.name).set(1)
        self.bus.start()
        self.health("starting")
        log.info("%s started for %s", self.name, self.config.home.name)

        tick = min(x for x in (every_s, self.settings.health_every_s) if x)  # a service may only react to events
        start = time.monotonic()
        next_job = next_health = 0.0
        while not self.stopping.is_set():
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
