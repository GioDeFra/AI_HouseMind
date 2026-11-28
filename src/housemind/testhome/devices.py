"""The devices of the test home that HouseMind can command (HOUSE-121), as the replay sees them.

deploy/homeassistant/configuration.yaml declares their entities: the battery's power, a thermostat for the water
heater and one for the heat pump (each with its heating switch and its temperature sensor), the dehumidifier, and
a button for the start of each cycle. Every time the replay writes the readings it reads these entities, moves
each device by a simple model and adds its power to the recorded consumption, so the import follows the commands:
the battery charging at 2 kW is 2 kW more from the grid, discharging at 2 kW is 2 kW less.
"""

from datetime import timedelta

BATTERY = "input_number.test_home_battery_power"
WATER_HEATER = "climate.test_home_water_heater"
WATER_HEATING = "input_boolean.test_home_water_heater_heating"
WATER_TEMPERATURE = "sensor.test_home_water_temperature"
HEAT_PUMP = "climate.test_home_heat_pump"
HEAT_PUMP_RUNNING = "input_boolean.test_home_heat_pump_running"
INDOOR_TEMPERATURE = "sensor.test_home_indoor_temperature"
DEHUMIDIFIER = "input_boolean.test_home_dehumidifier"
CYCLES = {
    "washing_machine": "input_button.test_home_washing_machine_start",
    "dishwasher": "input_button.test_home_dishwasher_start",
}
ENTITIES = (BATTERY, WATER_HEATING, HEAT_PUMP_RUNNING, DEHUMIDIFIER, *CYCLES.values())

CAPACITY_KWH, RESERVE = 10.0, 0.1  # the battery of houses/test-home.yaml
WATER_KW, WATER_KWH_PER_C, WATER_LOSS_C_H = 2.0, 0.174, 0.8  # 150 litres; standing loss and an average draw
HEAT_PUMP_KW, HEAT_PUMP_C_H, OUTSIDE_C, ROOM_TAU_H = 1.5, 1.2, 8.0, 30.0
DEHUMIDIFIER_KW = 0.3
CYCLE = {"washing_machine": (1.0, timedelta(hours=1.5)), "dishwasher": (1.2, timedelta(hours=2))}  # kW, length


def temperature(value):
    return {
        "state": f"{value:.1f}",
        "attributes": {"unit_of_measurement": "°C", "device_class": "temperature", "state_class": "measurement"},
    }


class TestDevices:
    """The state of the commanded devices between two readings of the replay."""

    __test__ = False  # not a pytest class

    def __init__(self, water_c=55.0, indoor_c=20.0):
        self.soc_kwh = CAPACITY_KWH / 2
        self.water_c, self.indoor_c = water_c, indoor_c
        self.pressed = {}  # cycle -> last press seen
        self.running = {}  # cycle -> end of its run
        self.last = None

    def step(self, read, now):
        """(kW added to the consumption, {sensor: state body}) for the interval since the last step.

        ``read(entity)`` is the state of an entity in Home Assistant, or None."""
        hours = 0.0 if self.last is None else max((now - self.last).total_seconds() / 3600, 0.0)
        self.last = now
        states = {entity: (read(entity) or {}).get("state") for entity in ENTITIES}
        kw = 0.0
        try:
            battery = float(states[BATTERY])
        except (TypeError, ValueError):
            battery = 0.0
        if battery > 0:  # what the cells can still take, or give above the reserve
            battery = min(battery, (CAPACITY_KWH - self.soc_kwh) / hours) if hours else battery
        elif hours:
            battery = max(battery, -(self.soc_kwh - RESERVE * CAPACITY_KWH) / hours)
        self.soc_kwh += battery * hours
        kw += battery
        heating = states[WATER_HEATING] == "on"
        self.water_c += ((WATER_KW / WATER_KWH_PER_C if heating else 0.0) - WATER_LOSS_C_H) * hours
        kw += WATER_KW if heating else 0.0
        running = states[HEAT_PUMP_RUNNING] == "on"
        self.indoor_c += ((HEAT_PUMP_C_H if running else 0.0) - (self.indoor_c - OUTSIDE_C) / ROOM_TAU_H) * hours
        kw += HEAT_PUMP_KW if running else 0.0
        kw += DEHUMIDIFIER_KW if states[DEHUMIDIFIER] == "on" else 0.0
        for cycle, entity in CYCLES.items():
            pressed = states[entity]
            if cycle in self.pressed and pressed not in (None, "unknown", self.pressed[cycle]):
                self.running[cycle] = now + CYCLE[cycle][1]  # pressed since the last step: one run
            self.pressed[cycle] = pressed
            if self.running.get(cycle, now) > now:
                kw += CYCLE[cycle][0]
        sensors = {WATER_TEMPERATURE: temperature(self.water_c), INDOOR_TEMPERATURE: temperature(self.indoor_c)}
        return kw, sensors
