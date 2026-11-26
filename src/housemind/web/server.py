"""The pages of HouseMind, opened from Home Assistant through Ingress (D-32, D-38).

Home Assistant's Supervisor proxies every request and adds who is asking (``X-Remote-User-Id``); any other
caller is refused. Whether that user is an administrator is asked to Home Assistant through the connector,
the only service that talks to it (D-28), and kept for a few minutes. The setup and the control page are for
administrators only. A JSON body is required for every change, so a page of another site cannot send one.

In development (``WEB_DEV_ADMIN=1``, compose publishes the port on 127.0.0.1 only) the browser of the PC is
treated as an administrator.
"""

import logging
import time
from datetime import UTC, datetime, timedelta
from importlib import resources
from zoneinfo import ZoneInfo

from housemind.common.api import Api, ApiError, Client, Raw
from housemind.common.devices import KINDS
from housemind.common.events import RULES_CHANGED, RulesChanged
from housemind.common.presence import check_presence, decide, states_at
from housemind.common.rules import PROFILE_LABELS, check_rules, default_rules
from housemind.web import setup

log = logging.getLogger(__name__)
ADMINS_FOR_S = 300
STATIC = {
    "index.html": "text/html; charset=utf-8",
    "setup.js": "text/javascript; charset=utf-8",
    "devices.js": "text/javascript; charset=utf-8",
    "rules.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
}


def static(name):
    return Raw(resources.files("housemind.web").joinpath("static", name).read_bytes(), STATIC[name])


class Web(Api):
    def __init__(self, settings, clients=None, bus=None, clock=time.monotonic, now=lambda: datetime.now(UTC)):
        super().__init__(key=None, uploads={"/api/history/upload"})
        self.settings = settings
        key = settings.api_key()
        self.clients = clients or {name: Client(url, key) for name, url in settings.api_urls.items()}
        self.bus = bus
        self.clock = clock
        self.now = now
        self.admins = (None, set())
        for name in STATIC:
            self.route("GET", "/" + ("" if name == "index.html" else name), lambda request, n=name: static(n))
        self.route("GET", "/api/me", self.me)
        self.route("GET", "/api/setup", self.setup_view)
        self.route("POST", "/api/setup/check", self.check)
        self.route("POST", "/api/setup/save", self.save)
        self.route("POST", "/api/devices/limits", self.limits)
        self.route("POST", "/api/history/upload", self.history_upload)
        self.route("POST", "/api/history/import", lambda r: self.client("connector").post("/csv/import", r.body))
        self.route("GET", "/api/history", lambda r: self.client("connector").get("/imports"))
        self.route("DELETE", "/api/history/{id}", self.history_remove)
        self.route("GET", "/api/rules", self.rules)
        self.route("POST", "/api/rules/defaults", self.rule_defaults)
        self.route("PUT", "/api/rules", self.change_rules)
        self.route("GET", "/api/presence/sources", lambda r: self.client("connector").get("/presence/sources"))
        self.route("POST", "/api/presence/preview", self.presence_preview)

    def client(self, service):
        if service not in self.clients:
            raise ApiError(503, f"{service} is not reachable from the web service")
        return self.clients[service]

    # who is asking ---------------------------------------------------------------------------------------
    def is_admin(self, user_id):
        fetched, ids = self.admins
        if fetched is None or self.clock() - fetched > ADMINS_FOR_S:
            users = self.client("connector").get("/users")["users"]
            ids = {u["id"] for u in users if u["is_admin"]}
            self.admins = (self.clock(), ids)
        return user_id in ids

    def authorize(self, request):
        if self.settings.web_dev_admin:
            request.user = {"id": "dev", "name": "Sviluppo", "is_admin": True}
        elif request.peer != self.settings.ingress_proxy or not request.headers.get("x-remote-user-id"):
            raise ApiError(403, "HouseMind si apre da Home Assistant")
        else:
            user_id = request.headers["x-remote-user-id"]
            name = request.headers.get("x-remote-user-display-name") or request.headers.get("x-remote-user-name")
            request.user = {"id": user_id, "name": name, "is_admin": self.is_admin(user_id)}
        changes = request.headers.get("content-length", "0") != "0"
        if changes and not request.headers.get("content-type", "").startswith(("application/json", "text/csv")):
            raise ApiError(415, "only JSON or CSV bodies")
        if request.path.startswith("/api/") and request.path != "/api/me" and not request.user["is_admin"]:
            raise ApiError(403, "solo gli amministratori di Home Assistant")

    def me(self, request):
        return {"user": request.user, "set_up": setup.current(self.settings.house_config) is not None}

    # setup ------------------------------------------------------------------------------------------------
    def setup_view(self, request):
        """The saved home (if any), the example contract and what Home Assistant has."""
        try:
            ha = self.client("connector").get("/setup/home-assistant")
        except ApiError as e:
            ha = {"error": str(e)}
        kinds = {
            kind: {"label": spec["label"], "fields": {name: f[0] for name, f in spec["fields"].items()}}
            for kind, spec in KINDS.items()
        }
        return {
            "current": setup.current(self.settings.house_config),
            "example_tariff": setup.EXAMPLE_TARIFF,
            "kinds": kinds,
            "ha": ha,
        }

    def check(self, request):
        return setup.check(request.body or {})

    def save(self, request):
        result = setup.check(request.body or {})
        if result["errors"]:
            raise ApiError(422, "; ".join(result["errors"]))
        try:
            text = setup.write_home(self.settings.house_config, result["home"])
        except OSError as e:
            # read-only file (development compose): the page offers the file to download instead
            log.warning("home file not written: %s", e)
            return {**result, "saved": False, "yaml": setup.yaml_text(result["home"])}
        log.info("home file written by %s", request.user["name"])
        return {**result, "saved": True, "yaml": text}

    # devices and past readings (HOUSE-87) -------------------------------------------------------------------
    def limits(self, request):
        """Limits proposed from brand and model; only kind, brand and model reach the assistant (D-35)."""
        body = request.body or {}
        return self.client("assistant").post(
            "/limits", {"kind": body.get("kind"), "brand": body.get("brand"), "model": body.get("model")}
        )

    def history_upload(self, request):
        return self.client("connector").call("POST", "/csv/upload", raw=request.raw, content_type="text/csv")

    def history_remove(self, request):
        return self.client("connector").delete(f"/imports/{int(request.params['id'])}")

    # rules, presence and night (HOUSE-88) -------------------------------------------------------------------
    def saved_home(self):
        home = setup.current(self.settings.house_config)
        if home is None:
            raise ApiError(409, "salva prima il file della casa")
        return home

    def rules(self, request):
        """The rules as the planner keeps them; before the planner has any, the base ones (D-37)."""
        try:
            return self.client("planner").get("/rules")
        except ApiError:
            devices = self.saved_home()["devices"]
            return {
                "profile": "balanced",
                "profiles": PROFILE_LABELS,
                "rules": default_rules(devices),
                "presence": None,
            }

    def rule_defaults(self, request):
        """Rules of a profile for the devices on the page, which may not be saved yet."""
        body = request.body or {}
        devices = [d for d in body.get("devices", []) if d.get("kind") in KINDS and d.get("id")]
        return {
            "profile": body.get("profile", "balanced"),
            "rules": default_rules(devices, body.get("profile", "balanced")),
        }

    def change_rules(self, request):
        """Check the rules against the saved home and publish them: the planner keeps them and plans again."""
        body = request.body or {}
        devices = self.saved_home()["devices"]
        profile = body.get("profile", "balanced")
        if profile not in PROFILE_LABELS:
            raise ValueError(f"unknown profile {profile!r}")
        check_rules(body.get("rules", []), devices)
        if body.get("presence") is not None:
            check_presence(body["presence"])
        if self.bus is None:
            raise ApiError(503, "the web service is not connected to the bus")
        event = RulesChanged(
            source="web",
            profile=profile,
            rules=body.get("rules", []),
            presence=body.get("presence"),
            changed_by=request.user["name"],
        )
        self.bus.publish(RULES_CHANGED, event, retain=True)
        log.info("rules changed by %s (%s profile)", request.user["name"], profile)
        return {"published": True}

    def presence_preview(self, request):
        """What the chosen sources would have decided last night, hour by hour (D-41)."""
        choice = (request.body or {}).get("presence")
        check_presence(choice)
        tz = ZoneInfo(self.saved_home()["home"]["timezone"])
        local = self.now().astimezone(tz)
        end = local.replace(hour=9, minute=0, second=0, microsecond=0)
        if end > local:
            end -= timedelta(days=1)
        start = end - timedelta(hours=15)  # from 18:00 to 9:00
        entities = sorted({e for q in ("away", "night") for s in choice[q]["sources"] for e in s["entities"]})
        history = {}
        if entities:
            query = f"/presence/history?entities={','.join(entities)}&start={start.isoformat()}&end={end.isoformat()}"
            history = self.client("connector").get(query.replace("+", "%2B"))["history"]
        timeline = {e: [(datetime.fromisoformat(t), state) for t, state in changes] for e, changes in history.items()}
        hours = []
        for k in range(16):
            at = start + timedelta(hours=k)
            hours.append({"at": at.strftime("%H:%M"), **decide(choice, states_at(timeline, at), at)})
        return {"from": start.isoformat(), "hours": hours}
