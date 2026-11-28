"""SQLite persistence for agent-shell sessions (same DB file as the rest of Atlas)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS shell_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cwd TEXT NOT NULL,
    title TEXT,
    mode TEXT NOT NULL DEFAULT 'work',
    model_role TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    plan TEXT NOT NULL DEFAULT '[]',
    files TEXT NOT NULL DEFAULT '[]',
    steps INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS shell_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES shell_sessions(id),
    message TEXT NOT NULL,
    compacted INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_shell_messages_session ON shell_messages(session_id, compacted);
CREATE TABLE IF NOT EXISTS shell_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    path TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding TEXT
);
CREATE INDEX IF NOT EXISTS idx_shell_chunks_session ON shell_chunks(session_id);
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class SessionStore:
    def __init__(self, db_path: str | Path):
        db_path = Path(db_path)
        if str(db_path) != ":memory:":
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ---- sessions
    def create(self, cwd: str, mode: str = "work", model_role: str | None = None) -> int:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO shell_sessions (cwd, mode, model_role, created_at, updated_at) VALUES (?,?,?,?,?)",
                (cwd, mode, model_role, now(), now()))
            self.conn.commit()
            return int(cur.lastrowid)

    def get(self, sid: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM shell_sessions WHERE id=?", (sid,)).fetchone()
        if not row:
            return None
        d = dict(row)
        d["plan"] = json.loads(d["plan"] or "[]")
        d["files"] = json.loads(d["files"] or "[]")
        return d

    def update(self, sid: int, **fields: Any) -> None:
        if not fields:
            return
        for k in ("plan", "files"):
            if k in fields and not isinstance(fields[k], str):
                fields[k] = json.dumps(fields[k])
        fields["updated_at"] = now()
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.lock:
            self.conn.execute(f"UPDATE shell_sessions SET {cols} WHERE id=?", (*fields.values(), sid))
            self.conn.commit()

    def latest(self, cwd: str | None = None) -> dict[str, Any] | None:
        if cwd:
            row = self.conn.execute("SELECT id FROM shell_sessions WHERE cwd=? ORDER BY updated_at DESC, id DESC LIMIT 1",
                                    (cwd,)).fetchone()
        else:
            row = None
        if row is None:
            row = self.conn.execute("SELECT id FROM shell_sessions ORDER BY updated_at DESC, id DESC LIMIT 1").fetchone()
        return self.get(row["id"]) if row else None

    def recent(self, limit: int = 15) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT s.id, s.cwd, s.title, s.mode, s.status, s.steps, s.updated_at,"
            " (SELECT COUNT(*) FROM shell_messages m WHERE m.session_id=s.id) AS n"
            " FROM shell_sessions s ORDER BY s.updated_at DESC, s.id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ---- messages
    def add_message(self, sid: int, message: dict[str, Any]) -> int:
        with self.lock:
            cur = self.conn.execute("INSERT INTO shell_messages (session_id, message, created_at) VALUES (?,?,?)",
                                    (sid, json.dumps(message, default=str), now()))
            self.conn.commit()
            return int(cur.lastrowid)

    def messages(self, sid: int) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT message FROM shell_messages WHERE session_id=? AND compacted=0 ORDER BY id",
                                 (sid,)).fetchall()
        return [json.loads(r["message"]) for r in rows]

    def replace_messages(self, sid: int, messages: list[dict[str, Any]]) -> None:
        """After compaction: old rows are kept but marked compacted; the new list becomes live."""
        with self.lock:
            self.conn.execute("UPDATE shell_messages SET compacted=1 WHERE session_id=? AND compacted=0", (sid,))
            self.conn.executemany("INSERT INTO shell_messages (session_id, message, created_at) VALUES (?,?,?)",
                                  [(sid, json.dumps(m, default=str), now()) for m in messages])
            self.conn.commit()

    # ---- chunks (semantic index over dropped files)
    def clear_chunks(self, sid: int) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM shell_chunks WHERE session_id=?", (sid,))
            self.conn.commit()

    def add_chunks(self, sid: int, rows: list[tuple[str, int, int, str, list[float] | None]]) -> None:
        with self.lock:
            self.conn.executemany(
                "INSERT INTO shell_chunks (session_id, path, start_line, end_line, text, embedding) VALUES (?,?,?,?,?,?)",
                [(sid, p, a, b, t, json.dumps(e) if e else None) for p, a, b, t, e in rows])
            self.conn.commit()

    def chunks(self, sid: int) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT path, start_line, end_line, text, embedding FROM shell_chunks WHERE session_id=?",
                                 (sid,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["embedding"] = json.loads(d["embedding"]) if d["embedding"] else None
            out.append(d)
        return out

    def indexed_paths(self, sid: int) -> set[str]:
        return {r["path"] for r in self.conn.execute("SELECT DISTINCT path FROM shell_chunks WHERE session_id=?", (sid,))}
