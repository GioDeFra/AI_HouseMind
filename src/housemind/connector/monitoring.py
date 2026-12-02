"""Monitoring for the family, in Home Assistant (D-53).

The connector listens to the state of every service, the forecast in use and the latest plan, and every
5 minutes writes four sensors in Home Assistant: overall status, age of the newest reading, forecast in use,
estimated saving. For the dashboard (HOUSE-111) it also writes the saving of the day and of the month, the
advice, the plan of each device and the forecasts with their P10-P90 band, hour by hour in the attributes, and
the comfort now; ``deploy/homeassistant/housemind-dashboard.yaml`` is a ready dashboard of them. Their history and graphs are Home Assistant's own. When a service stops answering or the
readings stop arriving, a notification goes to the phone, once per problem, and once more when it is over.
Prometheus and Grafana (deploy/monitoring) are for development and test; this is what the family sees.
"""

import json
import logging
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

from housemind.common.units import to_fahrenheit
from housemind.common.api import ApiError, Client

log = logging.getLogger(__name__)
SERVICES = ("connector", "forecaster", "planner", "assistant", "web")
SILENT_AFTER = timedelta(minutes=3)  # services report every minute
STALE_AFTER = timedelta(minutes=30)  # readings arrive every 5 minutes
WEATHER_STALE_AFTER = timedelta(hours=3)  # a forecast is fetched every hour


def api_url(base_url, path):
    """REST address in Home Assistant; through the Supervisor the prefix is /core/api."""
    return f"{base_url.rstrip('/')}/api/{path}"


def post(base_url, token, path, body, opener=urlopen, timeout_s=10):
    request = Request(  # noqa: S310 - the address comes from the add-on settings, http(s) only
        api_url(base_url, path),
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    if not request.full_url.startswith(("http://", "https://")):
        raise ValueError("Home Assistant address must be http or https")
    with opener(request, timeout=timeout_s) as response:
        return response.status


def get(base_url, token, path, opener=urlopen, timeout_s=10):
    """JSON of a REST address of Home Assistant, such as the state of an entity."""
    request = Request(  # noqa: S310 - the address comes from the add-on settings, http(s) only
        api_url(base_url, path), headers={"Authorization": f"Bearer {token}"}, method="GET"
    )
    if not request.full_url.startswith(("http://", "https://")):
        raise ValueError("Home Assistant address must be http or https")
    with opener(request, timeout=timeout_s) as response:
        return json.loads(response.read())


class Monitor:
    def __init__(self, settings, opener=urlopen):
        self.settings = settings
        self.opener = opener
        self.health = {}
        self.methods = {}
        self.plan = None
        self.problems = set()
        self.newest_weather = None  # the newest live weather forecast, set by the job before each check
        self.home = None  # the home's currency and unit system (HOUSE-145), set by the job too
        self.started = None
        self.forecasts = {}
        url = settings.api_urls.get("assistant")
        self.assistant = Client(url, settings.api_key(), timeout_s=10) if url else None

    # events --------------------------------------------------------------------------------------------
    def on_health(self, service, event):
        self.health[event.source] = event

    def on_forecast(self, service, event):
        if event.horizon == "24h":  # the sensor shows what the day's plan uses
            self.methods[event.quantity] = event.method
            self.forecasts[event.quantity] = event

    def on_plan(self, service, event):
        self.plan = event

    def on_notification(self, service, event):
        """Deliver a notification of the planner or the forecaster to the family's phones; one the rules decided
        is reworded by the assistant when it can (D-72), else sent as the rules wrote it."""
        message = event.message
        if event.facts is not None and self.assistant is not None:
            try:
                message = self.assistant.post("/write", {"template": event.message, "facts": event.facts})["text"]
            except (ApiError, KeyError, TypeError):
                log.info("the assistant did not reword a notification: sent as written")
        self.notify(event.title, message)

    # checks --------------------------------------------------------------------------------------------
    def current_problems(self, now, newest_reading):
        found = set()
        for name in SERVICES:
            event = self.health.get(name)
            if event is None or now - event.sent_at > SILENT_AFTER:
                found.add(f"{name} does not answer")
            elif event.status == "error":
                found.add(f"{name} in error")
        if newest_reading is None or now - newest_reading > STALE_AFTER:
            found.add("no recent reading from Home Assistant")
        # no new weather forecast for three hours: no internet, or Open-Meteo does not answer (HOUSE-144)
        self.started = self.started or now
        weather = self.newest_weather or self.started
        if now - weather > WEATHER_STALE_AFTER:
            found.add("no new weather forecast for 3 hours (no internet?)")
        return found

    def check(self, now, newest_reading):
        """Notify each new problem once, and each problem that is over."""
        found = self.current_problems(now, newest_reading)
        for problem in sorted(found - self.problems):
            self.notify("HouseMind: problem", problem.capitalize() + ".")
        for problem in sorted(self.problems - found):
            self.notify("HouseMind: solved", problem.capitalize() + ": fine again.")
        self.problems = found
        return found

    # Home Assistant --------------------------------------------------------------------------------------
    def configured(self):
        return bool(self.settings.ha_url and self.settings.ha_token)

    def currency(self):
        return self.home.currency if self.home is not None else "EUR"

    def notify(self, title, message):
        if not self.configured():
            log.warning("notification not sent, Home Assistant is not configured: %s", title)
            return
        target = self.settings.notify_service.split(".", 1)[1]
        post(
            self.settings.ha_url,
            self.settings.ha_token,
            f"services/notify/{target}",
            {"title": title, "message": message},
            self.opener,
        )

    def sensors(self, now, newest_reading):
        """The sensors written in Home Assistant: (entity id, state, attributes)."""
        problems = self.current_problems(now, newest_reading)
        age = None if newest_reading is None else round((now - newest_reading).total_seconds() / 60)
        services = {name: (self.health[name].status if name in self.health else "unknown") for name in SERVICES}
        return [
            (
                "sensor.housemind_status",
                "problem" if problems else "ok",
                {"friendly_name": "HouseMind", "problems": sorted(problems), **services},
            ),
            (
                "sensor.housemind_data_age",
                age if age is not None else "unknown",
                {"friendly_name": "HouseMind latest reading", "unit_of_measurement": "min"},
            ),
            (
                "sensor.housemind_forecast",
                self.methods.get("consumption", "none"),
                {"friendly_name": "HouseMind forecast in use", **{f"{q}_method": m for q, m in self.methods.items()}},
            ),
            (
                "sensor.housemind_saving",
                round(self.plan.estimated_saving_eur, 2) if self.plan else "unknown",
                {
                    "friendly_name": "HouseMind expected saving (24 h)",
                    "unit_of_measurement": self.currency(),
                    "safe_plan": self.plan.fallback if self.plan else None,
                },
            ),
        ]

    def dashboard(self):
        """The sensors of the dashboard (HOUSE-111): saving, advice, each device's plan, forecasts, comfort."""
        found = []
        plan = self.plan
        if plan is not None and plan.saving_today_eur is not None:
            for key, value, name in (
                ("saving_today", plan.saving_today_eur, "HouseMind saving today"),
                ("saving_month", plan.saving_month_eur, "HouseMind saving this month"),
            ):
                found.append(
                    (f"sensor.housemind_{key}", value, {"friendly_name": name, "unit_of_measurement": self.currency()})
                )
            found.append(
                (
                    "sensor.housemind_advice",
                    len(plan.advice),
                    {"friendly_name": "HouseMind advice", "advice": plan.advice},
                )
            )
            hours = [
                (plan.starts_at + timedelta(hours=k)).isoformat() for k in range(24)
            ] if plan.starts_at else []  # fmt: skip
            for device, kw in plan.devices.items():
                found.append(
                    (
                        f"sensor.housemind_plan_{device}",
                        kw[0] if kw else 0.0,
                        {
                            "friendly_name": f"HouseMind plan {device}",
                            "unit_of_measurement": "kW",
                            "hours": hours,
                            "kw": kw,
                        },
                    )
                )
            if plan.comfort and plan.comfort.get("temperature") is not None:
                imperial = self.home is not None and self.home.units == "imperial"
                value = plan.comfort["temperature"]
                found.append(
                    (
                        "sensor.housemind_comfort",
                        round(to_fahrenheit(value) if imperial else value, 1),
                        {
                            "friendly_name": "HouseMind comfort",
                            "unit_of_measurement": "°F" if imperial else "°C",
                            **plan.comfort,
                        },
                    )
                )
        for quantity, event in self.forecasts.items():
            steps = event.steps
            found.append(
                (
                    f"sensor.housemind_forecast_{quantity}",
                    round(steps[0].p50, 3) if steps else "unknown",
                    {
                        "friendly_name": f"HouseMind forecast {quantity}",
                        "unit_of_measurement": "kW",
                        "hours": [s.valid_at.isoformat() for s in steps],
                        "p10": [round(s.p10, 3) for s in steps],
                        "p50": [round(s.p50, 3) for s in steps],
                        "p90": [round(s.p90, 3) for s in steps],
                    },
                )
            )
        return found

    def publish(self, now, newest_reading):
        """Write the sensors and notify problems; does nothing without Home Assistant."""
        if not self.configured():
            return 0
        self.check(now, newest_reading)
        written = self.sensors(now, newest_reading) + self.dashboard()
        for entity, state, attributes in written:
            post(
                self.settings.ha_url,
                self.settings.ha_token,
                f"states/{entity}",
                {"state": state, "attributes": attributes},
                self.opener,
            )
        return len(written)


def newest_reading(db):
    value = db.execute("SELECT MAX(ts) FROM readings").fetchone()[0]
    return datetime.fromisoformat(value) if value else None
