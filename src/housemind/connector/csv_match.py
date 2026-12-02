"""A first guess of how the columns of a CSV file match the sensors of the home (D-31).

The page shows the guess next to the first rows of the file; the user corrects it. The guess looks at the
names of the columns (a unit in brackets, words like "date" or "prelievo"), the first values (a decimal comma,
the layout of the times) and the sensors declared in the home file.
"""

import re
from datetime import datetime
from difflib import SequenceMatcher

from housemind.common.config import UNITS

TIME_WORDS = ("time", "date", "data", "ora", "timestamp", "giorno", "datetime", "zeit", "datum")
TIME_FORMATS = [
    None,  # ISO 8601
    "%d/%m/%Y %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d.%m.%Y %H:%M",
    "%d-%m-%Y %H:%M",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d %H:%M",
]
# Words that tell the role of a column in distributor and inverter exports
ROLE_WORDS = {
    "grid_import": ("prelievo", "prelevata", "import", "bezug", "consumption from grid", "acquist"),
    "grid_export": ("immissione", "immessa", "export", "einspeisung", "ceduta"),
    "pv": ("pv", "solar", "fotovolta", "produzione", "inverter", "yield"),
    "consumption": ("consumo", "consumption", "verbrauch", "load"),
}
UNIT_IN_NAME = re.compile(r"[\[(]\s*(kWh|Wh|kW|W|°C|°F|%)\s*[\])]", re.IGNORECASE)


def time_format(values):
    """The first format that reads every sample value, or False if none does."""
    samples = [v.strip() for v in values if v and v.strip()]
    for fmt in TIME_FORMATS:
        try:
            for v in samples:
                datetime.fromisoformat(v) if fmt is None else datetime.strptime(v, fmt)
        except ValueError:
            continue
        return fmt
    return False


def decimal_of(rows, columns):
    values = [row[i] for row in rows for i in columns if i < len(row)]
    return "," if any(re.fullmatch(r"-?\d+,\d+", v.strip()) for v in values) else "."


def unit_of(name):
    found = UNIT_IN_NAME.search(name)
    if not found:
        return None
    unit = found.group(1)
    return {"kwh": "kWh", "wh": "Wh", "kw": "kW", "w": "W"}.get(unit.lower(), unit)


def score(column, role, sensor):
    """How well a column name fits a declared sensor: its role words first, then the entity's name."""
    name = column.lower()
    words = ROLE_WORDS.get(role, ())
    by_role = 1.0 if any(w in name for w in words) else 0.0
    entity = sensor.source.split(".", 1)[-1].replace("_", " ").lower()
    plain = UNIT_IN_NAME.sub("", name).replace("_", " ").strip()
    return by_role + SequenceMatcher(None, plain, entity).ratio()


def propose_mapping(preview, config):
    """{"time_column", "time_format", "decimal", "timezone", "columns": {column: sensor}, "units": {...}}."""
    header, rows = preview["header"], preview["rows"]
    time_column, fmt = None, None
    by_name = sorted(header, key=lambda c: not any(w in c.lower() for w in TIME_WORDS))
    for column in by_name:
        i = header.index(column)
        found = time_format([row[i] for row in rows if i < len(row)])
        if found is not False:
            time_column, fmt = column, found
            break
    declared = config.sensors.all() if config else []
    columns, units = {}, {}
    taken = set()
    for column in header:
        if column == time_column:
            continue
        unit = unit_of(column)
        fits = [(role, s) for role, s in declared if s.source not in taken and (unit is None or unit in UNITS[s.kind])]
        if not fits:
            continue
        role, best = max(fits, key=lambda rs: score(column, *rs))
        if score(column, role, best) < 0.6:
            continue
        columns[column] = best.source
        units[column] = unit or best.unit
        taken.add(best.source)
    others = [i for i, c in enumerate(header) if c != time_column]
    return {
        "time_column": time_column,
        "time_format": fmt,
        "decimal": decimal_of(rows, others),
        "delimiter": preview["delimiter"],
        "timezone": config.home.timezone if config else "UTC",
        "columns": columns,
        "units": units,
    }
