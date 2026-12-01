"""Commands to Home Assistant for the devices in automatic mode (HOUSE-118, HOUSE-119).

The connector is the only service that speaks with Home Assistant. A command from the planner becomes one service
call; a minute later the entity is read back: it shows what was asked (confirmed) or not (not followed). While a
command holds, the entity is read again every five minutes: a different value nobody at HouseMind asked for is a
change made by hand, which always wins (overridden). Every outcome goes back to the planner.
"""

import json
import logging
from datetime import datetime, timedelta

from housemind.common.events import COMMANDS_RESULT, CommandResult
from housemind.connector.monitoring import get, post
from housemind.connector.readings import utc_text

log = logging.getLogger(__name__)
READ_BACK_AFTER = timedelta(minutes=1)
TOLERANCE = 0.25


def matches(expect, state):
    """Whether the state of an entity (Home Assistant's JSON) shows what a command expected."""
    if not expect:
        return True
    if state is None:
        return False
    if "attribute" in expect:
        found, wanted = (state.get("attributes") or {}).get(expect["attribute"]), expect["value"]
    else:
        found, wanted = state.get("state"), expect["state"]
    try:
        return abs(float(found) - float(wanted)) <= TOLERANCE
    except (TypeError, ValueError):
        return str(found) == str(wanted)


class Commander:
    def __init__(self, settings, clock, opener=None):
        self.settings = settings
        self.opener = opener
        self.clock = clock

    def call(self, path, body):
        kwargs = {"opener": self.opener} if self.opener else {}
        return post(self.settings.ha_url, self.settings.ha_token, path, body, **kwargs)

    def state(self, entity):
        kwargs = {"opener": self.opener} if self.opener else {}
        try:
            return get(self.settings.ha_url, self.settings.ha_token, f"states/{entity}", **kwargs)
        except (OSError, ValueError):
            return None

    def result(self, service, command_id, device, result, detail=None):
        service.bus.publish(
            COMMANDS_RESULT,
            CommandResult(source=service.name, command_id=command_id, device=device, result=result, detail=detail),
        )

    def on_command(self, service, event):
        """Send the service call; tell the planner it was sent, or why it failed."""
        now = self.clock()
        controls = {d.id: d.control for d in service.config.devices}
        if controls.get(event.device) != event.entity:  # only the entity the setup chose for that device
            log.warning("command to %s refused: %s is not its entity", event.device, event.entity)
            self.result(service, event.command_id, event.device, "failed", "entity not chosen in the setup")
            return
        try:
            if not (self.settings.ha_url and self.settings.ha_token):
                raise OSError("Home Assistant is not configured")
            self.call(f"services/{event.domain}/{event.service}", {"entity_id": event.entity, **event.data})
        except (OSError, ValueError) as e:
            log.warning("command to %s failed: %s", event.device, e)
            self.result(service, event.command_id, event.device, "failed", type(e).__name__)
            return
        with service.db:
            service.db.execute(
                "INSERT OR REPLACE INTO sent_commands (command_id, device, entity, expect, sent_at, status)"
                " VALUES (?, ?, ?, ?, ?, 'sent')",
                (event.command_id, event.device, event.entity, json.dumps(event.expect), utc_text(now)),
            )
        self.result(service, event.command_id, event.device, "sent")

    def check(self, service, now):
        """Read back the commands sent a minute ago, and the ones that hold, for changes made by hand."""
        rows = service.db.execute(
            "SELECT * FROM sent_commands WHERE status IN ('sent', 'confirmed') ORDER BY command_id"
        )
        for row in rows.fetchall():
            if row["status"] == "sent" and now - datetime.fromisoformat(row["sent_at"]) < READ_BACK_AFTER:
                continue
            newer = service.db.execute(
                "SELECT 1 FROM sent_commands WHERE entity = ? AND command_id > ?", (row["entity"], row["command_id"])
            ).fetchone()
            if newer:  # a later command speaks for the entity now
                self.close(service, row, "replaced")
                if row["status"] == "sent":  # never read back: the planner closes it too
                    self.result(service, row["command_id"], row["device"], "replaced")
                continue
            state = self.state(row["entity"])
            followed = matches(json.loads(row["expect"]), state)
            if row["status"] == "sent":
                if followed:
                    self.close(service, row, "confirmed")
                    self.result(service, row["command_id"], row["device"], "confirmed")
                else:
                    shown = None if state is None else state.get("state")
                    self.close(service, row, "not_followed")
                    self.result(service, row["command_id"], row["device"], "not_followed", f"stato letto: {shown}")
            elif not followed and state is not None:
                self.close(service, row, "overridden")
                self.result(
                    service, row["command_id"], row["device"], "overridden", f"stato letto: {state.get('state')}"
                )

    def close(self, service, row, status):
        with service.db:
            service.db.execute("UPDATE sent_commands SET status = ? WHERE command_id = ?", (status, row["command_id"]))
