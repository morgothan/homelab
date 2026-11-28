"""SQLite store for IP intelligence, investigation reports, and the event ledger.

These three stores used to be large JSON files rewritten whole on every change.
They now live in one WAL-mode SQLite database shared by the web and worker
processes. Every value is redacted before it is written, preserving the
guarantee ``storage.save_json`` gave. The legacy JSON files are imported once
per store and renamed with a ``.migrated`` suffix.

Imports only ``config``, ``privacy`` and the standard library.
"""

import fcntl
import json
import logging
import os
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import config
from privacy import redact_data

log = logging.getLogger(__name__)

_IN_CHUNK = 500
_SQL_INT_MAX = 2**63 - 1  # SQLite rejects larger LIMIT/OFFSET values
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ip_intel (
    ip TEXT PRIMARY KEY,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS investigations (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    id TEXT NOT NULL UNIQUE,
    investigated_at TEXT,
    incident_key TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS investigations_incident_key ON investigations(incident_key);
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT NOT NULL PRIMARY KEY,
    observed_at TEXT NOT NULL,
    service TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_observed_at ON events(observed_at);
CREATE INDEX IF NOT EXISTS events_service ON events(service);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""
# Store name -> config attribute naming its legacy JSON file.
_LEGACY = {
    "ip_intel": "IP_INTEL_FILE",
    "investigations": "INVESTIGATIONS_ARCHIVE_FILE",
    "events": "EVENT_LEDGER_FILE",
}
# Newest-first ledger order; rowid breaks observed_at ties in insertion order,
# matching the stable sort the JSON ledger used.
_EVENT_ORDER = "ORDER BY observed_at DESC, rowid ASC"

_state_lock = threading.Lock()
_initialized: set[str] = set()
_migrated: set[tuple[str, str]] = set()


def _reset_process_state() -> None:
    """Forget per-process init/migration memos (tests simulate a fresh process)."""
    with _state_lock:
        _initialized.clear()
        _migrated.clear()


def _dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def _open(path: str) -> sqlite3.Connection:
    # ponytail: one short-lived connection per operation keeps threads and the
    # supervisor's processes independent; at tens of thousands of rows that is
    # cheap. Pool connections only if open/close shows up in profiles.
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _initialize(path: str) -> None:
    """Create the database file, enable WAL and create the schema once per process.

    Switching a new database to WAL needs a lock upgrade that ``busy_timeout``
    does not wait for, so processes starting together would fail with
    "database is locked". An exclusive ``flock`` on a sidecar file serializes
    this setup across processes; it is held only for the pragma and schema.
    """
    if path in _initialized:
        return
    with _state_lock:
        if path in _initialized:
            return
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(f"{path}.init.lock", "a", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                conn = _open(path)
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
                finally:
                    conn.close()
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        _initialized.add(path)


@contextmanager
def _connect(store: str | None = None) -> Iterator[sqlite3.Connection]:
    """Yield an autocommit connection, migrating STORE's legacy file on first use."""
    path = config.NEWSROOM_DB
    _initialize(path)
    conn = _open(path)
    try:
        if store is not None and (path, store) not in _migrated:
            _migrate(conn, store)
            with _state_lock:
                _migrated.add((path, store))
        yield conn
    finally:
        conn.close()


@contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Run the block as one ``BEGIN IMMEDIATE`` write transaction."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        # A failed COMMIT or a lost transaction must not mask the original error.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


# ── Legacy JSON migration ────────────────────────────────────────────────────

def _legacy_rows(store: str, data: Any) -> list[tuple] | None:
    """Convert a parsed legacy document into redacted insert rows, or None if malformed."""
    if store == "ip_intel":
        if not isinstance(data, dict):
            return None
        return [(str(ip), _dumps(redact_data(entry)))
                for ip, entry in data.items() if isinstance(entry, dict)]
    if not isinstance(data, list):
        return None
    if store == "investigations":
        return [_report_row(redact_data(report)) for report in data
                if isinstance(report, dict) and report.get("id")]
    return [_event_row(redact_data(event)) for event in data
            if isinstance(event, dict) and isinstance(event.get("event_id"), str)
            and isinstance(event.get("observed_at"), str)]


_INSERT_LEGACY = {
    "ip_intel": "INSERT OR IGNORE INTO ip_intel (ip, data) VALUES (?, ?)",
    "investigations": ("INSERT OR IGNORE INTO investigations (id, investigated_at, incident_key, data) "
                       "VALUES (?, ?, ?, ?)"),
    "events": "INSERT OR IGNORE INTO events (event_id, observed_at, service, data) VALUES (?, ?, ?, ?)",
}


def _migrate(conn: sqlite3.Connection, store: str) -> None:
    """Import STORE's legacy JSON once per database, safely across processes.

    The legacy file is parsed and redacted before taking the write lock so the
    other workers starting at the same moment wait only for the inserts. The
    ``meta`` marker is re-checked under ``BEGIN IMMEDIATE``, so only one process
    ever imports. Only the importing process renames the file, after commit.
    """
    key = f"migrated:{store}"
    if conn.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone():
        return
    legacy = getattr(config, _LEGACY[store])
    rows: list[tuple] = []
    imported = False
    try:
        with open(legacy, encoding="utf-8") as source:
            parsed = json.load(source)
    except FileNotFoundError:
        parsed = None
    except (OSError, UnicodeError, ValueError) as error:
        log.warning("Not migrating unreadable %s: %s", legacy, error)
        parsed = None
    else:
        converted = _legacy_rows(store, parsed)
        if converted is None:
            log.warning("Not migrating %s: unexpected top-level %s", legacy, type(parsed).__name__)
        else:
            rows, imported = converted, True
    with _transaction(conn):
        if conn.execute("SELECT 1 FROM meta WHERE key = ?", (key,)).fetchone():
            return
        conn.executemany(_INSERT_LEGACY[store], rows)
        conn.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                     (key, datetime.now(timezone.utc).isoformat()))
    if imported:
        log.info("Migrated %d %s rows from %s", len(rows), store, legacy)
        try:
            if os.path.exists(legacy):
                os.replace(legacy, legacy + ".migrated")
        except OSError as error:
            log.warning("Migrated %s but could not rename it: %s", legacy, error)


# ── IP intelligence ──────────────────────────────────────────────────────────

def ip_intel_load(ips: Iterable[str] | None = None) -> dict[str, dict]:
    """Return cached intel for IPS (every cached IP when None)."""
    with _connect("ip_intel") as conn:
        if ips is None:
            rows = conn.execute("SELECT ip, data FROM ip_intel").fetchall()
        else:
            wanted = list(dict.fromkeys(ips))
            rows = []
            for start in range(0, len(wanted), _IN_CHUNK):
                chunk = wanted[start:start + _IN_CHUNK]
                rows += conn.execute(
                    f"SELECT ip, data FROM ip_intel WHERE ip IN ({','.join('?' * len(chunk))})",
                    chunk,
                ).fetchall()
    return {ip: json.loads(data) for ip, data in rows}


def ip_intel_save(entries: dict[str, dict]) -> None:
    """Insert or replace the cached intel for each IP in ENTRIES."""
    if not entries:
        return
    rows = [(str(ip), _dumps(redact_data(entry))) for ip, entry in entries.items()]
    with _connect("ip_intel") as conn, _transaction(conn):
        conn.executemany(
            "INSERT INTO ip_intel (ip, data) VALUES (?, ?) "
            "ON CONFLICT(ip) DO UPDATE SET data = excluded.data",
            rows,
        )


# ── Investigation reports ────────────────────────────────────────────────────

def _optional_text(value: Any) -> str | None:
    return None if value is None else str(value)


def _report_row(report: dict) -> tuple:
    return (str(report["id"]), _optional_text(report.get("investigated_at")),
            _optional_text(report.get("incident_key")), _dumps(report))


def _older_than(stamp: str | None, cutoff: datetime) -> bool:
    """True when STAMP parses to a time before CUTOFF; missing or bad stamps are kept."""
    if stamp is None:
        return False
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment < cutoff


def investigations_all() -> list[dict]:
    """Return every archived report, oldest appended first."""
    with _connect("investigations") as conn:
        rows = conn.execute("SELECT data FROM investigations ORDER BY seq").fetchall()
    return [json.loads(data) for (data,) in rows]


def investigations_revision() -> tuple[int, int]:
    """Return ``(max seq, count)``; it changes whenever a report is added or pruned."""
    with _connect("investigations") as conn:
        top, count = conn.execute(
            "SELECT COALESCE(MAX(seq), 0), COUNT(*) FROM investigations").fetchone()
    return int(top), int(count)


def investigations_append(reports: list[dict], retention_days: int) -> list[dict]:
    """Archive reports with unseen ids, prune expired ones, and return only the new.

    Reports older than RETENTION_DAYS (naive timestamps mean UTC) are pruned in
    the same transaction; reports with a missing or unparseable timestamp are
    kept. Pruning runs before the insert, so a report is never dropped by the
    call that archives it. Empty input is a no-op returning ``[]``.
    """
    if not reports:
        return []
    candidates = [(report, _report_row(redact_data(report))) for report in reports
                  if isinstance(report, dict) and report.get("id")]
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    new: list[dict] = []
    with _connect("investigations") as conn, _transaction(conn):
        expired = [(seq,) for seq, stamp in
                   conn.execute("SELECT seq, investigated_at FROM investigations")
                   if _older_than(stamp, cutoff)]
        conn.executemany("DELETE FROM investigations WHERE seq = ?", expired)
        for report, row in candidates:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO investigations (id, investigated_at, incident_key, data) "
                "VALUES (?, ?, ?, ?)", row)
            if cursor.rowcount:
                new.append(report)
    return new


# ── Event ledger ─────────────────────────────────────────────────────────────

def _event_row(event: dict) -> tuple:
    service = event.get("service")
    return (event["event_id"], event["observed_at"],
            service if isinstance(service, str) else None, _dumps(event))


def _events(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(f"SELECT data FROM events {_EVENT_ORDER}").fetchall()
    return [json.loads(data) for (data,) in rows]


def events_all() -> list[dict]:
    """Return the retained ledger, newest first."""
    with _connect("events") as conn:
        return _events(conn)


def events_append(events: list[dict], *, retention_days: int = 90,
                  max_events: int = 20000) -> list[dict]:
    """Upsert EVENTS by ``event_id``, apply retention and the cap, return the ledger.

    Events older than RETENTION_DAYS or with an unparseable ``observed_at`` are
    dropped, then only the newest MAX_EVENTS are kept. Returns the retained
    ledger newest first; empty input returns it unchanged.
    """
    if not events:
        return events_all()
    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    with _connect("events") as conn, _transaction(conn):
        for event in events:
            redacted = redact_data(event)
            if not isinstance(redacted.get("observed_at"), str):
                # Unretainable: like the JSON ledger, it also displaces any old copy.
                conn.execute("DELETE FROM events WHERE event_id = ?", (redacted["event_id"],))
                continue
            conn.execute(
                "INSERT INTO events (event_id, observed_at, service, data) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(event_id) DO UPDATE SET observed_at = excluded.observed_at, "
                "service = excluded.service, data = excluded.data",
                _event_row(redacted),
            )
        expired = []
        for event_id, observed_at in conn.execute("SELECT event_id, observed_at FROM events"):
            try:
                if datetime.fromisoformat(observed_at) >= cutoff:
                    continue
            except (TypeError, ValueError):
                pass
            expired.append((event_id,))
        conn.executemany("DELETE FROM events WHERE event_id = ?", expired)
        conn.execute(
            f"DELETE FROM events WHERE event_id IN "
            f"(SELECT event_id FROM events {_EVENT_ORDER} LIMIT -1 OFFSET ?)",
            (max(0, max_events),),
        )
        return _events(conn)


def event_service_counts() -> list[tuple[str, int]]:
    """Return ``(service, event count)`` pairs, most events first.

    Ties keep the order the old ledger scan produced (most recently active
    service first), then name.
    """
    with _connect("events") as conn:
        rows = conn.execute(
            "SELECT service, COUNT(*) AS total FROM events "
            "WHERE service IS NOT NULL AND service != '' "
            "GROUP BY service ORDER BY total DESC, MAX(observed_at) DESC, service"
        ).fetchall()
    return [(service, int(total)) for service, total in rows]


def events_for_service(name: str, offset: int, limit: int) -> tuple[int, list[dict]]:
    """Return ``(total, page)`` of NAME's events, newest first."""
    with _connect("events") as conn:
        (total,) = conn.execute(
            "SELECT COUNT(*) FROM events WHERE service = ?", (name,)).fetchone()
        rows = conn.execute(
            f"SELECT data FROM events WHERE service = ? {_EVENT_ORDER} LIMIT ? OFFSET ?",
            (name, min(max(0, limit), _SQL_INT_MAX), min(max(0, offset), _SQL_INT_MAX)),
        ).fetchall()
    return int(total), [json.loads(data) for (data,) in rows]


# ── Backup ───────────────────────────────────────────────────────────────────

def backup(dest: str) -> bool:
    """Write a consistent copy of the database to DEST; False (logged) on error.

    A live WAL database copied mid-write may be torn, so snapshot tools should
    back up this copy instead of the live file.
    """
    temporary = os.path.join(os.path.dirname(dest) or ".",
                             f".{os.path.basename(dest)}.{os.getpid()}.tmp")
    try:
        if os.path.exists(temporary):
            os.unlink(temporary)
        with _connect() as conn:
            conn.execute("VACUUM INTO ?", (temporary,))
        os.replace(temporary, dest)
        return True
    except (OSError, sqlite3.Error) as error:
        log.warning("Failed to back up %s to %s: %s", config.NEWSROOM_DB, dest, error)
        try:
            os.unlink(temporary)
        except OSError:
            pass
        return False
