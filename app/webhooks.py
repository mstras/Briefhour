"""Outgoing webhooks: signed JSON events, queued in SQLite and retried with backoff.

Signature header (verify on the receiving side):
    X-Briefhour-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>
Reject anything older than a few minutes and compare in constant time.
"""
import datetime as dt
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
import uuid

from . import crypto, db

log = logging.getLogger("webhooks")
EVENTS = ["expense.created", "expense.updated", "expense.deleted", "client.created", "client.updated", "matter.created", "matter.updated",
          "time_entry.created", "time_entry.updated", "time_entry.deleted",
          "invoice.created", "invoice.voided", "flat_fee.created", "flat_fee.deleted", "payment.recorded", "payment.reversed",
          "dispute.opened", "dispute.appealed", "dispute.closed", "ping"]
MAX_ATTEMPTS = 8
_wake = threading.Event()


def new_secret() -> str:
    return "whsec_" + secrets.token_urlsafe(24)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def emit(event: str, data: dict, only_webhook: int | None = None) -> int:
    hooks = db.query("SELECT * FROM webhooks WHERE active=1" + (" AND id=?" if only_webhook else ""),
                     (only_webhook,) if only_webhook else ())
    n = 0
    for h in hooks:
        wanted = h["events"].split()
        if event != "ping" and "*" not in wanted and event not in wanted:
            continue
        eid = "evt_" + uuid.uuid4().hex
        body = json.dumps({"id": eid, "type": event, "created_at": _now(), "data": data}, separators=(",", ":"))
        db.execute("INSERT INTO webhook_deliveries(webhook_id,event_id,event,payload) VALUES(?,?,?,?)",
                   (h["id"], eid, event, body))
        n += 1
    if n:
        _wake.set()
    return n


def sign(secret: str, body: str, ts: int | None = None) -> str:
    ts = ts or int(time.time())
    mac = hmac.new(secret.encode(), f"{ts}.{body}".encode(), hashlib.sha256).hexdigest()
    return f"t={ts},v1={mac}"


def _deliver(d: dict, hook: dict) -> None:
    sig = sign(hook["secret"], d["payload"])
    req = urllib.request.Request(hook["url"], data=d["payload"].encode(), method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "Briefhour-Webhooks/1",
        "X-Briefhour-Event": d["event"], "X-Briefhour-Delivery": d["event_id"],
        "X-Briefhour-Signature": sig,
        # the old header names, so receivers set up under the name PointOne keep working
        "X-PointOne-Event": d["event"], "X-PointOne-Delivery": d["event_id"], "X-PointOne-Signature": sig})
    code, err = None, None
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            code = r.status
    except urllib.error.HTTPError as e:
        code, err = e.code, f"HTTP {e.code}"
    except Exception as e:
        err = str(e)[:300]
    attempts = d["attempts"] + 1
    if code and 200 <= code < 300:
        db.execute("UPDATE webhook_deliveries SET status='delivered', attempts=?, last_code=?, last_error=NULL, "
                   "delivered_at=datetime('now') WHERE id=?", (attempts, code, d["id"]))
    elif attempts >= MAX_ATTEMPTS or (code and 400 <= code < 500 and code not in (408, 409, 425, 429)):
        db.execute("UPDATE webhook_deliveries SET status='failed', attempts=?, last_code=?, last_error=? WHERE id=?",
                   (attempts, code, err, d["id"]))
    else:
        delay = min(30 * 2 ** (attempts - 1), 6 * 3600)  # 30s, 1m, 2m, 4m … capped at 6h
        db.execute("UPDATE webhook_deliveries SET attempts=?, last_code=?, last_error=?, "
                   "next_at=datetime('now', ?) WHERE id=?", (attempts, code, err, f"+{delay} seconds", d["id"]))


def run_due(limit: int = 50) -> int:
    due = db.query("SELECT d.*, h.url, h.secret FROM webhook_deliveries d JOIN webhooks h ON h.id=d.webhook_id "
                   "WHERE d.status='pending' AND d.next_at <= datetime('now') AND h.active=1 ORDER BY d.id LIMIT ?",
                   (limit,))
    for d in due:
        _deliver(d, {"url": d["url"], "secret": crypto.dec(d["secret"])})
    return len(due)


def redeliver(delivery_id: int) -> None:
    db.execute("UPDATE webhook_deliveries SET status='pending', next_at=datetime('now') WHERE id=?", (delivery_id,))
    _wake.set()


def start_worker() -> None:
    def loop():
        while True:
            try:
                run_due()
            except Exception:
                log.exception("webhook worker")
            _wake.wait(15)
            _wake.clear()

    threading.Thread(target=loop, daemon=True, name="webhooks").start()
