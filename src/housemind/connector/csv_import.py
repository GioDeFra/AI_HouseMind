"""Past readings from a CSV file (D-31).

The user uploads a file in any reasonable layout: one time column and one column per sensor. The setup shows
a preview, the user maps each column to a declared sensor (with its unit) and says which time zone the times
are in. Distributor and inverter portals often export local time with ';' and a decimal comma, so both are
handled. Each import is recorded, so it can be removed as a whole (D-40).

The interval of the readings is found from the times (the median step) and checked (HOUSE-126): every 15 minutes
or finer serves both models, and the intervals aggregate the finer readings to 15 minutes as they do for Home
Assistant's (mean of power, sum of energy, differences of cumulative meters); hourly readings serve only the 24-hour
model and are never split into quarters, the 2-hour model waits for Home Assistant's; coarser files are refused.
When the steps are irregular the user chooses the interval.
"""

import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from housemind.connector.readings import Reading, ingest, utc_text

SAMPLE_BYTES = 64 * 1024
# A year of 15-minute readings with a few columns is a few MB: far larger files are refused before reading.
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_COLUMNS = 200
FINE_S = 15 * 60  # both models: the 2-hour one reads 15-minute intervals
HOURLY_S = 60 * 60  # the 24-hour model only
REGULAR_SHARE = 0.9  # the share of steps on the median step (or a few of them: a gap) for a regular file


@dataclass(frozen=True)
class CsvMapping:
    time_column: str
    timezone: str
    columns: dict[str, str]
    units: dict[str, str] = field(default_factory=dict)
    time_format: str | None = None
    decimal: str = "."
    delimiter: str | None = None
    interval_s: int | None = None  # chosen by the user when the steps of the file are irregular


def detect_delimiter(path):
    sample = Path(path).read_text(encoding="utf-8-sig", errors="replace")[:SAMPLE_BYTES]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t").delimiter
    except csv.Error:
        return ","


def preview(path, rows=5):
    """First rows of the file, for the column mapping page of the setup."""
    check_file(path)
    delimiter = detect_delimiter(path)
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f, delimiter=delimiter)
        header = next(reader, [])
        first = [row for _, row in zip(range(rows), reader, strict=False)]
    return {"delimiter": delimiter, "header": header, "rows": first}


def localize(naive, tz, previous):
    """UTC time of a local wall-clock time, or None if that time does not exist (spring forward).

    In the hour repeated in autumn the first pass is read before the change and the second after, which
    is how the portals list it; ``previous`` is the last UTC time of the file, in file order.
    """
    first = naive.replace(tzinfo=tz, fold=0)
    if first.astimezone(UTC).astimezone(tz).replace(tzinfo=None) != naive:
        return None
    second = naive.replace(tzinfo=tz, fold=1)
    if first.utcoffset() != second.utcoffset() and previous is not None and first.astimezone(UTC) <= previous:
        return second.astimezone(UTC)
    return first.astimezone(UTC)


def parse_time(text, mapping, tz, previous):
    try:
        if mapping.time_format:
            ts = datetime.strptime(text.strip(), mapping.time_format)
        else:
            ts = datetime.fromisoformat(text.strip())
    except ValueError:
        return None
    if ts.tzinfo is not None:
        return ts.astimezone(UTC)
    return localize(ts, tz, previous)


def parse_value(text, decimal):
    text = text.strip()
    if decimal != ".":
        text = text.replace(".", "").replace(decimal, ".")
    return text


def times_of(path, mapping):
    """The times of the file in UTC, in file order: the rows whose time cannot be read are skipped."""
    tz = ZoneInfo(mapping.timezone)
    delimiter = mapping.delimiter or detect_delimiter(path)
    found, previous = [], None
    with open(path, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f, delimiter=delimiter):
            ts = parse_time(row.get(mapping.time_column) or "", mapping, tz, previous)
            if ts is not None:
                found.append(ts)
                previous = ts
    return found


def minutes_text(seconds):
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return "hour" if hours == 1 else f"{hours} hours"
    minutes = round(seconds / 60, 1)
    return f"{minutes:g} minute" + ("" if minutes == 1 else "s")


def interval_rule(step_s):
    """(models, note) for readings every ``step_s`` seconds; ValueError for a file coarser than an hour."""
    if step_s <= 0:
        raise ValueError("the times of the file do not move forward")
    if step_s > HOURLY_S:
        raise ValueError(
            f"readings every {minutes_text(step_s)}: HouseMind needs readings every hour or finer, the 2-hour "
            "model every 15 minutes"
        )
    if step_s <= FINE_S:
        finer = " They are added up to 15 minutes." if step_s < FINE_S else ""
        return ["24h", "2h"], "They serve both models." + finer
    return ["24h"], (
        "They serve the 24-hour model only, and are not split into 15-minute values: the 2-hour model waits for "
        "the 15-minute data from Home Assistant."
    )


def interval_of(times, chosen_s=None):
    """The interval of the readings: the median step, whether the steps are regular, and what the file can serve.

    {"step_s", "regular", "from", "to", "models", "text"}; ``chosen_s`` is the user's choice for irregular steps.
    A missing reading leaves a step of a few intervals, which is a gap, not an irregular file.
    """
    if not times:
        raise ValueError("no row with a readable time")
    steps = [(b - a).total_seconds() for a, b in zip(times, times[1:], strict=False)]
    if not steps and not chosen_s:
        raise ValueError("one reading only: choose the interval it stands for")
    found = median(steps) if steps else chosen_s
    on_grid = [s for s in steps if found > 0 and s > 0 and abs(s / found - round(s / found)) < 0.01]
    regular = bool(steps) and len(on_grid) >= REGULAR_SHARE * len(steps)
    step_s = int(chosen_s or round(found))
    models, note = interval_rule(step_s)
    first, last = min(times), max(times)
    text = f"Readings every {minutes_text(step_s)}, from {first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M} UTC. {note}"
    if not regular and not chosen_s:
        text = (
            f"The steps between the readings are irregular (most often {minutes_text(round(found))}): choose the "
            f"interval the values stand for, from {first:%Y-%m-%d %H:%M} to {last:%Y-%m-%d %H:%M} UTC."
        )
    return {
        "step_s": step_s,
        "regular": regular,
        "from": utc_text(first),
        "to": utc_text(last),
        "models": models,
        "text": text,
    }


def check_mapping(header, mapping, config):
    declared = {sensor.source: sensor for _, sensor in config.sensors.all()}
    missing = [c for c in [mapping.time_column, *mapping.columns] if c not in header]
    if missing:
        raise ValueError(f"columns not in the file: {', '.join(missing)}")
    unknown = [s for s in mapping.columns.values() if s not in declared]
    if unknown:
        raise ValueError(f"sensors not declared in the configuration: {', '.join(unknown)}")
    return {column: mapping.units.get(column, declared[s].unit) for column, s in mapping.columns.items()}


def check_file(path):
    size = Path(path).stat().st_size
    if size > MAX_FILE_BYTES:
        raise ValueError(f"file too large: {size // 2**20} MB, at most {MAX_FILE_BYTES // 2**20} MB")


def read_readings(path, mapping, config):
    """Readings of the mapped columns and a count of the rows refused before ingestion."""
    check_file(path)
    tz = ZoneInfo(mapping.timezone)
    delimiter = mapping.delimiter or detect_delimiter(path)
    refused = Counter()
    readings = []
    previous = None
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, delimiter=delimiter)
        if len(reader.fieldnames or []) > MAX_COLUMNS:
            raise ValueError(f"too many columns: at most {MAX_COLUMNS}")
        units = check_mapping(reader.fieldnames or [], mapping, config)
        for row in reader:
            ts = parse_time(row[mapping.time_column] or "", mapping, tz, previous)
            if ts is None:
                refused["T1"] += 1
                continue
            previous = ts
            for column, sensor in mapping.columns.items():
                raw = row[column]
                if raw is None or not raw.strip():
                    continue
                readings.append(Reading(sensor, ts, parse_value(raw, mapping.decimal), units[column]))
    return readings, refused


def display_name(name):
    """The uploaded file's name, only as a label: no folders, no control characters, not too long."""
    name = Path(str(name).replace("\\", "/")).name
    return "".join(ch for ch in name if ch.isprintable())[:120] or "import"


def import_csv(db, path, mapping, config, name=None):
    """Load a CSV file as a new import; return its id, the ingestion report and the interval of its readings."""
    readings, refused = read_readings(path, mapping, config)
    interval = interval_of(times_of(path, mapping), mapping.interval_s)
    if not interval["regular"] and not mapping.interval_s:
        raise ValueError("the steps between the readings are irregular: choose the interval of the file")
    with db:
        import_id = db.execute(
            "INSERT INTO imports (name, created_at, step_s) VALUES (?, ?, ?)",
            (display_name(name or Path(path).name), utc_text(datetime.now(UTC)), interval["step_s"]),
        ).lastrowid
    report = ingest(db, readings, config, "dataset", import_id)
    report.rejected.update(refused)
    with db:
        db.execute(
            "UPDATE imports SET accepted = ?, rejected = ?, problems = ? WHERE id = ?",
            (report.accepted, report.total_rejected, json.dumps(dict(report.rejected)), import_id),
        )
    return import_id, report, interval


def remove_import(db, import_id):
    """Delete an import and the readings it brought; return how many readings went."""
    with db:
        removed = db.execute("DELETE FROM readings WHERE import_id = ?", (import_id,)).rowcount
        db.execute("DELETE FROM imports WHERE id = ?", (import_id,))
    return removed
