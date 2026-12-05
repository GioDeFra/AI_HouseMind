"""Database schema of the planner service, as numbered migrations (D-25, D-29)."""

from housemind.common.store import HISTORY

MIGRATIONS = [
    """
    CREATE TABLE plans (
        id INTEGER PRIMARY KEY,
        computed_at TEXT NOT NULL,
        reason TEXT NOT NULL CHECK (reason IN ('hourly', 'rules', 'cycle', 'manual')),
        estimated_cost_eur REAL,
        solve_s REAL
    );
    CREATE TABLE plan_steps (
        plan_id INTEGER NOT NULL REFERENCES plans (id) ON DELETE CASCADE,
        ts TEXT NOT NULL,
        device TEXT NOT NULL,
        action TEXT NOT NULL,
        value REAL,
        PRIMARY KEY (plan_id, ts, device)
    );
    CREATE TABLE advice (
        id INTEGER PRIMARY KEY,
        plan_id INTEGER REFERENCES plans (id),
        created_at TEXT NOT NULL,
        device TEXT NOT NULL,
        text TEXT NOT NULL,
        at TEXT NOT NULL,
        estimated_saving_eur REAL,
        notified_to TEXT,
        outcome TEXT NOT NULL DEFAULT 'pending' CHECK (outcome IN ('pending', 'followed', 'ignored'))
    );
    CREATE TABLE commands (
        id INTEGER PRIMARY KEY,
        sent_at TEXT NOT NULL,
        device TEXT NOT NULL,
        value REAL,
        reason TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('plan', 'request', 'manual')),
        result TEXT NOT NULL DEFAULT 'pending' CHECK (result IN ('pending', 'ok', 'refused', 'failed')),
        confirmed_at TEXT
    );
    CREATE TABLE rules (
        id INTEGER PRIMARY KEY,
        type TEXT NOT NULL,
        params TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,
        changed_at TEXT NOT NULL,
        changed_by TEXT
    );
    CREATE TABLE device_modes (
        device TEXT PRIMARY KEY,
        mode TEXT NOT NULL CHECK (mode IN ('manual', 'advice', 'automatic', 'paused')),
        paused_until TEXT
    );
    CREATE TABLE requests (
        id INTEGER PRIMARY KEY,
        user TEXT NOT NULL,
        device TEXT NOT NULL,
        finish_by TEXT NOT NULL,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'planned', 'done', 'cancelled'))
    );
    """,
    # Modes of each device from the control page (D-36, D-38): a trial of 24 hours comes before automatic, and
    # every change records when and by whom.
    """
    CREATE TABLE device_modes_new (
        device TEXT PRIMARY KEY,
        mode TEXT NOT NULL CHECK (mode IN ('manual', 'advice', 'trial', 'automatic', 'paused')),
        paused_until TEXT,
        since TEXT,
        trial_started_at TEXT,
        changed_by TEXT
    );
    INSERT INTO device_modes_new (device, mode, paused_until) SELECT device, mode, paused_until FROM device_modes;
    DROP TABLE device_modes;
    ALTER TABLE device_modes_new RENAME TO device_modes;
    """,
    # The plan of the whole home (HOUSE-102): the planner's own copy of the device models, of the latest readings and
    # weather, and the state each plan starts from (battery charge, heat in the tank, dehumidifier of the hour).
    """
    CREATE TABLE device_models (
        device TEXT PRIMARY KEY,
        model TEXT NOT NULL
    );
    CREATE TABLE readings (
        quantity TEXT NOT NULL,
        start TEXT NOT NULL,
        value REAL,
        PRIMARY KEY (quantity, start)
    );
    CREATE TABLE weather (
        valid_at TEXT PRIMARY KEY,
        temperature_c REAL,
        irradiance_w_m2 REAL,
        humidity REAL
    );
    CREATE TABLE state (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    """,
    # Plans made again when something changes (HOUSE-105): the home left empty or the night beginning. SQLite cannot
    # change a CHECK in place, so the table is copied with its rows, the foreign keys of the steps left as they are.
    """
    PRAGMA foreign_keys = OFF;
    CREATE TABLE plans_new (
        id INTEGER PRIMARY KEY,
        computed_at TEXT NOT NULL,
        reason TEXT NOT NULL CHECK (reason IN ('hourly', 'rules', 'cycle', 'manual', 'change')),
        estimated_cost_eur REAL,
        solve_s REAL
    );
    INSERT INTO plans_new SELECT * FROM plans;
    DROP TABLE plans;
    ALTER TABLE plans_new RENAME TO plans;
    PRAGMA foreign_keys = ON;
    """,
    # The saving of every hour carried out (HOUSE-111): the first hour of each hourly plan against every device on
    # its own controller, for the saving of the day and of the month.
    """
    CREATE TABLE savings (
        hour TEXT PRIMARY KEY,
        eur REAL NOT NULL
    );
    """,
    # Proactive notifications (HOUSE-113, D-72): what went out and when, for the pause before the same one again.
    """
    CREATE TABLE notified (
        key TEXT NOT NULL,
        kind TEXT NOT NULL,
        sent_at TEXT NOT NULL
    );
    """,
    # What each rule costs (HOUSE-114, D-37): the inputs of the hourly plans of the last four weeks, to make them
    # again with each rule relaxed, and the latest result.
    """
    CREATE TABLE plan_inputs (
        plan_id INTEGER PRIMARY KEY,
        start TEXT NOT NULL,
        inputs TEXT NOT NULL
    );
    CREATE TABLE rule_costs (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        result TEXT NOT NULL
    );
    """,
    # Automatic mode (HOUSE-118, HOUSE-119, HOUSE-120): every command with its plan, the call and what was read back;
    # a device paused by a change made by hand goes back to the mode it had.
    """
    CREATE TABLE commands_new (
        id INTEGER PRIMARY KEY,
        sent_at TEXT NOT NULL,
        device TEXT NOT NULL,
        value REAL,
        reason TEXT NOT NULL,
        origin TEXT NOT NULL CHECK (origin IN ('plan', 'request', 'manual')),
        result TEXT NOT NULL DEFAULT 'pending' CHECK (
            result IN ('pending', 'sent', 'failed', 'confirmed', 'not_followed', 'overridden', 'refused', 'replaced')
        ),
        confirmed_at TEXT,
        plan_id INTEGER,
        entity TEXT,
        call TEXT,
        detail TEXT
    );
    INSERT INTO commands_new (id, sent_at, device, value, reason, origin, result, confirmed_at)
        SELECT id, sent_at, device, value, reason, origin,
            CASE result WHEN 'ok' THEN 'confirmed' ELSE result END, confirmed_at FROM commands;
    DROP TABLE commands;
    ALTER TABLE commands_new RENAME TO commands;
    ALTER TABLE device_modes ADD COLUMN resume_mode TEXT;
    """,
    # 1.0.0: which version of HouseMind applied each migration (HOUSE-125).
    HISTORY,
]
