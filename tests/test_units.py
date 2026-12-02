"""Currency and unit system of the home (HOUSE-145): chosen in the setup, proposed from Home Assistant, used for
everything the family reads and for the setpoints sent to a thermostat; inside, kW, kWh and °C."""

from datetime import timedelta

import numpy as np
import pytest
import yaml
from conftest import EXAMPLE
from pydantic import ValidationError
from test_monitoring import NOW, monitor
from test_probe import FakeHomeAssistant

from housemind.common.config import Home, Kind, load_config
from housemind.common.events import PlanUpdated
from housemind.common.units import degrees, money, temperature
from housemind.connector.intervals import normalise
from housemind.connector.readings import Reading, problem
from housemind.connector.setup import home_assistant_view
from housemind.planner import notify
from housemind.planner.advice import for_heat_pump
from housemind.planner.commands import in_home_units, set_temperature


def test_amounts_and_temperatures_as_the_family_reads_them():
    assert money(1.346, "EUR") == "€1.35" and money(1.346, "USD") == "$1.35" and money(2, "SEK") == "2.00 SEK"
    assert temperature(21.5) == "21.5 °C" and temperature(21.5, "imperial") == "70.7 °F"
    assert degrees(1.0, "imperial") == "1.8 °F"


def test_the_home_file_keeps_currency_and_units_with_defaults(tmp_path):
    home = load_config(EXAMPLE).home
    assert (home.currency, home.units) == ("EUR", "metric")  # files written before HOUSE-145 still load
    data = yaml.safe_load(EXAMPLE.read_text())
    data["home"].update(currency="USD", units="imperial")
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(data))
    assert (load_config(path).home.currency, load_config(path).home.units) == ("USD", "imperial")
    for wrong in ({"currency": "dollars"}, {"units": "kelvin"}):
        with pytest.raises(ValidationError):
            Home(name="x", latitude=0, longitude=0, timezone="UTC", **wrong)


def test_the_setup_proposes_them_from_home_assistant(monkeypatch):
    class Imperial(FakeHomeAssistant):
        def call(self, kind, **payload):
            found = super().call(kind, **payload)
            if kind == "get_config":
                return {**found, "currency": "USD", "unit_system": {"temperature": "°F"}}
            return found

    home = home_assistant_view(Imperial(), NOW)["home"]
    assert (home["currency"], home["units"]) == ("USD", "imperial")
    assert (home_assistant_view(FakeHomeAssistant(), NOW)["home"]["units"]) == "metric"


def test_a_sensor_in_fahrenheit_is_read_in_celsius():
    assert normalise(Kind.TEMPERATURE, 68.0, "°F") == pytest.approx(20.0)
    assert normalise(Kind.TEMPERATURE, 20.0, "°C") == 20.0
    declared = {"sensor.outdoor": type("S", (), {"kind": Kind.TEMPERATURE})()}
    assert problem(Reading("sensor.outdoor", NOW, 95.0, "°F"), declared) is None  # a hot day, not a fault
    assert problem(Reading("sensor.outdoor", NOW, 300.0, "°F"), declared) == "range"


def test_a_thermostat_of_an_imperial_home_gets_whole_fahrenheit():
    call = set_temperature("climate.living", 21.5)
    assert in_home_units(call, "metric") == call
    sent = in_home_units(call, "imperial")
    assert sent["data"]["temperature"] == 71.0 and sent["expect"]["value"] == 71.0  # read back in the same unit
    assert in_home_units({"data": {}, "expect": {}}, "imperial") == {"data": {}, "expect": {}}  # not a setpoint


def test_advice_and_messages_in_the_home_s_currency_and_units():
    planned = {"temp": [21.5] * 24, "running": [1] * 24}
    plan = type("P", (), {"times": [NOW + timedelta(minutes=15 * k) for k in range(96)]})()
    device = type("D", (), {"id": "heat_pump"})()
    (advice,) = for_heat_pump(device, planned, plan, NOW.tzinfo, "heat pump", "imperial")
    assert "70.7 °F" in advice.text
    plan = type("P", (), {"fallback": False, "saving_eur": 1.5, "times": [NOW], "devices": {}})()
    now_advice = type("A", (), {"now": True, "at": NOW, "text": "Start the washer.", "device": "washer"})()
    (action,) = notify.actions(plan, [now_advice], 0.2, "USD")
    assert action.template.endswith("Estimated saving $1.50.")
    hot = {"kind": "heat_pump", "temp": [24.0] * 6, "low": [20.0] * 6, "high": [22.0] * 6}
    (risk,) = notify.risks(type("P", (), {"devices": {"heat_pump": hot}})(), "imperial")
    assert "3.6 °F" in risk.template


def test_the_sensors_in_home_assistant_follow_the_home(tmp_path):
    m, ha = monitor()
    data = yaml.safe_load(EXAMPLE.read_text())
    data["home"].update(currency="USD", units="imperial")
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(data))
    m.home = load_config(path).home
    m.plan = PlanUpdated(
        source="planner",
        plan_id=1,
        computed_at=NOW,
        estimated_cost_eur=2.0,
        estimated_saving_eur=1.0,
        fallback=False,
        saving_today_eur=0.5,
        saving_month_eur=3.0,
        advice=[],
        devices={},
        starts_at=NOW,
        comfort={"temperature": 20.0},
    )
    states = {entity: (state, attributes) for entity, state, attributes in m.sensors(NOW, NOW) + m.dashboard()}
    assert states["sensor.housemind_saving"][1]["unit_of_measurement"] == "USD"
    assert states["sensor.housemind_saving_today"][1]["unit_of_measurement"] == "USD"
    comfort, attributes = states["sensor.housemind_comfort"]
    assert np.isclose(comfort, 68.0) and attributes["unit_of_measurement"] == "°F"
