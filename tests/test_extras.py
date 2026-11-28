"""Extra sensors as inputs of the models, kept by the study only when they help (HOUSE-109).

On the synthetic home: an on/off sensor that tells when guests are in drives the consumption, another one is pure
noise. The study keeps the first and drops the second; without extras the features and tables do not change.
"""

import json
from datetime import timedelta
from types import SimpleNamespace

import numpy as np
import pytest
import yaml
from conftest import EXAMPLE
from synthetic import HOUR, START, home
from test_device_models import FakeBus
from test_setup import draft

from housemind.common.config import ConfigError, load_config
from housemind.common.store import open_store
from housemind.connector.extras import read_binary
from housemind.connector.probe import candidates, problems_of
from housemind.connector.schema import MIGRATIONS as CONNECTOR
from housemind.connector.series import extra_series
from housemind.forecaster.data import Home, build_inputs, kept_extras, weather_from_dict
from housemind.forecaster.features import extra_names, present, table
from housemind.forecaster.model import PARAMS, home_inputs
from housemind.forecaster.schema import MIGRATIONS as FORECASTER
from housemind.trainer import study
from housemind.web.setup import home_file

DAYS = 84
NOW = START + timedelta(days=DAYS)


def guests_home(seed=5):
    """Consumption with guests now and then (1 kW more for days at a time), the guests sensor and a noise one."""
    load, _, weather = home(DAYS, seed=seed)
    rng = np.random.default_rng(seed)
    hours = sorted(load)
    guests, on, left = {}, False, 0
    for t in hours:
        if left == 0:
            on, left = bool(rng.random() < 0.4), int(rng.integers(36, 96))
        left -= 1
        guests[t] = 1.0 if on else 0.0
        load[t] += 1.0 * on
    noise = {t: float(rng.random() < 0.5) for t in hours}
    return load, weather, guests, noise


def payload(load, guests, noise):
    def pairs(values):
        return [[t.isoformat(), v] for t, v in sorted(values.items())]

    return {
        "quantity": "consumption",
        "timezone": "Europe/Rome",
        "now": NOW.isoformat(),
        "observations": pairs(load),
        "weather": [],
        "extra": {"extra:guests": pairs(guests), "extra:noise": pairs(noise)},
    }


def with_extras(tmp_path, extras):
    raw = load_config(EXAMPLE).model_dump(mode="json", by_alias=True, exclude_none=True)
    raw["sensors"]["extras"] = extras
    path = tmp_path / "home.yaml"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True))
    return load_config(path)


GUESTS = {"name": "guests", "source": "binary_sensor.guest_room_occupancy", "kind": "presence"}


def test_an_extra_sensor_is_declared_with_its_kind(tmp_path):
    config = with_extras(
        tmp_path, [GUESTS, {"name": "attic", "source": "sensor.attic", "kind": "temperature", "unit": "°C"}]
    )
    assert [e.name for e in config.sensors.extras] == ["guests", "attic"]
    assert ("extra", config.sensors.extras[0].sensor()) in config.sensors.all()
    assert Home.of(config).extras == ("guests", "attic") and "extra:guests" not in Home.of(config).sources()
    with pytest.raises(ConfigError, match="unit"):
        with_extras(tmp_path, [{"name": "attic", "source": "sensor.attic", "kind": "temperature", "unit": "W"}])
    with pytest.raises(ConfigError, match="same name"):
        with_extras(tmp_path, [GUESTS, {**GUESTS, "source": "binary_sensor.other"}])


@pytest.mark.requirement("RF-04")
def test_the_setup_page_adds_extra_sensors(tmp_path):
    states = [{"entity_id": "binary_sensor.guest_room_occupancy", "state": "off", "attributes": {}}]
    (found,) = candidates(states)
    assert found.config_kind == "on_off" and problems_of(found) == []  # read from its state, no statistics
    base = draft()
    sensors = {**base["sensors"], "binary_sensor.guest_room_occupancy": {"kind": "on_off", "unit": "on/off"}}
    page = {**base, "sensors": sensors, "boxes": {**base["boxes"], "extras": ["binary_sensor.guest_room_occupancy"]}}
    (extra,) = home_file(page)["sensors"]["extras"]
    assert extra == {"name": "guest_room_occupancy", "source": GUESTS["source"], "kind": "presence", "unit": "on/off"}


def test_the_connector_reads_on_off_extras_from_their_state(tmp_path):
    config = with_extras(tmp_path, [GUESTS])
    db = open_store(tmp_path / "connector.sqlite", CONNECTOR)
    service = SimpleNamespace(name="connector", db=db, config=config, bus=FakeBus())

    class States:
        def call(self, kind, **payload):
            return [{"entity_id": GUESTS["source"], "state": "on"}, {"entity_id": "light.x", "state": "on"}]

    for minutes in range(0, 125, 5):
        assert read_binary(service, NOW + timedelta(minutes=minutes), States()) == 1
    later = NOW + 2 * HOUR
    points = extra_series(config.sensors.extras[0])(db, config, "15min", NOW.isoformat(), later.isoformat())
    assert points and points[0].kw == 1.0  # on the whole quarter


@pytest.mark.requirement("RF-09")
def test_without_extras_the_features_do_not_change_and_extras_read_only_the_past():
    sources = {"target", "calendar", "weather", "irradiance", "outdoor_temperature"}
    assert present("consumption", "24h", sources) == present("consumption", "24h", sources | set())
    with_guests = present("consumption", "24h", sources | {"extra:guests"})
    assert with_guests[: len(present("consumption", "24h", sources))] == present("consumption", "24h", sources)
    assert (
        with_guests[-4:]
        == extra_names({"extra:guests"})
        == [
            "x_guests_now",
            "x_guests_mean_3h",
            "x_guests_mean_24h",
            "x_guests_yesterday",
        ]
    )
    load, weather, guests, _ = guests_home()
    home_ = Home.of("Europe/Rome")

    def rows(values):
        series = {"target": load, "extra:guests": values}
        inputs = build_inputs(home_, series, weather_from_dict(weather), START, NOW, HOUR, 24)
        return table("consumption", "24h", inputs, np.array([24 * 30]), training=False)

    plain = table(
        "consumption", "24h", build_inputs(home_, {"target": load}, weather_from_dict(weather), START, NOW, HOUR, 24),
        np.array([24 * 30]), training=False,
    )  # fmt: skip
    found = rows(guests)
    assert all(np.array_equal(plain[c], found[c], equal_nan=True) for c in plain)  # the other inputs are the same
    issue = START + 24 * 30 * HOUR
    future = {t: (5.0 if t >= issue else v) for t, v in guests.items()}  # the future changes, the inputs do not
    assert all(np.array_equal(found[c], rows(future)[c], equal_nan=True) for c in extra_names({"extra:guests"}))


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(study, "FOLDS", 3)


@pytest.mark.requirement("RF-07")
def test_the_study_keeps_a_useful_extra_and_drops_a_noise_one(quick):
    load, _, guests, noise = guests_home()
    inputs, _, now, _ = study.unpack(payload(load, guests, noise))
    spec = study.spec_for("consumption", "24h", inputs.sources())
    rows = study.table("consumption", "24h", inputs, np.arange(7 * 24, inputs.position(NOW - 24 * HOUR), 4))
    folds = study.make_folds(inputs, rows, now)
    params = {**PARAMS, "nthread": 2, "seed": 0}
    kept, report = study.choose_extras(rows, spec, folds, inputs, None, None, params, "consumption")
    assert kept == ["guests"], report
    assert report["importance"]["guests"] > report["importance"]["noise"]
    assert report["pinball_with_kept"] < report["pinball_without"] and report["gain"] > 0


def test_production_reads_only_the_kept_extras_and_drops_one_that_disappears(tmp_path):
    config = with_extras(tmp_path, [GUESTS, {"name": "noise", "source": "binary_sensor.noise", "kind": "on_off"}])
    db = open_store(tmp_path / "forecaster.sqlite", FORECASTER)
    with db:
        db.execute(
            "INSERT INTO studies (quantity, horizon, reason, status, requested_at, settings)"
            " VALUES ('consumption', '24h', 'first study', 'done', ?, ?)",
            (NOW.isoformat(), json.dumps({"extras": ["guests"]})),
        )
        db.executemany(
            "INSERT INTO observations (quantity, start, kw) VALUES (?, ?, ?)",
            [
                (q, (START + k * HOUR).isoformat(), 1.0)
                for q in ("consumption", "extra:guests", "extra:noise")
                for k in range(48)
            ],
        )
    home_ = Home.of(config)
    assert kept_extras(db, "consumption", home_) == ["extra:guests"]
    inputs = home_inputs(db, "consumption", home_, START, START + 48 * HOUR)
    assert "extra:guests" in inputs.series and "extra:noise" not in inputs.series
    gone = Home.of(with_extras(tmp_path, [{"name": "noise", "source": "binary_sensor.noise", "kind": "on_off"}]))
    assert kept_extras(db, "consumption", gone) == []  # its model no longer fits: put aside, a study asked (HOUSE-96)
