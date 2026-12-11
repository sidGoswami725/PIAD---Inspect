"""SQLite inspection database (stdlib only), schema v5 (Phase 6.3; v4: 6.2; v3: 6.1).

Guarantees enforced by the schema, not only by the coordinator:
  * every inspection (table ``items``) has a unique id (UUID4) and sequence number; an optional external ``item_ref``
    (conveyor tracking id, ``<session>:<frame>``) is unique too, so a duplicate submission cannot create a second item;
  * at most ONE final decision per inspection (``decisions.item_id`` primary key) and at most ONE actuator command
    (``actuations.item_id`` primary key);
  * the final outcome is consistent with its basis: SYSTEM_FAILURE <=> basis system_failure; a 'review' decision is
    only possible without a model verdict (basis model_uncertain or system_failure), so system failures and held
    items are never counted as model-detected defects;
  * every prediction record is stored with its request id (primary key), model, score, threshold set, heatmap
    reference and whether it arrived late (after the decision was final; late records never change the decision).
Images, thumbnails and heatmaps are files (``piad_ec.app.storage``); the DB holds relative references and hashes.

Schema versions: v2 (Phase 5, D66), v3 (6.1) and v4 (6.2: per-prediction transport timings of remote inference) are
migrated in place to v5 (6.3: acquisition sessions with created / started / stopped times, end reason, error and
replay link; per-item acquisition queue wait ``queue_ms``); a ``.v<N>.bak`` copy of the file is kept. v1 files
(earliest skeleton) are refused. Concurrency: one connection guarded by a re-entrant lock, WAL journal for files.
"""
from __future__ import annotations

import json
import math
import shutil
import sqlite3
import threading
import uuid
from pathlib import Path

from piad_ec.inference.record import utc_now, validate_record
from piad_ec.service.policy import outcome_of

DB_SCHEMA_VERSION = 5
ITEM_META_FIELDS = ("session_id", "source_type", "filename", "frame_seq", "submitted_utc", "image_ref",
                    "image_sha256", "thumb_ref", "queue_ms")
SESSION_STATES = ("created", "running", "paused", "stopping", "stopped", "completed", "failed", "interrupted")
ACTIVE_SESSION_STATES = ("created", "running", "paused", "stopping")
TRACE_FIELDS = ("basis", "route_state", "edge_score", "edge_status", "cloud_score", "cloud_status", "cloud_decision",
                "policy_id", "policy_status", "thresholds", "deadline_ms", "time_left_ms", "deadline_met")
ERROR_EVENT_KINDS = ("edge_unavailable", "edge_invalid_output", "cloud_unavailable", "cloud_invalid_output",
                     "cloud_backlog_full", "system_failure", "coordinator_error", "actuation_failed",
                     "late_cloud_failure", "late_cloud_invalid_output", "late_cloud_logging_error",
                     "recovered_undecided_inspection")

_DECISIONS_V3 = """
CREATE TABLE IF NOT EXISTS decisions (
  item_id TEXT PRIMARY KEY REFERENCES items(item_id),
  decision TEXT NOT NULL CHECK (decision IN ('accept', 'reject', 'review')),
  outcome TEXT NOT NULL CHECK (outcome IN ('ACCEPT', 'REJECT', 'REVIEW', 'SYSTEM_FAILURE')),
  basis TEXT NOT NULL CHECK (basis IN ('model', 'model_fallback', 'model_uncertain', 'system_failure')),
  source TEXT NOT NULL,
  reason TEXT NOT NULL,
  route_state TEXT NOT NULL,
  edge_score REAL,
  edge_status TEXT NOT NULL,
  cloud_score REAL,
  cloud_status TEXT NOT NULL,
  cloud_decision TEXT,
  policy_id TEXT NOT NULL,
  policy_status TEXT NOT NULL,
  thresholds_json TEXT NOT NULL,
  request_ids_json TEXT NOT NULL,
  decided_utc TEXT NOT NULL,
  latency_ms REAL,
  deadline_ms REAL,
  time_left_ms REAL,
  deadline_met INTEGER CHECK (deadline_met IN (0, 1)),
  CHECK (decision != 'review' OR basis IN ('model_uncertain', 'system_failure')),
  CHECK ((outcome = 'SYSTEM_FAILURE') = (basis = 'system_failure')),
  CHECK (outcome = 'SYSTEM_FAILURE' OR outcome = upper(decision))
);"""
_SESSIONS_V5 = """
CREATE TABLE IF NOT EXISTS sessions (
  session_id TEXT PRIMARY KEY,
  source_type TEXT NOT NULL,
  category_key TEXT,
  policy_id TEXT,
  config_json TEXT NOT NULL,
  state TEXT NOT NULL,
  created_utc TEXT NOT NULL,
  started_utc TEXT,
  stopped_utc TEXT,
  end_reason TEXT,
  error TEXT,
  replay_of TEXT,
  counters_json TEXT NOT NULL DEFAULT '{}'
);"""
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
""" + _SESSIONS_V5 + """
CREATE TABLE IF NOT EXISTS items (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT NOT NULL UNIQUE,
  item_ref TEXT UNIQUE,
  created_utc TEXT NOT NULL,
  capture_utc TEXT,
  category_key TEXT NOT NULL,
  source_ref TEXT,
  deadline_ms REAL,
  session_id TEXT REFERENCES sessions(session_id),
  source_type TEXT,
  filename TEXT,
  frame_seq INTEGER,
  submitted_utc TEXT,
  image_ref TEXT,
  image_sha256 TEXT,
  thumb_ref TEXT,
  queue_ms REAL
);
CREATE TABLE IF NOT EXISTS records (
  request_id TEXT PRIMARY KEY,
  item_id TEXT NOT NULL REFERENCES items(item_id),
  role TEXT NOT NULL CHECK (role IN ('edge', 'cloud')),
  status TEXT NOT NULL,
  score REAL,
  late INTEGER NOT NULL DEFAULT 0 CHECK (late IN (0, 1)),
  stored_utc TEXT NOT NULL,
  record_json TEXT NOT NULL,
  model_name TEXT,
  model_version TEXT,
  threshold_set_id TEXT,
  heatmap_ref TEXT,
  total_ms REAL,
  round_trip_ms REAL,
  service_ms REAL,
  transport_json TEXT
);
""" + _DECISIONS_V3 + """
CREATE TABLE IF NOT EXISTS actuations (
  item_id TEXT PRIMARY KEY REFERENCES items(item_id),
  command TEXT NOT NULL CHECK (command IN ('PASS', 'REJECT', 'HOLD_FOR_REVIEW', 'SAFE_HOLD')),
  ok INTEGER NOT NULL CHECK (ok IN (0, 1)),
  detail TEXT,
  actuator TEXT NOT NULL,
  simulated INTEGER NOT NULL CHECK (simulated IN (0, 1)),
  issued_utc TEXT NOT NULL,
  completed_utc TEXT
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id TEXT REFERENCES items(item_id),
  kind TEXT NOT NULL,
  detail_json TEXT NOT NULL,
  utc TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS records_item ON records(item_id);
CREATE INDEX IF NOT EXISTS events_item ON events(item_id);
CREATE INDEX IF NOT EXISTS events_kind ON events(kind, utc);
CREATE INDEX IF NOT EXISTS items_created ON items(created_utc);
CREATE INDEX IF NOT EXISTS items_category ON items(category_key);
CREATE INDEX IF NOT EXISTS items_session ON items(session_id);
CREATE INDEX IF NOT EXISTS decisions_outcome ON decisions(outcome);
CREATE INDEX IF NOT EXISTS sessions_created ON sessions(created_utc);
"""

# Schema v2 (Phase 5 follow-up 2, D66) - kept verbatim so migrations can be tested.
SCHEMA_V2_SQL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS items (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT NOT NULL UNIQUE, item_ref TEXT UNIQUE, created_utc TEXT NOT NULL,
  capture_utc TEXT, category_key TEXT NOT NULL, source_ref TEXT, deadline_ms REAL);
CREATE TABLE IF NOT EXISTS records (
  request_id TEXT PRIMARY KEY, item_id TEXT NOT NULL REFERENCES items(item_id),
  role TEXT NOT NULL CHECK (role IN ('edge', 'cloud')), status TEXT NOT NULL, score REAL,
  late INTEGER NOT NULL DEFAULT 0 CHECK (late IN (0, 1)), stored_utc TEXT NOT NULL, record_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (
  item_id TEXT PRIMARY KEY REFERENCES items(item_id),
  decision TEXT NOT NULL CHECK (decision IN ('accept', 'reject', 'review')),
  basis TEXT NOT NULL CHECK (basis IN ('model', 'model_fallback', 'system_failure')),
  source TEXT NOT NULL, reason TEXT NOT NULL, route_state TEXT NOT NULL, edge_score REAL, edge_status TEXT NOT NULL,
  cloud_score REAL, cloud_status TEXT NOT NULL, cloud_decision TEXT, policy_id TEXT NOT NULL,
  policy_status TEXT NOT NULL, thresholds_json TEXT NOT NULL, request_ids_json TEXT NOT NULL,
  decided_utc TEXT NOT NULL, latency_ms REAL, deadline_ms REAL, time_left_ms REAL,
  deadline_met INTEGER CHECK (deadline_met IN (0, 1)), CHECK (decision != 'review' OR basis = 'system_failure'));
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, item_id TEXT REFERENCES items(item_id), kind TEXT NOT NULL,
  detail_json TEXT NOT NULL, utc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS records_item ON records(item_id);
CREATE INDEX IF NOT EXISTS events_item ON events(item_id);
"""


class DecisionExists(RuntimeError):
    pass


class ActuationExists(RuntimeError):
    pass


def normalize_utc(value: str | None) -> str | None:
    """A time-range bound in the stored timestamp format (UTC, ``datetime.isoformat()``: ``...+00:00``).

    Accepts ISO 8601 with ``Z``, any UTC offset, fractional seconds, or no offset (taken as UTC). Stored timestamps
    use the same format, in which lexicographic order equals time order, so range filters compare strings safely.
    Raises ValueError for anything else."""
    if value is None or value == "":
        return None
    import datetime as _dt
    v = str(value).strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"
    try:
        t = _dt.datetime.fromisoformat(v)
    except ValueError:
        raise ValueError(f"not an ISO 8601 time: {value!r}") from None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t.astimezone(_dt.timezone.utc).isoformat()


class DuplicateItem(RuntimeError):
    def __init__(self, item_ref: str, item_id: str):
        super().__init__(f"item_ref {item_ref!r} already submitted as {item_id}")
        self.item_ref, self.item_id = item_ref, item_id


def _chunks(seq, n: int = 400):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def json_safe(v):
    """JSON without NaN / Infinity (strict JSON for the API): non-finite floats become strings."""
    if isinstance(v, float) and not math.isfinite(v):
        return str(v)
    if isinstance(v, dict):
        return {k: json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [json_safe(x) for x in v]
    return v


def _statements(sql: str) -> list[str]:
    """Split a schema script into statements (no ';' occurs inside the statements of this module)."""
    return [x.strip() for x in sql.split(";") if x.strip()]


def _migrate_v2_to_v3(con: sqlite3.Connection) -> None:
    # Statements are executed one by one: executescript() would COMMIT the open transaction.
    con.execute("BEGIN IMMEDIATE")
    try:
        for col, typ in (("session_id", "TEXT REFERENCES sessions(session_id)"), ("source_type", "TEXT"),
                         ("filename", "TEXT"), ("frame_seq", "INTEGER"), ("submitted_utc", "TEXT"),
                         ("image_ref", "TEXT"), ("image_sha256", "TEXT"), ("thumb_ref", "TEXT")):
            con.execute(f"ALTER TABLE items ADD COLUMN {col} {typ}")
        for col, typ in (("model_name", "TEXT"), ("model_version", "TEXT"), ("threshold_set_id", "TEXT"),
                         ("heatmap_ref", "TEXT"), ("total_ms", "REAL")):
            con.execute(f"ALTER TABLE records ADD COLUMN {col} {typ}")
        for rid, rj in con.execute("SELECT request_id, record_json FROM records").fetchall():
            r = json.loads(rj)
            con.execute("UPDATE records SET model_name = ?, model_version = ?, threshold_set_id = ?, heatmap_ref = ?, "
                        "total_ms = ? WHERE request_id = ?",
                        (r["model"]["name"], r["model"]["version"], r.get("threshold_set_id"),
                         (r.get("heatmap") or {}).get("uri"), (r.get("timing_ms") or {}).get("total"), rid))
        con.execute("ALTER TABLE decisions RENAME TO decisions_v2")
        for st in _statements(_DECISIONS_V3.replace("CREATE TABLE IF NOT EXISTS", "CREATE TABLE")):
            con.execute(st)
        con.execute("INSERT INTO decisions SELECT item_id, decision, CASE WHEN basis = 'system_failure' "
                    "THEN 'SYSTEM_FAILURE' ELSE upper(decision) END, basis, source, reason, route_state, edge_score, "
                    "edge_status, cloud_score, cloud_status, cloud_decision, policy_id, policy_status, thresholds_json, "
                    "request_ids_json, decided_utc, latency_ms, deadline_ms, time_left_ms, deadline_met FROM decisions_v2")
        con.execute("DROP TABLE decisions_v2")
        for st in _statements(SCHEMA_SQL):  # new tables (sessions, actuations) and indexes; others exist already
            con.execute(st)
        con.execute("UPDATE meta SET value = '3' WHERE key = 'schema_version'")
        con.execute("INSERT INTO events (item_id, kind, detail_json, utc) VALUES (NULL, 'schema_migrated', ?, ?)",
                    (json.dumps({"from": 2, "to": 3}), utc_now()))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def _migrate_v3_to_v4(con: sqlite3.Connection) -> None:
    con.execute("BEGIN IMMEDIATE")
    try:
        for col, typ in (("round_trip_ms", "REAL"), ("service_ms", "REAL"), ("transport_json", "TEXT")):
            con.execute(f"ALTER TABLE records ADD COLUMN {col} {typ}")
        con.execute("UPDATE meta SET value = '4' WHERE key = 'schema_version'")
        con.execute("INSERT INTO events (item_id, kind, detail_json, utc) VALUES (NULL, 'schema_migrated', ?, ?)",
                    (json.dumps({"from": 3, "to": 4}), utc_now()))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise


def _migrate_v4_to_v5(con: sqlite3.Connection) -> None:
    """Rebuild ``sessions`` (``started_utc`` becomes nullable: a session is created before it starts; new columns
    created_utc, end_reason, error, replay_of) and add ``items.queue_ms``. Foreign keys are switched off for the
    rebuild (SQLite's documented table-rebuild procedure) and checked before committing."""
    con.execute("PRAGMA foreign_keys = OFF")
    con.execute("BEGIN IMMEDIATE")
    try:
        con.execute("ALTER TABLE items ADD COLUMN queue_ms REAL")
        con.execute(_SESSIONS_V5.replace("CREATE TABLE IF NOT EXISTS sessions", "CREATE TABLE sessions_v5").rstrip(";"))
        con.execute("INSERT INTO sessions_v5 (session_id, source_type, category_key, policy_id, config_json, state, "
                    "created_utc, started_utc, stopped_utc, counters_json) SELECT session_id, source_type, "
                    "category_key, policy_id, config_json, state, started_utc, started_utc, stopped_utc, counters_json "
                    "FROM sessions")
        con.execute("DROP TABLE sessions")
        con.execute("ALTER TABLE sessions_v5 RENAME TO sessions")
        con.execute("CREATE INDEX IF NOT EXISTS sessions_created ON sessions(created_utc)")
        bad = con.execute("PRAGMA foreign_key_check").fetchall()
        if bad:
            raise RuntimeError(f"foreign key check failed after the v4 -> v5 migration: {bad[:3]}")
        con.execute("UPDATE meta SET value = '5' WHERE key = 'schema_version'")
        con.execute("INSERT INTO events (item_id, kind, detail_json, utc) VALUES (NULL, 'schema_migrated', ?, ?)",
                    (json.dumps({"from": 4, "to": 5}), utc_now()))
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    finally:
        con.execute("PRAGMA foreign_keys = ON")


MIGRATIONS = {2: _migrate_v2_to_v3, 3: _migrate_v3_to_v4, 4: _migrate_v4_to_v5}


class InspectionDB:
    def __init__(self, path: str | Path = ":memory:"):
        self.path = str(path)
        file_db = self.path != ":memory:"
        if file_db:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        existing = self._existing_version(path) if file_db else None
        if existing is not None and existing not in (*MIGRATIONS, DB_SCHEMA_VERSION):
            raise RuntimeError(f"{path}: inspection DB schema {existing} is not supported "
                               f"(expected {sorted((*MIGRATIONS, DB_SCHEMA_VERSION))})")
        if existing is not None and existing < DB_SCHEMA_VERSION:
            shutil.copy2(path, f"{path}.v{existing}.bak")
        self._con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._con.execute("PRAGMA foreign_keys = ON")
            if file_db:
                self._con.execute("PRAGMA journal_mode = WAL")
                self._con.execute("PRAGMA busy_timeout = 5000")
            if existing is not None and existing < DB_SCHEMA_VERSION:
                for v in range(existing, DB_SCHEMA_VERSION):
                    MIGRATIONS[v](self._con)
            else:
                self._con.executescript(SCHEMA_SQL)
                self._con.execute("INSERT OR IGNORE INTO meta VALUES ('schema_version', ?)", (str(DB_SCHEMA_VERSION),))
            v = self._con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0]
            if v != str(DB_SCHEMA_VERSION):
                raise RuntimeError(f"{path}: inspection DB schema {v}, expected {DB_SCHEMA_VERSION}")

    @staticmethod
    def _existing_version(path) -> int | None:
        if not Path(path).exists() or Path(path).stat().st_size == 0:
            return None
        con = sqlite3.connect(str(path))
        try:
            if not con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'meta'").fetchone():
                return None
            r = con.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            return int(r[0]) if r else None
        finally:
            con.close()

    def close(self) -> None:
        with self._lock:
            self._con.close()

    def schema_version(self) -> int:
        return int(self._rows("SELECT value FROM meta WHERE key = 'schema_version'")[0]["value"])

    def check_writable(self) -> None:
        """Raises if the database cannot take a write lock (health check; nothing is written)."""
        with self._lock:
            self._con.execute("BEGIN IMMEDIATE")
            self._con.execute("ROLLBACK")

    # ------------------------------------------------------------------ writes
    def create_item(self, *, category_key: str, capture_utc: str | None, source_ref: str | None,
                    deadline_ms: float | None, item_ref: str | None = None, **meta) -> str:
        """New inspection. Raises DuplicateItem if ``item_ref`` was already submitted. ``meta``: ITEM_META_FIELDS."""
        bad = set(meta) - set(ITEM_META_FIELDS)
        if bad:
            raise ValueError(f"unknown item fields {sorted(bad)}")
        item_id = str(uuid.uuid4())
        cols = ["item_id", "item_ref", "created_utc", "capture_utc", "category_key", "source_ref", "deadline_ms",
                *meta]
        vals = [item_id, item_ref, utc_now(), capture_utc, category_key, source_ref, deadline_ms, *meta.values()]
        with self._lock:
            try:
                self._con.execute(f"INSERT INTO items ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
            except sqlite3.IntegrityError as e:
                if item_ref is not None and "item_ref" in str(e):
                    row = self._con.execute("SELECT item_id FROM items WHERE item_ref = ?", (item_ref,)).fetchone()
                    raise DuplicateItem(item_ref, row[0]) from e
                raise
        return item_id

    def add_record(self, item_id: str, record: dict, late: bool = False, transport: dict | None = None) -> None:
        """``transport``: timings of a remote call (round_trip_ms, service_ms, ...), None for in-process models."""
        validate_record(record)
        if record["image_id"] != item_id:
            raise ValueError("record.image_id must equal the item id")
        hm = record.get("heatmap") or {}
        with self._lock:
            self._con.execute(
                "INSERT INTO records (request_id, item_id, role, status, score, late, stored_utc, record_json, "
                "model_name, model_version, threshold_set_id, heatmap_ref, total_ms, round_trip_ms, service_ms, "
                "transport_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (record["request_id"], item_id, record["role"], record["status"], record["score"], int(late),
                 utc_now(), json.dumps(record, sort_keys=True), record["model"]["name"], record["model"]["version"],
                 record.get("threshold_set_id"), hm.get("uri"), (record.get("timing_ms") or {}).get("total"),
                 (transport or {}).get("round_trip_ms"), (transport or {}).get("service_ms"),
                 json.dumps(json_safe(transport), sort_keys=True) if transport else None))

    def finalize(self, item_id: str, *, decision: str, source: str, reason: str, request_ids: list[str],
                 latency_ms: float | None, trace: dict) -> str:
        missing = [k for k in TRACE_FIELDS if k not in trace]
        if missing:
            raise ValueError(f"decision trace lacks {missing}")
        t = trace
        dm = None if t["deadline_met"] is None else int(bool(t["deadline_met"]))
        decided = utc_now()
        with self._lock:
            try:
                self._con.execute(
                    "INSERT INTO decisions (item_id, decision, outcome, basis, source, reason, route_state, edge_score, "
                    "edge_status, cloud_score, cloud_status, cloud_decision, policy_id, policy_status, thresholds_json, "
                    "request_ids_json, decided_utc, latency_ms, deadline_ms, time_left_ms, deadline_met) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (item_id, decision, outcome_of(decision, t["basis"]), t["basis"], source, reason, t["route_state"],
                     t["edge_score"], t["edge_status"], t["cloud_score"], t["cloud_status"], t["cloud_decision"],
                     t["policy_id"], t["policy_status"], json.dumps(json_safe(t["thresholds"]), sort_keys=True),
                     json.dumps(request_ids), decided, latency_ms, t["deadline_ms"], t["time_left_ms"], dm))
            except sqlite3.IntegrityError as e:
                if "UNIQUE" in str(e) or "PRIMARY KEY" in str(e):
                    raise DecisionExists(f"{item_id} already has a final decision") from e
                raise
        return decided

    def record_actuation(self, item_id: str, *, command: str, ok: bool, detail: str | None, actuator: str,
                         simulated: bool, issued_utc: str, completed_utc: str | None) -> None:
        with self._lock:
            try:
                self._con.execute("INSERT INTO actuations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                  (item_id, command, int(ok), detail, actuator, int(simulated), issued_utc,
                                   completed_utc))
            except sqlite3.IntegrityError as e:
                if "UNIQUE" in str(e) or "PRIMARY KEY" in str(e):
                    raise ActuationExists(f"{item_id} already has an actuator command") from e
                raise

    def add_event(self, item_id: str | None, kind: str, detail: dict | None = None) -> None:
        with self._lock:
            self._con.execute("INSERT INTO events (item_id, kind, detail_json, utc) VALUES (?, ?, ?, ?)",
                              (item_id, kind, json.dumps(json_safe(detail or {}), sort_keys=True, default=str),
                               utc_now()))

    def create_session(self, *, source_type: str, category_key: str | None, policy_id: str | None, config: dict,
                       state: str = "created", replay_of: str | None = None, session_id: str | None = None) -> str:
        sid = session_id or str(uuid.uuid4())
        with self._lock:
            self._con.execute("INSERT INTO sessions (session_id, source_type, category_key, policy_id, config_json, "
                              "state, created_utc, replay_of) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                              (sid, source_type, category_key, policy_id, json.dumps(json_safe(config), sort_keys=True),
                               state, utc_now(), replay_of))
        return sid

    def update_session(self, session_id: str, *, state: str | None = None, counters: dict | None = None,
                       started: bool = False, stopped: bool = False, end_reason: str | None = None,
                       error: str | None = None) -> None:
        if state is not None and state not in SESSION_STATES:
            raise ValueError(f"unknown session state {state!r}")
        sets, args = [], []
        for col, v in (("state", state), ("end_reason", end_reason), ("error", error)):
            if v is not None:
                sets.append(f"{col} = ?")
                args.append(v)
        if counters is not None:
            sets.append("counters_json = ?")
            args.append(json.dumps(json_safe(counters), sort_keys=True))
        if started:
            sets.append("started_utc = COALESCE(started_utc, ?)")
            args.append(utc_now())
        if stopped:
            sets.append("stopped_utc = COALESCE(stopped_utc, ?)")
            args.append(utc_now())
        if not sets:
            return
        with self._lock:
            self._con.execute(f"UPDATE sessions SET {', '.join(sets)} WHERE session_id = ?", (*args, session_id))

    def update_session_config(self, session_id: str, config: dict) -> None:
        """Replace a session's stored (public) configuration: live pacing changes."""
        with self._lock:
            self._con.execute("UPDATE sessions SET config_json = ? WHERE session_id = ?",
                              (json.dumps(json_safe(config), sort_keys=True), session_id))

    def sessions(self, *, limit: int = 20, offset: int = 0, states: tuple[str, ...] | None = None) -> list[dict]:
        sql, args = "SELECT * FROM sessions", []
        if states:
            sql += f" WHERE state IN ({', '.join('?' * len(states))})"
            args += list(states)
        rows = self._rows(sql + " ORDER BY created_utc DESC, rowid DESC LIMIT ? OFFSET ?",
                          (*args, int(limit), int(offset)))
        for r in rows:
            r["config"], r["counters"] = json.loads(r.pop("config_json")), json.loads(r.pop("counters_json"))
        return rows

    def count_sessions(self) -> int:
        return self._rows("SELECT COUNT(*) AS n FROM sessions")[0]["n"]

    def interrupt_active_sessions(self, reason: str) -> list[str]:
        """Sessions left active by a previous process (crash or kill): marked 'interrupted' at start-up."""
        with self._lock:
            ids = [r[0] for r in self._con.execute(
                f"SELECT session_id FROM sessions WHERE state IN ({', '.join('?' * len(ACTIVE_SESSION_STATES))})",
                ACTIVE_SESSION_STATES).fetchall()]
            for sid in ids:
                self._con.execute("UPDATE sessions SET state = 'interrupted', end_reason = ?, "
                                  "stopped_utc = COALESCE(stopped_utc, ?) WHERE session_id = ?", (reason, utc_now(), sid))
        return ids

    def session_item_stats(self, session_id: str) -> dict:
        """Per-session facts from the stored inspections (the session summary is built from these, not from memory)."""
        rows = self._rows("SELECT i.item_id, i.frame_seq, i.filename, i.queue_ms, d.outcome, d.route_state, d.source, "
                          "d.latency_ms, d.deadline_ms, d.time_left_ms, d.deadline_met, a.command "
                          "FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id "
                          "LEFT JOIN actuations a ON a.item_id = i.item_id WHERE i.session_id = ? ORDER BY i.seq",
                          (session_id,))
        return {"items": rows,
                "late_records": self._rows("SELECT COUNT(*) AS n FROM records r JOIN items i ON i.item_id = r.item_id "
                                           "WHERE i.session_id = ? AND r.late = 1", (session_id,))[0]["n"]}

    # ------------------------------------------------------------------ data management (deletion)
    def item_files(self, item_ids: list[str]) -> list[dict]:
        """Stored file references of inspections: image, thumbnail and the heatmap URIs of their predictions."""
        out = []
        for chunk in _chunks(item_ids):
            ph = ", ".join("?" * len(chunk))
            items = self._rows(f"SELECT item_id, session_id, image_ref, thumb_ref FROM items WHERE item_id IN ({ph})",
                               tuple(chunk))
            hm: dict[str, list[str]] = {}
            for r in self._rows(f"SELECT item_id, heatmap_ref FROM records WHERE item_id IN ({ph}) "
                                "AND heatmap_ref IS NOT NULL", tuple(chunk)):
                hm.setdefault(r["item_id"], []).append(r["heatmap_ref"])
            out += [{**r, "heatmap_refs": hm.get(r["item_id"], [])} for r in items]
        return out

    def delete_items(self, item_ids: list[str], *, session_ids: list[str] = (), audit: dict) -> dict:
        """Delete inspections (items with their records, decision, actuator record and per-item events) and the given
        session rows, in ONE transaction, and write one ``data_deleted`` audit event (kept). Returns row counts."""
        counts = {t: 0 for t in ("events", "actuations", "decisions", "records", "items", "sessions")}
        with self._lock:
            self._con.execute("BEGIN IMMEDIATE")
            try:
                for chunk in _chunks(item_ids):
                    ph = ", ".join("?" * len(chunk))
                    for t in ("events", "actuations", "decisions", "records", "items"):
                        counts[t] += self._con.execute(f"DELETE FROM {t} WHERE item_id IN ({ph})", tuple(chunk)).rowcount
                for chunk in _chunks(list(session_ids)):
                    ph = ", ".join("?" * len(chunk))
                    left = self._con.execute(f"SELECT COUNT(*) FROM items WHERE session_id IN ({ph})",
                                             tuple(chunk)).fetchone()[0]
                    if left:
                        raise ValueError(f"{left} inspection(s) of the session(s) were not selected for deletion")
                    counts["sessions"] += self._con.execute(f"DELETE FROM sessions WHERE session_id IN ({ph})",
                                                            tuple(chunk)).rowcount
                self._con.execute("INSERT INTO events (item_id, kind, detail_json, utc) VALUES (NULL, 'data_deleted', ?, ?)",
                                  (json.dumps(json_safe({**audit, "rows": counts}), sort_keys=True, default=str), utc_now()))
                self._con.execute("COMMIT")
            except BaseException:
                self._con.execute("ROLLBACK")
                raise
        return counts

    def referenced_files(self) -> tuple[set[str], set[str]]:
        """(image and thumbnail refs, heatmap URIs) referenced by the database (orphan check)."""
        refs = set()
        for r in self._rows("SELECT image_ref, thumb_ref FROM items"):
            refs.update(x for x in (r["image_ref"], r["thumb_ref"]) if x)
        return refs, {r["heatmap_ref"] for r in self._rows("SELECT heatmap_ref FROM records WHERE heatmap_ref IS NOT NULL")}

    def table_counts(self) -> dict:
        return {t: self._rows(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"]
                for t in ("items", "decisions", "records", "actuations", "events", "sessions")}

    def checkpoint(self) -> None:
        """Write the WAL back into the database file (after large deletions; best effort)."""
        try:
            with self._lock:
                self._con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------------ reads
    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._con.execute(sql, args).fetchall()]

    def decision(self, item_id: str) -> dict | None:
        r = self._rows("SELECT * FROM decisions WHERE item_id = ?", (item_id,))
        if not r:
            return None
        d = r[0]
        d["request_ids"] = json.loads(d.pop("request_ids_json"))
        d["thresholds"] = json.loads(d.pop("thresholds_json"))
        d["deadline_met"] = None if d["deadline_met"] is None else bool(d["deadline_met"])
        return d

    def actuation(self, item_id: str) -> dict | None:
        r = self._rows("SELECT * FROM actuations WHERE item_id = ?", (item_id,))
        if not r:
            return None
        a = r[0]
        a["ok"], a["simulated"] = bool(a["ok"]), bool(a["simulated"])
        return a

    def item_id_for_ref(self, item_ref: str) -> str | None:
        r = self._rows("SELECT item_id FROM items WHERE item_ref = ?", (item_ref,))
        return r[0]["item_id"] if r else None

    def session(self, session_id: str) -> dict | None:
        r = self._rows("SELECT * FROM sessions WHERE session_id = ?", (session_id,))
        if not r:
            return None
        s = r[0]
        s["config"], s["counters"] = json.loads(s.pop("config_json")), json.loads(s.pop("counters_json"))
        return s

    def item(self, item_id: str) -> dict | None:
        it = self._rows("SELECT * FROM items WHERE item_id = ?", (item_id,))
        if not it:
            return None
        recs = self._rows("SELECT request_id, role, status, score, late, stored_utc, model_name, model_version, "
                          "threshold_set_id, heatmap_ref, total_ms, round_trip_ms, service_ms, transport_json, "
                          "record_json FROM records WHERE item_id = ? ORDER BY stored_utc", (item_id,))
        for r in recs:
            r["record"] = json.loads(r.pop("record_json"))
            r["late"] = bool(r["late"])
            tj = r.pop("transport_json")
            r["transport"] = json.loads(tj) if tj else None
        ev = self._rows("SELECT kind, detail_json, utc FROM events WHERE item_id = ? ORDER BY id", (item_id,))
        for e in ev:
            e["detail"] = json.loads(e.pop("detail_json"))
        return {**it[0], "decision": self.decision(item_id), "actuation": self.actuation(item_id), "records": recs,
                "events": ev}

    _LIST_SQL = ("SELECT i.seq, i.item_id, i.item_ref, i.created_utc, i.capture_utc, i.submitted_utc, i.category_key, "
                 "i.source_ref, i.source_type, i.session_id, i.filename, i.frame_seq, i.queue_ms, i.thumb_ref, d.decision, "
                 "d.outcome, d.basis, "
                 "d.source, d.reason, d.route_state, d.edge_score, d.cloud_score, d.cloud_status, d.policy_id, "
                 "d.policy_status, d.decided_utc, d.latency_ms, d.deadline_met, d.rowid AS decision_seq, "
                 "a.command AS actuator_command, "
                 "a.ok AS actuation_ok FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id "
                 "LEFT JOIN actuations a ON a.item_id = i.item_id WHERE 1 = 1")

    def _filters(self, *, decision=None, source=None, basis=None, category_key=None, outcome=None, session_id=None,
                 source_type=None, since=None, until=None, q=None, min_edge_score=None, max_edge_score=None,
                 escalated=None, item_ids=None):
        sql, args = "", []
        if item_ids is not None:                    # explicit selection (data management: export / delete)
            ids = list(item_ids)
            sql += f" AND i.item_id IN ({', '.join('?' * len(ids))})" if ids else " AND 0"
            args += ids
        for col, v in (("d.decision", decision), ("d.source", source), ("d.basis", basis),
                       ("i.category_key", category_key), ("d.outcome", outcome), ("i.session_id", session_id),
                       ("i.source_type", source_type)):
            if v is not None:
                sql += f" AND {col} = ?"
                args.append(v)
        since, until = normalize_utc(since), normalize_utc(until)     # range [since, until), UTC
        if since is not None:
            sql += " AND i.created_utc >= ?"
            args.append(since)
        if until is not None:
            sql += " AND i.created_utc < ?"
            args.append(until)
        if min_edge_score is not None:
            sql += " AND d.edge_score >= ?"
            args.append(float(min_edge_score))
        if max_edge_score is not None:
            sql += " AND d.edge_score <= ?"
            args.append(float(max_edge_score))
        if escalated is not None:
            sql += (" AND d.route_state IN ('uncertain', 'no_edge_score')" if escalated
                    else " AND d.route_state IN ('confident_normal', 'confident_anomaly')")
        if q:
            sql += " AND (i.item_id LIKE ? OR i.filename LIKE ? OR i.item_ref LIKE ? OR i.source_ref LIKE ?)"
            like = f"%{q}%"
            args += [f"{q}%", like, like, like]
        return sql, args

    def items(self, *, limit: int = 50, offset: int = 0, **filters) -> list[dict]:
        where, args = self._filters(**filters)
        rows = self._rows(self._LIST_SQL + where + " ORDER BY i.seq DESC LIMIT ? OFFSET ?",
                          tuple(args) + (int(limit), int(offset)))
        for r in rows:
            r["deadline_met"] = None if r["deadline_met"] is None else bool(r["deadline_met"])
            r["actuation_ok"] = None if r["actuation_ok"] is None else bool(r["actuation_ok"])
        return rows

    def _fix_bools(self, rows: list[dict]) -> list[dict]:
        for r in rows:
            r["deadline_met"] = None if r["deadline_met"] is None else bool(r["deadline_met"])
            r["actuation_ok"] = None if r["actuation_ok"] is None else bool(r["actuation_ok"])
        return rows

    def item_row(self, item_id: str) -> dict | None:
        """History row of one inspection (same columns as ``items``)."""
        r = self._fix_bools(self._rows(self._LIST_SQL + " AND i.item_id = ?", (item_id,)))
        return r[0] if r else None

    def decided_after(self, decision_seq: int, limit: int = 500) -> list[dict]:
        """History rows of the inspections decided after ``decision_seq`` (decision order): live-update replay."""
        return self._fix_bools(self._rows(self._LIST_SQL + " AND d.rowid > ? ORDER BY d.rowid LIMIT ?",
                                          (int(decision_seq), int(limit))))

    def latest_decision_seq(self) -> int:
        return self._rows("SELECT COALESCE(MAX(rowid), 0) AS n FROM decisions")[0]["n"]

    def count_items(self, **filters) -> int:
        where, args = self._filters(**filters)
        return self._rows("SELECT COUNT(*) AS n FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id "
                          "WHERE 1 = 1" + where, tuple(args))[0]["n"]

    def outcome_rows(self, **filters) -> list[dict]:
        """(outcome, route_state, category, source, latency, deadline_met, created) of decided items (analytics)."""
        where, args = self._filters(**filters)
        return self._rows("SELECT d.outcome, d.route_state, d.basis, d.source, d.reason, d.policy_status, i.category_key, "
                          "d.latency_ms, d.deadline_met, i.created_utc, i.source_type, i.session_id, d.cloud_status, "
                          "d.deadline_ms, d.time_left_ms, i.queue_ms, d.policy_id FROM items i JOIN decisions d "
                          "ON d.item_id = i.item_id WHERE 1 = 1" + where, tuple(args))

    def inference_times(self, role: str, *, include_late: bool = False, **filters) -> list[float]:
        """Model time (record ``timing_ms.total``) of valid predictions; ``filters`` as for ``items`` (time range =
        inspection creation time)."""
        where, args = self._filters(**filters)
        sql = ("SELECT r.total_ms FROM records r JOIN items i ON i.item_id = r.item_id "
               "LEFT JOIN decisions d ON d.item_id = i.item_id WHERE r.role = ? AND r.status IN ('ok', 'degraded') "
               "AND r.total_ms IS NOT NULL")
        if not include_late:
            sql += " AND r.late = 0"
        return [r["total_ms"] for r in self._rows(sql + where, (role, *args))]

    def transport_times(self, role: str = "cloud", *, include_late: bool = False, **filters) -> list[dict]:
        where, args = self._filters(**filters)
        sql = ("SELECT r.round_trip_ms, r.service_ms, r.total_ms FROM records r JOIN items i ON i.item_id = r.item_id "
               "LEFT JOIN decisions d ON d.item_id = i.item_id WHERE r.role = ? AND r.round_trip_ms IS NOT NULL "
               "AND r.status IN ('ok', 'degraded')")
        if not include_late:
            sql += " AND r.late = 0"
        return self._rows(sql + where, (role, *args))

    def late_record_count(self, **filters) -> int:
        where, args = self._filters(**filters)
        return self._rows("SELECT COUNT(*) AS n FROM records r JOIN items i ON i.item_id = r.item_id "
                          "LEFT JOIN decisions d ON d.item_id = i.item_id WHERE r.late = 1" + where, tuple(args))[0]["n"]

    def event_counts_between(self, since: str | None, until: str | None, kinds: tuple[str, ...] | None = None) -> dict:
        """Event counts by kind with ``since <= utc < until`` (UTC)."""
        sql, args = "SELECT kind, COUNT(*) AS n FROM events WHERE 1 = 1", []
        for op, v in ((">=", normalize_utc(since)), ("<", normalize_utc(until))):
            if v is not None:
                sql += f" AND utc {op} ?"
                args.append(v)
        if kinds:
            sql += f" AND kind IN ({', '.join('?' * len(kinds))})"
            args += list(kinds)
        return {r["kind"]: r["n"] for r in self._rows(sql + " GROUP BY kind", tuple(args))}

    def error_event_counts(self, kinds: tuple[str, ...], **filters) -> dict:
        """Counts by kind of the events attached to the selected inspections (item filters, creation-time range)."""
        where, args = self._filters(**filters)
        return {r["kind"]: r["n"] for r in self._rows(
            f"SELECT e.kind, COUNT(*) AS n FROM events e JOIN items i ON i.item_id = e.item_id "
            f"LEFT JOIN decisions d ON d.item_id = i.item_id WHERE e.kind IN ({', '.join('?' * len(kinds))})"
            + where + " GROUP BY e.kind", (*kinds, *args))}

    def events_of_kind(self, kind: str, until: str | None = None) -> list[dict]:
        """All events of one kind (oldest first) with ``utc < until``: used for acquisition snapshots."""
        sql, args = "SELECT utc, detail_json FROM events WHERE kind = ?", [kind]
        if normalize_utc(until) is not None:
            sql += " AND utc < ?"
            args.append(normalize_utc(until))
        rows = self._rows(sql + " ORDER BY id", tuple(args))
        for r in rows:
            r["detail"] = json.loads(r.pop("detail_json"))
        return rows

    def sessions_overlapping(self, since: str | None, until: str | None) -> list[dict]:
        """Sessions whose [started (or created), stopped (or now)) interval overlaps [since, until)."""
        sql, args = "SELECT * FROM sessions WHERE 1 = 1", []
        s_, u_ = normalize_utc(since), normalize_utc(until)
        if u_ is not None:
            sql += " AND COALESCE(started_utc, created_utc) < ?"
            args.append(u_)
        if s_ is not None:
            sql += " AND (stopped_utc IS NULL OR stopped_utc >= ?)"
            args.append(s_)
        rows = self._rows(sql + " ORDER BY created_utc", tuple(args))
        for r in rows:
            r["config"], r["counters"] = json.loads(r.pop("config_json")), json.loads(r.pop("counters_json"))
        return rows

    def model_versions(self, **filters) -> list[dict]:
        """Model versions used by the valid predictions of the selected inspections (role, name, version, n)."""
        where, args = self._filters(**filters)
        return self._rows("SELECT r.role, r.model_name, r.model_version, COUNT(*) AS n FROM records r "
                          "JOIN items i ON i.item_id = r.item_id LEFT JOIN decisions d ON d.item_id = i.item_id "
                          "WHERE r.late = 0" + where + " GROUP BY r.role, r.model_name, r.model_version "
                          "ORDER BY r.role, n DESC", tuple(args))

    def routing_configs(self, **filters) -> list[dict]:
        """Routing policies and thresholds recorded with the selected decisions (policy, status, thresholds, n)."""
        where, args = self._filters(**filters)
        return self._rows("SELECT i.category_key, d.policy_id, d.policy_status, d.thresholds_json, COUNT(*) AS n "
                          "FROM items i JOIN decisions d ON d.item_id = i.item_id WHERE 1 = 1" + where +
                          " GROUP BY i.category_key, d.policy_id, d.policy_status, d.thresholds_json", tuple(args))

    _EXPORT_SQL = (
        "SELECT i.item_id, i.created_utc, i.capture_utc, d.decided_utc, i.category_key, i.source_type, i.session_id, "
        "i.filename, i.frame_seq, d.outcome, d.basis, d.source AS decided_by, d.route_state, d.reason, d.edge_score, "
        "d.edge_status, (SELECT r.model_version FROM records r WHERE r.item_id = i.item_id AND r.role = 'edge' "
        "AND r.late = 0 ORDER BY r.stored_utc LIMIT 1) AS edge_model_version, d.cloud_score, d.cloud_status, "
        "(SELECT r.model_version FROM records r WHERE r.item_id = i.item_id AND r.role = 'cloud' AND r.late = 0 "
        "ORDER BY r.stored_utc LIMIT 1) AS cloud_model_version, (SELECT COUNT(*) FROM records r WHERE r.item_id = "
        "i.item_id AND r.late = 1) AS late_cloud_records, d.policy_id, d.policy_status, d.thresholds_json, "
        "d.latency_ms AS decision_latency_ms, i.queue_ms, d.deadline_ms, d.time_left_ms, d.deadline_met, "
        "a.command AS actuator_command, a.simulated AS actuator_simulated, a.ok AS actuation_ok, i.image_sha256 "
        "FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id LEFT JOIN actuations a ON a.item_id = i.item_id "
        "WHERE 1 = 1")

    def export_rows(self, *, limit: int = 100000, **filters) -> list[dict]:
        """Inspection rows for CSV export (no file references: images and heatmaps are addressed by API paths)."""
        where, args = self._filters(**filters)
        return self._rows(self._EXPORT_SQL + where + " ORDER BY i.seq LIMIT ?", (*args, int(limit)))

    def events(self, *, kinds: tuple[str, ...] | None = None, limit: int = 50) -> list[dict]:
        sql, args = "SELECT id, item_id, kind, detail_json, utc FROM events", []
        if kinds:
            sql += f" WHERE kind IN ({', '.join('?' * len(kinds))})"
            args += list(kinds)
        rows = self._rows(sql + " ORDER BY id DESC LIMIT ?", tuple(args) + (int(limit),))
        for e in rows:
            e["detail"] = json.loads(e.pop("detail_json"))
        return rows

    def event_counts(self, kinds: tuple[str, ...] | None = None) -> dict:
        sql, args = "SELECT kind, COUNT(*) AS n FROM events", []
        if kinds:
            sql += f" WHERE kind IN ({', '.join('?' * len(kinds))})"
            args += list(kinds)
        return {r["kind"]: r["n"] for r in self._rows(sql + " GROUP BY kind ORDER BY n DESC", tuple(args))}

    def stats(self) -> dict:
        n = self._rows("SELECT COUNT(*) AS n FROM items")[0]["n"]
        by = self._rows("SELECT decision, basis, source, COUNT(*) AS n FROM decisions "
                        "GROUP BY decision, basis, source ORDER BY decision, basis, source")
        routes = self._rows("SELECT route_state, COUNT(*) AS n FROM decisions GROUP BY route_state ORDER BY route_state")
        outcomes = {r["outcome"]: r["n"] for r in
                    self._rows("SELECT outcome, COUNT(*) AS n FROM decisions GROUP BY outcome")}
        commands = {r["command"]: r["n"] for r in
                    self._rows("SELECT command, COUNT(*) AS n FROM actuations GROUP BY command")}
        late = self._rows("SELECT COUNT(*) AS n FROM records WHERE late = 1")[0]["n"]
        undecided = self._rows("SELECT COUNT(*) AS n FROM items i LEFT JOIN decisions d ON d.item_id = i.item_id "
                               "WHERE d.item_id IS NULL")[0]["n"]
        cnt = lambda where: self._rows(f"SELECT COUNT(*) AS n FROM decisions WHERE {where}")[0]["n"]  # noqa: E731
        return {"items": n, "undecided": undecided, "decisions": by, "route_states": routes, "late_records": late,
                "outcomes": {o: outcomes.get(o, 0) for o in ("ACCEPT", "REJECT", "REVIEW", "SYSTEM_FAILURE")},
                "actuator_commands": commands,
                "actuations_failed": self._rows("SELECT COUNT(*) AS n FROM actuations WHERE ok = 0")[0]["n"],
                "model_rejects": cnt("outcome = 'REJECT'"),
                "system_failure_dispositions": cnt("basis = 'system_failure'"),
                "deadline_missed": cnt("deadline_met = 0"),
                "demo_policy_decisions": cnt("policy_status = 'demo'"),
                "duplicate_submissions": self._rows("SELECT COUNT(*) AS n FROM events WHERE kind = 'duplicate_submission'")[0]["n"]}
