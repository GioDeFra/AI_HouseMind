"""Configuration of a home: houses/<home>.yaml (D-26, Confluence page 09).

The file holds only what the user declares during setup. The code never contains names of homes or sensors:
it reads them from here.
"""

from enum import StrEnum
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from housemind.common.devices import required

FORMAT_VERSION = 1


class ConfigError(Exception):
    """The configuration file is missing, unreadable or does not respect the format."""


class Kind(StrEnum):
    POWER = "power"
    COUNTER = "counter"
    ENERGY = "energy"
    TEMPERATURE = "temperature"
    HUMIDITY = "humidity"
    STATE_OF_CHARGE = "state_of_charge"  # the charge of a battery, as a share or as energy (HOUSE-108)
    ON_OFF = "on_off"  # a binary sensor: 1 when on, 0 when off; its intervals hold the share of time on (HOUSE-109)


# Units accepted for each kind of sensor; anything else is a setup mistake.
UNITS = {
    Kind.POWER: {"W", "kW"},
    Kind.COUNTER: {"Wh", "kWh"},
    Kind.ENERGY: {"Wh", "kWh"},
    Kind.TEMPERATURE: {"°C", "°F"},  # °F converted to °C as it is read (HOUSE-145)
    Kind.HUMIDITY: {"%"},
    Kind.STATE_OF_CHARGE: {"%", "kWh"},
    Kind.ON_OFF: {"on/off"},
}
# Kinds of an extra sensor the user may add as an input of the models (HOUSE-109), and the kind it is read as
EXTRA_KINDS = {
    "temperature": Kind.TEMPERATURE,
    "humidity": Kind.HUMIDITY,
    "power": Kind.POWER,
    "on_off": Kind.ON_OFF,
    "presence": Kind.ON_OFF,
}


PLACE = r"^[^\x00-\x1f<>&]+$"  # a room or floor name: plain text, shown on the dashboard


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Sensor(Model):
    source: str = Field(min_length=1)
    kind: Kind
    unit: str

    @model_validator(mode="after")
    def unit_matches_kind(self):
        if self.unit not in UNITS[self.kind]:
            raise ValueError(f"{self.source}: unit {self.unit!r} does not fit kind {self.kind}")
        return self


class Extra(Model):
    """A sensor the user adds as an input of the forecasts (HOUSE-109): kept only if the study finds it helps."""

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,30}$")
    source: str = Field(min_length=1)
    kind: Literal["temperature", "humidity", "power", "on_off", "presence"]
    unit: str = "on/off"

    @model_validator(mode="after")
    def unit_matches_kind(self):
        if self.unit not in UNITS[EXTRA_KINDS[self.kind]]:
            raise ValueError(f"{self.source}: unit {self.unit!r} does not fit an extra of kind {self.kind}")
        return self

    def sensor(self):
        """The extra as the connector reads it."""
        return Sensor(source=self.source, kind=EXTRA_KINDS[self.kind], unit=self.unit)


class Derived(Model):
    """Consumption computed by HouseMind: the sum of the submeters, or the balance
    grid import + PV production - grid export (D-34)."""

    from_: Literal["submeters", "balance"] = Field(alias="from")


class Sensors(Model):
    consumption: Sensor | Derived
    grid_import: Sensor | None = None
    pv: list[Sensor] = []
    grid_export: Sensor | None = None
    submeters: list[Sensor] = []
    indoor_temperature: Sensor | None = None
    indoor_humidity: Sensor | None = None
    # the state of the devices the plan moves: battery charge and power, tank temperature (HOUSE-108)
    states: list[Sensor] = []
    # sensors the user adds as inputs of the models (HOUSE-109)
    extras: list[Extra] = []

    def all(self):
        """Every declared sensor with its role."""
        single = {
            "consumption": self.consumption,
            "grid_import": self.grid_import,
            "grid_export": self.grid_export,
            "indoor_temperature": self.indoor_temperature,
            "indoor_humidity": self.indoor_humidity,
        }
        found = [(role, s) for role, s in single.items() if isinstance(s, Sensor)]
        found += [("pv", s) for s in self.pv] + [("submeter", s) for s in self.submeters]
        found += [("state", s) for s in self.states]
        found += [("extra", e.sensor()) for e in self.extras]
        return found

    @model_validator(mode="after")
    def one_role_per_sensor(self):
        seen = {}
        for role, sensor in self.all():
            if sensor.source in seen:
                raise ValueError(f"{sensor.source} is both {seen[sensor.source]} and {role}: one role per sensor")
            seen[sensor.source] = role
        names = [e.name for e in self.extras]
        if len(names) != len(set(names)):
            raise ValueError("two extra sensors have the same name")
        derived = self.consumption.from_ if isinstance(self.consumption, Derived) else None
        if derived == "submeters" and not self.submeters:
            raise ValueError("consumption comes from submeters, but no submeter is declared")
        if derived == "balance" and self.grid_import is None:
            raise ValueError("consumption comes from the balance, but grid_import is not declared")
        return self


class DeviceKind(StrEnum):
    BATTERY = "battery"
    HEAT_PUMP = "heat_pump"
    WATER_HEATER = "water_heater"
    SHIFTABLE_CYCLE = "shiftable_cycle"
    DEHUMIDIFIER = "dehumidifier"
    EV_CHARGER = "ev_charger"  # the electric car, charged by a deadline (D-44)


class Device(Model):
    id: str = Field(min_length=1)
    kind: DeviceKind
    brand: str | None = None  # brand and model, from which the limits were proposed (D-35)
    model: str | None = None
    power: str | list[str] | None = None
    control: str | None = None
    max_kw: float | None = Field(default=None, gt=0)
    min_kw: float | None = Field(default=None, ge=0)
    cycle_hours: float | None = Field(default=None, gt=0)
    after: str | None = None
    capacity_kwh: float | None = Field(default=None, gt=0)
    max_charge_kw: float | None = Field(default=None, gt=0)
    max_discharge_kw: float | None = Field(default=None, gt=0)
    tank_litres: float | None = Field(default=None, gt=0)  # water heater: size of the tank (D-69)
    cop: float | None = Field(default=None, gt=0)  # water heater: efficiency on the nameplate, if known
    # shiftable cycle: the Home Assistant entity (an input_datetime) where the family sets the time by which a cycle
    # loaded "to start when convenient" must end (HOUSE-105)
    request: str | None = None
    # battery: the sensor of its charge, % or kWh (HOUSE-108); its ``power`` is positive when charging
    soc: str | None = None
    # water heater: the temperature of its tank, one sensor or two (top and bottom, averaged) (HOUSE-108)
    temperature: str | list[str] | None = None
    setpoint_c: float | None = Field(default=None, ge=30, le=80)  # water heater: thermostat setpoint, if known
    # heat pump: forecast and left to its thermostat (the default), or managed by the plan (D-67)
    mode: Literal["forecast", "managed"] | None = None
    # where the device is, as the family names it, for the map of the dashboard (HOUSE-126); only shown, never planned
    room: str | None = Field(default=None, min_length=1, max_length=40, pattern=PLACE)
    floor: str | None = Field(default=None, min_length=1, max_length=40, pattern=PLACE)

    @model_validator(mode="after")
    def has_its_limits(self):
        missing = [name for name in required(self.kind) if getattr(self, name) is None]
        if missing:
            raise ValueError(f"{self.id}: a {self.kind} needs {', '.join(missing)}")
        if self.min_kw is not None and self.max_kw is not None and self.min_kw > self.max_kw:
            raise ValueError(f"{self.id}: min_kw is above max_kw")
        if self.mode is not None and self.kind != DeviceKind.HEAT_PUMP:
            raise ValueError(f"{self.id}: only a heat pump is forecast or managed")
        if self.soc is not None and self.kind != DeviceKind.BATTERY:
            raise ValueError(f"{self.id}: only a battery has a state of charge")
        if self.temperature is not None and self.kind != DeviceKind.WATER_HEATER:
            raise ValueError(f"{self.id}: only a water heater has a tank temperature")
        if self.request is not None and (
            self.kind != DeviceKind.SHIFTABLE_CYCLE or not self.request.startswith("input_datetime.")
        ):
            raise ValueError(f"{self.id}: a request to start when convenient is an input_datetime of a cycle")
        return self

    @property
    def managed(self):
        """A heat pump the plan commands, with the thermal model of the house (D-67)."""
        return self.kind == DeviceKind.HEAT_PUMP and self.mode == "managed"


class Home(Model):
    name: str
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    timezone: str
    holidays: str | None = None
    # what the family reads: the currency of the tariff and the unit system of the pages (HOUSE-145)
    currency: str = Field(default="EUR", pattern=r"^[A-Z]{3}$")
    units: Literal["metric", "imperial"] = "metric"
    # the forecasts read the weather; off for a history whose weather is of another year, as a dataset whose dates
    # were moved to today (HOUSE-157)
    weather: bool = True


class Tariff(Model):
    type: Literal["single", "time_bands", "hourly"]  # single price, F1/F2/F3 bands, or a price per hour
    buy_eur_kwh: dict[str, float] | float
    sell_eur_kwh: float = Field(ge=0)
    contracted_kw: float | None = Field(default=None, gt=0)  # limit on grid import, asked by the setup (D-32)


# The map of the home (HOUSE-141): floors with rooms drawn on a plan of 1100 x 680, and the devices placed in them.
# It is only shown, never planned; the room and the floor of each device placed follow from it.
MAP_WIDTH, MAP_HEIGHT = 1100, 680
MAP_ID = r"^[A-Za-z0-9_-]{1,40}$"
# things of the home shown on the map that HouseMind does not plan
MAP_THINGS = Literal["fridge", "oven", "tv", "other"]


class MapRoom(Model):
    id: str = Field(pattern=MAP_ID)
    name: str = Field(min_length=1, max_length=40, pattern=PLACE)
    x: int = Field(ge=0, le=MAP_WIDTH - 80)
    y: int = Field(ge=0, le=MAP_HEIGHT - 80)
    w: int = Field(ge=80, le=MAP_WIDTH)
    h: int = Field(ge=80, le=MAP_HEIGHT)

    @model_validator(mode="after")
    def inside(self):
        if self.x + self.w > MAP_WIDTH or self.y + self.h > MAP_HEIGHT:
            raise ValueError(f"room {self.id} goes beyond the map")
        return self

    def holds(self, x, y):
        return self.x <= x <= self.x + self.w and self.y <= y <= self.y + self.h


class MapItem(Model):
    id: str = Field(pattern=MAP_ID)
    device: str | None = None  # a device of the home file
    thing: MAP_THINGS | None = None  # or a thing HouseMind does not plan
    name: str | None = Field(default=None, min_length=1, max_length=40, pattern=PLACE)
    x: int = Field(ge=0, le=MAP_WIDTH)
    y: int = Field(ge=0, le=MAP_HEIGHT)

    @model_validator(mode="after")
    def one_of(self):
        if (self.device is None) == (self.thing is None):
            raise ValueError(f"map item {self.id} is either a device or a thing")
        return self


class Outline(Model):
    """The outline of a floor (HOUSE-146): its rooms stay inside it."""

    x: int = Field(ge=0, le=MAP_WIDTH - 80)
    y: int = Field(ge=0, le=MAP_HEIGHT - 80)
    w: int = Field(ge=80, le=MAP_WIDTH)
    h: int = Field(ge=80, le=MAP_HEIGHT)

    @model_validator(mode="after")
    def inside(self):
        if self.x + self.w > MAP_WIDTH or self.y + self.h > MAP_HEIGHT:
            raise ValueError("the outline of a floor goes beyond the map")
        return self

    def holds(self, room):
        return (
            self.x <= room.x
            and self.y <= room.y
            and room.x + room.w <= self.x + self.w
            and room.y + room.h <= self.y + self.h
        )


class MapFloor(Model):
    id: str = Field(pattern=MAP_ID)
    name: str = Field(min_length=1, max_length=40, pattern=PLACE)
    # None: the whole map, as in the maps drawn before HOUSE-146
    outline: Outline | None = None
    rooms: list[MapRoom] = Field(default=[], max_length=40)
    items: list[MapItem] = Field(default=[], max_length=80)

    @model_validator(mode="after")
    def rooms_inside(self):
        outside = [r.name for r in self.rooms if self.outline is not None and not self.outline.holds(r)]
        if outside:
            raise ValueError(f"room {', '.join(outside)} goes beyond the floor {self.name}")
        return self

    def room_at(self, x, y):
        """The room under a point; where rooms overlap, the one drawn last, which the map shows on top."""
        return next((r for r in reversed(self.rooms) if r.holds(x, y)), None)


class HomeMap(Model):
    floors: list[MapFloor] = Field(min_length=1, max_length=10)

    def place_of(self, device_id):
        """(room, floor) of a device placed on the map, or None; the room is None outside every room."""
        for floor in self.floors:
            for item in floor.items:
                if item.device == device_id:
                    room = floor.room_at(item.x, item.y)
                    return (room.name if room else None), floor.name
        return None


class HouseConfig(Model):
    version: int
    home: Home
    tariff: Tariff
    sensors: Sensors
    devices: list[Device] = Field(min_length=1)
    map: HomeMap | None = None

    @model_validator(mode="after")
    def consistent(self):
        if self.version != FORMAT_VERSION:
            raise ValueError(f"format version {self.version} is not supported (expected {FORMAT_VERSION})")
        ids = [d.id for d in self.devices]
        if len(ids) != len(set(ids)):
            raise ValueError("two devices have the same id")
        sources = {sensor.source for _, sensor in self.sensors.all()}
        for device in self.devices:
            if device.after is not None and device.after not in ids:
                raise ValueError(f"{device.id} runs after {device.after!r}, which is not a device")
            power = [device.power] if isinstance(device.power, str) else device.power or []
            missing = [p for p in power if p not in sources]
            if missing:
                raise ValueError(f"{device.id}: power sensor {', '.join(missing)} is not declared in sensors")
            kinds = {sensor.source: sensor.kind for _, sensor in self.sensors.all()}
            temperature = [device.temperature] if isinstance(device.temperature, str) else device.temperature or []
            for source, kind in [(device.soc, Kind.STATE_OF_CHARGE)] * bool(device.soc) + [
                (t, Kind.TEMPERATURE) for t in temperature
            ]:
                if kinds.get(source) != kind:
                    raise ValueError(f"{device.id}: {source} is not a declared {kind} sensor")
            if len(temperature) > 2:
                raise ValueError(f"{device.id}: a tank has one temperature sensor, or two (top and bottom)")
        if self.map is not None:
            placed = [i.device for f in self.map.floors for i in f.items if i.device is not None]
            unknown = sorted(set(placed) - set(ids))
            if unknown:
                raise ValueError(f"the map places {', '.join(unknown)}, which is not a device")
            if len(placed) != len(set(placed)):
                raise ValueError("the map places a device twice")
            for found in ([f.id for f in self.map.floors], [x.id for f in self.map.floors for x in f.rooms + f.items]):
                if len(found) != len(set(found)):
                    raise ValueError("two parts of the map have the same id")
        return self

    def device(self, device_id):
        return next(d for d in self.devices if d.id == device_id)


def load_config(path):
    """Read and check a home configuration; raise ConfigError with a readable message."""
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"{path}: file not found") from None
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML ({e})") from None
    try:
        return HouseConfig.model_validate(raw)
    except ValidationError as e:
        problems = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'file'}: {err['msg']}" for err in e.errors())
        raise ConfigError(f"{path}: {problems}") from None
