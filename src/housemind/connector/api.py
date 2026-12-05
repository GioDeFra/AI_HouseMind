"""The connector's internal API for the pages (D-47): what Home Assistant has, and the user's data.

Each request opens its own connection to the connector's database, as the trainer API does: SQLite in WAL
mode lets the pages read while the five-minute job writes. A change that touches past intervals is only
recorded here; the job rebuilds that period on the service's own thread.
"""

import json
import logging
import re
import secrets
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from housemind.common.store import BUSY_S
from housemind.common.api import Api, ApiError, Raw
from housemind.common.times import utc_text
from housemind.connector.csv_import import CsvMapping, import_csv, interval_of, preview, remove_import, times_of
from housemind.connector.annotations import KINDS as ANNOTATIONS
from housemind.connector.annotations import add_annotation, annotations_between, remove_annotation
from housemind.connector.csv_match import propose_mapping
from housemind.connector.live import live
from housemind.connector.job import taking_in
from housemind.connector.presence import away_view, night_button, press_away, press_night
from housemind.connector.privacy import delete_everything, export_data
from housemind.connector.quality import quality, training_days
from housemind.connector.series import consumption, production
from housemind.connector.setup import (
    SetupReads,
    addresses,
    home_assistant_view,
    presence_sources,
    state_history,
    users,
)
from housemind.connector.weather import ARCHIVE_SINCE, coverage, home_sources, hours_before_archive

UPLOAD_FOR_S = 24 * 3600
TRAINING_WINDOW = timedelta(days=365)  # D-54
DELETE_WORD = "DELETE"  # typed by the user: deleting everything cannot be undone
UPLOAD_NAME = "^[0-9a-f]{32}$"

log = logging.getLogger(__name__)


def connect(path):
    db = sqlite3.connect(path, timeout=BUSY_S)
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
        api.route("GET", "/setup/addresses", self.addresses)
        api.route("GET", "/users", self.users)
        api.route("POST", "/csv/upload", self.csv_upload)
        api.route("POST", "/csv/import", self.csv_import)
        api.route("GET", "/imports", self.imports)
        api.route("GET", "/taking-in", self.taking_in)
        api.route("DELETE", "/imports/{id}", self.remove)
        api.route("GET", "/presence/sources", self.presence_sources)
        api.route("GET", "/night", self.night)
        api.route("POST", "/night", self.press_night)
        api.route("GET", "/away", self.away)
        api.route("POST", "/away", self.press_away)
        api.route("GET", "/presence/history", self.presence_history)
        api.route("GET", "/quality", self.quality)
        api.route("GET", "/weather", self.weather)
        api.route("GET", "/today", self.today)
        api.route("GET", "/live", self.live)
        api.route("GET", "/annotations", self.annotations)
        api.route("POST", "/annotations/effect", self.annotation_effect)
        api.route("POST", "/annotations", self.annotate)
        api.route("DELETE", "/annotations/{id}", self.unannotate)
        api.route("GET", "/export", self.export)
        api.route("POST", "/delete-everything", self.delete_everything)
        return api

    # the user's data (D-38, D-40) ------------------------------------------------------------------------------
    def quality(self, request):
        config = self.configured()
        db = self.db()
        try:
            return {"sensors": quality(db, config, self.clock(), int(request.arg("days", 7)))}
        finally:
            db.close()

    def weather(self, request):
        """How much of the history has weather forecasts, and whether the live one is fresh (HOUSE-144)."""
        db = self.db()
        try:
            return coverage(db, self.clock(), home_sources(self.configured()))
        finally:
            db.close()

    def today(self, request):
        """Consumption and solar production of the last 24 hours, hour by hour, in kW (HOUSE-111)."""
        config = self.configured()
        db = self.db()
        try:
            until = self.clock().replace(minute=0, second=0, microsecond=0)
            since = until - timedelta(hours=24)
            found = {}
            for name, build in (("consumption", consumption), ("pv", production)):
                found[name] = [
                    {"start": p.start, "kw": p.kw}
                    for p in build(db, config, "1h", since.isoformat(), until.isoformat())
                ]
            return found
        finally:
            db.close()

    def live(self, request):
        """The power of the home now: consumption, solar production and each device with a power sensor (HOUSE-150)."""
        db = self.db()
        try:
            return live(db, self.configured(), self.clock())
        finally:
            db.close()

    def annotations(self, request):
        db = self.db()
        try:
            now = self.clock()
            return {"annotations": annotations_between(db, now - TRAINING_WINDOW, now + timedelta(days=366))}
        finally:
            db.close()

    def period(self, body):
        start, end = datetime.fromisoformat(body["start"]), datetime.fromisoformat(body["end"])
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("times need their time zone")
        if end <= start:
            raise ValueError("an annotation must end after it starts")
        return start.astimezone(UTC), end.astimezone(UTC)

    def annotation_effect(self, request):
        """What an annotation would change, shown before it is confirmed: the days left for training."""
        start, end = self.period(request.body or {})
        now = self.clock()
        db = self.db()
        try:
            before = training_days(db, now - TRAINING_WINDOW, now)
            after = training_days(db, now - TRAINING_WINDOW, now, without=(start, end))
        finally:
            db.close()
        return {"training_days": before, "training_days_after": after}

    def annotate(self, request):
        config = self.configured()
        body = request.body or {}
        start, end = self.period(body)
        if body.get("kind") not in ANNOTATIONS:
            raise ValueError(f"kind must be one of {', '.join(sorted(ANNOTATIONS))}")
        db = self.db()
        try:
            note = str(body.get("note") or "")[:200]
            annotation_id = add_annotation(
                db,
                config,
                body["kind"],
                start,
                end,
                body.get("sensor") or None,
                note,
                "user",
                self.clock(),
                body.get("quantity") if body["kind"] in ("change", "mode") else None,
            )
            self.request_rebuild(db, utc_text(start), utc_text(end), f"annotation {annotation_id}")
        finally:
            db.close()
        return {"annotation": annotation_id}

    def unannotate(self, request):
        config = self.configured()
        db = self.db()
        try:
            row = db.execute("SELECT start, end FROM annotations WHERE id = ?", (int(request.params["id"]),)).fetchone()
            if row is None or not remove_annotation(db, config, int(request.params["id"]), self.clock()):
                raise ApiError(404, "annotation not found")
            self.request_rebuild(db, row["start"], row["end"], f"annotation {request.params['id']} removed")
        finally:
            db.close()
        return {"removed": True}

    def export(self, request):
        """Every reading, hourly interval and annotation, as one CSV file (D-40)."""
        path = self.uploads() / f"export-{secrets.token_hex(8)}.csv"
        db = self.db()
        try:
            export_data(db, path)
            return Raw(path.read_bytes(), "text/csv; charset=utf-8", f"housemind-{self.clock():%Y%m%d}.csv")
        finally:
            db.close()
            path.unlink(missing_ok=True)

    def delete_everything(self, request):
        if (request.body or {}).get("confirm") != DELETE_WORD:
            raise ValueError(f"type {DELETE_WORD} to confirm")
        db = self.db()
        try:
            return {"removed": delete_everything(db)}
        finally:
            db.close()

    # the night button (HOUSE-148): pressed on the dashboard or the control page, read by the decision of the night
    def night(self, request):
        db = self.db()
        try:
            return night_button(db, self.clock())
        finally:
            db.close()

    def press_night(self, request):
        config = self.configured()
        body = request.body or {}
        db = self.db()
        try:
            found = press_night(db, bool(body.get("on")), self.clock(), ZoneInfo(config.home.timezone), body.get("by"))
        finally:
            db.close()
        log.info("night button %s", "pressed" if found["on"] else "released")
        return found

    # the home empty switch (HOUSE-156): pressed on the dashboard, read by the decision of home empty
    def away(self, request):
        db = self.db()
        try:
            return away_view(db)
        finally:
            db.close()

    def press_away(self, request):
        body = request.body or {}
        db = self.db()
        try:
            found = press_away(db, bool(body.get("on")), self.clock(), body.get("by"))
        finally:
            db.close()
        log.info("home empty switch set to %s by hand", "empty" if found["away"] else "lived in")
        return found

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
            raise ApiError(409, "the home is not set up yet: save the home file first")
        return self.config

    def request_rebuild(self, db, start, end, reason):
        with db:
            db.execute(
                "INSERT INTO rebuilds (start, end, reason, requested_at, first) VALUES (?, ?, ?, ?, ?)",
                (start, end, reason, utc_text(self.clock()), start),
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
        mapping = propose_mapping(first, config)
        return {
            "upload": upload,
            "preview": first,
            "mapping": mapping,
            "sensors": sensors,
            "interval": self.interval(path, mapping),
        }

    @staticmethod
    def interval(path, mapping):
        """The interval of the readings for the preview (HOUSE-126), or why it cannot be used."""
        if not mapping["time_column"]:
            return {"error": "no column with readable times: choose the time column and its format"}
        try:
            fields = ("time_column", "timezone", "time_format", "delimiter")
            return interval_of(times_of(path, CsvMapping(columns={}, **{k: mapping[k] for k in fields})))
        except ValueError as e:
            return {"error": str(e)}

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
            interval_s=int(m["interval_s"]) if m.get("interval_s") else None,
        )
        if not mapping.columns:
            raise ValueError("no column matched to a sensor")
        db = self.db()
        try:
            import_id, report, interval = import_csv(db, path, mapping, config, name=body.get("name"))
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
            "interval": interval,
            # hours the weather archive does not reach: the models learn them from the calendar only (HOUSE-144)
            "without_weather_hours": hours_before_archive(span[0], span[1]) if span[0] else 0,
            "archive_since": ARCHIVE_SINCE.date().isoformat(),
        }

    def imports(self, request):
        db = self.db()
        try:
            rows = db.execute(
                "SELECT i.*, MIN(r.ts) AS first, MAX(r.ts) AS last FROM imports i"
                " LEFT JOIN readings r ON r.import_id = i.id GROUP BY i.id ORDER BY i.id"
            ).fetchall()
            return {
                "imports": [{**dict(r), "problems": json.loads(r["problems"])} for r in rows],
                "taking_in": taking_in(db),  # HOUSE-158
            }
        finally:
            db.close()

    def taking_in(self, request):
        db = self.db()
        try:
            return {"taking_in": taking_in(db)}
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

    def addresses(self, request):
        with self.home_assistant() as ha:
            return {"addresses": addresses(SetupReads(ha))}

    def users(self, request):
        with self.home_assistant() as ha:
            return {"users": users(SetupReads(ha))}
