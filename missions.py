"""Persistent NIDC mission dispatch.

The module keeps the durable state, validation and the Discord adapters in one
place so the bot stays a single lightweight process. SQLite is authoritative for
missions, audit events and the delivery outbox. Discord writes happen after the
database commit and are therefore never claimed to be atomic with it.
"""

import os
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from errors import Refuse
from mission_spec import (
    DIVISIONS,
    FIELDS,
    LABELS,
    LIMITS,
    MAX_BRIEF,
    MAX_REPORT,
    PRIORITIES,
    STATUS_ACCEPTED,
    STATUS_ASSIGNED,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_IN_PROGRESS,
    STATUS_PENDING,
    STATUS_SUPPORT,
    STATUSES,
    TERMINAL,
    canonical_route_text,
    parse_briefing,
    parse_route_selection,
    parse_time,
    route_pairs,
    sanitize_mentions,
    validate_embed,
)

__all__ = [
    "DIVISIONS",
    "FIELDS",
    "LABELS",
    "LIMITS",
    "MAX_BRIEF",
    "MAX_REPORT",
    "PRIORITIES",
    "STATUSES",
    "STATUS_ACCEPTED",
    "STATUS_ASSIGNED",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "STATUS_IN_PROGRESS",
    "STATUS_PENDING",
    "STATUS_SUPPORT",
    "TERMINAL",
    "Change",
    "Delivery",
    "Event",
    "Mission",
    "MissionService",
    "assigned",
    "briefing_embed",
    "can_act",
    "canonical_route_text",
    "command_member",
    "field_lead",
    "parse_briefing",
    "parse_route_selection",
    "resolve_db_path",
    "route_pairs",
    "sanitize_mentions",
]

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = Path.home() / ".local/share/nidc-ops/missions.sqlite3"
ID_RE = re.compile(r"^NIDC-OPS-\d{4,}$")
ACTIONS = {
    "acknowledge": (STATUS_ASSIGNED, {STATUS_PENDING}),
    "accept": (STATUS_ACCEPTED, {STATUS_PENDING, STATUS_ASSIGNED}),
    "begin": (STATUS_IN_PROGRESS, {STATUS_ACCEPTED}),
    "request_support": (STATUS_SUPPORT, {STATUS_IN_PROGRESS}),
    "complete": (STATUS_COMPLETED, {STATUS_IN_PROGRESS, STATUS_SUPPORT}),
    "fail": (
        STATUS_FAILED,
        {STATUS_ASSIGNED, STATUS_ACCEPTED, STATUS_IN_PROGRESS, STATUS_SUPPORT},
    ),
    "cancel": (
        STATUS_CANCELLED,
        {
            STATUS_PENDING,
            STATUS_ASSIGNED,
            STATUS_ACCEPTED,
            STATUS_IN_PROGRESS,
            STATUS_SUPPORT,
        },
    ),
}
REPORT_ACTIONS = {"request_support", "complete", "fail"}
FULL_FIELDS = (
    "id",
    "seq",
    *FIELDS,
    "status",
    "actor",
    "assignee",
    "last_report",
    "created_at",
    "updated_at",
    "revision",
)


@dataclass(frozen=True)
class Mission:
    id: str
    seq: int
    name: str
    division: str
    subdivision: str
    type: str
    priority: str
    location: str
    objectives: str
    personnel: str
    equipment: str
    time: str
    payout: str
    instructions: str
    status: str
    actor: int
    assignee: int | None
    last_report: str
    created_at: str
    updated_at: str
    revision: int

    @property
    def routes(self):
        return route_pairs(self.division, self.subdivision)


@dataclass(frozen=True)
class Change:
    mission: Mission
    event_id: int
    changed: bool
    action: str


@dataclass(frozen=True)
class Event:
    id: int
    mission_id: str
    at: str
    actor: int
    action: str
    detail: str


@dataclass(frozen=True)
class Delivery:
    mission_id: str
    kind: str
    channel_id: int
    message_id: int | None
    state: str
    attempts: int
    last_error: str


def resolve_db_path(value=None, root=ROOT):
    """Return a SQLite path outside the source tree, creating its directory."""

    raw = value if value is not None else os.environ.get("NIDC_MISSION_DB")
    path = Path(raw).expanduser() if raw else DEFAULT_DB
    path = path.resolve()
    root = Path(root).resolve()
    if path == root or root in path.parents:
        raise Refuse("Mission database must live outside the source directory.")
    if path.exists() and path.is_dir():
        raise Refuse("Mission database path is a directory.")
    parent = path.parent
    created_parent = not parent.exists()
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if created_parent:
        os.chmod(parent, 0o700)
    return path


def _check_fields(fields):
    if not isinstance(fields, dict) or set(fields) != set(FIELDS):
        raise Refuse("Mission briefing is incomplete.")
    clean = {}
    for name in FIELDS:
        value = fields[name]
        if not isinstance(value, str):
            raise Refuse(f"{LABELS[name]} must be text.")
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in value):
            raise Refuse(f"{LABELS[name]} contains control characters.")
        value = sanitize_mentions(value).strip()
        if not value or len(value) > LIMITS[name]:
            raise Refuse(f"{LABELS[name]} must be 1-{LIMITS[name]} characters.")
        clean[name] = value
    divisions, pairs = parse_route_selection(
        clean["division"], clean["subdivision"]
    )
    clean["division"], clean["subdivision"] = canonical_route_text(divisions, pairs)
    if clean["priority"] not in PRIORITIES:
        raise Refuse("Priority must be Low, Normal, High or Critical.")
    clean["time"] = parse_time(clean["time"])
    if sum(len(value) for value in clean.values()) > MAX_BRIEF:
        raise Refuse(f"Briefing must be {MAX_BRIEF} characters or fewer.")
    return clean


def route(config, division, subdivision):
    try:
        return config["routes"][division][subdivision]
    except (KeyError, TypeError):
        raise Refuse("Mission route is not configured.")


def route_role(config, division, subdivision):
    return route(config, division, subdivision)["role"]


def command_member(role_ids, config):
    return bool(set(role_ids) & set(config["command_roles"]))


def assigned(role_ids, config, division, subdivision):
    return route_role(config, division, subdivision) in set(role_ids)


def assigned_any(role_ids, config, routes):
    role_ids = set(role_ids)
    return any(route_role(config, division, subdivision) in role_ids for division, subdivision in routes)


def field_lead_any(role_ids, config, routes):
    role_ids = set(role_ids)
    return bool(role_ids & set(config["field_lead_roles"])) and assigned_any(
        role_ids, config, routes
    )


def field_lead(role_ids, config, division, subdivision):
    role_ids = set(role_ids)
    return bool(role_ids & set(config["field_lead_roles"])) and assigned(
        role_ids, config, division, subdivision
    )


def can_act(action, role_ids, config, mission):
    """Authorization is re-evaluated on every click from fresh guild roles."""

    routes = mission.routes
    if action in ("cancel", "retry"):
        return command_member(role_ids, config)
    if action in ("acknowledge", "accept", "request_support", "status"):
        return (
            assigned_any(role_ids, config, routes)
            or field_lead_any(role_ids, config, routes)
            or command_member(role_ids, config)
        )
    if action in ("begin", "complete", "fail"):
        return field_lead_any(role_ids, config, routes) or command_member(
            role_ids, config
        )
    return False


def briefing_embed(mission, report=None):
    """Deterministic twelve-field briefing, validated against embed limits."""

    description = f"**Status:** {mission.status}"
    body = mission.last_report if report is None else report
    if body:
        description += f"\n**Latest report:** {body[:MAX_REPORT]}"
    embed = {
        "title": f"{mission.id} • {mission.name}"[:256],
        "description": description[:4096],
        "color": {
            "Critical": 0xE74C3C,
            "High": 0xE67E22,
            "Normal": 0x3498DB,
            "Low": 0x95A5A6,
        }.get(mission.priority, 0x3498DB),
        "fields": [
            {"name": LABELS[name], "value": getattr(mission, name)[:1024], "inline": name in ("division", "subdivision", "priority", "time")}
            for name in FIELDS
        ],
        "footer": {"text": f"{mission.id} • NIDC Operations"},
        "timestamp": mission.created_at,
    }
    return validate_embed(embed)


class MissionService:
    def __init__(self, path=None, config=None, clock=None):
        self.path = resolve_db_path(path)
        self.config = config or {}
        self.clock = clock or (lambda: datetime.now(UTC))
        self._init()
        self._secure_files()

    def _secure_files(self):
        for suffix in ("", "-wal", "-shm"):
            target = Path(str(self.path) + suffix)
            if target.exists():
                os.chmod(target, 0o600)

    def _now(self):
        value = self.clock()
        return value.astimezone(UTC).isoformat(timespec="seconds")

    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    @contextmanager
    def _write(self):
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
            self._secure_files()

    @contextmanager
    def _read(self):
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    def _init(self):
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS missions (
                    id TEXT PRIMARY KEY,
                    seq INTEGER NOT NULL UNIQUE,
                    name TEXT NOT NULL,
                    division TEXT NOT NULL,
                    subdivision TEXT NOT NULL,
                    type TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    location TEXT NOT NULL,
                    objectives TEXT NOT NULL,
                    personnel TEXT NOT NULL,
                    equipment TEXT NOT NULL,
                    time TEXT NOT NULL,
                    payout TEXT NOT NULL,
                    instructions TEXT NOT NULL,
                    status TEXT NOT NULL,
                    actor INTEGER NOT NULL,
                    assignee INTEGER,
                    last_report TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS mission_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mission_id TEXT NOT NULL REFERENCES missions(id),
                    at TEXT NOT NULL,
                    actor INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    mission_id TEXT NOT NULL REFERENCES missions(id),
                    kind TEXT NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    state TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (mission_id, kind, channel_id)
                );
                CREATE TABLE IF NOT EXISTS audit_deliveries (
                    event_id INTEGER NOT NULL,
                    channel_id INTEGER NOT NULL,
                    message_id INTEGER,
                    state TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (event_id, channel_id)
                );
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            old = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'audit_outbox'"
            ).fetchone()
            if old:
                conn.execute(
                    "INSERT OR IGNORE INTO audit_deliveries("
                    "event_id, channel_id, message_id, state, attempts, last_error) "
                    "SELECT event_id, channel_id, message_id, state, attempts, last_error "
                    "FROM audit_outbox"
                )
            conn.commit()
        finally:
            conn.close()

    def _row(self, row):
        return Mission(**{name: row[name] for name in FULL_FIELDS})

    def get(self, mission_id):
        key = str(mission_id).strip().upper()
        if not ID_RE.fullmatch(key):
            raise Refuse("Mission ID must look like NIDC-OPS-0001.")
        with self._read() as conn:
            row = conn.execute("SELECT * FROM missions WHERE id = ?", (key,)).fetchone()
        if row is None:
            raise Refuse("No such mission.")
        return self._row(row)

    def create(self, fields, actor):
        fields = _check_fields(fields)
        for division, subdivision in route_pairs(
            fields["division"], fields["subdivision"]
        ):
            route(self.config, division, subdivision)
        now = self._now()
        with self._write() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'mission_seq'").fetchone()
            seq = int(row["value"]) + 1 if row else 1
            mission_id = f"NIDC-OPS-{seq:04d}"
            conn.execute(
                "INSERT INTO meta(key, value) VALUES('mission_seq', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(seq),),
            )
            conn.execute(
                "INSERT INTO missions("
                + ", ".join(FULL_FIELDS)
                + ") VALUES ("
                + ", ".join("?" for _ in FULL_FIELDS)
                + ")",
                (
                    mission_id,
                    seq,
                    *[fields[name] for name in FIELDS],
                    STATUS_PENDING,
                    int(actor),
                    None,
                    "",
                    now,
                    now,
                    0,
                ),
            )
            event = conn.execute(
                "INSERT INTO mission_events(mission_id, at, actor, action, detail) "
                "VALUES(?, ?, ?, 'Created', ?)",
                (mission_id, now, int(actor), fields["name"]),
            )
            event_id = event.lastrowid
        return Change(self.get(mission_id), event_id, True, "Created")

    def transition(self, mission_id, action, actor, report=""):
        if action not in ACTIONS:
            raise Refuse("Unknown mission action.")
        target, allowed_from = ACTIONS[action]
        report = "" if report is None else str(report).strip()
        if any(ord(ch) < 32 and ch not in "\n\t" for ch in report):
            raise Refuse("Report contains control characters.")
        report = sanitize_mentions(report)
        if action in REPORT_ACTIONS and not report:
            raise Refuse("A report is required for this action.")
        if len(report) > MAX_REPORT:
            raise Refuse(f"Report must be {MAX_REPORT} characters or fewer.")
        now = self._now()
        with self._write() as conn:
            row = conn.execute("SELECT * FROM missions WHERE id = ?", (mission_id,)).fetchone()
            if row is None:
                raise Refuse("No such mission.")
            current = row["status"]
            if current == target and action in ("acknowledge", "accept"):
                return Change(self._row(row), 0, False, action)
            if current not in allowed_from:
                raise Refuse(f"Cannot {action.replace('_', ' ')} from {current}.")
            if action == "accept" or action == "acknowledge" and row["assignee"] is None:
                assignee = int(actor)
            else:
                assignee = row["assignee"]
            last_report = report or row["last_report"]
            cursor = conn.execute(
                "UPDATE missions SET status = ?, assignee = ?, last_report = ?, "
                "updated_at = ?, revision = revision + 1 "
                "WHERE id = ? AND status = ?",
                (target, assignee, last_report, now, mission_id, current),
            )
            if cursor.rowcount != 1:
                raise Refuse("Mission changed concurrently; reload and retry.")
            event = conn.execute(
                "INSERT INTO mission_events(mission_id, at, actor, action, detail) "
                "VALUES(?, ?, ?, ?, ?)",
                (mission_id, now, int(actor), action, report),
            )
            event_id = event.lastrowid
        return Change(self.get(mission_id), event_id, True, action)

    def events(self, mission_id):
        self.get(mission_id)
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM mission_events WHERE mission_id = ? ORDER BY id",
                (str(mission_id).strip().upper(),),
            ).fetchall()
        return [
            Event(r["id"], r["mission_id"], r["at"], r["actor"], r["action"], r["detail"])
            for r in rows
        ]

    def event(self, event_id):
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM mission_events WHERE id = ?", (int(event_id),)
            ).fetchone()
        if row is None:
            return None
        return Event(
            row["id"],
            row["mission_id"],
            row["at"],
            row["actor"],
            row["action"],
            row["detail"],
        )

    def active(self):
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM missions WHERE status NOT IN (?, ?, ?) ORDER BY seq",
                tuple(TERMINAL),
            ).fetchall()
        return [self._row(r) for r in rows]

    def ensure_delivery(self, mission_id, kind, channel_id):
        with self._write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO deliveries(mission_id, kind, channel_id) "
                "VALUES(?, ?, ?)",
                (mission_id, kind, int(channel_id)),
            )

    def delivery(self, mission_id, kind, channel_id):
        with self._read() as conn:
            row = conn.execute(
                "SELECT * FROM deliveries WHERE mission_id = ? AND kind = ? AND channel_id = ?",
                (mission_id, kind, int(channel_id)),
            ).fetchone()
        if row is None:
            return None
        return Delivery(row["mission_id"], row["kind"], row["channel_id"], row["message_id"], row["state"], row["attempts"], row["last_error"])

    def deliveries(self, mission_id):
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM deliveries WHERE mission_id = ? ORDER BY kind, channel_id",
                (mission_id,),
            ).fetchall()
        return [Delivery(r["mission_id"], r["kind"], r["channel_id"], r["message_id"], r["state"], r["attempts"], r["last_error"]) for r in rows]

    def mark_delivery(self, mission_id, kind, channel_id, state, message_id=None, error=""):
        with self._write() as conn:
            conn.execute(
                "UPDATE deliveries SET state = ?, message_id = COALESCE(?, message_id), "
                "attempts = attempts + 1, last_error = ? "
                "WHERE mission_id = ? AND kind = ? AND channel_id = ?",
                (state, message_id, str(error)[:500], mission_id, kind, int(channel_id)),
            )

    def pending_deliveries(self, mission_id=None):
        query = "SELECT * FROM deliveries WHERE state != 'sent'"
        args = ()
        if mission_id:
            query += " AND mission_id = ?"
            args = (mission_id,)
        with self._read() as conn:
            rows = conn.execute(query + " ORDER BY mission_id, kind", args).fetchall()
        return [Delivery(r["mission_id"], r["kind"], r["channel_id"], r["message_id"], r["state"], r["attempts"], r["last_error"]) for r in rows]

    def ensure_audit(self, event_id, channel_id):
        with self._write() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO audit_deliveries(event_id, channel_id) VALUES(?, ?)",
                (int(event_id), int(channel_id)),
            )

    def audit_row(self, event_id, channel_id=None):
        query = "SELECT * FROM audit_deliveries WHERE event_id = ?"
        params = [int(event_id)]
        if channel_id is not None:
            query += " AND channel_id = ?"
            params.append(int(channel_id))
        with self._read() as conn:
            row = conn.execute(query, params).fetchone()
        if row is None:
            return None
        return {
            "event_id": row["event_id"],
            "channel_id": row["channel_id"],
            "message_id": row["message_id"],
            "state": row["state"],
            "attempts": row["attempts"],
            "last_error": row["last_error"],
        }

    def audit_sent_elsewhere(self, event_id, channel_id):
        with self._read() as conn:
            row = conn.execute(
                "SELECT 1 FROM audit_deliveries WHERE event_id = ? AND channel_id != ? "
                "AND state = 'sent'",
                (int(event_id), int(channel_id)),
            ).fetchone()
        return row is not None

    def mark_audit(self, event_id, channel_id, state, message_id=None, error=""):
        with self._write() as conn:
            conn.execute(
                "UPDATE audit_deliveries SET state = ?, message_id = COALESCE(?, message_id), "
                "attempts = attempts + 1, last_error = ? "
                "WHERE event_id = ? AND channel_id = ?",
                (
                    state,
                    message_id,
                    str(error)[:500],
                    int(event_id),
                    int(channel_id),
                ),
            )

    def supersede_audit(self, event_id, channel_id):
        with self._write() as conn:
            conn.execute(
                "UPDATE audit_deliveries SET state = 'superseded' "
                "WHERE event_id = ? AND channel_id != ? AND state != 'sent'",
                (int(event_id), int(channel_id)),
            )

    def pending_audit(self):
        with self._read() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_deliveries WHERE state IN ('pending', 'failed') "
                "ORDER BY event_id, channel_id"
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "channel_id": r["channel_id"],
                "message_id": r["message_id"],
                "state": r["state"],
                "attempts": r["attempts"],
                "last_error": r["last_error"],
            }
            for r in rows
        ]


def __getattr__(name):
    """Lazily expose Discord adapters without an import-order cycle.

    Importing ``missions_adapters`` first now works: it imports this store,
    which no longer imports the adapter module at import time. Any adapter
    symbol is resolved on first access.
    """

    if name.startswith("_"):
        raise AttributeError(name)
    from importlib import import_module

    try:
        return getattr(import_module("missions_adapters"), name)
    except AttributeError:
        raise AttributeError(name) from None
