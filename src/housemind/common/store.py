"""Local SQLite store of a service (D-25, D-29).

Each service owns one file and lists its schema as numbered migrations. The number of migrations already
applied is kept in SQLite's user_version, so opening the store twice never applies a migration twice.

An upgrade of the add-on opens the old file with the new list (HOUSE-125): before the first new migration a copy of
the file is kept next to it (``<file>.v<old version>.bak``, the latest one only), the migrations run one by one, each
in its own transaction, and ``schema_history`` records which version of HouseMind applied each of them. A file newer
than the code (an add-on put back to an older version) is refused, never changed.
"""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from housemind import __version__

# The last migration of every service since 1.0.0: which version of HouseMind applied each migration.
HISTORY = """
CREATE TABLE schema_history (
    number INTEGER PRIMARY KEY,
    version TEXT,  -- NULL: applied before 1.0.0, which did not keep the history
    applied_at TEXT
);
"""


# a service's periodic work and an API call can write at the same time: the second waits for the first, up to
# this long, instead of failing with "database is locked" (a CSV import during the weather archive, HOUSE-146)
BUSY_S = 60


def open_store(path, migrations):
    """Open (or create) the database at ``path`` and bring it up to date with ``migrations``."""
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=BUSY_S)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA foreign_keys = ON")
    current = db.execute("PRAGMA user_version").fetchone()[0]
    if 0 < current < len(migrations) and str(path) != ":memory:":
        keep_copy(db, path, current)
    migrate(db, migrations)
    return db


def keep_copy(db, path, version):
    """A consistent copy of the file before an upgrade; older copies of the same file are removed."""
    for old in path.parent.glob(f"{path.name}.v*.bak"):
        old.unlink()
    copy = sqlite3.connect(path.parent / f"{path.name}.v{version}.bak")
    try:
        db.backup(copy)
    finally:
        copy.close()


def migrate(db, migrations, version=__version__):
    current = db.execute("PRAGMA user_version").fetchone()[0]
    if current > len(migrations):
        raise RuntimeError(f"database is at version {current}, newer than this code ({len(migrations)})")
    for number, script in enumerate(migrations[current:], start=current + 1):
        with db:
            db.executescript(script)
            db.execute(f"PRAGMA user_version = {number}")
    final = len(migrations)
    if final > current and has_history(db):  # what ran before the history existed is marked as earlier
        when = datetime.now(UTC).isoformat(timespec="seconds")
        with db:
            db.executemany(
                "INSERT OR IGNORE INTO schema_history (number) VALUES (?)", [(k,) for k in range(1, current + 1)]
            )
            db.executemany(
                "INSERT OR IGNORE INTO schema_history (number, version, applied_at) VALUES (?, ?, ?)",
                [(k, version, when) for k in range(current + 1, final + 1)],
            )
    return db.execute("PRAGMA user_version").fetchone()[0]


def has_history(db):
    found = db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_history'").fetchone()
    return found is not None
