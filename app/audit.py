"""Tamper-evident audit trail.

Every security- or billing-relevant action is appended with who (UI session / API token / system), from where,
what and when. Each row stores SHA-256(previous hash + row contents), so editing or deleting any row breaks the
chain and `verify()` reports where. Database triggers refuse UPDATE and DELETE on the table.
Content of emails is never written here — only ids, counts and names of records.
"""
import contextvars
import hashlib
import json
import threading

from . import db

actor_var = contextvars.ContextVar("actor", default="system")
ip_var = contextvars.ContextVar("ip", default=None)
_lock = threading.Lock()
GENESIS = "0" * 64


SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_log (
    id        INTEGER PRIMARY KEY,
    at        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    ip        TEXT,
    action    TEXT NOT NULL,
    entity    TEXT,
    entity_id TEXT,
    detail    TEXT,
    prev_hash TEXT NOT NULL,
    hash      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS audit_at ON audit_log(at);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
    BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def _digest(prev: str, at: str, actor: str, ip, action: str, entity, entity_id, detail) -> str:
    payload = json.dumps([prev, at, actor, ip, action, entity, entity_id, detail], separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def log(action: str, entity: str | None = None, entity_id=None, actor: str | None = None, **detail) -> None:
    actor = actor or actor_var.get()
    ip = ip_var.get()
    det = json.dumps(detail, separators=(",", ":"), default=str) if detail else None
    eid = None if entity_id is None else str(entity_id)
    with _lock:
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            last = conn.execute("SELECT hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS
            at = conn.execute(f"SELECT {db._NOW}").fetchone()[0]
            h = _digest(prev, at, actor, ip, action, entity, eid, det)
            conn.execute("INSERT INTO audit_log(at,actor,ip,action,entity,entity_id,detail,prev_hash,hash) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", (at, actor, ip, action, entity, eid, det, prev, h))
            conn.commit()
        finally:
            conn.close()


def verify() -> dict:
    prev, n = GENESIS, 0
    conn = db.connect()
    try:
        for r in conn.execute("SELECT * FROM audit_log ORDER BY id"):
            n += 1
            if r["prev_hash"] != prev:
                return {"ok": False, "checked": n, "broken_at": r["id"], "reason": "previous-hash mismatch (row removed?)"}
            if _digest(prev, r["at"], r["actor"], r["ip"], r["action"], r["entity"], r["entity_id"], r["detail"]) != r["hash"]:
                return {"ok": False, "checked": n, "broken_at": r["id"], "reason": "row contents changed"}
            prev = r["hash"]
    finally:
        conn.close()
    return {"ok": True, "checked": n, "head": prev}
