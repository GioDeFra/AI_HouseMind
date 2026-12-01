import pytest
from conftest import EXAMPLE, HOUSES

from housemind.common.config import ConfigError, DeviceKind, Derived, load_config


def test_example_configuration_loads():
    config = load_config(EXAMPLE)
    assert config.sensors.consumption.source == "sensor.home_power"
    assert config.device("battery").kind == DeviceKind.BATTERY


@pytest.mark.parametrize("path", sorted(HOUSES.glob("*.yaml")), ids=lambda p: p.stem)
def test_every_home_in_the_repository_loads(path):
    load_config(path)


def test_consumption_can_be_the_sum_of_submeters(home_raw, write_config):
    home_raw["sensors"]["consumption"] = {"from": "submeters"}
    config = load_config(write_config(home_raw))
    assert isinstance(config.sensors.consumption, Derived)


@pytest.mark.requirement("RF-04")
def test_minimal_home(write_config):
    minimal = {
        "version": 1,
        "home": {"name": "Flat", "latitude": 45.0, "longitude": 9.0, "timezone": "Europe/Rome"},
        "tariff": {"type": "time_bands", "buy_eur_kwh": 0.25, "sell_eur_kwh": 0},
        "sensors": {"consumption": {"source": "sensor.power", "kind": "power", "unit": "W"}},
        "devices": [{"id": "washer", "kind": "shiftable_cycle"}],
    }
    config = load_config(write_config(minimal))
    assert config.sensors.pv == [] and config.tariff.contracted_kw is None


def test_consumption_can_come_from_the_balance(home_raw, write_config):
    home_raw["sensors"]["consumption"] = {"from": "balance"}
    config = load_config(write_config(home_raw))
    assert config.sensors.consumption.from_ == "balance"
    del home_raw["sensors"]["grid_import"]
    with pytest.raises(ConfigError, match="grid_import is not declared"):
        load_config(write_config(home_raw))


def test_missing_file_is_a_clear_error(tmp_path):
    with pytest.raises(ConfigError, match="file not found"):
        load_config(tmp_path / "nowhere.yaml")


def test_consumption_is_required(home_raw, write_config):
    del home_raw["sensors"]["consumption"]
    with pytest.raises(ConfigError, match="consumption"):
        load_config(write_config(home_raw))


def test_at_least_one_device(home_raw, write_config):
    home_raw["devices"] = []
    with pytest.raises(ConfigError, match="devices"):
        load_config(write_config(home_raw))


def test_a_sensor_has_one_role(home_raw, write_config):
    home_raw["sensors"]["pv"].append(dict(home_raw["sensors"]["submeters"][0]))
    with pytest.raises(ConfigError, match="one role per sensor"):
        load_config(write_config(home_raw))


@pytest.mark.requirement("RF-04")
def test_unit_must_fit_the_kind(home_raw, write_config):
    home_raw["sensors"]["submeters"][0]["unit"] = "kWh"
    with pytest.raises(ConfigError, match="does not fit kind power"):
        load_config(write_config(home_raw))


def test_submeters_needed_when_consumption_comes_from_them(home_raw, write_config):
    home_raw["sensors"]["consumption"] = {"from": "submeters"}
    home_raw["sensors"]["submeters"] = []
    for device in home_raw["devices"]:
        device.pop("power", None)
    with pytest.raises(ConfigError, match="no submeter is declared"):
        load_config(write_config(home_raw))


def test_device_power_must_be_a_declared_sensor(home_raw, write_config):
    home_raw["devices"][0]["power"] = "sensor.not_declared"
    with pytest.raises(ConfigError, match="not declared in sensors"):
        load_config(write_config(home_raw))


def test_after_must_name_a_device(home_raw, write_config):
    home_raw["devices"][2]["after"] = "boiler"
    with pytest.raises(ConfigError, match="which is not a device"):
        load_config(write_config(home_raw))


def test_battery_needs_its_capacity(home_raw, write_config):
    battery = next(d for d in home_raw["devices"] if d["kind"] == "battery")
    del battery["capacity_kwh"]
    with pytest.raises(ConfigError, match="capacity_kwh"):
        load_config(write_config(home_raw))


def test_unknown_fields_are_refused(home_raw, write_config):
    home_raw["home"]["colour"] = "blue"
    with pytest.raises(ConfigError, match="colour"):
        load_config(write_config(home_raw))


def test_unsupported_format_version(home_raw, write_config):
    home_raw["version"] = 2
    with pytest.raises(ConfigError, match="version 2"):
        load_config(write_config(home_raw))


def test_a_device_may_say_its_room_and_floor(home_raw, write_config):
    # where it is, for the map of the dashboard (HOUSE-126): optional, plain text the family writes
    home_raw["devices"][0].update(room="Laundry", floor="Ground floor")
    device = load_config(write_config(home_raw)).devices[0]
    assert (device.room, device.floor) == ("Laundry", "Ground floor")
    assert load_config(EXAMPLE).devices[0].room is None
    for bad in ("", "x" * 41, "<b>Kitchen</b>", "Kitchen\n"):
        home_raw["devices"][0]["room"] = bad
        with pytest.raises(ConfigError):
            load_config(write_config(home_raw))
