"""The shared feature module against the notebooks' own code (HOUSE-92, D-55).

On a synthetic home in CI, and on the NIST tables when they are on this machine (licensed, never in CI). The
synthetic home crosses a clock change, has gaps and an alarm, so the local-clock routine and the missing values
are exercised too.
"""

import json
import os
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pytest
from conftest import ROOT

from housemind.common.holidays import easter, holiday_dates
from housemind.forecaster.features import (
    FEATURES_VERSION,
    Inputs,
    anchors,
    catalogue,
    present,
    signature,
    table,
)

pd = pytest.importorskip("pandas")
import nist_reference as reference  # noqa: E402 - needs pandas

NY = "America/New_York"
START = datetime(2026, 2, 1, 5, tzinfo=UTC)  # midnight in New York; the clocks go forward on 8 March
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data")) / "NIST" / "processed"


def synthetic(h, days=45, seed=1):
    rng = np.random.default_rng(seed)
    n = days * 24 * h
    grid = pd.date_range(START, periods=n, freq=f"{60 // h}min", tz="UTC")
    hour = np.asarray(grid.tz_convert(NY).hour, dtype=float)
    load = 0.4 + 1.2 * ((hour >= 18) & (hour <= 21)) + rng.normal(0, 0.1, n).clip(-0.3)
    load[rng.random(n) < 0.03] = np.nan  # gaps
    sun = np.clip(np.sin(np.pi * (hour - 6) / 12), 0, None) * rng.uniform(0.3, 1.0, n)
    pv = 4 * sun + rng.normal(0, 0.05, n) * (sun > 0)
    temp = 5 + 8 * np.sin(np.pi * hour / 24) + rng.normal(0, 1, n)
    heat = np.clip(1.5 - 0.1 * temp + rng.normal(0, 0.3, n), 0, None)
    indoor = 21 + rng.normal(0, 0.4, n)
    humidity = 45 + rng.normal(0, 3, n)
    leads = 24 if h == 1 else 8  # the leads of the notebooks: 24 hours, or 8 quarter-hours
    forecast = {
        "temp_forecast": np.stack([np.roll(temp, -k) + rng.normal(0, 1, n) for k in range(leads)], axis=1),
        "sun_forecast": np.stack([np.roll(sun, -k) * rng.uniform(0.8, 1.2, n) for k in range(leads)], axis=1),
    }
    away = [(START + timedelta(days=d, hours=13), START + timedelta(days=d, hours=21)) for d in range(0, days, 2)]
    intervals = np.array([[a.timestamp(), b.timestamp()] for a, b in away])
    return (
        grid,
        {"load": load, "pv": pv, "sun": sun, "temp": temp, "heat": heat, "indoor": indoor, "rh": humidity},
        (
            forecast,
            intervals,
        ),
    )


def compare(module_rows, reference_rows, names):
    found = pd.DataFrame(module_rows)
    assert len(found) == len(reference_rows) > 0
    np.testing.assert_array_equal(found["issue"].to_numpy(), reference_rows["issue"].to_numpy())
    np.testing.assert_array_equal(found["target"].to_numpy(), reference_rows["target"].to_numpy())
    for name in names:
        np.testing.assert_allclose(
            found[name].to_numpy(dtype=float),
            reference_rows[name].to_numpy(dtype=float),
            rtol=1e-6,
            atol=1e-9,
            equal_nan=True,
            err_msg=name,
        )


@pytest.mark.requirement("RF-07")
@pytest.mark.parametrize("h", [1, 4])
def test_consumption_features_equal_the_notebook(h):
    grid, s, (_, intervals) = synthetic(h)
    holidays = {date(2026, 2, 16)}
    horizon = "24h" if h == 1 else "2h"
    inputs = Inputs(START, timedelta(minutes=60 // h), ZoneInfo(NY), {"target": s["load"]}, holidays=holidays)
    inputs.presence = intervals
    issues = np.arange(28 * 24 * h + 3, len(grid) - 24 * h, 5)
    found = table("consumption", horizon, inputs, issues)
    expected = reference.consumption_rows(s["load"], grid, NY, holidays, h, 24 if h == 1 else 2, issues, intervals)
    names = [n for n in present("consumption", horizon, inputs.sources())]
    assert {"holiday", "armed_now", "now_vs_usual", "weekday_4w_median"} <= set(names)
    assert ("trend_15m" in names) == (h == 4)
    compare(found, expected, [*names, "scale", "y", "y_norm"])


@pytest.mark.requirement("RF-06")
@pytest.mark.parametrize("h", [1, 4])
def test_pv_features_equal_the_notebook(h):
    grid, s, (forecast, _) = synthetic(h)
    horizon = "24h" if h == 1 else "2h"
    leads = 24 * h if h == 1 else 8
    series = {"target": s["pv"], "irradiance": s["sun"], "outdoor_temperature": s["temp"]}
    fc = {"temperature": forecast["temp_forecast"], "irradiance": forecast["sun_forecast"]}
    inputs = Inputs(START, timedelta(minutes=60 // h), ZoneInfo(NY), series, fc, latitude=39.1, longitude=-77.2)
    inputs.measured_weather = True
    issues = np.arange(15 * 24 * h, len(grid) - 24 * h, 7)
    found = table("pv", horizon, inputs, issues)
    ref_series = {"target": s["pv"], "sun": s["sun"], "temp": s["temp"]}
    window = 3 if h == 1 else 5
    expected = reference.pv_rows(ref_series, grid, NY, forecast, 39.1, -77.2, h, 24 if h == 1 else 2, issues, window)
    names = present("pv", horizon, inputs.sources())
    assert len(names) == len(catalogue("pv", horizon)) and leads == found["lead"].max()
    columns = ["physical", "smart_persistence", "physical_measured", "k_sun_target_measured", "hour"]
    compare(found, expected, [*names, *columns])


@pytest.mark.requirement("RF-07")
@pytest.mark.parametrize("h", [1, 4])
def test_heat_pump_features_equal_the_notebook(h):
    grid, s, (forecast, intervals) = synthetic(h)
    horizon = "24h" if h == 1 else "2h"
    in_event = np.zeros(len(grid), dtype=bool)
    in_event[30 * 24 * h : 31 * 24 * h] = True
    target = np.where(in_event, np.nan, s["heat"])
    series = {
        "target": target,
        "outdoor_temperature": s["temp"],
        "irradiance": s["sun"],
        "indoor_temperature": s["indoor"],
        "rooms": s["indoor"] + 0.5,
        "indoor_humidity": s["rh"],
    }
    fc = {"temperature": forecast["temp_forecast"], "irradiance": forecast["sun_forecast"]}
    inputs = Inputs(START, timedelta(minutes=60 // h), ZoneInfo(NY), series, fc, presence=intervals, excluded=in_event)
    issues = np.arange(7 * 24 * h + 1, len(grid) - 24 * h, 5)
    found = table("heat_pump", horizon, inputs, issues)
    ref_series = {
        "target": target,
        "temp": s["temp"],
        "sun": s["sun"],
        "thermostat": s["indoor"],
        "house": s["indoor"] + 0.5,
        "humidity": s["rh"],
    }
    expected = reference.heat_pump_rows(
        ref_series, grid, NY, forecast, h, 24 if h == 1 else 2, issues, in_event, intervals
    )
    names = present("heat_pump", horizon, inputs.sources())
    assert ("last" in names) == (h == 4) and "armed_now" in names
    compare(found, expected, names)


def test_a_feature_exists_only_when_the_home_has_its_data():
    bare = present("consumption", "24h", {"target"})
    assert "holiday" not in bare and "armed_now" not in bare and "weekday_4w_median" in bare
    assert "holiday" in present("consumption", "24h", {"target", "holidays"})
    pv_bare = present("pv", "24h", {"target"})
    assert "sun_target_forecast" not in pv_bare and "sun_elevation" not in pv_bare and "pv_mean_3h" in pv_bare
    assert anchors("pv", {"target"}) == ["smart_persistence", "yesterday"]
    assert "physical" in anchors("pv", {"target", "weather", "irradiance"})
    heat = present("heat_pump", "24h", {"target", "weather", "outdoor_temperature"})
    assert "temp_path_forecast" in heat and "thermostat_now" not in heat and "sun_now" not in heat
    # the table holds only what the home has, by name
    inputs = Inputs(START, timedelta(hours=1), ZoneInfo(NY), {"target": np.ones(60 * 24)})
    rows = table("consumption", "24h", inputs, np.array([30 * 24]))
    assert "holiday" not in rows and "weekday_4w_mean" in rows


def test_the_signature_carries_version_and_names():
    names = present("pv", "2h", {"target"})
    assert signature("pv", "2h", names) == {"version": FEATURES_VERSION, "kind": "pv", "horizon": "2h", "names": names}


@pytest.mark.requirement("RF-09")
@pytest.mark.parametrize("kind", ["consumption", "pv", "heat_pump"])
@pytest.mark.parametrize("h", [1, 4])
def test_no_feature_reads_the_future(kind, h):
    """Changing every value from the issue time on leaves every input unchanged, but the weather forecasts."""
    grid, s, (forecast, intervals) = synthetic(h)
    horizon = "24h" if h == 1 else "2h"
    source = {"consumption": "load", "pv": "pv", "heat_pump": "heat"}[kind]
    issue = len(grid) // 2 + 3

    def build(shift):
        series = {"target": s[source].copy(), "outdoor_temperature": s["temp"].copy(), "irradiance": s["sun"].copy()}
        series |= {"indoor_temperature": s["indoor"].copy(), "indoor_humidity": s["rh"].copy()}
        for values in series.values():
            values[issue:] += shift
        fc = {"temperature": forecast["temp_forecast"], "irradiance": forecast["sun_forecast"]}
        inputs = Inputs(START, timedelta(minutes=60 // h), ZoneInfo(NY), series, fc, holidays=set())
        inputs.latitude, inputs.longitude, inputs.presence = 45.0, 9.0, intervals
        return table(kind, horizon, inputs, np.array([issue]), training=False)

    before, after = build(0.0), build(5.0)
    for name, values in before.items():
        if name in ("y", "y_norm") or name.endswith("_forecast") or name in ("physical",):
            continue
        np.testing.assert_array_equal(values, after[name], err_msg=name)


def test_holidays():
    assert easter(2026) == date(2026, 4, 5) and easter(2015) == date(2015, 4, 5)
    italy = holiday_dates("it", [2026])
    assert {date(2026, 4, 6), date(2026, 6, 2), date(2026, 12, 8)} <= italy
    us = holiday_dates("US", [2015])
    assert {date(2015, 5, 25), date(2015, 9, 7), date(2015, 11, 26), date(2015, 1, 19)} <= us
    assert holiday_dates("XX", [2026]) == set() and holiday_dates(None, [2026]) == set()


# --- the NIST tables, when they are on this machine -------------------------------------------------------------

nist = pytest.mark.skipif(not (DATA / "Consumption-hour-observations.parquet").exists(), reason="NIST data not here")
NIST_HOLIDAYS = [
    "2015-02-16",
    "2015-05-25",
    "2015-07-03",
    "2015-07-04",
    "2015-09-07",
    "2015-11-26",
    "2015-11-27",
    "2015-12-24",
    "2015-12-25",
    "2016-01-01",
    "2016-01-18",
]
REMOVED = [
    "Load_ClothesWasherPowerWithStandby",
    "Load_DryerPowerTotal",
    "Elec_PowerDishwasher",
    "DHW_HeatPumpWaterHeaterPowerTotal",
    "HVAC_HeatPumpIndoorUnitPower",
    "HVAC_HeatPumpOutdoorUnitPower",
    "HVAC_DehumidifierPower",
]


def nist_grid(h):
    name = "hour" if h == 1 else "15min"
    manifest = json.loads((DATA / f"Consumption-{name}-observations-manifest.json").read_text())
    assert manifest["house_timezone"] == NY
    return name, f"Consumption-{name}-observations.parquet"


def nist_forecast(grid, h):
    stored = pd.read_parquet(DATA / ("Weather-forecast-hour.parquet" if h == 1 else "Weather-forecast-15min.parquet"))
    leads = 24 if h == 1 else 8
    issued_at = grid.get_indexer(pd.to_datetime(stored["issue_utc"], utc=True))
    about = grid.get_indexer(pd.to_datetime(stored["target_utc"], utc=True))
    usable = (issued_at >= 0) & (about >= 0) & (about - issued_at >= 0) & (about - issued_at < leads)
    found = {name: np.full((len(grid), leads), np.nan) for name in ("temp_forecast", "sun_forecast")}
    for name, values in found.items():
        values[issued_at[usable], (about - issued_at)[usable]] = stored[name].to_numpy(dtype=float)[usable]
    return found


@nist
@pytest.mark.requirement("RF-07")
@pytest.mark.parametrize("h", [1, 4])
def test_nist_consumption_features_equal_the_notebook(h):
    _, file = nist_grid(h)
    frame = pd.read_parquet(DATA / file, columns=["available_consumption_W", "is_complete_interval", *REMOVED])
    grid = pd.DatetimeIndex(frame.index.tz_convert("UTC"), freq=None)
    complete = frame["is_complete_interval"].to_numpy()
    whole = np.where(complete, frame["available_consumption_W"].to_numpy() / 1000, np.nan)
    y = np.where(complete, np.clip(whole - frame[REMOVED].to_numpy().sum(axis=1) / 1000, 0, None), np.nan)
    holidays = pd.to_datetime(NIST_HOLIDAYS).date
    issues = np.arange(168 * h, len(grid) - 24 * h, 13 * h)
    expected = reference.consumption_rows(y, grid, NY, holidays, h, 24 if h == 1 else 2, issues)
    inputs = Inputs(
        grid[0].to_pydatetime(), timedelta(minutes=60 // h), ZoneInfo(NY), {"target": y}, holidays=set(holidays)
    )
    horizon = "24h" if h == 1 else "2h"
    found = table("consumption", horizon, inputs, issues)
    compare(found, expected, [*present("consumption", horizon, inputs.sources()), "scale", "y_norm"])


@nist
@pytest.mark.requirement("RF-07")
@pytest.mark.parametrize("h", [1, 4])
def test_nist_pv_and_heat_pump_features_equal_the_notebook(h):
    name, file = nist_grid(h)
    production = pd.read_parquet(DATA / f"PV-{name}.parquet")
    weather = pd.read_parquet(DATA / f"Weather-{name}.parquet")
    rooms = ["IndEnv_RoomTempLRTemp", "IndEnv_RoomTempKitchenTemp", "IndEnv_RoomTempMBRTemp"]
    humidity = ["IndEnv_KitchenRH", "IndEnv_LivingRmRH", "IndEnv_MastBedRmRH"]
    units = ["HVAC_HeatPumpIndoorUnitPower", "HVAC_HeatPumpOutdoorUnitPower"]
    frame = pd.read_parquet(DATA / file, columns=["OutEnv_OutdoorAmbTemp", *units, *rooms, *humidity])
    grid = pd.DatetimeIndex(frame.index.tz_convert("UTC"), freq=None)
    forecast = nist_forecast(grid, h)
    fc = {"temperature": forecast["temp_forecast"], "irradiance": forecast["sun_forecast"]}
    sun, temp = weather["insolation"].to_numpy(dtype=float), frame["OutEnv_OutdoorAmbTemp"].to_numpy(dtype=float)
    step, horizon = timedelta(minutes=60 // h), "24h" if h == 1 else "2h"

    pv = production["pv_kw"].to_numpy(dtype=float)
    inputs = Inputs(
        grid[0].to_pydatetime(), step, ZoneInfo(NY), {"target": pv, "irradiance": sun, "outdoor_temperature": temp}, fc
    )
    inputs.latitude, inputs.longitude, inputs.measured_weather = 39.135, -77.216, True
    issues = np.arange(15 * 24 * h, len(grid) - 24 * h, 11 * h)
    expected = reference.pv_rows(
        {"target": pv, "sun": sun, "temp": temp},
        grid,
        NY,
        forecast,
        39.135,
        -77.216,
        h,
        24 if h == 1 else 2,
        issues,
        3 if h == 1 else 5,
    )
    compare(table("pv", horizon, inputs, issues), expected, [*present("pv", horizon, inputs.sources()), "physical"])

    heat = ((frame[units[0]] + frame[units[1]]) / 1000).to_numpy()
    in_event = np.zeros(len(grid), dtype=bool)
    series = {
        "target": heat,
        "outdoor_temperature": temp,
        "irradiance": sun,
        "indoor_temperature": frame["IndEnv_RoomTempLRTemp"].to_numpy(dtype=float),
        "rooms": frame[rooms].mean(axis=1).to_numpy(),
        "indoor_humidity": frame[humidity].mean(axis=1).to_numpy() * 100,
    }
    inputs = Inputs(grid[0].to_pydatetime(), step, ZoneInfo(NY), series, fc)
    issues = np.arange(168 * h, len(grid) - 24 * h, 11 * h)
    ref_series = {
        "target": heat,
        "temp": temp,
        "sun": sun,
        "thermostat": series["indoor_temperature"],
        "house": series["rooms"],
        "humidity": series["indoor_humidity"],
    }
    expected = reference.heat_pump_rows(ref_series, grid, NY, forecast, h, 24 if h == 1 else 2, issues, in_event)
    compare(table("heat_pump", horizon, inputs, issues), expected, present("heat_pump", horizon, inputs.sources()))
