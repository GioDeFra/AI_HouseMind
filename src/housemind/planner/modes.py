"""Mode of each device, changed from the control page (D-36, D-38, D-42, D-43).

Every device starts in advice. Automatic comes one device at a time and only through a trial: the device needs
a command entity and its own power sensor, HouseMind needs at least 7 days of plans on the home and a trained
model in use. For 24 hours the trial shows what would have been commanded, without commanding it; then the
administrator confirms. Going back to advice (one device, or all at once) is always allowed.
"""

from datetime import datetime, timedelta

from housemind.common.config import DeviceKind
from housemind.common.times import utc_text

MODES = ("manual", "advice", "trial", "automatic", "paused")
PLANS_FOR = timedelta(days=7)
TRIAL_FOR = timedelta(hours=24)
PAUSE_FOR = timedelta(hours=2)  # manual use pauses HouseMind on that device (D-36)


def modes(db, config):
    """{device: row} for every device of the home; a device never set is in advice."""
    stored = {r["device"]: dict(r) for r in db.execute("SELECT * FROM device_modes")}
    return {d.id: stored.get(d.id, {"device": d.id, "mode": "advice"}) for d in config.devices}


def missing_for_automatic(db, device, model_in_use, now):
    """What keeps a device from leaving advice; empty when the trial may start."""
    missing = []
    if not device.control:
        missing.append("nessuna entità di comando")
    if not device.power and device.kind != DeviceKind.BATTERY:
        missing.append("nessun sensore di potenza proprio")
    first = db.execute("SELECT MIN(computed_at) FROM plans").fetchone()[0]
    if first is None or now - datetime.fromisoformat(first) < PLANS_FOR:
        missing.append("meno di 7 giorni di piani sulla casa")
    if not model_in_use:
        missing.append("nessun modello addestrato in uso")
    return missing


def set_mode(db, config, device_id, mode, user, model_in_use, now):
    """Change one device's mode, or raise ValueError with the reason it is not allowed."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    device = next((d for d in config.devices if d.id == device_id), None)
    if device is None:
        raise ValueError(f"{device_id} is not a device of the home")
    current = modes(db, config)[device_id]
    trial_started = current.get("trial_started_at")
    paused_until = None
    if mode == "trial":
        missing = missing_for_automatic(db, device, model_in_use, now)
        if missing:
            raise ValueError(f"{device_id} resta in consigli: " + "; ".join(missing))
        trial_started = utc_text(now)
    elif mode == "automatic":
        if current["mode"] != "trial" or now - datetime.fromisoformat(trial_started) < TRIAL_FOR:
            raise ValueError(f"{device_id}: l'automatico si conferma dopo 24 ore di prova")
    else:
        trial_started = None
        if mode == "paused":
            paused_until = utc_text(now + PAUSE_FOR)
    with db:
        db.execute(
            "INSERT INTO device_modes (device, mode, paused_until, since, trial_started_at, changed_by)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (device) DO UPDATE SET mode = excluded.mode,"
            " paused_until = excluded.paused_until, since = excluded.since,"
            " trial_started_at = excluded.trial_started_at, changed_by = excluded.changed_by",
            (device_id, mode, paused_until, utc_text(now), trial_started, user),
        )
    return modes(db, config)[device_id]


def all_to_advice(db, config, user, now):
    """The button that brings every device back to advice at once."""
    for device in config.devices:
        set_mode(db, config, device.id, "advice", user, False, now)
    return modes(db, config)


def would_have_sent(db, device, since):
    """During the trial: what the plans would have commanded at their first step, without sending it. Every
    device the plan moves has its steps (HOUSE-105); the battery is kept under its own name."""
    name = "battery" if device.kind == DeviceKind.BATTERY else device.id
    rows = db.execute(
        "SELECT s.ts, s.action, s.value FROM plan_steps s JOIN plans p ON p.id = s.plan_id"
        " WHERE s.device = ? AND s.ts = (SELECT MIN(ts) FROM plan_steps WHERE plan_id = p.id)"
        " AND p.computed_at >= ? ORDER BY s.ts",
        (name, since),
    ).fetchall()
    return [dict(r) for r in rows]
