"""Local SQLite store of a service (D-25, D-29).

Each service owns one file and lists its schema as numbered migrations. The number of migrations already
applied is kept in SQLite's user_version, so opening the store twice never applies a migration twice.
"""

import sqlite3
from pathlib import Path


def open_store(path, migrations):
    """Open (or create) the database at ``path`` and bring it up to date with ``migrations``."""
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA foreign_keys = ON")
    migrate(db, migrations)
    return db


def migrate(db, migrations):
    current = db.execute("PRAGMA user_version").fetchone()[0]
    if current > len(migrations):
        raise RuntimeError(f"database is at version {current}, newer than this code ({len(migrations)})")
    for number, script in enumerate(migrations[current:], start=current + 1):
        with db:
            db.executescript(script)
            db.execute(f"PRAGMA user_version = {number}")
    return db.execute("PRAGMA user_version").fetchone()[0]
