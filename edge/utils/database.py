"""
TimeLapse Pro — Edge Database
===============================
SQLite database with WAL mode for resilience against power loss.
Stores capture records, diagnostics, upload queue, and config history.

SABSA: Accountability — full audit trail of every capture and system event.
       Integrity      — SHA-256 and quality scores stored per image.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

DB_VERSION = 5
SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version     INTEGER PRIMARY KEY,
    applied_at  TEXT NOT NULL
);

-- One row per captured image
CREATE TABLE IF NOT EXISTS captures (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id       TEXT NOT NULL,
    camera_model    TEXT,
    driver_name     TEXT,
    filepath        TEXT NOT NULL UNIQUE,
    filename        TEXT NOT NULL,
    filesize        INTEGER,
    sha256          TEXT NOT NULL,
    captured_at     TEXT NOT NULL,   -- UTC ISO-8601
    exposure_time   TEXT,
    aperture        TEXT,
    iso             INTEGER,
    focus_mode      TEXT,

    -- Quality assessment
    quality_flag    TEXT,            -- ok / blurry / underexposed / overexposed / error
    quality_passed  INTEGER,         -- 0 or 1
    blur_score      REAL,
    brightness_mean REAL,

    -- Upload tracking
    uploaded_primary   INTEGER DEFAULT 0,   -- 0/1
    uploaded_secondary INTEGER DEFAULT 0,
    uploaded_tertiary  INTEGER DEFAULT 0,
    uploaded_at        TEXT,
    upload_attempts    INTEGER DEFAULT 0,

    -- Sync to headend API
    synced_to_headend  INTEGER DEFAULT 0,
    synced_at          TEXT,

    -- Edge-local retention. Headend/project data is authoritative; these
    -- fields only record that the local buffer copy was pruned after delivery.
    local_files_deleted_at TEXT,
    local_retention_reason TEXT,

    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE INDEX IF NOT EXISTS idx_captures_uploaded ON captures(uploaded_primary);
CREATE INDEX IF NOT EXISTS idx_captures_captured_at ON captures(captured_at);
CREATE INDEX IF NOT EXISTS idx_captures_synced ON captures(synced_to_headend);

-- Diagnostics time-series (heartbeat data)
CREATE TABLE IF NOT EXISTS diagnostics (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id       TEXT NOT NULL,
    recorded_at     TEXT NOT NULL,
    cpu_temp_c      REAL,
    cpu_load_pct    REAL,
    ram_used_mb     INTEGER,
    disk_used_gb    REAL,
    battery_v       REAL,
    solar_v         REAL,
    connectivity    TEXT,   -- ethernet / wifi / 5g / none
    uptime_s        INTEGER,
    extra           TEXT    -- JSON for extensibility
);

CREATE INDEX IF NOT EXISTS idx_diag_recorded ON diagnostics(recorded_at);

-- Event log (errors, state changes, updates)
CREATE TABLE IF NOT EXISTS events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    event_at    TEXT NOT NULL,
    level       TEXT NOT NULL,   -- INFO / WARNING / ERROR / CRITICAL
    category    TEXT NOT NULL,   -- capture / upload / camera / system / update
    message     TEXT NOT NULL,
    extra       TEXT             -- JSON
);

CREATE INDEX IF NOT EXISTS idx_events_at ON events(event_at);

-- Upload queue (retry tracking)
CREATE TABLE IF NOT EXISTS upload_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    capture_id      INTEGER NOT NULL REFERENCES captures(id),
    target          TEXT NOT NULL,      -- 'primary' or 'secondary'
    remote_path     TEXT NOT NULL,
    queued_at       TEXT NOT NULL,
    attempts        INTEGER DEFAULT 0,
    last_attempt_at TEXT,
    last_error      TEXT,
    completed       INTEGER DEFAULT 0,
    completed_at    TEXT
);

CREATE INDEX IF NOT EXISTS idx_queue_pending ON upload_queue(completed, attempts);

-- One attempt per scheduled capture slot, regardless of success/failure.
CREATE TABLE IF NOT EXISTS capture_slots (
    slot_id       TEXT PRIMARY KEY,
    device_id     TEXT NOT NULL,
    mode          TEXT NOT NULL,
    scheduled_at  TEXT NOT NULL,
    status        TEXT NOT NULL,
    claimed_at    TEXT NOT NULL,
    completed_at  TEXT,
    capture_id    INTEGER,
    result        TEXT,
    error         TEXT
);

CREATE INDEX IF NOT EXISTS idx_capture_slots_scheduled ON capture_slots(scheduled_at);

-- Per-target retry/backoff state. One row per (capture, transport) so a
-- failing customer-SFTP delivery can neither consume the backup target's
-- attempts nor head-of-line block later captures. There is deliberately
-- no permanent attempt cap: next_retry_at only spaces retries out.
CREATE TABLE IF NOT EXISTS upload_retry_state (
    capture_id      INTEGER NOT NULL REFERENCES captures(id),
    target          TEXT NOT NULL,   -- canonical upload column / sync key
    attempts        INTEGER NOT NULL DEFAULT 0,
    last_attempt_at TEXT,
    next_retry_at   TEXT,
    last_error      TEXT,
    PRIMARY KEY (capture_id, target)
);
"""


class EdgeDatabase:
    """
    Thread-safe SQLite wrapper for the edge agent.
    Uses WAL mode and NORMAL synchronous for power-loss resilience.
    """

    def __init__(self, config: dict):
        db_path = config.get("storage", {}).get(
            "db_path", "/data/timelapse_edge.db"
        )
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            row = conn.execute(
                "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO schema_version VALUES (?, ?)",
                    (DB_VERSION, _now())
                )
            self._migrate(conn, row["version"] if row else 0)
            log.info("Database ready: %s", self._db_path)

    def _migrate(self, conn: sqlite3.Connection, current_version: int) -> None:
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(captures)").fetchall()
        }
        if "uploaded_tertiary" not in columns:
            conn.execute("ALTER TABLE captures ADD COLUMN uploaded_tertiary INTEGER DEFAULT 0")
            columns.add("uploaded_tertiary")
        if "local_files_deleted_at" not in columns:
            conn.execute("ALTER TABLE captures ADD COLUMN local_files_deleted_at TEXT")
            columns.add("local_files_deleted_at")
        if "local_retention_reason" not in columns:
            conn.execute("ALTER TABLE captures ADD COLUMN local_retention_reason TEXT")
            columns.add("local_retention_reason")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS capture_slots (
                slot_id       TEXT PRIMARY KEY,
                device_id     TEXT NOT NULL,
                mode          TEXT NOT NULL,
                scheduled_at  TEXT NOT NULL,
                status        TEXT NOT NULL,
                claimed_at    TEXT NOT NULL,
                completed_at  TEXT,
                capture_id    INTEGER,
                result        TEXT,
                error         TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_capture_slots_scheduled ON capture_slots(scheduled_at)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS upload_retry_state (
                capture_id      INTEGER NOT NULL REFERENCES captures(id),
                target          TEXT NOT NULL,
                attempts        INTEGER NOT NULL DEFAULT 0,
                last_attempt_at TEXT,
                next_retry_at   TEXT,
                last_error      TEXT,
                PRIMARY KEY (capture_id, target)
            )
        """)
        # NOTE (phase-1 dataloss fix; Edge NO-GO/GO review 2026-12-13, fund 1):
        # uploaded_secondary is the customer-SFTP delivery flag. A previous
        # migration ran on every
        # startup and set uploaded_secondary=1 wherever the primary upload
        # had succeeded. That silently marked customer-SFTP deliveries as
        # done without any SFTP receipt, after which local retention could
        # delete the only remaining copy. Delivery flags must only ever be
        # set by mark_uploaded() after a verified transport receipt, so no
        # such backfill exists here. Rows already falsely flagged by the old
        # code cannot be distinguished from genuinely delivered rows and
        # are therefore left untouched (no speculative re-delivery).
        if current_version < DB_VERSION:
            conn.execute(
                "INSERT OR REPLACE INTO schema_version VALUES (?, ?)",
                (DB_VERSION, _now()),
            )

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self._db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ── Captures ────────────────────────────────────────────────────────────

    def insert_capture(
        self,
        *,
        device_id:    str,
        filepath:     Path,
        sha256:       str,
        captured_at:  datetime,
        camera_model: Optional[str]  = None,
        driver_name:  Optional[str]  = None,
        filesize:     Optional[int]  = None,
        exposure_time:Optional[str]  = None,
        aperture:     Optional[str]  = None,
        iso:          Optional[int]  = None,
        focus_mode:   Optional[str]  = None,
        quality_flag: Optional[str]  = None,
        quality_passed:Optional[bool]= None,
        blur_score:   Optional[float]= None,
        brightness:   Optional[float]= None,
    ) -> int:
        """Insert a new capture record. Returns the row id."""
        with self._connect() as conn:
            cur = conn.execute("""
                INSERT INTO captures (
                    device_id, camera_model, driver_name,
                    filepath, filename, filesize, sha256, captured_at,
                    exposure_time, aperture, iso, focus_mode,
                    quality_flag, quality_passed, blur_score, brightness_mean
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                device_id, camera_model, driver_name,
                str(filepath), filepath.name, filesize,
                sha256, captured_at.isoformat(),
                exposure_time, aperture, iso, focus_mode,
                quality_flag,
                int(quality_passed) if quality_passed is not None else None,
                blur_score, brightness,
            ))
            return cur.lastrowid

    def claim_capture_slot(self, *, slot_id: str, device_id: str, mode: str, scheduled_at: datetime) -> bool:
        """Return True only for the first attempt against a scheduled slot."""
        with self._connect() as conn:
            try:
                conn.execute(
                    """
                    INSERT INTO capture_slots (slot_id, device_id, mode, scheduled_at, status, claimed_at)
                    VALUES (?, ?, ?, ?, 'claimed', ?)
                    """,
                    (slot_id, device_id, mode, scheduled_at.isoformat(), _now()),
                )
                return True
            except sqlite3.IntegrityError:
                return False

    def complete_capture_slot(
        self,
        *,
        slot_id: str,
        status: str,
        capture_id: int | None = None,
        result: str | None = None,
        error: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE capture_slots
                SET status=?, completed_at=?, capture_id=?, result=?, error=?
                WHERE slot_id=?
                """,
                (status, _now(), capture_id, result, error, slot_id),
            )

    def capture_slot(self, slot_id: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM capture_slots WHERE slot_id=?", (slot_id,)).fetchone()
            return dict(row) if row else None

    def mark_uploaded(
        self,
        capture_id: int,
        target: str,
    ) -> None:
        """Mark one transport delivered. Call ONLY after a verified receipt
        from that transport (API success / SFTP size-verified put)."""
        col = _upload_column(target)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE captures SET {col}=1, uploaded_at=? WHERE id=?",
                (_now(), capture_id)
            )
            conn.execute(
                "DELETE FROM upload_retry_state WHERE capture_id=? AND target=?",
                (capture_id, col),
            )

    def is_uploaded(self, capture_id: int, target: str) -> bool:
        col = _upload_column(target)
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {col} AS delivered FROM captures WHERE id=?",
                (capture_id,),
            ).fetchone()
            return bool(row and row["delivered"])

    def record_upload_failure(
        self,
        capture_id: int,
        target: str,
        error: str = "",
        *,
        base_delay_s: int = 60,
        max_delay_s: int = 3600,
        now: Optional[datetime] = None,
    ) -> dict:
        """Record a failed delivery attempt for one transport and schedule
        its next retry with capped exponential backoff.

        Returns {attempts, next_retry_at}. There is no permanent cap: an
        undelivered capture stays pending (and locally retained) until a
        transport receipt marks it delivered, however many attempts fail.
        `target` may also be the metadata-sync key 'synced_to_headend'.
        """
        key = target if target == "synced_to_headend" else _upload_column(target)
        now = now or datetime.now(timezone.utc)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT attempts FROM upload_retry_state "
                "WHERE capture_id=? AND target=?",
                (capture_id, key),
            ).fetchone()
            attempts = int(row["attempts"] or 0) + 1 if row else 1
            delay = min(max_delay_s, base_delay_s * (2 ** min(attempts - 1, 16)))
            next_retry = now + timedelta(seconds=delay)
            conn.execute(
                """
                INSERT INTO upload_retry_state
                    (capture_id, target, attempts, last_attempt_at,
                     next_retry_at, last_error)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(capture_id, target) DO UPDATE SET
                    attempts=excluded.attempts,
                    last_attempt_at=excluded.last_attempt_at,
                    next_retry_at=excluded.next_retry_at,
                    last_error=excluded.last_error
                """,
                (capture_id, key, attempts, _fmt(now), _fmt(next_retry),
                 str(error)[:500]),
            )
            return {"attempts": attempts, "next_retry_at": _fmt(next_retry)}

    def is_file_uploaded(self, filepath: str) -> bool:
        """Return True if the file has been uploaded to primary."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT uploaded_primary FROM captures WHERE filepath=?",
                (filepath,)
            ).fetchone()
            return bool(row and row["uploaded_primary"])

    def get_pending_uploads(
        self,
        target: str = "primary",
        limit: int = 50,
        *,
        exclude_ids: Optional[list[int]] = None,
        now: Optional[datetime] = None,
    ) -> list[dict]:
        """Return captures due for delivery to the given target, oldest first.

        Captures whose per-target backoff has not yet expired are skipped
        (not returned), so one poison/unreachable item cannot head-of-line
        block later captures; it becomes due again after its backoff.
        Captures whose local files were already pruned are never returned:
        there is nothing left to deliver and they must not block the queue.
        """
        col = _upload_column(target)
        now_s = _fmt(now or datetime.now(timezone.utc))
        exclude = [int(i) for i in (exclude_ids or [])]
        exclude_sql = ""
        params: list = [now_s]
        if exclude:
            exclude_sql = f" AND c.id NOT IN ({','.join('?' * len(exclude))})"
            params.extend(exclude)
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* FROM captures c
                LEFT JOIN upload_retry_state r
                       ON r.capture_id = c.id AND r.target = '{col}'
                WHERE c.{col}=0
                  AND c.local_files_deleted_at IS NULL
                  AND (r.next_retry_at IS NULL OR r.next_retry_at <= ?)
                  {exclude_sql}
                ORDER BY c.captured_at, c.id
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def local_retention_candidates(
        self,
        required_targets: list[str],
        limit: int = 200,
    ) -> list[dict]:
        """Return oldest captures whose local files may be pruned safely."""
        columns = [_upload_column(target) for target in required_targets]
        # Keep the SQL identifiers on the fixed upload-column allowlist.
        predicates = " AND ".join(f"{col}=1" for col in sorted(set(columns)))
        if predicates:
            predicates = f" AND {predicates}"
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT * FROM captures
                WHERE local_files_deleted_at IS NULL
                {predicates}
                ORDER BY captured_at ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_local_files_deleted(self, capture_id: int, reason: str) -> None:
        """Record that Edge-local buffer files were removed after delivery."""
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE captures
                SET local_files_deleted_at=?, local_retention_reason=?
                WHERE id=?
                """,
                (_now(), reason, capture_id),
            )

    def increment_upload_attempts(self, capture_id: int) -> int:
        """Atomically record one real SFTP retry attempt and return the new count."""
        with self._connect() as conn:
            conn.execute(
                "UPDATE captures SET upload_attempts=upload_attempts+1 WHERE id=?",
                (capture_id,),
            )
            row = conn.execute(
                "SELECT upload_attempts FROM captures WHERE id=?",
                (capture_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Capture {capture_id} not found")
            return int(row["upload_attempts"] or 0)

    def get_capture(self, capture_id: int) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM captures WHERE id=?", (capture_id,)).fetchone()
            return dict(row) if row else None

    def get_unsynced_captures(
        self,
        limit: int = 100,
        *,
        exclude_ids: Optional[list[int]] = None,
        now: Optional[datetime] = None,
    ) -> list[dict]:
        """Return captures due for metadata sync (backoff-aware, see
        get_pending_uploads)."""
        now_s = _fmt(now or datetime.now(timezone.utc))
        exclude = [int(i) for i in (exclude_ids or [])]
        exclude_sql = ""
        params: list = [now_s]
        if exclude:
            exclude_sql = f" AND c.id NOT IN ({','.join('?' * len(exclude))})"
            params.extend(exclude)
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT c.* FROM captures c
                LEFT JOIN upload_retry_state r
                       ON r.capture_id = c.id AND r.target = 'synced_to_headend'
                WHERE c.synced_to_headend=0
                  AND (r.next_retry_at IS NULL OR r.next_retry_at <= ?)
                  {exclude_sql}
                ORDER BY c.captured_at, c.id
                LIMIT ?
                """,
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_synced(self, capture_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE captures SET synced_to_headend=1, synced_at=? WHERE id=?",
                (_now(), capture_id)
            )
            conn.execute(
                "DELETE FROM upload_retry_state WHERE capture_id=? AND target='synced_to_headend'",
                (capture_id,),
            )

    # ── Diagnostics ──────────────────────────────────────────────────────────

    def insert_diagnostics(self, device_id: str, diag: dict) -> None:
        with self._connect() as conn:
            conn.execute("""
                INSERT INTO diagnostics (
                    device_id, recorded_at,
                    cpu_temp_c, cpu_load_pct, ram_used_mb,
                    disk_used_gb, battery_v, solar_v,
                    connectivity, uptime_s, extra
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (
                device_id, _now(),
                diag.get("cpu_temperature"),
                diag.get("cpu_load"),
                diag.get("memory_used_mb"),
                diag.get("disk_used_gb"),
                diag.get("battery_voltage"),
                diag.get("solar_voltage"),
                diag.get("connectivity_type"),
                diag.get("uptime_s"),
                json.dumps(diag.get("extra", {})),
            ))

    def get_latest_diagnostics(self, device_id: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM diagnostics WHERE device_id=? ORDER BY recorded_at DESC LIMIT 1",
                (device_id,)
            ).fetchone()
            return dict(row) if row else None

    # ── Events ───────────────────────────────────────────────────────────────

    def log_event(
        self,
        device_id: str,
        level: str,
        category: str,
        message: str,
        extra: Optional[dict] = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO events (device_id, event_at, level, category, message, extra) "
                "VALUES (?,?,?,?,?,?)",
                (device_id, _now(), level, category, message,
                 json.dumps(extra) if extra else None)
            )

    def get_recent_events(self, device_id: str, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM events WHERE device_id=? ORDER BY event_at DESC LIMIT ?",
                (device_id, limit)
            ).fetchall()
            return [dict(r) for r in rows]

    # ── Stats ────────────────────────────────────────────────────────────────

    def capture_stats(self, device_id: str) -> dict:
        """Return summary statistics for dashboard / heartbeat."""
        with self._connect() as conn:
            row = conn.execute("""
                SELECT
                    COUNT(*)                                    AS total,
                    SUM(CASE WHEN quality_passed=1 THEN 1 END) AS passed,
                    SUM(CASE WHEN uploaded_primary=1 THEN 1 END) AS uploaded,
                    SUM(CASE WHEN synced_to_headend=0 AND uploaded_primary=1 THEN 1 END) AS pending_sync,
                    MAX(captured_at)                           AS last_capture_at
                FROM captures
                WHERE device_id=?
            """, (device_id,)).fetchone()
            return dict(row) if row else {}


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> str:
    return _fmt(datetime.now(timezone.utc))


def _upload_column(target: str) -> str:
    mapping = {
        "primary": "uploaded_primary",
        "api_primary": "uploaded_primary",
        "secondary": "uploaded_secondary",
        "customer_sftp": "uploaded_secondary",
        "tertiary": "uploaded_tertiary",
        "backup_sftp": "uploaded_tertiary",
        "secondary_sftp": "uploaded_secondary",
    }
    try:
        return mapping[target]
    except KeyError:
        # Never guess: silently mapping an unknown transport onto the
        # customer-SFTP flag could mark an undelivered capture delivered
        # (and locally deletable). Fail loudly instead.
        raise ValueError(f"Unknown upload target: {target!r}") from None
