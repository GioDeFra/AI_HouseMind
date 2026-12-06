"""Database schema of the forecaster service, as numbered migrations (D-25, D-29)."""

from housemind.common.store import HISTORY

MIGRATIONS = [
    # Every forecast is kept with issue time, target time, horizon and source, so the nightly comparison
    # and drift checks can look back (D-13).
    """
    CREATE TABLE models (
        id INTEGER PRIMARY KEY,
        quantity TEXT NOT NULL,
        horizon TEXT NOT NULL CHECK (horizon IN ('2h', '24h')),
        version INTEGER NOT NULL,
        trained_at TEXT NOT NULL,
        error REAL,
        baseline_error REAL,
        active INTEGER NOT NULL DEFAULT 0,
        file TEXT NOT NULL,
        UNIQUE (quantity, horizon, version)
    );
    CREATE TABLE forecasts (
        issued_at TEXT NOT NULL,
        valid_at TEXT NOT NULL,
        quantity TEXT NOT NULL,
        horizon TEXT NOT NULL,
        p10 REAL,
        p50 REAL,
        p90 REAL,
        source TEXT NOT NULL,
        PRIMARY KEY (issued_at, valid_at, quantity, horizon)
    );
    """,
    # The forecaster's own copy of the data it needs, received with the events (D-29), and what it needs to
    # watch its models: a status for each version, the nightly scores of every source, the reference the
    # drift is measured against (D-13, D-43).
    """
    CREATE TABLE observations (
        quantity TEXT NOT NULL,
        start TEXT NOT NULL,
        kw REAL,
        PRIMARY KEY (quantity, start)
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
    ALTER TABLE models ADD COLUMN status TEXT NOT NULL DEFAULT 'challenger'
        CHECK (status IN ('champion', 'challenger', 'retired'));
    ALTER TABLE models ADD COLUMN coverage REAL;
    ALTER TABLE models ADD COLUMN reference TEXT;
    CREATE TABLE evaluations (
        day TEXT NOT NULL,
        quantity TEXT NOT NULL,
        source TEXT NOT NULL,
        pinball REAL NOT NULL,
        mae REAL NOT NULL,
        coverage REAL NOT NULL,
        n INTEGER NOT NULL,
        PRIMARY KEY (day, quantity, source)
    );
    CREATE TABLE drift (
        checked_at TEXT NOT NULL,
        quantity TEXT NOT NULL,
        feature TEXT NOT NULL,
        psi REAL NOT NULL,
        PRIMARY KEY (checked_at, quantity, feature)
    );
    """,
    # A sudden, very strong drift can be a change in the home or data that someone altered (poisoning): the
    # training waits for the administrator (D-51).
    """
    CREATE TABLE training_requests (
        id INTEGER PRIMARY KEY,
        quantity TEXT NOT NULL,
        reason TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'done')),
        created_at TEXT NOT NULL,
        decided_at TEXT
    );
    """,
    # Training on a PC of the home (D-43, D-46, D-54): the PC is paired once with a short code and then uses a
    # token; only hashes are stored. The hyperparameters it finds are candidates the next training tries.
    """
    CREATE TABLE pairing_codes (
        code_hash TEXT PRIMARY KEY,
        expires_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE trainer_tokens (
        token_hash TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        created_at TEXT NOT NULL,
        last_seen_at TEXT
    );
    CREATE TABLE hyperparameters (
        id INTEGER PRIMARY KEY,
        quantity TEXT NOT NULL,
        params TEXT NOT NULL,
        pinball REAL NOT NULL,
        trials INTEGER NOT NULL,
        received_at TEXT NOT NULL
    );
    ALTER TABLE models ADD COLUMN params_from TEXT NOT NULL DEFAULT 'fixed';
    """,
    # The inputs each version was trained with (HOUSE-82): a version whose list differs from the code's is
    # never used, so a feature added or changed later cannot feed a model the wrong columns.
    """
    ALTER TABLE models ADD COLUMN features TEXT;
    """,
    # The study on a PC of the home (HOUSE-93, D-54, D-58): when one is due and what it found, the past weather
    # from the archive (D-62), and the version a study sends, which enters as challenger.
    """
    ALTER TABLE weather ADD COLUMN archive INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE studies (
        id INTEGER PRIMARY KEY,
        quantity TEXT NOT NULL,
        horizon TEXT NOT NULL DEFAULT '24h',
        reason TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'due' CHECK (status IN ('due', 'done', 'failed')),
        requested_at TEXT NOT NULL,
        finished_at TEXT,
        data_days REAL,
        settings TEXT,
        report TEXT,
        model_id INTEGER
    );
    """,
    # The 2-hour models and the heat pump (HOUSE-95, D-60): the 15-minute copy of the series, and the daily
    # calibration of the heat pump's nearly-off hours, computed on the last 30 days.
    """
    CREATE TABLE observations_fine (
        quantity TEXT NOT NULL,
        start TEXT NOT NULL,
        kw REAL,
        PRIMARY KEY (quantity, start)
    );
    CREATE TABLE calibrations (
        model_id INTEGER NOT NULL,
        day TEXT NOT NULL,
        data TEXT NOT NULL,
        PRIMARY KEY (model_id, day)
    );
    """,
    # Changes in the home (HOUSE-96, D-61): the exceptional periods and the dated changes the connector sends,
    # the changes already acted on, and the question to the administrator when the data say something changed.
    """
    CREATE TABLE periods (
        kind TEXT NOT NULL CHECK (kind IN ('exceptional', 'change')),
        quantity TEXT,
        start TEXT NOT NULL,
        end TEXT NOT NULL
    );
    CREATE TABLE changes (
        quantity TEXT NOT NULL,
        since TEXT NOT NULL,
        seen_at TEXT NOT NULL,
        PRIMARY KEY (quantity, since)
    );
    ALTER TABLE training_requests ADD COLUMN kind TEXT NOT NULL DEFAULT 'level' CHECK (kind IN ('level', 'change'));
    ALTER TABLE training_requests ADD COLUMN since TEXT;
    """,
    # Models of the devices the plan controls (HOUSE-101, D-69): fitted on the server once a week, kept with the
    # reason when one is not ready.
    """
    CREATE TABLE device_models (
        device TEXT PRIMARY KEY,
        fitted_at TEXT NOT NULL,
        kind TEXT NOT NULL,
        ready INTEGER NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        params TEXT NOT NULL
    );
    """,
    # The periods the heat pump was managed by the plan (HOUSE-103, D-67): its reference model never learns them.
    """
    CREATE TABLE periods_new (
        kind TEXT NOT NULL CHECK (kind IN ('exceptional', 'change', 'managed')),
        quantity TEXT,
        start TEXT NOT NULL,
        end TEXT NOT NULL
    );
    INSERT INTO periods_new SELECT kind, quantity, start, end FROM periods;
    DROP TABLE periods;
    ALTER TABLE periods_new RENAME TO periods;
    """,
    # Home empty (HOUSE-104, D-41): the periods the chosen source said so, for the alarm features of the notebooks.
    """
    CREATE TABLE presence (
        start TEXT NOT NULL,
        end TEXT NOT NULL
    );
    CREATE TABLE presence_source (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        declared INTEGER NOT NULL
    );
    """,
    # Questions to the administrator the data raise (HOUSE-115): is there an electric car (D-44)?
    """
    CREATE TABLE questions (
        kind TEXT PRIMARY KEY,
        status TEXT NOT NULL CHECK (status IN ('pending', 'yes', 'no', 'done')),
        created_at TEXT NOT NULL,
        answered_at TEXT,
        details TEXT NOT NULL
    );
    """,
    # 1.0.0: which version of HouseMind applied each migration (HOUSE-125).
    HISTORY,
    # When a paired PC took the data of a study due: the control page shows it at work (HOUSE-147).
    """
    ALTER TABLE studies ADD COLUMN started_at TEXT;
    """,
    # When the PC found too little recent data for a study due: the control page says so, not "studying" (HOUSE-150).
    """
    ALTER TABLE studies ADD COLUMN skipped_at TEXT;
    """,
    # The one-year replay a PC makes with the first study: only its figures, for the control page (HOUSE-151).
    """
    CREATE TABLE replays (
        id INTEGER PRIMARY KEY,
        received_at TEXT NOT NULL,
        report TEXT NOT NULL
    );
    """,
    # A battery to try in the replay only, from the control page: never planned, never commanded (HOUSE-151).
    """
    CREATE TABLE replay_battery (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        capacity_kwh REAL NOT NULL,
        power_kw REAL NOT NULL,
        changed_at TEXT NOT NULL
    );
    """,
    # When each version became the one in use: the replay plays the months after the first model of the home
    # with the settings studied on it (HOUSE-168).
    """
    ALTER TABLE models ADD COLUMN promoted_at TEXT;
    """,
]
