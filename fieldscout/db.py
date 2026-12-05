"""SQLite persistence. Every stage writes here, so runs are resumable and fully auditable."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Iterable

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  industry TEXT NOT NULL, industry_slug TEXT, city TEXT NOT NULL,
  target INTEGER NOT NULL DEFAULT 50,
  status TEXT NOT NULL DEFAULT 'queued',      -- queued|running|done|failed|stopped
  stage TEXT, progress REAL DEFAULT 0,
  stats TEXT DEFAULT '{}', error TEXT,
  started_at TEXT, finished_at TEXT, created_at TEXT
);
CREATE TABLE IF NOT EXISTS companies (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER NOT NULL REFERENCES runs(id),
  name TEXT NOT NULL, norm_name TEXT, domain TEXT, website TEXT, maps_url TEXT,
  sub_type TEXT, city TEXT, address TEXT,
  n_sites INTEGER, sites_note TEXT,
  workers_est INTEGER, workers_method TEXT,
  tasks TEXT DEFAULT '[]', why TEXT, description TEXT,
  emails TEXT DEFAULT '[]', phones TEXT DEFAULT '[]',
  sources TEXT DEFAULT '[]',          -- [{url, kind, note}]
  signals TEXT DEFAULT '{}',          -- raw discovery signals (snippets, osm counts...)
  scores TEXT DEFAULT '{}', score REAL, priority TEXT, rank INTEGER, pre_score REAL,
  first_channel TEXT,
  verification TEXT DEFAULT '{}', verified INTEGER DEFAULT 0,
  status TEXT DEFAULT 'candidate',    -- candidate|enriched|qualified|disqualified|dropped|ranked
  drop_reason TEXT,
  checked_by_human INTEGER DEFAULT 0, edited_by_hand TEXT DEFAULT '',
  outreach_status TEXT DEFAULT 'not_started', -- not_started|in_sequence|replied|opted_out|bounced|finished|paused
  outreach_started_at TEXT,
  created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_companies_run ON companies(run_id);
CREATE TABLE IF NOT EXISTS contacts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  name TEXT NOT NULL, title TEXT, role TEXT DEFAULT 'other',  -- primary|backup|other
  linkedin_url TEXT, email TEXT, email_kind TEXT, phone TEXT,
  source_url TEXT, evidence TEXT,
  verified INTEGER DEFAULT 0, verification_note TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_contacts_company ON contacts(company_id);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  company_id INTEGER NOT NULL REFERENCES companies(id),
  contact_id INTEGER,
  channel TEXT NOT NULL,      -- email|linkedin
  step INTEGER NOT NULL, kind TEXT NOT NULL,
  subject TEXT, body TEXT NOT NULL,
  status TEXT DEFAULT 'draft',  -- draft|scheduled|sent|failed|skipped|cancelled
  intended_to TEXT, sent_to TEXT, test_mode INTEGER,
  scheduled_for TEXT, sent_at TEXT,
  thread_id TEXT, external_id TEXT, evidence TEXT, error TEXT,
  created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_messages_company ON messages(company_id);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER, company_id INTEGER,
  ts TEXT NOT NULL, level TEXT DEFAULT 'info', stage TEXT, message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_run ON events(run_id, id);
CREATE TABLE IF NOT EXISTS cache (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, ts TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id INTEGER, kind TEXT, model TEXT,
  input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0, cost REAL DEFAULT 0, ts TEXT
);
"""

JSON_FIELDS = {"tasks", "emails", "phones", "sources", "signals", "scores", "verification", "stats"}

_lock = threading.RLock()
_local = threading.local()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = sqlite3.connect(settings.db_path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        c.executescript(SCHEMA)
        _local.conn = c
    return c


@contextmanager
def tx():
    with _lock:
        c = _conn()
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise


def _decode(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    for k in JSON_FIELDS & d.keys():
        try:
            d[k] = json.loads(d[k]) if d[k] else ([] if k in {"tasks", "emails", "phones", "sources"} else {})
        except (TypeError, json.JSONDecodeError):
            pass
    return d


def _encode(values: dict) -> dict:
    out = {}
    for k, v in values.items():
        out[k] = json.dumps(v, ensure_ascii=False) if k in JSON_FIELDS and not isinstance(v, str) else v
    return out


TIMESTAMPED = {"runs", "companies", "contacts", "messages"}


def insert(table: str, values: dict) -> int:
    values = _encode({"created_at": now(), **values}) if table in TIMESTAMPED else _encode(values)
    cols = ", ".join(values)
    qs = ", ".join("?" for _ in values)
    with tx() as c:
        cur = c.execute(f"INSERT INTO {table} ({cols}) VALUES ({qs})", list(values.values()))
        return int(cur.lastrowid)


def update(table: str, row_id: int, values: dict) -> None:
    if not values:
        return
    if table == "companies":
        values = {**values, "updated_at": now()}
    values = _encode(values)
    sets = ", ".join(f"{k} = ?" for k in values)
    with tx() as c:
        c.execute(f"UPDATE {table} SET {sets} WHERE id = ?", [*values.values(), row_id])


def get(table: str, row_id: int) -> dict | None:
    with tx() as c:
        return _decode(c.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone())


def query(sql: str, params: Iterable[Any] = ()) -> list[dict]:
    with tx() as c:
        return [_decode(r) for r in c.execute(sql, list(params)).fetchall()]  # type: ignore[misc]


def execute(sql: str, params: Iterable[Any] = ()) -> None:
    with tx() as c:
        c.execute(sql, list(params))


# ---- events (live log shown in CLI + web UI) -------------------------
def log_event(run_id: int | None, message: str, stage: str = "", level: str = "info", company_id: int | None = None) -> None:
    insert("events", {"run_id": run_id, "company_id": company_id, "ts": now(), "level": level, "stage": stage, "message": message})


def events_since(run_id: int, after_id: int = 0, limit: int = 500) -> list[dict]:
    return query("SELECT * FROM events WHERE run_id = ? AND id > ? ORDER BY id LIMIT ?", (run_id, after_id, limit))


# ---- cache -------------------------------------------------------------
def cache_get(key: str, max_age_days: float | None = None) -> Any:
    rows = query("SELECT value, ts FROM cache WHERE key = ?", (key,))
    if not rows:
        return None
    if max_age_days is not None:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(rows[0]["ts"])
        if age.total_seconds() > max_age_days * 86400:
            return None
    return json.loads(rows[0]["value"])


def cache_set(key: str, value: Any) -> None:
    with tx() as c:
        c.execute("INSERT OR REPLACE INTO cache (key, value, ts) VALUES (?, ?, ?)",
                  (key, json.dumps(value, ensure_ascii=False), now()))


# ---- convenience -------------------------------------------------------
def companies_for_run(run_id: int, statuses: Iterable[str] | None = None, order: str = "COALESCE(rank, 9999), score DESC") -> list[dict]:
    if statuses:
        st = list(statuses)
        qs = ",".join("?" for _ in st)
        return query(f"SELECT * FROM companies WHERE run_id = ? AND status IN ({qs}) ORDER BY {order}", (run_id, *st))
    return query(f"SELECT * FROM companies WHERE run_id = ? ORDER BY {order}", (run_id,))


def contacts_for(company_id: int) -> list[dict]:
    return query("SELECT * FROM contacts WHERE company_id = ? ORDER BY CASE role WHEN 'primary' THEN 0 WHEN 'backup' THEN 1 ELSE 2 END, id", (company_id,))


def messages_for(company_id: int) -> list[dict]:
    return query("SELECT * FROM messages WHERE company_id = ? ORDER BY step, channel, id", (company_id,))


def record_usage(run_id: int | None, kind: str, model: str, tin: int, tout: int, cost: float) -> None:
    insert("usage", {"run_id": run_id, "kind": kind, "model": model, "input_tokens": tin, "output_tokens": tout, "cost": cost, "ts": now()})


def usage_for_run(run_id: int) -> dict:
    rows = query("SELECT kind, SUM(input_tokens) i, SUM(output_tokens) o, SUM(cost) c, COUNT(*) n FROM usage WHERE run_id = ? GROUP BY kind", (run_id,))
    total = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "calls": 0, "by_kind": {}}
    for r in rows:
        total["input_tokens"] += r["i"] or 0
        total["output_tokens"] += r["o"] or 0
        total["cost_usd"] += r["c"] or 0
        total["calls"] += r["n"]
        total["by_kind"][r["kind"]] = {"calls": r["n"], "cost_usd": round(r["c"] or 0, 4)}
    total["cost_usd"] = round(total["cost_usd"], 4)
    return total
