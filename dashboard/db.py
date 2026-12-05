"""SQLite storage. Thin, explicit, no ORM magic.

The dashboard reads the same tables the detector writes, so every number on
screen is a stored measurement — never a rendered fiction.
"""
import json
import sqlite3
import time
import uuid
from typing import Any

from config import settings

ACTIVE_STATUSES = ("arming", "detected", "diagnosed", "approved", "executing", "recovering")


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(settings.db_path, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def init() -> None:
    with _conn() as c:
        c.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS samples(
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts REAL NOT NULL,
                mem_pct REAL, mem_mb REAL, cpu_pct REAL, latency_ms REAL,
                requests INTEGER, errors INTEGER, leak_active INTEGER
            );
            CREATE TABLE IF NOT EXISTS incidents(
                id TEXT PRIMARY KEY,
                service TEXT NOT NULL,
                type TEXT NOT NULL,
                severity TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                evidence TEXT,
                root_cause TEXT,
                confidence REAL,
                recommendation TEXT,
                action_log TEXT NOT NULL DEFAULT '[]',
                verification TEXT
            );
            CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
            """
        )
        # forward migration for the dashboard-only telemetry fields
        have = {row[1] for row in c.execute("PRAGMA table_info(samples)").fetchall()}
        for col, decl in (
            ("disk_pct", "REAL"),
            ("net_mbps", "REAL"),
            ("uptime_s", "REAL"),
            ("slow_ms", "REAL"),
            ("error_rate", "REAL"),
        ):
            if col not in have:
                c.execute(f"ALTER TABLE samples ADD COLUMN {col} {decl}")


def add_sample(m: dict[str, Any]) -> None:
    with _conn() as c:
        c.execute(
            "INSERT INTO samples(ts, mem_pct, mem_mb, cpu_pct, latency_ms, requests, errors, leak_active, "
            "disk_pct, net_mbps, uptime_s, slow_ms, error_rate) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                time.time(),
                m.get("mem_pct"),
                m.get("mem_mb"),
                m.get("cpu_pct"),
                m.get("latency_ms"),
                m.get("requests"),
                m.get("errors"),
                1 if m.get("leak_active") else 0,
                m.get("disk_pct"),
                m.get("net_mbps"),
                m.get("uptime_s"),
                m.get("slow_ms"),
                m.get("error_rate"),
            ),
        )


def recent_samples(limit: int = 30) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM samples ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in reversed(rows)]


def samples_before(ts: float, limit: int = 20) -> list[dict]:
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM samples WHERE ts <= ? ORDER BY id DESC LIMIT ?", (ts, limit)
        ).fetchall()
    return [dict(r) for r in reversed(rows)]


def latest_sample() -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM samples ORDER BY id DESC LIMIT 1").fetchone()
    return dict(row) if row else None


def active_incident() -> dict | None:
    q = f"SELECT * FROM incidents WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))}) ORDER BY created_at DESC LIMIT 1"
    with _conn() as c:
        row = c.execute(q, ACTIVE_STATUSES).fetchone()
    return _row_to_incident(row) if row else None


def create_incident(service: str, anomaly: dict) -> dict:
    iid = uuid.uuid4().hex[:12]
    now = time.time()
    with _conn() as c:
        c.execute(
            "INSERT INTO incidents(id, service, type, severity, status, created_at, updated_at, evidence) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (iid, service, anomaly["type"], anomaly["severity"], "detected", now, now, json.dumps(anomaly["evidence"])),
        )
    return get_incident(iid)  # type: ignore[return-value]


def get_incident(iid: str) -> dict | None:
    with _conn() as c:
        row = c.execute("SELECT * FROM incidents WHERE id=?", (iid,)).fetchone()
    return _row_to_incident(row) if row else None


def list_incidents(limit: int = 50) -> list[dict]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return [_row_to_incident(r) for r in rows]


def sweep_active(reason: str = "backend restarted while this incident was in flight") -> int:
    """Close incidents a restart left mid-flight.

    The approve -> execute -> verify chain runs as an asyncio task. If the
    process dies between approve and close, the row stays in an active status
    forever and the dashboard shows a spinner that can never resolve. Closing
    them at boot keeps every screen honest: a task that died is a failed run,
    not a pending one.
    """
    q = (
        f"UPDATE incidents SET status='failed', updated_at=?, verification=? "
        f"WHERE status IN ({','.join('?' * len(ACTIVE_STATUSES))})"
    )
    payload = json.dumps({"verified": False, "summary": reason, "checks": []})
    with _conn() as c:
        cur = c.execute(q, (time.time(), payload, *ACTIVE_STATUSES))
        return cur.rowcount


def update_incident(iid: str, **fields: Any) -> None:
    allowed = {"status", "evidence", "root_cause", "confidence", "recommendation", "verification", "severity"}
    sets, vals = [], []
    for k, v in fields.items():
        if k not in allowed:
            continue
        sets.append(f"{k}=?")
        vals.append(json.dumps(v) if isinstance(v, (dict, list)) else v)
    sets.append("updated_at=?")
    vals.append(time.time())
    vals.append(iid)
    with _conn() as c:
        c.execute(f"UPDATE incidents SET {', '.join(sets)} WHERE id=?", vals)


def append_action(iid: str, entry: dict) -> None:
    inc = get_incident(iid)
    if not inc:
        return
    log = inc.get("action_log") or []
    log.append(entry)
    with _conn() as c:
        c.execute("UPDATE incidents SET action_log=?, updated_at=? WHERE id=?", (json.dumps(log), time.time(), iid))


def set_meta(k: str, v: str) -> None:
    with _conn() as c:
        c.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


def get_meta(k: str, default: str = "") -> str:
    with _conn() as c:
        row = c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row["v"] if row else default


def bump(k: str, n: int = 1) -> None:
    current = int(float(get_meta(k, "0") or 0))
    set_meta(k, str(current + n))


def _row_to_incident(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["evidence"] = json.loads(d["evidence"]) if d.get("evidence") else None
    d["recommendation"] = json.loads(d["recommendation"]) if d.get("recommendation") else None
    d["action_log"] = json.loads(d["action_log"]) if d.get("action_log") else []
    d["verification"] = json.loads(d["verification"]) if d.get("verification") else None
    return d
