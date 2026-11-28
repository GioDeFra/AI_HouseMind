"""Cycles to start when convenient, asked from Home Assistant (HOUSE-105).

The family loads the washing machine and, instead of starting it, sets on the device's ``input_datetime`` the time
by which it must have finished. The connector reads only the state of these entities; a new time in the future is
a request the planner places in the cheapest hours, and the advice says when to press start.
"""

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from housemind.common.events import CYCLE_REQUESTED, CycleRequested
from housemind.connector.setup import SetupReads

UNKNOWN = {None, "", "unknown", "unavailable"}


def finish_by(state, now, tz):
    """The time an input_datetime state asks for, in UTC: a date and time, or a time alone (the next one)."""
    if state in UNKNOWN:
        return None
    try:
        if " " in state or "T" in state:
            local = datetime.fromisoformat(state.replace(" ", "T"))
            return (local if local.tzinfo else local.replace(tzinfo=tz)).astimezone(now.tzinfo)
        clock = time.fromisoformat(state)
    except ValueError:
        return None
    today = now.astimezone(tz)
    local = today.replace(hour=clock.hour, minute=clock.minute, second=0, microsecond=0)
    if local <= today:
        local += timedelta(days=1)
    return local.astimezone(now.tzinfo)


def watch_requests(service, now, ha):
    """Send a request for every entity whose time changed to one in the future; return the requests sent."""
    entities = {d.request: d.id for d in service.config.devices if d.request}
    if not entities:
        return []
    states = {s["entity_id"]: s.get("state") for s in SetupReads(ha).call("get_states") if s["entity_id"] in entities}
    tz = ZoneInfo(service.config.home.timezone)
    sent = []
    for entity, device in entities.items():
        state = states.get(entity)
        before = service.db.execute("SELECT state FROM request_states WHERE entity = ?", (entity,)).fetchone()
        if before is not None and before["state"] == state:
            continue
        with service.db:
            service.db.execute("INSERT OR REPLACE INTO request_states (entity, state) VALUES (?, ?)", (entity, state))
        when = finish_by(state, now, tz)
        if before is None or when is None or when <= now:  # the first state read is not a new request
            continue
        event = CycleRequested(source=service.name, device=device, finish_by=when)
        service.bus.publish(CYCLE_REQUESTED, event)
        sent.append(event)
    return sent
