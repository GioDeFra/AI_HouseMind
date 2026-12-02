"""The Home Assistant add-on (HOUSE-124): its files, what each process gets, the secrets and the restarts."""

import json
import stat

import pytest
import yaml
from conftest import ROOT

import housemind
from housemind import addon
from housemind.common.settings import SERVICES, Settings

CONFIG = yaml.safe_load((ROOT / "addon" / "config.yaml").read_text())
BASE = {"PATH": "/usr/bin", "SUPERVISOR_TOKEN": "supervisor-token-123", "HA_TOKEN": "old", "HOME": "/root"}


def test_the_add_on_is_a_repository_home_assistant_can_add():
    repository = yaml.safe_load((ROOT / "repository.yaml").read_text())
    assert repository["url"] == CONFIG["url"] == "https://github.com/GioDeFra/AI_HouseMind"
    assert CONFIG["version"] == housemind.__version__ and CONFIG["slug"] == "housemind"
    assert set(CONFIG["arch"]) == {"amd64", "aarch64"} and "{arch}" in CONFIG["image"]
    assert CONFIG["ingress"] and CONFIG["ingress_port"] == addon.WEB_PORT
    assert CONFIG["panel_admin"] is False  # the family opens the dashboard too; the pages check the role
    assert CONFIG["homeassistant_api"] is True and "hassio_api" not in CONFIG
    assert set(CONFIG["options"]) == set(CONFIG["schema"]) == set(addon.OPTIONS)
    assert CONFIG["options"] == addon.OPTIONS
    assert list(CONFIG["ports"]) == [f"{addon.TRAINER_PORT}/tcp"]


def test_a_backup_of_home_assistant_has_every_database_whole():
    assert CONFIG["backup"] == "cold" and CONFIG["backup_exclude"] == ["*.bak"]


@pytest.mark.requirement("RNF-01")
def test_only_the_connector_gets_the_supervisors_token():
    envs = {name: addon.service_env(name, addon.OPTIONS, BASE) for name in SERVICES}
    assert envs["connector"]["SUPERVISOR_TOKEN"] == "supervisor-token-123"
    assert all("SUPERVISOR_TOKEN" not in env for name, env in envs.items() if name != "connector")
    assert all("HA_TOKEN" not in env and "HOME" not in env for env in envs.values())
    settings = Settings.from_env(envs["connector"])
    assert settings.ha_url == "http://supervisor/core" and settings.ha_token == "supervisor-token-123"


def test_everything_is_kept_under_data_and_the_apis_stay_inside():
    envs = {name: addon.service_env(name, addon.OPTIONS, BASE) for name in SERVICES}
    ports = [int(env["API_PORT"]) for env in envs.values() if "API_PORT" in env]
    assert len(ports) == len(set(ports)) == 4 and addon.WEB_PORT not in ports
    for name, env in envs.items():
        settings = Settings.from_env(env)
        assert str(settings.database(name)).startswith("/data/") and str(settings.house_config) == "/data/home.yaml"
        assert str(settings.mqtt_secrets) == "/data/secrets" and settings.mqtt_host == "127.0.0.1"
        # the metrics of each service only inside the container, on a port of its own (HOUSE-142)
        assert settings.api_host == "127.0.0.1" and settings.metrics_port == addon.METRICS_PORTS[name]
        assert set(settings.api_urls) == set(addon.API_PORTS) - {name}
    assert Settings.from_env(envs["web"]).web_port == 8099 and "TRAINER_PORT" not in envs["forecaster"]
    on = addon.service_env("forecaster", {**addon.OPTIONS, "trainer": True}, BASE)
    assert Settings.from_env(on).trainer_port == addon.TRAINER_PORT
    # with a PC that may train, the forecaster reads the metrics of every service to pass them on (HOUSE-142)
    assert Settings.from_env(on).metrics_urls == {
        s: f"http://127.0.0.1:{port}/metrics" for s, port in addon.METRICS_PORTS.items()
    }
    assert Settings.from_env(envs["forecaster"]).metrics_urls == {}
    # the pages know the trainer is on and link the add-on's configuration (HOUSE-140)
    web = Settings.from_env(
        addon.service_env("web", {**addon.OPTIONS, "trainer": True}, {**BASE, "HOSTNAME": "625bac82-housemind"})
    )
    assert web.trainer_port == addon.TRAINER_PORT and web.addon_slug == "625bac82_housemind"


def test_the_options_of_the_supervisor_with_their_defaults(tmp_path):
    assert addon.read_options(tmp_path / "options.json") == addon.OPTIONS
    (tmp_path / "options.json").write_text(json.dumps({"log_level": "debug", "unknown": 1}))
    options = addon.read_options(tmp_path / "options.json")
    assert options["log_level"] == "debug" and "unknown" not in options
    assert addon.service_env("planner", options, BASE)["LOG_LEVEL"] == "DEBUG"


@pytest.mark.requirement("RNF-01")
def test_the_passwords_are_made_once_and_kept_across_upgrades(tmp_path):
    first = addon.ensure_secrets(tmp_path / "secrets")
    assert set(first) == set(SERVICES) and len(set(first.values())) == len(SERVICES)
    assert stat.S_IMODE((tmp_path / "secrets" / "api").stat().st_mode) == 0o400
    assert stat.S_IMODE((tmp_path / "secrets").stat().st_mode) == 0o700
    assert addon.ensure_secrets(tmp_path / "secrets") == first
    config = addon.mosquitto_config(tmp_path, "/etc/housemind/acl")
    assert "listener 1883 127.0.0.1" in config and "allow_anonymous false" in config
    assert f"password_file {tmp_path}/mosquitto/passwd" in config and str(tmp_path / "secrets") not in config


class Child:
    def __init__(self, codes):
        self.codes = list(codes)
        self.terminated = False

    def poll(self):
        return self.codes.pop(0) if self.codes else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout):
        return 0


def test_a_service_that_stops_is_started_again(monkeypatch):
    started = []
    children = iter([Child([None, 0]), Child([1]), Child([3]), Child([None])])

    def start(command, env, user):
        started.append((command[-1], user))
        return next(children)

    process = addon.Process("planner", ["python", "-m", "housemind.planner"], {}, user="housemind", start=start)
    process.launch(0)
    process.check(1)  # running
    process.check(2)  # stopped after a new setup: again at once
    assert len(started) == 2 and process.failures == 0
    process.check(3)  # crashed: 2 s
    process.check(4)
    assert len(started) == 2
    process.check(5)
    assert len(started) == 3
    process.check(6)  # crashed again: 4 s
    process.check(9)
    assert len(started) == 3
    process.check(10)
    assert len(started) == 4 and started[-1] == ("housemind.planner", "housemind")
    process.stop()
    assert process.child.terminated


def test_the_launcher_starts_the_broker_and_every_service():
    found = addon.processes(addon.OPTIONS, BASE, start=None)
    assert [p.name for p in found] == ["mosquitto", *SERVICES]
    assert found[0].user is None and all(p.user == "housemind" for p in found[1:])
    assert [p.command[-1] for p in found[1:]] == [f"housemind.{s}" for s in SERVICES]
