from datetime import UTC, datetime, timedelta

import pytest
import yaml

from housemind.common.config import Kind, load_config
from housemind.connector.probe import Candidate, ReadOnly, energy_sources, probe, problems_of, read_env, write_report

NOW = datetime(2026, 11, 26, 8, 0, tzinfo=UTC)


def ms(ts):
    return ts.timestamp() * 1000


def state(entity, device_class, unit, state_class="measurement", value="12.5"):
    attributes = {"device_class": device_class, "unit_of_measurement": unit, "friendly_name": entity}
    if state_class:
        attributes["state_class"] = state_class
    return {"entity_id": entity, "state": value, "attributes": attributes}


class FakeHomeAssistant:
    """A home with a grid meter, solar, a plug, and three sensors that cannot be used as they are."""

    def __init__(self, energy=True):
        self.sent = []
        self.energy = energy

    def call(self, kind, **payload):
        self.sent.append(kind)
        if kind == "get_config":
            return {
                "location_name": "Casa",
                "latitude": 47.6634,
                "longitude": 9.1754,
                "time_zone": "Europe/Berlin",
                "country": "DE",
                "version": "2026.11.3",
                "unit_system": {"temperature": "°C"},
            }
        if kind == "get_states":
            return [
                state("sensor.grid_import", "energy", "kWh", "total_increasing"),
                state("sensor.grid_export", "energy", "kWh", "total_increasing"),
                state("sensor.solar_energy", "energy", "kWh", "total_increasing"),
                state("sensor.washer_power", "power", "W"),
                state("sensor.kettle_power", "power", "W", state_class=None),  # no statistics
                state("sensor.old_meter", "energy", "MJ", "total"),  # unit not accepted
                state("sensor.broken_power", "power", "W", value="unavailable"),
                state("sensor.cpu_usage", None, "%"),  # not a sensor HouseMind reads
                {"entity_id": "switch.boiler", "state": "on", "attributes": {}},
            ]
        if kind == "energy/get_prefs":
            if not self.energy:
                raise RuntimeError("energy/get_prefs: not found")
            return {
                "energy_sources": [
                    {
                        "type": "grid",
                        "flow_from": [{"stat_energy_from": "sensor.grid_import"}],
                        "flow_to": [{"stat_energy_to": "sensor.grid_export"}],
                    },
                    {"type": "solar", "stat_energy_from": "sensor.solar_energy"},
                ],
                "device_consumption": [{"stat_consumption": "sensor.washer_power"}],
            }
        if kind == "recorder/list_statistic_ids":
            ids = ["sensor.grid_import", "sensor.grid_export", "sensor.solar_energy", "sensor.washer_power"]
            return [{"statistic_id": i} for i in [*ids, "sensor.old_meter", "sensor.broken_power"]]
        if kind == "recorder/statistics_during_period":
            days = 400 if payload["period"] == "day" else 10
            first = NOW - timedelta(days=days)
            return {e: [{"start": ms(first), "end": ms(first + timedelta(hours=1))}] for e in payload["statistic_ids"]}
        raise AssertionError(kind)


@pytest.mark.requirement("RF-01")
def test_only_read_commands_reach_home_assistant():
    ha = FakeHomeAssistant()
    with pytest.raises(PermissionError):
        ReadOnly(ha).call("recorder/import_statistics")
    with pytest.raises(PermissionError):
        ReadOnly(ha).call("call_service", domain="switch", service="turn_off")
    probe(ha, NOW)
    assert set(ha.sent) <= {
        "get_config",
        "get_states",
        "energy/get_prefs",
        "recorder/list_statistic_ids",
        "recorder/statistics_during_period",
    }


def test_the_report_tells_what_is_wrong_and_how_to_fix_it(tmp_path):
    config, prefs, found = probe(FakeHomeAssistant(), NOW)
    by_entity = {c.entity: c for c in found}
    assert "sensor.cpu_usage" not in by_entity and "switch.boiler" not in by_entity
    assert by_entity["sensor.grid_import"].problems == []
    assert by_entity["sensor.grid_import"].history_days == 400
    assert by_entity["sensor.grid_import"].five_minute_days == 10
    assert "state_class" in by_entity["sensor.kettle_power"].problems[0]
    assert any("MJ" in p for p in by_entity["sensor.old_meter"].problems)
    assert any("unavailable" in p for p in by_entity["sensor.broken_power"].problems)
    report, home = write_report(config, prefs, found, tmp_path, NOW)
    text = report.read_text()
    assert "4 of 7 sensors can be used as they are" in text
    assert "does not pass" not in text


def test_the_proposed_home_comes_from_the_energy_panel_and_passes_the_checks(tmp_path):
    config, prefs, found = probe(FakeHomeAssistant(), NOW)
    _, home = write_report(config, prefs, found, tmp_path, NOW)
    loaded = load_config(home)
    assert loaded.sensors.consumption.from_ == "balance"
    assert loaded.sensors.grid_import.source == "sensor.grid_import"
    assert str(loaded.sensors.grid_import.kind) == "counter"
    assert [s.source for s in loaded.sensors.pv] == ["sensor.solar_energy"]
    assert [s.source for s in loaded.sensors.submeters] == ["sensor.washer_power"]
    raw = yaml.safe_load(home.read_text())
    assert raw["home"] == {
        "name": "Casa",
        "latitude": 47.66,
        "longitude": 9.18,
        "timezone": "Europe/Berlin",
        "holidays": "DE",
    }


def test_without_an_energy_panel_a_power_sensor_is_proposed(tmp_path):
    config, prefs, found = probe(FakeHomeAssistant(energy=False), NOW)
    assert prefs is None
    report, home = write_report(config, prefs, found, tmp_path, NOW)
    assert load_config(home).sensors.consumption.source == "sensor.washer_power"
    assert "Not set up" in report.read_text()


def test_newer_grid_sources_are_read_too():
    prefs = {"energy_sources": [{"type": "grid", "stat_energy_from": "sensor.a", "stat_energy_to": "sensor.b"}]}
    assert energy_sources(prefs)[:2] == (["sensor.a"], ["sensor.b"])


def test_settings_are_read_from_the_env_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nHA_URL=http://ha.local:8123\nHA_TOKEN='abc'\n\nOTHER = x\n")
    assert read_env(env) == {"HA_URL": "http://ha.local:8123", "HA_TOKEN": "abc", "OTHER": "x"}


def test_a_sensor_created_today_can_be_chosen():
    # HOUSE-145: hours of statistics are enough to choose a sensor; its past can come from a CSV file
    today = Candidate(
        "sensor.new_power", "New", Kind.POWER, "kW", "0", "measurement", history_days=0, has_statistics=True
    )
    assert problems_of(today) == []
    never = Candidate("sensor.new_power", "New", Kind.POWER, "kW", "0", "measurement", has_statistics=False)
    assert problems_of(never) == ["no long-term statistics yet"]
