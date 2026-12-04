"""Events the services exchange on MQTT (D-29, Confluence page 03).

A publisher does not know who listens: a service that is down never blocks the others. Every payload is JSON
and carries the service that sent it and the time in UTC.
"""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

PREFIX = "housemind"

READINGS_READY = f"{PREFIX}/readings/ready"
FORECASTS_UPDATED = f"{PREFIX}/forecasts/updated"
RULES_CHANGED = f"{PREFIX}/rules/changed"
PLAN_UPDATED = f"{PREFIX}/plan/updated"
COMMANDS_REQUEST = f"{PREFIX}/commands/request"
COMMANDS_RESULT = f"{PREFIX}/commands/result"
NOTIFICATIONS_SEND = f"{PREFIX}/notifications/send"
SERIES_UPDATED = f"{PREFIX}/series/updated"
WEATHER_UPDATED = f"{PREFIX}/weather/updated"
TRAINING_DECISION = f"{PREFIX}/training/decision"
PERIODS_CHANGED = f"{PREFIX}/periods/changed"
PRESENCE_UPDATED = f"{PREFIX}/presence/updated"
HISTORY_PROGRESS = f"{PREFIX}/history/progress"
CYCLE_REQUESTED = f"{PREFIX}/requests/cycle"
STATE_UPDATED = f"{PREFIX}/devices/state"
DEVICES_UPDATED = f"{PREFIX}/devices/models"


def health_topic(service):
    return f"{PREFIX}/health/{service}"


def now():
    return datetime.now(UTC)


class Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    sent_at: datetime = Field(default_factory=now)

    def to_json(self):
        return self.model_dump_json()

    @classmethod
    def from_json(cls, payload):
        return cls.model_validate_json(payload)


class Health(Event):
    status: Literal["starting", "ok", "error", "stopping"]
    last_work_at: datetime | None = None
    error: str | None = None
    # what the service is doing now, in plain words, for the control page (HOUSE-149)
    activity: str | None = None


class ReadingsReady(Event):
    resolution: Literal["5min", "15min", "1h"]
    up_to: datetime


# Event-carried data: the services never read each other's database (D-29), so the data a service needs
# travel inside the event and the receiver keeps its own copy.


class SeriesPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: datetime
    kw: float | None


class SeriesUpdated(Event):
    """Series of one quantity, hourly or every 15 minutes, as the connector rebuilt it: kW for consumption,
    production and heat pump; °C and % for the indoor temperature and humidity the heat pump model reads.
    ``device`` names the device whose own power a "device" series is, for the device models (D-69), or the extra
    sensor an "extra" series is (HOUSE-109)."""

    quantity: Literal[
        "consumption",
        "non_controllable",
        "pv",
        "heat_pump",
        "indoor_temperature",
        "indoor_humidity",
        "device",
        "soc",
        "tank_temperature",
        "extra",
    ]
    resolution: Literal["15min", "1h"]
    points: list[SeriesPoint]
    device: str | None = None


class WeatherHour(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    valid_at: datetime
    issued_at: datetime | None = None  # only for the archive, where every hour has its own issue time
    irradiance_w_m2: float | None = None
    temperature_c: float | None = None
    cloud_cover: float | None = None
    humidity: float | None = None


class WeatherUpdated(Event):
    issued_at: datetime
    hours: list[WeatherHour]
    archive: bool = False  # past forecasts from the Open-Meteo archive, for the history before HouseMind (D-62)


class ForecastStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    valid_at: datetime
    p10: float
    p50: float
    p90: float


class ForecastsUpdated(Event):
    """The forecast the planner should use: from the model when it beats the baseline rule, else the rule (D-03).

    Every hour for the next 24 hours; every 15 minutes for the next 2 hours (D-60), from the 2-hour model once
    there is enough 15-minute history, before that from the 24-hour forecast in use.
    """

    issued_at: datetime
    quantity: Literal["consumption", "non_controllable", "pv", "heat_pump"]
    horizon: Literal["24h", "2h"] = "24h"
    method: str  # "baseline", "24h" (2 hours taken from the 24-hour forecast) or the model version, e.g. "model-v3"
    steps: list[ForecastStep]


class PlanUpdated(Event):
    """A new plan, with what the dashboards show of it (HOUSE-111): each device's mean kW hour by hour (the
    battery positive when charging), the advice, the saving so far today and this month, the comfort now."""

    plan_id: int
    computed_at: datetime
    estimated_cost_eur: float
    estimated_saving_eur: float
    fallback: bool
    starts_at: datetime | None = None
    devices: dict[str, list[float]] = {}
    advice: list[str] = []
    saving_today_eur: float | None = None
    saving_month_eur: float | None = None
    comfort: dict | None = None


class CommandRequest(Event):
    """A step of the plan for a device in automatic mode, as a Home Assistant service call (HOUSE-118).

    ``expect`` is what the entity must show once the call is done: its state, or an attribute and its value; the
    connector reads it back and reports whether the device followed."""

    command_id: int
    device: str
    entity: str
    domain: str
    service: str
    data: dict = {}
    expect: dict = {}


class CommandResult(Event):
    """What became of a command (HOUSE-119): sent or failed by the connector, then confirmed when the entity shows
    what was asked, not followed when it does not, overridden when someone changed it by hand afterwards, replaced
    when a newer command for the same entity came before it was read back."""

    command_id: int
    device: str
    result: Literal["sent", "failed", "confirmed", "not_followed", "overridden", "replaced"]
    detail: str | None = None


class Notification(Event):
    """A message for the family. One the planner's rules decided (D-72) carries its ``kind`` and ``facts``: the
    connector may have the assistant reword it, and sends the message itself when the assistant cannot."""

    title: str
    message: str
    kind: str | None = None
    facts: dict | None = None


class TrainingDecision(Event):
    """The administrator's answer when a sudden drift held back a training (D-51), or to the question "has
    something changed at home since day X?" (``kind`` "change", D-61): yes is ``approve``."""

    quantity: Literal["consumption", "non_controllable", "pv", "heat_pump"]
    approve: bool
    kind: Literal["level", "change"] = "level"


class Period(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["exceptional", "change", "managed"]
    quantity: str | None = None
    start: datetime
    end: datetime


class PeriodsChanged(Event):
    """Every exceptional period and change in the home, from the annotations (D-61). Published retained."""

    periods: list[Period]


class DevicesUpdated(Event):
    """The model of every device the plan may control, fitted on the home's history (D-69). Published retained.

    ``models`` maps a device id to {"kind", "ready", "reason", "fitted_at", "params"}: a device whose model is
    not ready stays out of the plan, on its own controller."""

    models: dict[str, dict]


class Span(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: datetime
    end: datetime


class PresenceUpdated(Event):
    """Home empty and night now, from the sources the people chose (D-41), and the periods the home was empty
    (the latest still open ends far ahead). Published retained, on every change and every hour (HOUSE-104).

    ``declared`` is false when no source of home empty is enabled: then nothing reads the alarm features."""

    at: datetime
    declared: bool
    away: bool
    night: bool
    away_by: str | None = None
    night_by: str | None = None
    empty: list[Span] = []
    schedule: dict | None = None  # the sleep schedule, the last source of the night


class CycleRequested(Event):
    """A cycle the family asks to start when convenient, ending by ``finish_by`` (HOUSE-105): from the Home
    Assistant entity of the device, the time the person set."""

    device: str
    finish_by: datetime


class DeviceState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    device: str
    quantity: Literal["soc_kwh", "battery_kw", "tank_c"]
    value: float
    measured_at: datetime


class StateUpdated(Event):
    """The measured state of the battery and of the tank, as the sensors read it now (HOUSE-108): the charge in
    kWh, the battery's power (positive when charging), the tank's mean temperature."""

    states: list[DeviceState]


class RulesChanged(Event):
    """Every rule of the home at once, from the pages (D-37), the presence and night sources (D-41) and how much
    comfort weighs in the plan (D-68).

    Published retained: a planner that starts later, or again after a new home file, still receives it.
    """

    profile: Literal["saving", "balanced", "comfort"]
    rules: list[dict]
    comfort_level: Literal["saving", "balanced", "comfort"] = "balanced"
    presence: dict | None = None
    changed_by: str | None = None


class HistoryProgress(Event):
    """How much of an imported history the connector has still to rebuild and send (HOUSE-158): told to the PC,
    whose page shows a bar and says to study once it is all in. Published retained, every run of the connector."""

    days_left: int = Field(ge=0)
    minutes_left: int = Field(ge=0)
    percent: int = Field(ge=0, le=100)
