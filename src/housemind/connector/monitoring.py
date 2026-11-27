"""Monitoring for the family, in Home Assistant (D-53).

The connector listens to the state of every service, the forecast in use and the latest plan, and every
5 minutes writes four sensors in Home Assistant: overall status, age of the newest reading, forecast in use,
estimated saving. Their history and graphs are Home Assistant's own. When a service stops answering or the
readings stop arriving, a notification goes to the phone, once per problem, and once more when it is over.
Prometheus and Grafana (deploy/monitoring) are for development and test; this is what the family sees.
"""

import json
import logging
from datetime import datetime, timedelta
from urllib.request import Request, urlopen

log = logging.getLogger(__name__)
SERVICES = ("connector", "forecaster", "planner", "assistant", "web")
SILENT_AFTER = timedelta(minutes=3)  # services report every minute
STALE_AFTER = timedelta(minutes=30)  # readings arrive every 5 minutes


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


class Monitor:
    def __init__(self, settings, opener=urlopen):
        self.settings = settings
        self.opener = opener
        self.health = {}
        self.methods = {}
        self.plan = None
        self.problems = set()

    # events --------------------------------------------------------------------------------------------
    def on_health(self, service, event):
        self.health[event.source] = event

    def on_forecast(self, service, event):
        if event.horizon == "24h":  # the sensor shows what the day's plan uses
            self.methods[event.quantity] = event.method

    def on_plan(self, service, event):
        self.plan = event

    def on_notification(self, service, event):
        """Deliver a notification of the planner or the forecaster to the family's phones."""
        self.notify(event.title, event.message)

    # checks --------------------------------------------------------------------------------------------
    def current_problems(self, now, newest_reading):
        found = set()
        for name in SERVICES:
            event = self.health.get(name)
            if event is None or now - event.sent_at > SILENT_AFTER:
                found.add(f"{name} non risponde")
            elif event.status == "error":
                found.add(f"{name} in errore")
        if newest_reading is None or now - newest_reading > STALE_AFTER:
            found.add("nessuna misura recente da Home Assistant")
        return found

    def check(self, now, newest_reading):
        """Notify each new problem once, and each problem that is over."""
        found = self.current_problems(now, newest_reading)
        for problem in sorted(found - self.problems):
            self.notify("HouseMind: problema", problem.capitalize() + ".")
        for problem in sorted(self.problems - found):
            self.notify("HouseMind: risolto", problem.capitalize() + ": di nuovo a posto.")
        self.problems = found
        return found

    # Home Assistant --------------------------------------------------------------------------------------
    def configured(self):
        return bool(self.settings.ha_url and self.settings.ha_token)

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
                {"friendly_name": "HouseMind ultima misura", "unit_of_measurement": "min"},
            ),
            (
                "sensor.housemind_forecast",
                self.methods.get("consumption", "none"),
                {"friendly_name": "HouseMind previsione in uso", **{f"{q}_method": m for q, m in self.methods.items()}},
            ),
            (
                "sensor.housemind_saving",
                round(self.plan.estimated_saving_eur, 2) if self.plan else "unknown",
                {
                    "friendly_name": "HouseMind risparmio previsto (24 h)",
                    "unit_of_measurement": "EUR",
                    "safe_plan": self.plan.fallback if self.plan else None,
                },
            ),
        ]

    def publish(self, now, newest_reading):
        """Write the sensors and notify problems; does nothing without Home Assistant."""
        if not self.configured():
            return 0
        self.check(now, newest_reading)
        for entity, state, attributes in self.sensors(now, newest_reading):
            post(
                self.settings.ha_url,
                self.settings.ha_token,
                f"states/{entity}",
                {"state": state, "attributes": attributes},
                self.opener,
            )
        return 4


def newest_reading(db):
    value = db.execute("SELECT MAX(ts) FROM readings").fetchone()[0]
    return datetime.fromisoformat(value) if value else None
