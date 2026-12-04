"""Database schema of the connector service, as numbered migrations (D-25, D-29)."""

from housemind.common.store import HISTORY

MIGRATIONS = [
    # Readings as received and the regular intervals built from them (data contract, D-27).
    # Times are ISO 8601 strings in UTC.
    """
    CREATE TABLE readings (
        sensor TEXT NOT NULL,
        ts TEXT NOT NULL,
        value REAL,
        unit TEXT NOT NULL,
        source TEXT NOT NULL
            CHECK (source IN ('ha_statistics_5min', 'ha_statistics_hour', 'ha_state', 'dataset', 'simulator')),
        PRIMARY KEY (sensor, ts)
    );
    CREATE TABLE intervals (
        sensor TEXT NOT NULL,
        resolution TEXT NOT NULL CHECK (resolution IN ('15min', '1h')),
        start TEXT NOT NULL,
        role TEXT NOT NULL,
        kind TEXT NOT NULL,
        value REAL,
        coverage REAL NOT NULL CHECK (coverage BETWEEN 0 AND 1),
        invalidated_by TEXT,
        PRIMARY KEY (sensor, resolution, start)
    );
    CREATE TABLE weather (
        issued_at TEXT NOT NULL,
        valid_at TEXT NOT NULL,
        irradiance_w_m2 REAL,
        temperature_c REAL,
        cloud_cover REAL,
        humidity REAL,
        PRIMARY KEY (issued_at, valid_at)
    );
    CREATE TABLE prices (
        hour TEXT PRIMARY KEY,
        buy_eur_kwh REAL NOT NULL,
        sell_eur_kwh REAL NOT NULL
    );
    """,
    # Files of past readings loaded by the user (D-31). Each reading keeps the import it came from, so an
    # import can be removed as a whole (D-40).
    """
    CREATE TABLE imports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL,
        accepted INTEGER NOT NULL DEFAULT 0,
        rejected INTEGER NOT NULL DEFAULT 0,
        problems TEXT NOT NULL DEFAULT '{}'
    );
    ALTER TABLE readings ADD COLUMN import_id INTEGER REFERENCES imports (id) ON DELETE CASCADE;
    CREATE INDEX readings_by_import ON readings (import_id);
    """,
    # Periods the user (or the assistant, once confirmed) marks on the data (D-40, D-41). The readings are
    # never touched: a fault hides a sensor's intervals, the other kinds tell the forecaster what to skip.
    """
    CREATE TABLE annotations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK (kind IN ('fault', 'away', 'exceptional')),
        sensor TEXT,
        start TEXT NOT NULL,
        end TEXT NOT NULL CHECK (end > start),
        note TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'assistant', 'system')),
        created_at TEXT NOT NULL
    );
    CREATE INDEX annotations_by_time ON annotations (start, end);
    -- sensors whose history was already asked to Home Assistant, found or not
    CREATE TABLE history_fetched (
        sensor TEXT PRIMARY KEY,
        fetched_at TEXT NOT NULL
    );
    """,
    # Periods to rebuild after a change made from the pages (an import loaded or removed, an annotation): the
    # five-minute job rebuilds their intervals and sends the series again, on the service's own thread.
    """
    CREATE TABLE rebuilds (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        start TEXT NOT NULL,
        end TEXT NOT NULL,
        reason TEXT NOT NULL,
        requested_at TEXT NOT NULL
    );
    """,
    # Past weather forecasts for the history imported from before HouseMind was installed (D-62): marked as
    # archive in the same table, and the days already asked to the archive, found or not.
    """
    ALTER TABLE weather ADD COLUMN archive INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE weather_archive (
        day TEXT PRIMARY KEY,
        fetched_at TEXT NOT NULL
    );
    """,
    # A change in the home (D-61): a device or a sensor added, removed or replaced, dated, with the quantity it
    # touches. SQLite cannot change a CHECK constraint in place, so the table is copied.
    """
    CREATE TABLE annotations_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK (kind IN ('fault', 'away', 'exceptional', 'change')),
        sensor TEXT,
        start TEXT NOT NULL,
        end TEXT NOT NULL CHECK (end > start),
        note TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'assistant', 'system')),
        created_at TEXT NOT NULL,
        quantity TEXT
    );
    INSERT INTO annotations_new (id, kind, sensor, start, end, note, source, created_at)
        SELECT id, kind, sensor, start, end, note, source, created_at FROM annotations;
    DROP TABLE annotations;
    ALTER TABLE annotations_new RENAME TO annotations;
    CREATE INDEX annotations_by_time ON annotations (start, end);
    """,
    # The heat pump forecast or managed (HOUSE-103, D-67): each switch is marked with the mode it starts, so the
    # forecaster can leave the managed periods out of the heat pump's reference model.
    """
    CREATE TABLE annotations_new (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        kind TEXT NOT NULL CHECK (kind IN ('fault', 'away', 'exceptional', 'change', 'mode')),
        sensor TEXT,
        start TEXT NOT NULL,
        end TEXT NOT NULL CHECK (end > start),
        note TEXT NOT NULL DEFAULT '',
        source TEXT NOT NULL DEFAULT 'user' CHECK (source IN ('user', 'assistant', 'system')),
        created_at TEXT NOT NULL,
        quantity TEXT
    );
    INSERT INTO annotations_new SELECT * FROM annotations;
    DROP TABLE annotations;
    ALTER TABLE annotations_new RENAME TO annotations;
    CREATE INDEX annotations_by_time ON annotations (start, end);
    """,
    # Home empty and night in real time (HOUSE-104, D-41): the sources chosen with the rules and every change of
    # what they say, kept a year for the alarm features.
    """
    CREATE TABLE presence_choice (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        choice TEXT NOT NULL
    );
    CREATE TABLE presence_log (
        at TEXT PRIMARY KEY,
        away INTEGER NOT NULL,
        night INTEGER NOT NULL,
        away_by TEXT,
        night_by TEXT
    );
    """,
    # Cycles to start when convenient (HOUSE-105): the last state read of each device's input_datetime.
    """
    CREATE TABLE request_states (
        entity TEXT PRIMARY KEY,
        state TEXT
    );
    """,
    # Commands for the devices in automatic mode (HOUSE-118): each one sent, until it is read back and while it holds.
    """
    CREATE TABLE sent_commands (
        command_id INTEGER PRIMARY KEY,
        device TEXT NOT NULL,
        entity TEXT NOT NULL,
        expect TEXT NOT NULL,
        sent_at TEXT NOT NULL,
        status TEXT NOT NULL
    );
    """,
    # 1.0.0: which version of HouseMind applied each migration (HOUSE-125).
    HISTORY,
    # The interval of the readings of each imported file, found or chosen at import (HOUSE-126).
    """
    ALTER TABLE imports ADD COLUMN step_s INTEGER;
    """,
    # The night button of HouseMind (HOUSE-148): pressed, everyone is in bed until the next wake-up.
    """
    CREATE TABLE night_button (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        pressed_at TEXT NOT NULL,
        until TEXT NOT NULL,
        by TEXT
    );
    """,
    # The home empty switch of HouseMind (HOUSE-156): pressed by hand, it holds until the sources of Home Assistant
    # change their answer; with no source, until it is pressed again. The row stays once used: the home then has a
    # source of home empty for the forecasts. "source" is the answer of the sources when it was pressed.
    """
    CREATE TABLE away_switch (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        away INTEGER,
        pressed_at TEXT NOT NULL,
        by TEXT,
        source TEXT
    );
    """,
    # Where each rebuild started, so the pages can show how much of an import is in (HOUSE-158).
    """
    ALTER TABLE rebuilds ADD COLUMN first TEXT;
    """,
]
