"""Home empty and night: sources chosen by the user, proposed by the system (D-41).

The sources come from what Home Assistant has: the alarm, the ``person`` entities, a button («Siamo via»,
«Buonanotte»), the phone's do-not-disturb sensor. The user picks which to use and in what order; the first
enabled source that answers decides. For the night the sleep schedule is always the last source. Personal
sources (people, phones) start off and are used only with the user's consent. Only states are read, never a
position. Presence is never deduced from consumption here: that would feed the models with their own output
(D-18).
"""

import re
from datetime import datetime, time, timedelta

UNKNOWN = {None, "", "unknown", "unavailable"}
AWAY_ALARM = {"armed_away", "armed_vacation"}
NIGHT_ALARM = {"armed_night"}
NIGHT_PHONE = {"on", "true", "priority_only", "total_silence", "alarms_only", "sleep", "do_not_disturb"}
AWAY_WORDS = ("away", "via", "vacanz", "assenz", "fuori")
NIGHT_WORDS = ("goodnight", "good_night", "buonanotte", "notte", "sleep", "dormi")
PHONE = re.compile(r"^(binary_sensor|sensor)\.\w+_(focus|do_not_disturb(_sensor)?|dnd)$")
DEFAULT_SCHEDULE = {"weekday": {"sleep": "23:00", "wake": "07:00"}, "weekend": {"sleep": "23:30", "wake": "08:30"}}
# HouseMind's own night button (HOUSE-148), pressed on its pages: the first source of the night, before those of
# Home Assistant; "on" until the next wake-up of the sleep schedule, else it does not answer
NIGHT_BUTTON = "housemind.night_button"
NIGHT_BUTTON_NAME = "Night button of HouseMind"
# HouseMind's own home empty switch (HOUSE-156), pressed on its pages: it wins over the sources of Home Assistant
# until they change their answer
AWAY_SWITCH_NAME = "Home empty switch of HouseMind"
# what can be chosen as a night (or away) button of Home Assistant: something that is on or off
BUTTON_DOMAINS = {"input_boolean", "switch", "binary_sensor"}
TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def source(kind, entities, name, personal=False):
    return {
        "kind": kind,
        "entities": entities,
        "name": name,
        "personal": personal,
        "enabled": not personal,  # personal sources wait for consent
        "consent": False,
    }


def discover(states):
    """{"away": {...}, "night": {...}}: the sources found in Home Assistant, ready for the user to choose."""
    names = {s["entity_id"]: s.get("attributes", {}).get("friendly_name", s["entity_id"]) for s in states}
    away, night, people = [], [], []
    for entity, name in sorted(names.items()):
        domain = entity.split(".", 1)[0]
        text = f"{entity} {name}".lower().replace(" ", "_")
        if domain == "alarm_control_panel":
            away.append(source("alarm", [entity], name))
            night.append(source("alarm", [entity], name))
        elif domain == "person":
            people.append(entity)
        elif domain == "input_boolean" and any(w in text for w in NIGHT_WORDS):
            night.append(source("button", [entity], name))
        elif domain == "input_boolean" and any(w in text for w in AWAY_WORDS):
            away.append(source("button", [entity], name))
        elif PHONE.match(entity):
            night.append(source("phone", [entity], name, personal=True))
    if people:
        away.append(source("people", people, "People of Home Assistant", personal=True))
    # anything on or off can be chosen as a button, not only what the names suggest (HOUSE-148)
    buttons = [{"entity": e, "name": n} for e, n in sorted(names.items()) if e.split(".", 1)[0] in BUTTON_DOMAINS]
    return {
        "away": {"sources": away, "people": "all"},
        "night": {"sources": night, "schedule": DEFAULT_SCHEDULE},
        "buttons": buttons,
    }


def usable(s):
    return s.get("enabled") and (not s.get("personal") or s.get("consent"))


def answer(s, states, question, people="all"):
    """True or False from one source, or None if it does not answer now."""
    values = [states.get(e) for e in s["entities"]]
    known = [v for v in values if v not in UNKNOWN]
    if not known:
        return None
    if s["kind"] == "alarm":
        return known[0] in (AWAY_ALARM if question == "away" else NIGHT_ALARM)
    if s["kind"] == "people":
        out = [v != "home" for v in known]
        return any(out) if people == "any" else all(out)
    if s["kind"] == "phone":
        return any(v in NIGHT_PHONE for v in known)
    return known[0] == "on"  # a button


def next_wake(schedule, local):
    """The next wake-up of the sleep schedule after ``local``: when a night button pressed now goes off."""
    for days in range(0, 3):
        day = local + timedelta(days=days)
        times = schedule["weekend" if day.weekday() >= 5 else "weekday"]
        wake = datetime.combine(day.date(), time.fromisoformat(times["wake"]), local.tzinfo)
        if wake > local + timedelta(minutes=30):  # pressed at 06:50, it lasts to the next morning, not ten minutes
            return wake
    return local + timedelta(hours=8)


def asleep(schedule, local):
    """Whether ``local`` falls between the sleep and wake times of its day (weekday or weekend)."""
    day = schedule["weekend" if local.weekday() >= 5 else "weekday"]
    sleep, wake = time.fromisoformat(day["sleep"]), time.fromisoformat(day["wake"])
    now = local.time()
    return (sleep <= now or now < wake) if sleep > wake else (sleep <= now < wake)


def decide(choice, states, local):
    """{"away", "away_by", "night", "night_by"} at local time ``local`` with the states of the entities."""
    result = {"away": False, "away_by": None, "night": None, "night_by": None}
    for s in choice["away"]["sources"]:
        if usable(s):
            found = answer(s, states, "away", choice["away"].get("people", "all"))
            if found is not None:
                result["away"], result["away_by"] = found, s["name"]
                break
    if states.get(NIGHT_BUTTON) == "on":  # pressed on the pages of HouseMind: it comes first (HOUSE-148)
        result["night"], result["night_by"] = True, NIGHT_BUTTON_NAME
    for s in [] if result["night"] else choice["night"]["sources"]:
        if usable(s):
            found = answer(s, states, "night")
            if found is not None:
                result["night"], result["night_by"] = found, s["name"]
                break
    if result["night"] is None:  # the schedule always answers
        result["night"], result["night_by"] = asleep(choice["night"]["schedule"], local), "Sleep schedule"
    return result


def check_presence(choice):
    """Raise ValueError for a choice the planner should not keep."""
    for question in ("away", "night"):
        for s in choice[question]["sources"]:
            if s["kind"] not in {"alarm", "people", "button", "phone"} or not s.get("entities"):
                raise ValueError(f"unknown {question} source")
            if s["kind"] == "button" and any(e.split(".", 1)[0] not in BUTTON_DOMAINS for e in s["entities"]):
                raise ValueError(f"{s['name']}: a button is something on or off of Home Assistant")
            if s["kind"] in {"people", "phone"} and not s.get("personal"):
                raise ValueError(f"{s['name']}: a personal source stays personal")
            if s.get("enabled") and s.get("personal") and not s.get("consent"):
                raise ValueError(f"{s['name']}: a personal source needs the consent of the people it watches")
    if choice["away"].get("people", "all") not in {"any", "all"}:
        raise ValueError("people must be any or all")
    for day in ("weekday", "weekend"):
        for moment in ("sleep", "wake"):
            if not TIME.match(str(choice["night"]["schedule"][day][moment])):
                raise ValueError(f"{day} {moment} must be a time like 23:00")


def states_at(history, when):
    """{entity: state} at ``when`` from {entity: [[time, state], ...]} sorted by time."""
    found = {}
    for entity, changes in history.items():
        before = [state for at, state in changes if at <= when]
        found[entity] = before[-1] if before else None
    return found
