"""The connector's internal API for the pages (D-47): what Home Assistant has, and the user's data.

Each request opens its own connection to the connector's database, as the trainer API does: SQLite in WAL
mode lets the pages read while the five-minute job writes. A change that touches past intervals is only
recorded here; the job rebuilds that period on the service's own thread.
"""

import json
import re
import secrets
import sqlite3
import time
from datetime import UTC, datetime, timedelta

from housemind.common.api import Api, ApiError
from housemind.common.times import utc_text
from housemind.connector.csv_import import CsvMapping, import_csv, preview, remove_import
from housemind.connector.csv_match import propose_mapping
from housemind.connector.setup import SetupReads, home_assistant_view, presence_sources, state_history, users

UPLOAD_FOR_S = 24 * 3600
UPLOAD_NAME = "^[0-9a-f]{32}$"


def connect(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


class ConnectorApi:
    def __init__(self, settings, config, home_assistant, clock=None):
        self.settings = settings
        self.config = config
        self.home_assistant = home_assistant
        self.clock = clock or (lambda: datetime.now(UTC))

    def db(self):
        return connect(self.settings.database("connector"))

    def build(self, key):
        api = Api(key, uploads={"/csv/upload"})
        api.route("GET", "/setup/home-assistant", self.setup_view)
        api.route("GET", "/users", self.users)
        api.route("POST", "/csv/upload", self.csv_upload)
        api.route("POST", "/csv/import", self.csv_import)
        api.route("GET", "/imports", self.imports)
        api.route("DELETE", "/imports/{id}", self.remove)
        api.route("GET", "/presence/sources", self.presence_sources)
        api.route("GET", "/presence/history", self.presence_history)
        return api

    # presence and night (D-41) --------------------------------------------------------------------------------
    def presence_sources(self, request):
        with self.home_assistant() as ha:
            return presence_sources(ha)

    def presence_history(self, request):
        entities = [e for e in (request.arg("entities") or "").split(",") if e]
        start = datetime.fromisoformat(request.arg("start"))
        end = datetime.fromisoformat(request.arg("end"))
        if not timedelta(0) < end - start <= timedelta(days=2):
            raise ValueError("at most two days of history")
        with self.home_assistant() as ha:
            return {"history": state_history(ha, entities, start, end)}

    def configured(self):
        if self.config is None:
            raise ApiError(409, "la casa non è ancora configurata: salva prima il file della casa")
        return self.config

    def request_rebuild(self, db, start, end, reason):
        with db:
            db.execute(
                "INSERT INTO rebuilds (start, end, reason, requested_at) VALUES (?, ?, ?, ?)",
                (start, end, reason, utc_text(self.clock())),
            )

    # past readings from CSV (D-31) ----------------------------------------------------------------------------
    def uploads(self):
        folder = self.settings.data_dir / "uploads"
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("*.csv"):  # files never imported do not stay
            if time.time() - old.stat().st_mtime > UPLOAD_FOR_S:
                old.unlink(missing_ok=True)
        return folder

    def csv_upload(self, request):
        """Keep the file, show its first rows and a guess of the column matching."""
        config = self.configured()
        if not request.raw:
            raise ValueError("empty file")
        upload = secrets.token_hex(16)
        path = self.uploads() / f"{upload}.csv"
        path.write_bytes(request.raw)
        try:
            first = preview(path)
        except (ValueError, UnicodeDecodeError) as e:
            path.unlink(missing_ok=True)
            raise ValueError(f"not a readable CSV file ({e})") from None
        sensors = [
            {"source": s.source, "role": role, "kind": str(s.kind), "unit": s.unit} for role, s in config.sensors.all()
        ]
        return {"upload": upload, "preview": first, "mapping": propose_mapping(first, config), "sensors": sensors}

    def csv_import(self, request):
        config = self.configured()
        body = request.body or {}
        upload = str(body.get("upload", ""))
        if not re.fullmatch(UPLOAD_NAME, upload):
            raise ValueError("unknown upload")
        path = self.uploads() / f"{upload}.csv"
        if not path.exists():
            raise ApiError(404, "file no longer available: load it again")
        m = body.get("mapping") or {}
        mapping = CsvMapping(
            time_column=m["time_column"],
            timezone=m.get("timezone") or config.home.timezone,
            columns=dict(m.get("columns") or {}),
            units=dict(m.get("units") or {}),
            time_format=m.get("time_format") or None,
            decimal=m.get("decimal") or ".",
            delimiter=m.get("delimiter") or None,
        )
        if not mapping.columns:
            raise ValueError("no column matched to a sensor")
        db = self.db()
        try:
            import_id, report = import_csv(db, path, mapping, config, name=body.get("name"))
            span = db.execute("SELECT MIN(ts), MAX(ts) FROM readings WHERE import_id = ?", (import_id,)).fetchone()
            if span[0]:
                self.request_rebuild(db, span[0], span[1], f"import {import_id}")
        finally:
            db.close()
        path.unlink(missing_ok=True)
        return {
            "import": import_id,
            "accepted": report.accepted,
            "rejected": report.total_rejected,
            "problems": dict(report.rejected),
            "from": span[0],
            "to": span[1],
        }

    def imports(self, request):
        db = self.db()
        try:
            rows = db.execute(
                "SELECT i.*, MIN(r.ts) AS first, MAX(r.ts) AS last FROM imports i"
                " LEFT JOIN readings r ON r.import_id = i.id GROUP BY i.id ORDER BY i.id"
            ).fetchall()
            return {"imports": [{**dict(r), "problems": json.loads(r["problems"])} for r in rows]}
        finally:
            db.close()

    def remove(self, request):
        import_id = int(request.params["id"])
        db = self.db()
        try:
            span = db.execute("SELECT MIN(ts), MAX(ts) FROM readings WHERE import_id = ?", (import_id,)).fetchone()
            removed = remove_import(db, import_id)
            if span[0]:
                self.request_rebuild(db, span[0], span[1], f"import {import_id} removed")
        finally:
            db.close()
        return {"removed": removed}

    def setup_view(self, request):
        with self.home_assistant() as ha:
            return home_assistant_view(ha, self.clock())

    def users(self, request):
        with self.home_assistant() as ha:
            return {"users": users(SetupReads(ha))}
