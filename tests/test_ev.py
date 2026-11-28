"""Is there an electric car? (HOUSE-115, D-44): long blocks of a few kW ask the administrator, a yes proposes it."""

from datetime import timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from conftest import EXAMPLE
from synthetic import START, home
from test_device_models import FakeBus
from test_forecaster import receive
from test_setup import FakeConnector, web_settings

from housemind.common.config import load_config
from housemind.common.store import open_store
from housemind.forecaster.ev import charging_blocks, check_ev, pending
from housemind.forecaster.job import Forecaster
from housemind.forecaster.schema import MIGRATIONS
from housemind.forecaster.status_api import StatusApi
from housemind.web.server import Web

ROME = ZoneInfo("Europe/Rome")
DAYS = 50
NOW = START + timedelta(days=DAYS)


def with_car(load, nights=(40, 43, 46, 48)):
    """The same home with a car charging 4 hours at 3.7 kW on a few evenings."""
    found = dict(load)
    for day in nights:
        for h in range(4):
            t = START + timedelta(days=day, hours=19 + h)
            found[t] = found[t] + 3.7
    return found


@pytest.fixture
def db(tmp_path):
    return open_store(tmp_path / "forecaster.sqlite", MIGRATIONS)


def test_a_car_charging_leaves_long_blocks_in_the_consumption():
    load, _, _ = home(DAYS)
    assert charging_blocks(load, NOW) == []  # an ordinary home: nothing
    blocks = charging_blocks(with_car(load), NOW)
    assert len(blocks) == 4 and all(hours >= 2 and 3.0 <= kw <= 4.5 for _, hours, kw in blocks)


@pytest.mark.requirement("RF-04")
def test_the_administrator_is_asked_once_and_a_no_waits_three_months(db):
    load, _, weather = home(DAYS)
    receive(db, "consumption", with_car(load), weather)
    config = load_config(EXAMPLE)
    found = check_ev(db, config, NOW, ROME)
    assert found["days"] == 4 and 3.0 <= found["kw"] <= 4.5
    assert check_ev(db, config, NOW + timedelta(days=1), ROME) is None  # already asked
    db.execute("UPDATE questions SET status = 'no', answered_at = ?", (NOW.isoformat(),))
    assert check_ev(db, config, NOW + timedelta(days=30), ROME) is None
    car = config.devices[0].model_copy(update={"id": "car", "kind": "ev_charger", "capacity_kwh": 50, "max_kw": 7.4})
    with_ev = config.model_copy(update={"devices": [*config.devices, car]})
    db.execute("UPDATE questions SET status = 'yes'")
    assert check_ev(db, with_ev, NOW, ROME) is None and pending(db)["status"] == "done"  # the car is in the file


def test_the_forecaster_asks_with_a_notification(db, tmp_path):
    load, _, weather = home(DAYS)
    receive(db, "consumption", with_car(load), weather)
    service = SimpleNamespace(name="forecaster", db=db, config=load_config(EXAMPLE), bus=FakeBus())
    Forecaster(tmp_path / "models", clock=lambda: NOW).ask_about_car(service, NOW, SimpleNamespace(tz=ROME))
    (topic, event, _) = service.bus.sent[0]
    assert topic == "housemind/notifications/send" and "auto elettrica" in event.message


class Forecasts(FakeConnector):
    def __init__(self, api):
        super().__init__()
        self.api = api

    def get(self, path):
        if path == "/questions":
            return self.api.questions(None)
        return super().get(path)


@pytest.mark.requirement("RF-04")
def test_a_yes_proposes_the_car_in_the_setup(db, tmp_path):
    load, _, weather = home(DAYS)
    receive(db, "consumption", with_car(load), weather)
    check_ev(db, load_config(EXAMPLE), NOW, ROME)
    api = StatusApi(
        SimpleNamespace(database=lambda name: tmp_path / "forecaster.sqlite"), ["consumption"], clock=lambda: NOW
    )
    (question,) = api.questions(None)["questions"]
    assert question["status"] == "pending" and question["details"]["days"] == 4
    web = Web(web_settings(tmp_path), clients={"connector": FakeConnector(), "forecaster": Forecasts(api)})
    assert web.proposed_devices() == []  # not before the answer
    assert api.answer(SimpleNamespace(params={"kind": "ev"}, body={"yes": True}))["status"] == "yes"
    (car,) = web.proposed_devices()
    assert car["kind"] == "ev_charger" and car["unconfirmed"] and 3.0 <= car["max_kw"] <= 4.5
    with pytest.raises(ValueError):
        api.answer(SimpleNamespace(params={"kind": "boat"}, body={"yes": True}))
