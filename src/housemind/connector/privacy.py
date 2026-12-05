"""The user's rights over the data of the home (D-40, GDPR): take them away, delete them, keep no more than needed.

- Export: every reading, hourly interval and annotation in one CSV. Text that a spreadsheet would run as a
  formula (starting with = + - @) is neutralised, so opening the export can never execute anything.
- Deletion: everything the connector holds, then the file is compacted so the deleted rows are really gone.
- Retention, as in the data contract: raw readings and 15-minute intervals for 90 days, hourly intervals
  for as long as the add-on is installed.
"""

import csv
from datetime import datetime, timedelta

from housemind.common.times import utc_text

RETENTION = timedelta(days=90)
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
TABLES = ["readings", "intervals", "imports", "annotations", "history_fetched", "weather", "weather_archive", "prices"]


def safe(value):
    """A cell a spreadsheet will show as text, never run as a formula."""
    if isinstance(value, str) and value.startswith(FORMULA_START):
        return "'" + value
    return value


def export_data(db, path):
    """Write readings, hourly intervals and annotations to ``path``; return the number of rows."""
    rows = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["table", "sensor", "time", "value", "unit_or_kind", "source_or_note"])
        for r in db.execute("SELECT sensor, ts, value, unit, source FROM readings ORDER BY sensor, ts"):
            writer.writerow([safe(x) for x in ("readings", *tuple(r))])
            rows += 1
        for r in db.execute(
            "SELECT sensor, start, value, kind, invalidated_by FROM intervals WHERE resolution = '1h'"
            " ORDER BY sensor, start"
        ):
            writer.writerow([safe(x) for x in ("intervals_1h", *tuple(r))])
            rows += 1
        for r in db.execute("SELECT sensor, start, end, kind, note FROM annotations ORDER BY start"):
            writer.writerow([safe(x) for x in ("annotations", r["sensor"], r["start"], r["end"], r["kind"], r["note"])])
            rows += 1
    return rows


def delete_everything(db):
    """Delete every row the connector holds; return how many went."""
    removed = 0
    with db:
        for table in TABLES:
            removed += db.execute(f"DELETE FROM {table}").rowcount  # noqa: S608 - fixed table names
    db.execute("VACUUM")
    return removed


def apply_retention(db, now):
    """Remove raw readings and 15-minute intervals older than the retention period. Readings of a period still to
    be rebuilt (an imported CSV, two weeks at a time) stay until they are: removed earlier, that part of the history
    would be lost (HOUSE-158)."""
    limit = utc_text(now - RETENTION)
    pending = db.execute("SELECT MIN(start) FROM rebuilds").fetchone()[0]
    if pending is not None:
        limit = min(limit, utc_text(datetime.fromisoformat(pending)))
    with db:
        readings = db.execute("DELETE FROM readings WHERE ts < ?", (limit,)).rowcount
        quarters = db.execute("DELETE FROM intervals WHERE resolution = '15min' AND start < ?", (limit,)).rowcount
    return readings + quarters
