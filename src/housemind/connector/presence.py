"""Home empty and night in real time, from the sources the people chose (D-41, HOUSE-104).

The connector is the only service that speaks with Home Assistant: every five minutes it reads the state of the
chosen entities only (never a position, never an attribute), decides with ``common/presence.py`` and tells the
planner (a wider comfort band with the home empty, quiet at night) and the forecaster (the alarm features of the
notebooks). The choice itself arrives with the rules, as the planner keeps them.
"""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from housemind.common.events import PRESENCE_UPDATED, PresenceUpdated, Span
from housemind.common.presence import (
    AWAY_SWITCH_NAME,
    DEFAULT_SCHEDULE,
    NIGHT_BUTTON,
    check_presence,
    decide,
    next_wake,
    usable,
)
from housemind.connector.annotations import OPEN_END
from housemind.connector.readings import utc_text
from housemind.connector.setup import SetupReads

KEEP = timedelta(days=400)  # a year of the alarm features, and some more
EVERY = timedelta(hours=1)  # sent at least this often, so a late subscriber is never far behind


def keep_choice(db, choice):
    """The sources chosen on the rules page; None takes them away."""
    if choice is not None:
        check_presence(choice)
    with db:
        db.execute("DELETE FROM presence_choice")
        if choice is not None:
            db.execute("INSERT INTO presence_choice (id, choice) VALUES (1, ?)", (json.dumps(choice),))


def on_rules(service, event):
    keep_choice(service.db, event.presence)


def choice_of(db):
    row = db.execute("SELECT choice FROM presence_choice WHERE id = 1").fetchone()
    return json.loads(row["choice"]) if row else None


def watched(choice):
    """The entities of the sources in use: the only ones whose state is read."""
    return sorted({e for q in ("away", "night") for s in choice[q]["sources"] if usable(s) for e in s["entities"]})


def declared(choice):
    return any(usable(s) for s in choice["away"]["sources"])


def record(db, at, found):
    """Keep the decision when it differs from the last one; return True if it changed."""
    last = db.execute("SELECT away, night FROM presence_log ORDER BY at DESC LIMIT 1").fetchone()
    if last is not None and (bool(last["away"]), bool(last["night"])) == (found["away"], found["night"]):
        return False
    with db:
        db.execute(
            "INSERT OR REPLACE INTO presence_log (at, away, night, away_by, night_by) VALUES (?, ?, ?, ?, ?)",
            (utc_text(at), int(found["away"]), int(found["night"]), found["away_by"], found["night_by"]),
        )
        db.execute("DELETE FROM presence_log WHERE at < ?", (utc_text(at - KEEP),))
    return True


def empty_periods(db):
    """[(start, end)] the home was empty, from the decisions kept; the one under way ends far ahead."""
    found, since = [], None
    for row in db.execute("SELECT at, away FROM presence_log ORDER BY at"):
        at = datetime.fromisoformat(row["at"])
        if row["away"] and since is None:
            since = at
        elif not row["away"] and since is not None:
            found.append((since, at))
            since = None
    if since is not None:
        found.append((since, OPEN_END))
    return found


def night_button(db, now):
    """{"on", "until", "by"}: whether HouseMind's night button holds, and until when (HOUSE-148)."""
    row = db.execute("SELECT until, by FROM night_button WHERE id = 1").fetchone()
    if row is None or datetime.fromisoformat(row["until"]) <= now:
        return {"on": False, "until": None, "by": None}
    return {"on": True, "until": row["until"], "by": row["by"]}


def press_night(db, on, now, tz, by=None):
    """Press the night button (until the next wake-up of the sleep schedule) or release it."""
    with db:
        db.execute("DELETE FROM night_button")
        if on:
            choice = choice_of(db)
            schedule = (choice or {}).get("night", {}).get("schedule") or DEFAULT_SCHEDULE
            until = next_wake(schedule, now.astimezone(tz))
            db.execute(
                "INSERT INTO night_button (id, pressed_at, until, by) VALUES (1, ?, ?, ?)",
                (utc_text(now), utc_text(until), by),
            )
    return night_button(db, now)


NO_CHOICE = {"away": {"sources": [], "people": "all"}, "night": {"sources": [], "schedule": DEFAULT_SCHEDULE}}


def away_switch(db):
    """The home empty switch of HouseMind (HOUSE-156): None if never pressed; "away" None when it follows the sources."""
    row = db.execute("SELECT away, pressed_at, by, source FROM away_switch WHERE id = 1").fetchone()
    return dict(row) if row else None


def press_away(db, away, now, by=None):
    """Hold home empty (True) or home lived in (False) by hand; the next reading of the sources notes their answer."""
    with db:
        db.execute(
            "INSERT OR REPLACE INTO away_switch (id, away, pressed_at, by, source) VALUES (1, ?, ?, ?, NULL)",
            (int(bool(away)), utc_text(now), by),
        )
    return away_view(db)


def sources_say(found):
    """What the sources of Home Assistant answered: "away", "home", or "none" when no source answered."""
    return "none" if found["away_by"] is None else ("away" if found["away"] else "home")


def with_switch(db, found):
    """The decision with the switch: it holds until the sources change their answer from the one at the press."""
    switch = away_switch(db)
    if switch is None or switch["away"] is None:
        return found
    said = sources_say(found)
    if switch["source"] is None:  # the first reading after the press
        with db:
            db.execute("UPDATE away_switch SET source = ? WHERE id = 1", (said,))
    elif switch["source"] != said:  # the alarm was set or unset, someone came home: the sources lead again
        with db:
            db.execute("UPDATE away_switch SET away = NULL WHERE id = 1")
        return found
    return {**found, "away": bool(switch["away"]), "away_by": AWAY_SWITCH_NAME}


def away_view(db):
    """{"away", "by", "manual", "has_source"} for the pages: the switch held by hand, else the last decision."""
    choice = choice_of(db)
    switch = away_switch(db)
    has_source = bool(choice and declared(choice))
    if switch is not None and switch["away"] is not None:
        return {"away": bool(switch["away"]), "by": switch["by"], "manual": True, "has_source": has_source}
    last = db.execute("SELECT away, away_by FROM presence_log ORDER BY at DESC LIMIT 1").fetchone()
    away = bool(last and last["away"])
    return {"away": away, "by": last["away_by"] if away else None, "manual": False, "has_source": has_source}


class Presence:
    def __init__(self):
        self.sent = None  # (away, night) and the hour of the last message

    def __call__(self, service, now, ha):
        """Read the chosen sources, decide, and send when something changed or an hour has passed."""
        choice = choice_of(service.db)
        switch = away_switch(service.db)
        if choice is None:
            if switch is None:
                return None
            choice = NO_CHOICE  # the switch alone, before any rules were saved
        button = night_button(service.db, now)
        entities = watched(choice)
        states = {}
        if entities:
            wanted = set(entities)
            states = {
                s["entity_id"]: s.get("state") for s in SetupReads(ha).call("get_states") if s["entity_id"] in wanted
            }
        if button["on"]:
            states[NIGHT_BUTTON] = "on"
        found = with_switch(service.db, decide(choice, states, now.astimezone(ZoneInfo(service.config.home.timezone))))
        changed = record(service.db, now, found)
        key = (found["away"], found["night"])
        if not changed and self.sent is not None and self.sent[0] == key and now - self.sent[1] < EVERY:
            return found
        event = PresenceUpdated(
            source=service.name,
            at=now,
            declared=declared(choice) or switch is not None,  # a switch once used is a source (HOUSE-156)
            away=found["away"],
            night=found["night"],
            away_by=found["away_by"],
            night_by=found["night_by"],
            empty=[Span(start=a, end=b) for a, b in empty_periods(service.db)],
            schedule=choice["night"]["schedule"],
        )
        service.bus.publish(PRESENCE_UPDATED, event, retain=True)
        self.sent = (key, now)
        return found
