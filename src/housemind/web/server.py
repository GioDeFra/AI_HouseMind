"""The pages of HouseMind, opened from Home Assistant through Ingress (D-32, D-38).

Home Assistant's Supervisor proxies every request and adds who is asking (``X-Remote-User-Id``); any other
caller is refused. Whether that user is an administrator is asked to Home Assistant through the connector,
the only service that talks to it (D-28), and kept for a few minutes. The setup and the control page are for
administrators only. A JSON body is required for every change, so a page of another site cannot send one.

In development (``WEB_DEV_ADMIN=1``, compose publishes the port on 127.0.0.1 only) the browser of the PC is
treated as an administrator.
"""

import base64
import logging
import time
from datetime import UTC, datetime, timedelta
from importlib import resources
from zoneinfo import ZoneInfo

from housemind.common.config import HouseConfig
from housemind.common.api import Api, ApiError, Client, Raw
from housemind.common.devices import KINDS
from housemind.common.events import RULES_CHANGED, TRAINING_DECISION, RulesChanged, TrainingDecision
from housemind.common.presence import check_presence, decide, states_at
from pydantic import ValidationError

from housemind import __version__
from housemind.common.rules import ADDABLE, COMFORT_LABELS, LIMITS, PROFILE_LABELS, check_rules, default_rules
from housemind.web import setup
from housemind.web.pc_file import pc_bundle, pc_file

log = logging.getLogger(__name__)
ADMINS_FOR_S = 300
TRAINER_IMAGE = "ghcr.io/giodefra/housemind-trainer"
NO_PC_DAYS = 7  # a study due this long without a paired PC: the dashboard suggests one (HOUSE-147: a week)
STATIC = {
    "index.html": "text/html; charset=utf-8",
    "setup.js": "text/javascript; charset=utf-8",
    "devices.js": "text/javascript; charset=utf-8",
    "rules.js": "text/javascript; charset=utf-8",
    "admin.html": "text/html; charset=utf-8",
    "admin.js": "text/javascript; charset=utf-8",
    "style.css": "text/css; charset=utf-8",
    "home.css": "text/css; charset=utf-8",
    "dashboard.html": "text/html; charset=utf-8",
    "dashboard.js": "text/javascript; charset=utf-8",
    "llm.js": "text/javascript; charset=utf-8",
    "homemap.js": "text/javascript; charset=utf-8",
    "map.js": "text/javascript; charset=utf-8",
    "map.css": "text/css; charset=utf-8",
    "control-rules.js": "text/javascript; charset=utf-8",
    "lastpage.js": "text/javascript; charset=utf-8",  # HOUSE-158
}
# the rules the user can add, by device kind, with their starting values (D-80)
ADDABLE_VIEW = {kind: {"device_kind": device_kind, "params": params} for kind, (device_kind, params) in ADDABLE.items()}
LIMITS_VIEW = {}  # range and step of each number of a rule, for the inputs of the page
for (kind, name), limit in LIMITS.items():
    LIMITS_VIEW.setdefault(kind, {})[name] = limit
RULE_EXTRAS = {"addable": ADDABLE_VIEW, "limits": LIMITS_VIEW}
# what every user of Home Assistant may ask, not only the administrators: the dashboard of the home (HOUSE-111)
FAMILY = {
    "/api/me",
    "/api/dashboard",
    "/api/live",
    "/api/chat",
    "/api/night",
    "/api/away",
}  # the night button and the home empty switch are for everyone (HOUSE-148, HOUSE-156)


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
        self.admins = (None, {})
        self.services = {}
        for name in STATIC:
            if name != "index.html":
                self.route("GET", "/" + name, lambda request, n=name: static(n))
        self.route("GET", "/", self.index)
        self.route("GET", "/api/me", self.me)
        self.route("GET", "/api/setup", self.setup_view)
        # whether a home file is saved: then the administrator starts from the control page (HOUSE-147)
        self.route(
            "GET", "/api/setup/saved", lambda r: {"saved": setup.current(self.settings.house_config) is not None}
        )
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
        self.route("GET", "/api/night", lambda r: self.client("connector").get("/night"))
        self.route("POST", "/api/night", self.press_night)
        self.route("GET", "/api/away", lambda r: self.client("connector").get("/away"))
        self.route("POST", "/api/away", self.press_away)
        self.route("POST", "/api/climate", self.change_climate)
        self.route("POST", "/api/contract", self.change_contract)
        self.route("POST", "/api/weather", self.change_weather)  # HOUSE-157
        self.route(
            "GET", "/api/trainer/addresses", lambda r: self.client("connector").get("/setup/addresses")
        )  # administrators only, as every change of the home
        self.route("GET", "/api/control", self.control)
        self.route("GET", "/api/dashboard", self.dashboard)
        self.route("GET", "/api/live", lambda r: self.part("connector", "/live"))  # read again every half minute
        self.route("POST", "/api/chat", lambda r: self.client("assistant").post("/chat", r.body))
        self.route("GET", "/api/llm", lambda r: self.client("assistant").get("/llm"))
        self.route("POST", "/api/trainer/pairing", lambda r: self.client("forecaster").post("/pairing", {}))
        self.route("POST", "/api/trainer/pc-file", self.pc_file)
        self.route(
            "POST", "/api/trainer/disconnect", lambda r: self.client("forecaster").post("/pcs/disconnect", r.body or {})
        )  # a paired PC disconnected (HOUSE-162)
        self.route(
            "POST", "/api/replay/battery", lambda r: self.client("forecaster").post("/replay/battery", r.body or {})
        )  # a battery tried in the one-year replay only (HOUSE-151)
        self.route("GET", "/api/studies/{quantity}/{horizon}/drift", self.drift_report)
        self.route("PUT", "/api/llm", lambda r: self.client("assistant").put("/llm", r.body))
        self.route("PUT", "/api/modes/{device}", self.change_mode)
        self.route("POST", "/api/modes/advice", self.all_to_advice)
        self.route("POST", "/api/training/{quantity}", self.training_decision)
        self.route(
            "POST",
            "/api/questions/{kind}",
            lambda r: self.client("forecaster").post(f"/questions/{r.params['kind']}", r.body),
        )
        self.route(
            "POST", "/api/annotations/effect", lambda r: self.client("connector").post("/annotations/effect", r.body)
        )
        self.route("POST", "/api/annotations", lambda r: self.client("connector").post("/annotations", r.body))
        self.route("DELETE", "/api/annotations/{id}", self.remove_annotation)
        self.route("GET", "/api/export", self.export)
        self.route("POST", "/api/delete-everything", self.delete_everything)

    def client(self, service):
        if service not in self.clients:
            raise ApiError(503, f"{service} is not reachable from the web service")
        return self.clients[service]

    # who is asking ---------------------------------------------------------------------------------------
    def known_user(self, user_id):
        """{"name", "is_admin"} of a Home Assistant user, asked again every few minutes."""
        fetched, users = self.admins
        if fetched is None or self.clock() - fetched > ADMINS_FOR_S:
            users = {u["id"]: u for u in self.client("connector").get("/users")["users"]}
            self.admins = (self.clock(), users)
        return users.get(user_id, {"name": None, "is_admin": False})

    def authorize(self, request):
        if self.settings.web_dev_admin:
            request.user = {"id": "dev", "name": "Developer", "is_admin": True}
        elif request.peer != self.settings.ingress_proxy or not request.headers.get("x-remote-user-id"):
            raise ApiError(403, "HouseMind opens from Home Assistant")
        else:
            user_id = request.headers["x-remote-user-id"]
            known = self.known_user(user_id)
            name = request.headers.get("x-remote-user-display-name") or known.get("name")
            request.user = {"id": user_id, "name": name, "is_admin": bool(known.get("is_admin"))}
        changes = request.headers.get("content-length", "0") != "0"
        if changes and not request.headers.get("content-type", "").startswith(("application/json", "text/csv")):
            raise ApiError(415, "only JSON or CSV bodies")
        if request.path.startswith("/api/") and request.path not in FAMILY and not request.user["is_admin"]:
            raise ApiError(403, "Home Assistant administrators only")

    def index(self, request):
        """The first page: the setup until the home is saved, then the home today for everyone (HOUSE-153), sent by
        the server so no other page shows for an instant (HOUSE-149). The setup opens from the control page only,
        whole (?setup) or one step (?step=...). "entry" lets the page open the one each person left (HOUSE-158)."""
        asked = request.query or {}
        if not request.user["is_admin"]:
            return Raw(b"", "text/plain", headers={"Location": "dashboard.html?entry=1"}, status=302)
        if "setup" not in asked and "step" not in asked and setup.current(self.settings.house_config) is not None:
            return Raw(b"", "text/plain", headers={"Location": "dashboard.html?entry=1"}, status=302)
        return static("index.html")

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
            kind: {
                "label": spec["label"],
                "fields": {name: f[0] for name, f in spec["fields"].items()},
                "required": [name for name, f in spec["fields"].items() if f[3]],  # marked * (HOUSE-158)
            }
            for kind, spec in KINDS.items()
        }
        return {
            "current": setup.current(self.settings.house_config),
            "example_tariff": setup.EXAMPLE_TARIFF,
            "kinds": kinds,
            "ha": ha,
            "proposed": self.proposed_devices(),
        }

    def proposed_devices(self):
        """Devices the administrator said yes to (HOUSE-115): the car, with the power its charging showed."""
        found = self.part("forecaster", "/questions")
        proposed = []
        for question in found.get("questions", []) if isinstance(found, dict) else []:
            if question["kind"] == "ev" and question["status"] == "yes":
                details = question["details"]
                proposed.append(
                    {
                        "id": "auto_elettrica",
                        "kind": "ev_charger",
                        "max_kw": min(max(details.get("kw", 3.7), 1.4), 22.0),
                        "capacity_kwh": 50.0,  # a typical car, to correct: the charging seen tells the power only
                        "unconfirmed": True,
                    }
                )
        return proposed

    def check(self, request):
        return setup.check(request.body or {}, setup.current(self.settings.house_config))

    def save(self, request):
        body = request.body or {}
        result = setup.check(body, setup.current(self.settings.house_config))
        if result["errors"]:
            raise ApiError(422, "; ".join(result["errors"]))
        try:
            text = setup.write_home(self.settings.house_config, result["home"])
        except OSError as e:
            # read-only file (development compose): the page offers the file to download instead
            log.warning("home file not written: %s", e)
            return {**result, "saved": False, "yaml": setup.yaml_text(result["home"])}
        log.info("home file written by %s", request.user["name"])
        noted = self.note_changes(result["changes"], body.get("change") or {})
        return {**result, "saved": True, "yaml": text, "noted": noted}

    def note_changes(self, changes, answer):
        """A dated "change in the home" for each quantity the new file touches (D-61), unless the new sensors
        only continue the old ones; a switch of the heat pump between forecast and managed also marks the mode it
        starts (D-67)."""
        when = datetime.fromisoformat(answer["date"]) if answer.get("date") else self.now()
        if when.tzinfo is None:
            raise ValueError("the date of the change needs its time zone")
        noted = []
        for change in changes:
            if change["replaced"] and answer.get("continues"):
                continue
            # only a mistake of the setup corrected (a sensor in the wrong box): the history stays the home's own,
            # but a switch of the heat pump is a real change all the same (HOUSE-149)
            if answer.get("correction") and not change.get("mode"):
                continue
            self.client("connector").post(
                "/annotations",
                {
                    "kind": "change",
                    "quantity": change["quantity"],
                    "start": when.isoformat(),
                    "end": (when + timedelta(hours=1)).isoformat(),
                    "note": "; ".join(change["reasons"])[:200],
                },
            )
            noted.append(change["quantity"])
            if change.get("mode"):  # the heat pump switched between forecast and managed (D-67)
                self.client("connector").post(
                    "/annotations",
                    {
                        "kind": "mode",
                        "quantity": "heat_pump",
                        "start": when.isoformat(),
                        "end": (when + timedelta(hours=1)).isoformat(),
                        "note": change["mode"],
                    },
                )
        return noted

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
            raise ApiError(409, "save the home file first")
        return home

    def rules(self, request):
        """The rules as the planner keeps them; before the planner has any, the base ones (D-37)."""
        try:
            return {**self.client("planner").get("/rules"), **RULE_EXTRAS}
        except ApiError:
            devices = self.saved_home()["devices"]
            return {
                **RULE_EXTRAS,
                "profile": "balanced",
                "profiles": PROFILE_LABELS,
                "rules": default_rules(devices),
                "presence": None,
                "comfort_level": "balanced",
                "comfort_levels": COMFORT_LABELS,
            }

    def rule_defaults(self, request):
        """Rules of a profile for the devices on the page, which may not be saved yet."""
        body = request.body or {}
        devices = [d for d in body.get("devices", []) if d.get("kind") in KINDS and d.get("id")]
        return {
            "profile": body.get("profile", "balanced"),
            "rules": default_rules(devices, body.get("profile", "balanced")),
            **RULE_EXTRAS,
        }

    def change_rules(self, request):
        """Check the rules against the saved home and publish them: the planner keeps them and plans again."""
        body = request.body or {}
        devices = self.saved_home()["devices"]
        profile = body.get("profile", "balanced")
        if profile not in PROFILE_LABELS:
            raise ValueError(f"unknown profile {profile!r}")
        level = body.get("comfort_level", "balanced")
        if level not in COMFORT_LABELS:
            raise ValueError(f"unknown comfort level {level!r}")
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
            comfort_level=level,
            changed_by=request.user["name"],
        )
        self.bus.publish(RULES_CHANGED, event, retain=True)
        log.info("rules changed by %s (%s profile)", request.user["name"], profile)
        return {"published": True}

    def drift_report(self, request):
        """The Evidently report of a forecast's last study (D-56). It was made on a PC: its scripts run in a sandbox,
        apart from the pages, so they can never act as the administrator who opens it."""
        quantity, horizon = request.params["quantity"], request.params["horizon"]
        found = self.client("forecaster").get(f"/studies/{quantity}/{horizon}/drift")
        if not isinstance(found, Raw):
            raise ApiError(502, "the forecaster did not send a report")
        return Raw(found.data, "text/html; charset=utf-8", headers={"Content-Security-Policy": "sandbox allow-scripts"})

    def press_night(self, request):
        """The night button, pressed by anyone of the family: everyone is in bed until the next wake-up (HOUSE-148)."""
        on = bool((request.body or {}).get("on"))
        return self.client("connector").post("/night", {"on": on, "by": request.user.get("name")})

    def press_away(self, request):
        """The home empty switch, pressed by anyone of the family (HOUSE-156)."""
        on = bool((request.body or {}).get("on"))
        return self.client("connector").post("/away", {"on": on, "by": request.user.get("name")})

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

    # control page, administrators only (HOUSE-89) --------------------------------------------------------------
    def on_health(self, service, event):
        """State of each service from its health events (RNF-11)."""
        self.services[event.source] = event

    def part(self, service, path):
        try:
            return self.client(service).get(path)
        except ApiError as e:
            return {"error": str(e)}

    def control(self, request):
        """Everything the control page shows; a service that does not answer leaves only its part empty."""
        now = self.now()
        services = {}
        for name in ("connector", "forecaster", "planner", "assistant", "web"):
            event = self.services.get(name)
            age = None if event is None else round((now - event.sent_at).total_seconds())
            services[name] = {
                "status": "ok" if name == "web" else (event.status if event else "unknown"),
                "seconds_ago": 0 if name == "web" else age,
                "error": event.error if event else None,
                "activity": event.activity if event else None,  # HOUSE-149
            }
        return {
            "services": services,
            "modes": self.part("planner", "/modes"),
            "forecasts": self.part("forecaster", "/status"),
            "questions": self.part("forecaster", "/questions"),
            "quality": self.part("connector", "/quality"),
            "weather": self.part("connector", "/weather"),
            "annotations": self.part("connector", "/annotations"),
            "imports": self.part("connector", "/imports"),
            "taking_in": self.part("connector", "/taking-in"),  # HOUSE-158
            "llm": self.part("assistant", "/spend"),
            "trainer": self.trainer_view(),
            "currency": (current := setup.current(self.settings.house_config) or {})
            .get("home", {})
            .get("currency", "EUR"),
            # what the control page shows of the rules and of the contract, both changed from there (HOUSE-147)
            "contract": current.get("tariff"),
            # what the rules editor of this page needs of the home file (HOUSE-149)
            "home": {k: current.get("home", {}).get(k) for k in ("units", "currency", "timezone")} if current else None,
            "devices": [{"id": d["id"], "kind": d["kind"]} for d in current.get("devices", [])],
            "rules": self.part("planner", "/rules"),
            "night": self.part("connector", "/night"),  # the night button, also on this page (HOUSE-148)
            "use_weather": current.get("home", {}).get("weather", True),  # HOUSE-157
            "people": self.people(),  # who sees what (HOUSE-152)
        }

    def people(self):
        """The people of Home Assistant and what each one sees of HouseMind (HOUSE-152): the role is the one set in
        Home Assistant, read here and never changed by HouseMind."""
        try:
            users = self.client("connector").get("/users")["users"]
        except (ApiError, KeyError, TypeError) as e:
            return {"error": str(e)}
        return {"people": sorted(({"name": u.get("name") or "–", "is_admin": bool(u.get("is_admin"))} for u in users),
                                 key=lambda u: (not u["is_admin"], u["name"].lower()))}  # fmt: skip

    def pc_file(self, request):
        """The compose file for a PC of the home, with the code just given (HOUSE-142)."""
        body = request.body or {}
        try:
            text = pc_file(
                str(body.get("server", "")),
                str(body.get("code", "")),
                str(body.get("zone", "")),
                f"{TRAINER_IMAGE}:{__version__}",
                bool(body.get("history")),
            )
        except ValueError as e:
            raise ApiError(400, str(e)) from None
        # the zip with a starter for each system beside the file (HOUSE-151)
        return {"yaml": text, "zip": base64.b64encode(pc_bundle(text)).decode()}

    def trainer_view(self):
        """What the page needs to guide the pairing of a PC, also before the setup and with the trainer off."""
        slug = self.settings.addon_slug
        return {
            "enabled": bool(self.settings.trainer_port),
            "port": self.settings.trainer_port or 8765,
            "set_up": setup.current(self.settings.house_config) is not None,
            "image": f"{TRAINER_IMAGE}:{__version__}",
            "addon_config": f"/hassio/addon/{slug}/config" if slug else None,
        }

    def no_pc_for_long(self):
        """True when a study has waited a week and no PC is paired: forecasts could be better."""
        studies = self.part("forecaster", "/status").get("studies") or {}
        if studies.get("pcs") or not studies.get("due"):
            return False
        asked = [datetime.fromisoformat(s["requested_at"]) for s in studies["due"] if s.get("requested_at")]
        return bool(asked) and self.now() - min(asked) > timedelta(days=NO_PC_DAYS)

    def dashboard(self, request):
        """The home and its plan (HOUSE-111); a service that does not answer leaves only its part empty."""
        return {
            "plan": self.part("planner", "/dashboard"),
            "forecasts": self.part("forecaster", "/forecasts"),
            "today": self.part("connector", "/today"),
            "live": self.part("connector", "/live"),  # the power now, of the home and of each device (HOUSE-150)
            "rules": self.shown_rules(),
            "no_pc": self.no_pc_for_long(),
            "night": self.part("connector", "/night"),  # the night button, shown and pressed on the dashboard
            "away": self.part("connector", "/away"),  # the home empty switch (HOUSE-156)
            "taking_in": self.part("connector", "/taking-in"),  # an imported history still on its way (HOUSE-158)
            # the switches of the home, as in the prototype: who may press which, and the home's time zone (HOUSE-149)
            "admin": bool(request.user and request.user.get("is_admin")),
            "climate": self.climate_view(),
            "timezone": (setup.current(self.settings.house_config) or {}).get("home", {}).get("timezone"),
        }

    def climate_view(self):
        """The heat pump of the home and whether HouseMind runs it (managed) or only forecasts it; managed needs the
        indoor temperature, from which its thermal model is learned (D-67)."""
        home = setup.current(self.settings.house_config) or {}
        pump = next((d for d in home.get("devices", []) if d.get("kind") == "heat_pump"), None)
        if pump is None:
            return None
        return {
            "device": pump["id"],
            "mode": pump.get("mode") or "forecast",
            "can_manage": bool(home.get("sensors", {}).get("indoor_temperature")),
        }

    def change_contract(self, request):
        """The contract, changed on the control page (HOUSE-149): the home file gets the new tariff, checked like the
        rest of it, and the services start again with it."""
        old = setup.current(self.settings.house_config)
        if old is None:
            raise ApiError(409, "save the home file first")
        tariff = {k: v for k, v in ((request.body or {}).get("tariff") or {}).items() if v not in (None, "")}
        new = {**old, "tariff": tariff}
        try:
            HouseConfig.model_validate(new)
        except ValidationError as e:
            raise ApiError(422, "; ".join(setup.plain(err) for err in e.errors())) from None
        setup.write_home(self.settings.house_config, new)
        log.info("contract changed by %s", request.user["name"])
        return {"contract": new["tariff"]}

    def change_weather(self, request):
        """The weather in the forecasts or not (HOUSE-157): off for a history whose weather is of another year."""
        old = setup.current(self.settings.house_config)
        if old is None:
            raise ApiError(409, "save the home file first")
        on = bool((request.body or {}).get("on"))
        setup.write_home(self.settings.house_config, {**old, "home": {**old["home"], "weather": on}})
        log.info("weather in the forecasts %s by %s", "on" if on else "off", request.user["name"])
        return {"use_weather": on}

    def change_climate(self, request):
        """Climate managed or forecast, from the dashboard (HOUSE-149): the home file changes as in the setup, and the
        switch is noted like every switch of the heat pump (D-67)."""
        mode = (request.body or {}).get("mode")
        if mode not in ("managed", "forecast"):
            raise ValueError("mode is managed or forecast")
        old = setup.current(self.settings.house_config)
        climate = self.climate_view()
        if old is None or climate is None:
            raise ApiError(409, "no heat pump in the home file")
        if mode == "managed" and not climate["can_manage"]:
            raise ApiError(409, "a managed heat pump needs an indoor temperature sensor: add it in the setup")
        new = {**old, "devices": [{**d, "mode": mode} if d["id"] == climate["device"] else d for d in old["devices"]]}
        changes = setup.touched(old, new)
        setup.write_home(self.settings.house_config, new)
        self.note_changes(changes, {})
        log.info("heat pump %s by %s", mode, request.user["name"])
        return self.climate_view()

    def shown_rules(self):
        """The rules of the home, shown read-only on the dashboard (HOUSE-126): not the presence sources, which name
        people."""
        found = self.part("planner", "/rules")
        return {
            k: found[k]
            for k in ("error", "profile", "profiles", "rules", "comfort_level", "comfort_levels")
            if k in found
        }

    def change_mode(self, request):
        body = {"mode": (request.body or {}).get("mode"), "user": request.user["name"]}
        return self.client("planner").put(f"/modes/{request.params['device']}", body)

    def all_to_advice(self, request):
        return self.client("planner").post("/modes/advice", {"user": request.user["name"]})

    def training_decision(self, request):
        """The administrator's answer to a training held back by a sudden change of the data (D-51), or to "has
        something changed at home since day X?" (D-61): yes is a dated change, no an exceptional period."""
        quantity = request.params["quantity"]
        if quantity not in ("consumption", "non_controllable", "pv", "heat_pump"):
            raise ValueError(f"unknown quantity {quantity!r}")
        if self.bus is None:
            raise ApiError(503, "the web service is not connected to the bus")
        body = request.body or {}
        approve, kind = bool(body.get("approve")), body.get("kind", "level")
        if kind == "change":
            since = datetime.fromisoformat(body["since"])
            note = f"risposta dell'amministratore ({request.user['name']})"
            if approve:
                period = {"kind": "change", "quantity": quantity, "end": (since + timedelta(hours=1)).isoformat()}
            else:
                period = {"kind": "exceptional", "end": self.now().isoformat()}
            self.client("connector").post("/annotations", {**period, "start": since.isoformat(), "note": note})
        event = TrainingDecision(source="web", quantity=quantity, approve=approve, kind=kind)
        self.bus.publish(TRAINING_DECISION, event)
        log.info("training of %s %s by %s", quantity, "approved" if approve else "refused", request.user["name"])
        return {"published": True}

    def remove_annotation(self, request):
        return self.client("connector").delete(f"/annotations/{int(request.params['id'])}")

    def export(self, request):
        data = self.client("connector").get("/export")
        return Raw(data.data, "text/csv; charset=utf-8", f"housemind-{self.now():%Y%m%d}.csv")

    def delete_everything(self, request):
        log.warning("all the data of the home deleted by %s", request.user["name"])
        return self.client("connector").post("/delete-everything", {"confirm": (request.body or {}).get("confirm")})
