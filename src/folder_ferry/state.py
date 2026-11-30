"""SQLite state store: work items, metadata, crash recovery."""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
from pathlib import Path

from .util import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS work_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phase TEXT NOT NULL,
    key TEXT NOT NULL,
    src TEXT,
    dst TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    bytes_total INTEGER,
    bytes_done INTEGER,
    detail_json TEXT,
    last_error TEXT,
    log_path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(phase, key)
);
CREATE INDEX IF NOT EXISTS idx_items_phase_status ON work_items(phase, status);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    level TEXT NOT NULL,
    phase TEXT,
    item_key TEXT,
    message TEXT NOT NULL
);
"""


class State:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        try:
            os.chmod(db_path, 0o600)
        except OSError:
            pass

    # ------------------------------------------------------------------ items
    def upsert_item(
        self,
        phase: str,
        key: str,
        *,
        src: str = "",
        dst: str = "",
        bytes_total: int | None = None,
        detail: dict | None = None,
    ) -> None:
        now = now_iso()
        self.conn.execute(
            """
            INSERT INTO work_items
                (phase, key, src, dst, status, bytes_total, detail_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?)
            ON CONFLICT(phase, key) DO UPDATE SET
                src = excluded.src,
                dst = excluded.dst,
                bytes_total = COALESCE(excluded.bytes_total, work_items.bytes_total),
                detail_json = excluded.detail_json,
                updated_at = excluded.updated_at
            """,
            (
                phase,
                key,
                src,
                dst,
                bytes_total,
                json.dumps(detail or {}, ensure_ascii=False),
                now,
                now,
            ),
        )
        self.conn.commit()

    def get(self, phase: str, key: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM work_items WHERE phase=? AND key=?", (phase, key)
        ).fetchone()

    def by_id(self, item_id: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM work_items WHERE id=?", (item_id,)
        ).fetchone()

    def items(
        self,
        *,
        phase: str | None = None,
        status: str | None = None,
        order: str = "id",
    ) -> list[sqlite3.Row]:
        clauses, params = [], []
        if phase:
            clauses.append("phase=?")
            params.append(phase)
        if status:
            clauses.append("status=?")
            params.append(status)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        return list(
            self.conn.execute(
                f"SELECT * FROM work_items{where} ORDER BY {order}", params
            )
        )

    def set_status(
        self,
        item_id: int,
        status: str,
        *,
        error: str | None = None,
        log_path: str | None = None,
        bump_attempt: bool = False,
        bytes_done: int | None = None,
    ) -> None:
        sets = ["status=?", "updated_at=?"]
        params: list = [status, now_iso()]
        if error is not None:
            sets.append("last_error=?")
            params.append(error[:8000])
        if log_path is not None:
            sets.append("log_path=?")
            params.append(log_path)
        if bump_attempt:
            sets.append("attempts=attempts+1")
        if bytes_done is not None:
            sets.append("bytes_done=?")
            params.append(bytes_done)
        params.append(item_id)
        self.conn.execute(f"UPDATE work_items SET {', '.join(sets)} WHERE id=?", params)
        self.conn.commit()

    def reset_item(self, item_id: int) -> None:
        self.conn.execute(
            "UPDATE work_items SET status='pending', attempts=0, last_error=NULL, updated_at=? "
            "WHERE id=?",
            (now_iso(), item_id),
        )
        self.conn.commit()

    def reset_phase(self, phase: str, key: str | None = None) -> int:
        if key:
            cur = self.conn.execute(
                "UPDATE work_items SET status='pending', attempts=0, last_error=NULL, updated_at=? "
                "WHERE phase=? AND key=?",
                (now_iso(), phase, key),
            )
        else:
            cur = self.conn.execute(
                "UPDATE work_items SET status='pending', attempts=0, last_error=NULL, updated_at=? "
                "WHERE phase=?",
                (now_iso(), phase),
            )
        self.conn.commit()
        return cur.rowcount

    def mark_pending_except(self, phase: str, keep_keys: set[str]) -> int:
        rows = self.items(phase=phase, status="pending")
        removed = 0
        for row in rows:
            if row["key"] not in keep_keys:
                self.conn.execute(
                    "UPDATE work_items SET status='stale', updated_at=? WHERE id=?",
                    (now_iso(), row["id"]),
                )
                removed += 1
        self.conn.commit()
        return removed

    def recover_running(self) -> int:
        rows = self.items(status="running")
        for row in rows:
            self.conn.execute(
                "UPDATE work_items SET status='pending', updated_at=? WHERE id=?",
                (now_iso(), row["id"]),
            )
            self.event("WARN", row["phase"], row["key"], "recovered item left running by a crash")
        self.conn.commit()
        return len(rows)

    # ------------------------------------------------------------------- meta
    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.conn.commit()

    # ----------------------------------------------------------------- events
    def event(self, level: str, phase: str | None, item_key: str | None, message: str) -> None:
        self.conn.execute(
            "INSERT INTO events(ts, level, phase, item_key, message) VALUES(?,?,?,?,?)",
            (now_iso(), level, phase, item_key, message[:8000]),
        )
        self.conn.commit()

    # ---------------------------------------------------------------- summary
    def summary(self) -> dict:
        rows = self.conn.execute(
            "SELECT phase, status, COUNT(*) AS n FROM work_items GROUP BY phase, status"
        ).fetchall()
        out: dict[str, dict[str, int]] = {}
        for row in rows:
            out.setdefault(row["phase"], {})[row["status"]] = row["n"]
        return out

    def counts(self) -> dict[str, int]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS total, "
            "SUM(status='done') AS done, "
            "SUM(status='pending') AS pending, "
            "SUM(status='failed') AS failed, "
            "SUM(status='blocked') AS blocked, "
            "SUM(status='running') AS running "
            "FROM work_items"
        ).fetchone()
        return {k: int(row[k] or 0) for k in row.keys()}

    # ---------------------------------------------------------------- backups
    def backup(self) -> Path:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        target = self.db_path.parent / "backups" / f"state-{stamp}.db"
        target.parent.mkdir(parents=True, exist_ok=True)
        dst = sqlite3.connect(str(target))
        try:
            self.conn.backup(dst)
        finally:
            dst.close()
        return target

    def close(self) -> None:
        self.conn.close()
