import json

from conftest import EXAMPLE

from housemind.common.bus import Bus
from housemind.common.service import Service
from housemind.common.settings import Settings
from housemind.connector.schema import MIGRATIONS


class FakeBus:
    """Records what would go on MQTT, so the loop can be tested without a broker."""

    def __init__(self):
        self.sent = []

    def start(self):
        pass

    def stop(self):
        pass

    def publish(self, topic, event, retain=False):
        self.sent.append((topic, json.loads(event.to_json())))


def settings(tmp_path):
    env = {"HOUSE_CONFIG": str(EXAMPLE), "HOUSEMIND_DATA": str(tmp_path), "HEALTH_EVERY_S": "1"}
    return Settings.from_env(env)


def test_settings_defaults():
    s = Settings.from_env({})
    assert s.mqtt_port == 1883
    assert s.database("planner").name == "planner.sqlite"


def test_service_opens_its_own_database(tmp_path):
    service = Service("connector", MIGRATIONS, settings(tmp_path))
    assert (tmp_path / "connector.sqlite").exists()
    assert isinstance(service.bus, Bus)
    service.db.close()


def test_service_runs_the_job_and_reports_health(tmp_path):
    service = Service("connector", MIGRATIONS, settings(tmp_path))
    service.bus = FakeBus()
    runs = []

    def job(svc):
        runs.append(1)
        if len(runs) == 2:
            svc.stopping.set()

    service.run(job, every_s=1)

    statuses = [payload["status"] for topic, payload in service.bus.sent]
    assert len(runs) == 2
    assert statuses[0] == "starting" and statuses[-1] == "stopping"
    assert "ok" in statuses
    assert all(topic == "housemind/health/connector" for topic, _ in service.bus.sent)


def test_a_failing_job_is_reported_and_the_service_keeps_going(tmp_path):
    service = Service("connector", MIGRATIONS, settings(tmp_path))
    service.bus = FakeBus()
    runs = []

    def job(svc):
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("Home Assistant did not answer")
        svc.stopping.set()

    service.run(job, every_s=1)

    errors = [payload for _, payload in service.bus.sent if payload["status"] == "error"]
    assert len(runs) == 2
    assert errors and errors[0]["error"] == "Home Assistant did not answer"
