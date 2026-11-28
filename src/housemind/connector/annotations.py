"""Annotations on the data: faults, home empty, exceptional days, changes in the home (D-40, D-41, D-61).

The user adds and removes them from the control page; the assistant can only propose one for the user to
confirm (D-06). Adding or removing a fault rebuilds the intervals it touches, so the change shows at once
and can always be undone: the readings themselves never change (Q7).

A change in the home has a date and the quantity it touches (consumption, pv, heat_pump): from that day the
forecaster puts that quantity back on the baseline rule and studies it again once enough days have passed.
It is written by the setup page when a device or a sensor is added, removed or replaced, or by the
administrator answering "yes" to "has something changed at home since day X?". Its end only marks the hour.

A switch of the heat pump between forecast and managed (D-67) is a change of the heat pump, and a "mode" mark
whose note is the mode it starts: the managed periods it draws stay out of the heat pump's reference model.
"""

from datetime import UTC, datetime

from housemind.connector.intervals import RESOLUTIONS, build_intervals, floor
from housemind.connector.readings import utc_text

KINDS = {"fault", "away", "exceptional", "change", "mode"}
QUANTITIES = {"consumption", "pv", "heat_pump"}
WITH_QUANTITY = {"change", "mode"}
MODES = {"forecast", "managed"}
OPEN_END = datetime(2100, 1, 1, tzinfo=UTC)  # a managed period still under way


def rebuild(db, config, start, end, now):
    """Rebuild the ended intervals that overlap [start, end)."""
    for resolution, step in RESOLUTIONS.items():
        until = min(floor(now, step), floor(end, step) + step)
        if until > floor(start, step):
            build_intervals(db, config, resolution, floor(start, step), until)


def add_annotation(db, config, kind, start, end, sensor=None, note="", source="user", now=None, quantity=None):
    if kind not in KINDS:
        raise ValueError(f"unknown annotation kind {kind!r}")
    if (kind in WITH_QUANTITY) != (quantity is not None) or (quantity is not None and quantity not in QUANTITIES):
        raise ValueError("a change in the home needs the quantity it touches, and only a change has one")
    if kind == "mode" and (quantity != "heat_pump" or note not in MODES):
        raise ValueError("a switch of mode is of the heat pump, to forecast or managed")
    declared = {s.source for _, s in config.sensors.all()}
    if sensor is not None and sensor not in declared:
        raise ValueError(f"{sensor} is not declared in the configuration")
    if end <= start:
        raise ValueError("an annotation must end after it starts")
    now = now or datetime.now(UTC)
    with db:
        annotation_id = db.execute(
            "INSERT INTO annotations (kind, sensor, start, end, note, source, created_at, quantity)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, sensor, utc_text(start), utc_text(end), note, source, utc_text(now), quantity),
        ).lastrowid
    if kind == "fault":
        rebuild(db, config, start, end, now)
    return annotation_id


def remove_annotation(db, config, annotation_id, now=None):
    row = db.execute("SELECT kind, start, end FROM annotations WHERE id = ?", (annotation_id,)).fetchone()
    if row is None:
        return False
    with db:
        db.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
    if row["kind"] == "fault":
        rebuild(
            db,
            config,
            datetime.fromisoformat(row["start"]),
            datetime.fromisoformat(row["end"]),
            now or datetime.now(UTC),
        )
    return True


def annotations_between(db, since, until, kinds=KINDS):
    """Annotations overlapping [since, until), for the forecaster and the control page."""
    rows = db.execute(
        f"SELECT * FROM annotations WHERE start < ? AND end > ? AND kind IN ({','.join('?' * len(kinds))})"  # noqa: S608 - only "?" placeholders are joined; values are bound parameters
        " ORDER BY start",
        (utc_text(until), utc_text(since), *sorted(kinds)),
    ).fetchall()
    return [dict(r) for r in rows]


def periods(db):
    """What the forecaster needs of the annotations: the exceptional days it leaves out of training, the
    changes in the home, each with its quantity (D-61), and the periods the heat pump was managed (D-67)."""
    rows = db.execute(
        "SELECT kind, quantity, start, end FROM annotations WHERE kind IN ('exceptional', 'change') ORDER BY start, id"
    ).fetchall()
    return [dict(r) for r in rows] + managed_periods(db)


def managed_periods(db):
    """[start, end) of every period the heat pump was managed, from the switches of mode in time order."""
    found, since = [], None
    for row in db.execute("SELECT start, note FROM annotations WHERE kind = 'mode' ORDER BY start, id"):
        if row["note"] == "managed" and since is None:
            since = row["start"]
        elif row["note"] == "forecast" and since is not None:
            found.append({"kind": "managed", "quantity": "heat_pump", "start": since, "end": row["start"]})
            since = None
    if since is not None:
        found.append({"kind": "managed", "quantity": "heat_pump", "start": since, "end": utc_text(OPEN_END)})
    return found
