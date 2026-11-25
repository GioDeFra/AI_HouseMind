"""Annotations on the data: faults, home empty, exceptional days (D-40, D-41).

The user adds and removes them from the control page; the assistant can only propose one for the user to
confirm (D-06). Adding or removing a fault rebuilds the intervals it touches, so the change shows at once
and can always be undone: the readings themselves never change (Q7).
"""

from datetime import UTC, datetime

from housemind.connector.intervals import RESOLUTIONS, build_intervals, floor
from housemind.connector.readings import utc_text

KINDS = {"fault", "away", "exceptional"}


def rebuild(db, config, start, end, now):
    """Rebuild the ended intervals that overlap [start, end)."""
    for resolution, step in RESOLUTIONS.items():
        until = min(floor(now, step), floor(end, step) + step)
        if until > floor(start, step):
            build_intervals(db, config, resolution, floor(start, step), until)


def add_annotation(db, config, kind, start, end, sensor=None, note="", source="user", now=None):
    if kind not in KINDS:
        raise ValueError(f"unknown annotation kind {kind!r}")
    declared = {s.source for _, s in config.sensors.all()}
    if sensor is not None and sensor not in declared:
        raise ValueError(f"{sensor} is not declared in the configuration")
    if end <= start:
        raise ValueError("an annotation must end after it starts")
    now = now or datetime.now(UTC)
    with db:
        annotation_id = db.execute(
            "INSERT INTO annotations (kind, sensor, start, end, note, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (kind, sensor, utc_text(start), utc_text(end), note, source, utc_text(now)),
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
