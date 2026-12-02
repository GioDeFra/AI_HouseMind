"""A first look at a real Home Assistant, read only (HOUSE-83).

    python -m housemind.connector.probe --env .env --out reports

It asks Home Assistant what it has (entities, long-term statistics, the Energy panel, the place of the home)
and writes two local files: a report of the sensors HouseMind could use, with what is wrong with them and
how to fix it, and a proposed home file built from the Energy panel. It never writes anything in Home
Assistant: only the commands in READ_ONLY can be sent. Nothing leaves the PC; the report folder is ignored
by Git, since it names the devices of the home.
"""

import argparse
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from housemind.common.config import UNITS, ConfigError, Kind, load_config
from housemind.common.settings import Settings
from housemind.connector.homeassistant import HomeAssistant, statistic_time

log = logging.getLogger(__name__)

READ_ONLY = {
    "get_config",
    "get_states",
    "energy/get_prefs",
    "recorder/list_statistic_ids",
    "recorder/statistics_during_period",
}
HISTORY_FROM = datetime(2000, 1, 1, tzinfo=UTC)
RECENT = timedelta(days=12)  # Home Assistant keeps the 5-minute statistics for about ten days
DEVICE_CLASSES = {"power": Kind.POWER, "energy": Kind.ENERGY, "temperature": Kind.TEMPERATURE}
DEVICE_CLASSES["humidity"] = Kind.HUMIDITY
# a battery's charge: as a share (device class battery) or as the energy stored (HOUSE-108)
DEVICE_CLASSES["battery"] = DEVICE_CLASSES["energy_storage"] = Kind.STATE_OF_CHARGE


class ReadOnly:
    """Home Assistant through a guard: any command outside READ_ONLY is refused before it is sent."""

    def __init__(self, ha):
        self.ha = ha

    def call(self, kind, **payload):
        if kind not in READ_ONLY:
            raise PermissionError(f"the probe does not send {kind}")
        return self.ha.call(kind, **payload)


@dataclass
class Candidate:
    entity: str
    name: str
    kind: Kind
    unit: str | None
    state: str
    state_class: str | None
    history_days: int = 0
    five_minute_days: int = 0
    has_statistics: bool | None = None  # any statistic at all, even of a few hours; None: as many days as history
    problems: list = field(default_factory=list)

    @property
    def config_kind(self):
        """Kind in the home file: an energy meter that only grows is a counter."""
        if self.kind == Kind.ENERGY and self.state_class == "total_increasing":
            return Kind.COUNTER
        return self.kind


def candidates(states):
    """Sensors HouseMind could read: power, energy, temperature and humidity."""
    found = []
    for s in states:
        attributes = s.get("attributes", {})
        if s["entity_id"].startswith("binary_sensor."):  # on or off: an extra input of the models (HOUSE-109)
            found.append(
                Candidate(
                    entity=s["entity_id"],
                    name=attributes.get("friendly_name", s["entity_id"]),
                    kind=Kind.ON_OFF,
                    unit="on/off",
                    state=s.get("state", ""),
                    state_class=None,
                )
            )
            continue
        if not s["entity_id"].startswith("sensor."):
            continue
        kind = DEVICE_CLASSES.get(attributes.get("device_class"))
        if kind is None:
            continue
        found.append(
            Candidate(
                entity=s["entity_id"],
                name=attributes.get("friendly_name", s["entity_id"]),
                kind=kind,
                unit=attributes.get("unit_of_measurement"),
                state=s.get("state", ""),
                state_class=attributes.get("state_class"),
            )
        )
    return sorted(found, key=lambda c: c.entity)


def problems_of(c):
    """What keeps HouseMind from using a sensor, and how to fix it."""
    found = []
    if c.kind == Kind.ON_OFF:  # read from its state every five minutes, no statistics needed (HOUSE-109)
        return ["state is unavailable right now"] if c.state in ("unavailable", "unknown", "") else []
    if c.state_class is None:
        found.append("no state_class: Home Assistant keeps no statistics of it, set state_class in its integration")
    if c.unit not in UNITS[c.config_kind]:
        found.append(
            f"unit {c.unit!r} not accepted for {c.config_kind} (accepted: {', '.join(sorted(UNITS[c.config_kind]))})"
        )
    if c.kind == Kind.ENERGY and c.state_class == "measurement":
        found.append("energy with state_class measurement: it should be total or total_increasing")
    if c.state in ("unavailable", "unknown", ""):
        found.append(f"state is {c.state or 'empty'} right now")
    # a sensor created today has hours of statistics, not yet a whole day: enough to choose it, its past can come
    # from a CSV file (HOUSE-145)
    has = c.has_statistics if c.has_statistics is not None else c.history_days > 0
    if c.state_class is not None and not has:
        found.append("no long-term statistics yet")
    return found


def days_with_data(ha, entities, start, end, period):
    """{entity: whole days between its first statistic and ``end``}."""
    if not entities:
        return {}
    result = ha.call(
        "recorder/statistics_during_period",
        start_time=start.isoformat(),
        end_time=end.isoformat(),
        statistic_ids=entities,
        period=period,
        types=["mean", "sum"],
    )
    return {e: (end - statistic_time(rows[0]["start"])).days for e, rows in (result or {}).items() if rows}


def energy_sources(prefs):
    """(grid import, grid export, solar, battery in, battery out, devices) from the Energy panel."""
    grid_in, grid_out, solar, devices = [], [], [], []
    for source in (prefs or {}).get("energy_sources", []):
        if source.get("type") == "grid":
            # older Home Assistant versions list flows; newer ones have one grid source per meter
            grid_in += [f["stat_energy_from"] for f in source.get("flow_from", [])]
            grid_out += [f["stat_energy_to"] for f in source.get("flow_to", [])]
            grid_in += [source["stat_energy_from"]] if source.get("stat_energy_from") else []
            grid_out += [source["stat_energy_to"]] if source.get("stat_energy_to") else []
        elif source.get("type") == "solar":
            solar.append(source["stat_energy_from"])
    devices = [d["stat_consumption"] for d in (prefs or {}).get("device_consumption", [])]
    return grid_in, grid_out, solar, devices


def sensor_entry(c):
    return {"source": c.entity, "kind": str(c.config_kind), "unit": c.unit}


def proposed_home(config, prefs, found):
    """A home file to start from: the place from Home Assistant, the sensors from the Energy panel."""
    usable = {c.entity: c for c in found if not problems_of(c)}
    grid_in, grid_out, solar, devices = energy_sources(prefs)
    sensors = {}
    if grid_in and grid_in[0] in usable:
        sensors["grid_import"] = sensor_entry(usable[grid_in[0]])
        sensors["consumption"] = {"from": "balance"}
    if grid_out and grid_out[0] in usable:
        sensors["grid_export"] = sensor_entry(usable[grid_out[0]])
    pv = [sensor_entry(usable[e]) for e in solar if e in usable]
    if pv:
        sensors["pv"] = pv
    submeters = [sensor_entry(usable[e]) for e in devices if e in usable]
    if submeters:
        sensors["submeters"] = submeters
    if "consumption" not in sensors:
        power = [c for c in usable.values() if c.kind == Kind.POWER]
        sensors["consumption"] = sensor_entry(power[0]) if power else {"from": "submeters"}
    return {
        "version": 1,
        "home": {
            "name": config.get("location_name") or "My home",
            "latitude": round(config.get("latitude", 0.0), 2),  # two decimals are enough for the weather
            "longitude": round(config.get("longitude", 0.0), 2),
            "timezone": config.get("time_zone", "UTC"),
            "holidays": config.get("country"),
        },
        "tariff": {"type": "time_bands", "buy_eur_kwh": {"F1": 0.30, "F2": 0.27, "F3": 0.24}, "sell_eur_kwh": 0.10},
        "sensors": sensors,
        "devices": [
            {"id": "battery", "kind": "battery", "capacity_kwh": 10, "max_charge_kw": 5, "max_discharge_kw": 5}
        ],
    }


def probe(ha, now):
    """Everything the report needs, asked to Home Assistant with read-only commands."""
    ha = ReadOnly(ha)
    config = ha.call("get_config")
    found = candidates(ha.call("get_states"))
    try:
        prefs = ha.call("energy/get_prefs")
    except Exception:  # an Energy panel never set up answers with an error
        prefs = None
    listed = {s["statistic_id"] for s in ha.call("recorder/list_statistic_ids")}
    with_stats = [c.entity for c in found if c.entity in listed]
    history = days_with_data(ha, with_stats, HISTORY_FROM, now, "day")
    recent = days_with_data(ha, with_stats, now - RECENT, now, "5minute")
    for c in found:
        c.history_days, c.five_minute_days = history.get(c.entity, 0), recent.get(c.entity, 0)
        c.has_statistics = c.entity in history or c.entity in recent
        c.problems = problems_of(c)
    return config, prefs, found


def report_text(config, prefs, found, home, home_problem, now):
    grid_in, grid_out, solar, devices = energy_sources(prefs)
    lines = [
        f"# Home Assistant of {config.get('location_name', 'the home')}, read on {now:%Y-%m-%d %H:%M} UTC",
        "",
        f"Home Assistant {config.get('version', '?')}, time zone {config.get('time_zone', '?')},"
        f" temperatures in {config.get('unit_system', {}).get('temperature', '?')}.",
        "",
        "## Energy panel",
        "",
        "Not set up: HouseMind cannot propose the main sensors, choose them by hand."
        if prefs is None
        else f"Grid import {grid_in or '-'}, grid export {grid_out or '-'}, solar {solar or '-'},"
        f" {len(devices)} devices.",
        "",
        "## Sensors",
        "",
        "| Entity | Kind | Unit | state_class | Days of history | Days at 5 min | Problems |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in found:
        problems = "<br>".join(c.problems) or "ok"
        lines.append(
            f"| `{c.entity}` | {c.config_kind} | {c.unit or '-'} | {c.state_class or '-'} | {c.history_days}"
            f" | {c.five_minute_days} | {problems} |"
        )
    usable = sum(1 for c in found if not c.problems)
    lines += [
        "",
        f"{usable} of {len(found)} sensors can be used as they are.",
        "",
        "## Proposed home file",
        "",
        "Written next to this report. The tariff and the battery are examples: replace them with the home's."
        if home_problem is None
        else f"Written next to this report, but it does not pass the checks yet: {home_problem}",
    ]
    return "\n".join(lines) + "\n"


def write_report(config, prefs, found, out, now):
    """Write the report and the proposed home file in ``out``; return their paths."""
    out.mkdir(parents=True, exist_ok=True)
    home = proposed_home(config, prefs, found)
    home_path = out / f"home-{now:%Y%m%d}.yaml"
    home_path.write_text(yaml.safe_dump(home, sort_keys=False, allow_unicode=True), encoding="utf-8")
    try:
        load_config(home_path)
        home_problem = None
    except ConfigError as e:
        home_problem = str(e)
    report_path = out / f"probe-{now:%Y%m%d}.md"
    report_path.write_text(report_text(config, prefs, found, home, home_problem, now), encoding="utf-8")
    return report_path, home_path


def read_env(path):
    """KEY=VALUE lines of a .env file, without printing any of them."""
    values = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("'\"")
    return values


def main():
    logging.basicConfig(level="INFO", format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--env", default=".env", help="file with HA_URL and HA_TOKEN")
    parser.add_argument("--out", default="reports", type=Path, help="folder of the report (ignored by Git)")
    args = parser.parse_args()
    settings = Settings.from_env(read_env(args.env))
    if not (settings.ha_url and settings.ha_token):
        raise SystemExit(f"HA_URL and HA_TOKEN are needed in {args.env}")
    now = datetime.now(UTC)
    with HomeAssistant(settings.ha_url, settings.ha_token) as ha:
        config, prefs, found = probe(ha, now)
    report, home = write_report(config, prefs, found, args.out, now)
    log.info("%d sensors looked at; report %s, proposed home file %s", len(found), report, home)


if __name__ == "__main__":
    main()
