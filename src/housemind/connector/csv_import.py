"""Past readings from a CSV file (D-31).

The user uploads a file in any reasonable layout: one time column and one column per sensor. The setup shows
a preview, the user maps each column to a declared sensor (with its unit) and says which time zone the times
are in. Distributor and inverter portals often export local time with ';' and a decimal comma, so both are
handled. Each import is recorded, so it can be removed as a whole (D-40).
"""

import csv
import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from housemind.connector.readings import Reading, ingest, utc_text

SAMPLE_BYTES = 64 * 1024
# A year of 15-minute readings with a few columns is a few MB: far larger files are refused before reading.
MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_COLUMNS = 200


@dataclass(frozen=True)
class CsvMapping:
    time_column: str
    timezone: str
    columns: dict[str, str]
    units: dict[str, str] = field(default_factory=dict)
    time_format: str | None = None
    decimal: str = "."
    delimiter: str | None = None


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
    """Load a CSV file as a new import; return its id and the ingestion report."""
    readings, refused = read_readings(path, mapping, config)
    with db:
        import_id = db.execute(
            "INSERT INTO imports (name, created_at) VALUES (?, ?)",
            (display_name(name or Path(path).name), utc_text(datetime.now(UTC))),
        ).lastrowid
    report = ingest(db, readings, config, "dataset", import_id)
    report.rejected.update(refused)
    with db:
        db.execute(
            "UPDATE imports SET accepted = ?, rejected = ?, problems = ? WHERE id = ?",
            (report.accepted, report.total_rejected, json.dumps(dict(report.rejected)), import_id),
        )
    return import_id, report


def remove_import(db, import_id):
    """Delete an import and the readings it brought; return how many readings went."""
    with db:
        removed = db.execute("DELETE FROM readings WHERE import_id = ?", (import_id,)).rowcount
        db.execute("DELETE FROM imports WHERE id = ?", (import_id,))
    return removed
