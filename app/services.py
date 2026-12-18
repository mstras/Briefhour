"""Shared write operations and the public (API / export) representation of each record.
Both the web UI and REST API go through here so webhooks fire the same way for both."""
import datetime as dt
import os

from . import audit, billing, crypto, db, webhooks


def _event(event: str, data: dict, **extra) -> None:
    """Every write is both announced (webhooks) and recorded (audit trail)."""
    webhooks.emit(event, data)
    audit.log(event, event.split(".")[0], data.get("id"), **extra)


def on_hold(client_id: int | None, matter_id: int | None = None) -> bool:
    if client_id and db.query("SELECT 1 FROM clients WHERE id=? AND legal_hold=1", (client_id,), one=True):
        return True
    return bool(matter_id and db.query("SELECT 1 FROM matters WHERE id=? AND legal_hold=1", (matter_id,), one=True))


class NotFound(Exception):
    pass


class Forbidden(Exception):
    pass


class Conflict(Exception):
    pass


class Invalid(Exception):
    pass


def currency() -> str:
    return os.environ.get("CURRENCY", "USD")


def _money(c) -> str | None:
    return None if c is None else f"{c / 100:.2f}"


def iso(ts):
    """SQLite 'YYYY-MM-DD HH:MM:SS' (UTC) → ISO 8601 with Z, matching updated_at."""
    if not ts or "T" in ts:
        return ts
    return ts.replace(" ", "T") + "Z"


def _cents(v):
    return None if v in (None, "") else int(round(float(v) * 100))


# ---------------------------------------------------------------- public shapes

def client_out(c: dict) -> dict:
    return {"id": c["id"], "uid": c["uid"], "name": c["name"], "code": c["code"],
            "rate_cents": c["rate_cents"], "rate": _money(c["rate_cents"]), "currency": currency(),
            "billing_email": c["billing_email"], "address": c["address"], "active": bool(c["active"]),
            "created_at": iso(c["created_at"]), "updated_at": c["updated_at"]}


def matter_out(m: dict) -> dict:
    return {"id": m["id"], "uid": m["uid"], "client_id": m["client_id"], "client_uid": m.get("client_uid"),
            "client_name": m.get("client_name"), "name": m["name"], "number": m["number"],
            "client_matter_id": m["client_matter_id"], "rate_cents": m["rate_cents"], "rate": _money(m["rate_cents"]),
            "active": bool(m["active"]), "created_at": iso(m["created_at"]), "updated_at": m["updated_at"]}


MATTER_SQL = ("SELECT m.*, c.uid client_uid, c.name client_name FROM matters m JOIN clients c ON c.id=m.client_id")

ENTRY_SQL = ("SELECT t.*, c.uid client_uid, c.name client_name, c.code client_code, m.uid matter_uid, m.name matter_name, "
             "m.number matter_number, m.client_matter_id, i.uid invoice_uid, i.number invoice_number, "
             "e.subject email_subject, e.message_id email_message_id, e.folder email_folder, e.from_addr email_from, "
             "e.sent_at email_sent_at, u.uid user_uid, u.name tk_name, u.email tk_email, u.timekeeper_id tk_id, "
             "u.timekeeper_class tk_class "
             "FROM time_entries t JOIN clients c ON c.id=t.client_id LEFT JOIN matters m ON m.id=t.matter_id "
             "LEFT JOIN users u ON u.id=t.user_id "
             "LEFT JOIN invoices i ON i.id=t.invoice_id LEFT JOIN emails e ON e.id=t.email_id")


def entry_out(t: dict) -> dict:
    amount = db.amount_cents(t["tenths"], t["rate_cents"])
    f = billing.firm()
    return {
        "id": t["id"], "uid": t["uid"], "work_date": t["work_date"],
        "client_id": t["client_id"], "client_uid": t.get("client_uid"), "client_name": t.get("client_name"),
        "client_code": t.get("client_code"),
        "matter_id": t["matter_id"], "matter_uid": t.get("matter_uid"), "matter_name": t.get("matter_name"),
        "matter_number": t.get("matter_number"), "client_matter_id": t.get("client_matter_id"),
        "tenths": t["tenths"], "hours": f"{t['tenths'] / 10:.1f}", "minutes": t["tenths"] * 6,
        "rate_cents": t["rate_cents"], "rate": _money(t["rate_cents"]),
        "amount_cents": amount, "amount": _money(amount), "currency": currency(),
        "narrative": t["narrative"], "task_code": t["task_code"], "activity_code": t["activity_code"],
        "billed": t["invoice_id"] is not None, "invoice_id": t["invoice_id"], "invoice_uid": t.get("invoice_uid"),
        "invoice_number": t.get("invoice_number"),
        "user_id": t.get("user_id"), "user_uid": t.get("user_uid"),
        "timekeeper": {"id": t.get("tk_id") or f["timekeeper_id"], "name": t.get("tk_name") or f["timekeeper_name"],
                       "classification": t.get("tk_class") or f["timekeeper_class"], "email": t.get("tk_email")},
        "source": ({"type": "email", "email_id": t["email_id"], "subject": t.get("email_subject"),
                    "message_id": t.get("email_message_id"), "folder": t.get("email_folder"),
                    "from": t.get("email_from"), "sent_at": t.get("email_sent_at")}
                   if t["email_id"] else {"type": "manual"}),
        "created_at": iso(t["created_at"]), "updated_at": t["updated_at"],
    }


INVOICE_SQL = ("SELECT i.*, c.uid client_uid, c.name client_name, c.code client_code, m.uid matter_uid, m.name matter_name, "
               "(SELECT COUNT(*) FROM time_entries t WHERE t.invoice_id=i.id) line_count, "
               "(SELECT SUM(tenths) FROM time_entries t WHERE t.invoice_id=i.id) total_tenths "
               "FROM invoices i JOIN clients c ON c.id=i.client_id LEFT JOIN matters m ON m.id=i.matter_id")


def invoice_out(i: dict, lines: bool = False) -> dict:
    out = {"id": i["id"], "uid": i["uid"], "number": i["number"], "client_id": i["client_id"],
           "client_uid": i.get("client_uid"), "client_name": i.get("client_name"), "client_code": i.get("client_code"),
           "matter_id": i["matter_id"], "matter_uid": i.get("matter_uid"), "matter_name": i.get("matter_name"),
           "issued_date": i["issued_date"], "period_start": i["period_start"], "period_end": i["period_end"],
           "total_cents": i["total_cents"], "total": _money(i["total_cents"]), "currency": currency(),
           "line_count": i.get("line_count"), "total_hours": f"{(i.get('total_tenths') or 0) / 10:.1f}",
           "status": i.get("status") or "issued", "voided_at": i.get("voided_at"), "void_reason": i.get("void_reason"),
           "created_at": iso(i["created_at"]), "updated_at": i["updated_at"]}
    snap = None
    if i.get("lines_snapshot"):
        import json as _json
        snap = _json.loads(i["lines_snapshot"])
        out["line_count"] = len(snap)
        out["total_hours"] = f"{sum(l['tenths'] for l in snap) / 10:.1f}"
    if lines:
        out["lines"] = snap if snap is not None else [
            entry_out(t) for t in db.query(ENTRY_SQL + " WHERE t.invoice_id=? ORDER BY t.work_date, t.id", (i["id"],))]
    return out


def get_client(cid: int) -> dict:
    c = db.query("SELECT * FROM clients WHERE id=?", (cid,), one=True)
    if not c:
        raise NotFound(f"client {cid}")
    return client_out(c)


def get_matter(mid: int) -> dict:
    m = db.query(MATTER_SQL + " WHERE m.id=?", (mid,), one=True)
    if not m:
        raise NotFound(f"matter {mid}")
    return matter_out(m)


def get_entry(tid: int) -> dict:
    t = db.query(ENTRY_SQL + " WHERE t.id=?", (tid,), one=True)
    if not t:
        raise NotFound(f"time entry {tid}")
    return entry_out(t)


def get_invoice(iid: int, lines: bool = True) -> dict:
    i = db.query(INVOICE_SQL + " WHERE i.id=?", (iid,), one=True)
    if not i:
        raise NotFound(f"invoice {iid}")
    return invoice_out(i, lines)


# ---------------------------------------------------------------- writes

def _resolve_client(ref) -> int:
    """Accept an integer id or a uid string."""
    if ref is None:
        raise Invalid("client is required")
    row = db.query("SELECT id FROM clients WHERE id=? OR uid=?", (ref if isinstance(ref, int) else -1, str(ref)), one=True)
    if not row:
        raise Invalid(f"unknown client {ref}")
    return row["id"]


def _resolve_matter(ref, client_id: int) -> int | None:
    if ref in (None, ""):
        return None
    row = db.query("SELECT id, client_id FROM matters WHERE id=? OR uid=?", (ref if isinstance(ref, int) else -1, str(ref)),
                   one=True)
    if not row:
        raise Invalid(f"unknown matter {ref}")
    if row["client_id"] != client_id:
        raise Invalid("matter belongs to a different client")
    return row["id"]


def create_client(d: dict) -> dict:
    if not (d.get("name") or "").strip():
        raise Invalid("name is required")
    cid = db.execute("INSERT INTO clients(name,code,rate_cents,billing_email,address,active) VALUES(?,?,?,?,?,?)",
                     (d["name"].strip(), d.get("code"), d.get("rate_cents", _cents(d.get("rate"))),
                      d.get("billing_email"), d.get("address"), int(d.get("active", True))))
    out = get_client(cid)
    _event("client.created", out)
    return out


def update_client(cid: int, d: dict) -> dict:
    cur = db.query("SELECT * FROM clients WHERE id=?", (cid,), one=True)
    if not cur:
        raise NotFound(f"client {cid}")
    if "rate" in d and "rate_cents" not in d:
        d["rate_cents"] = _cents(d["rate"])
    fields = {k: d[k] for k in ("name", "code", "rate_cents", "billing_email", "address", "active") if k in d}
    if "active" in fields:
        fields["active"] = int(bool(fields["active"]))
    if fields:
        db.execute(f"UPDATE clients SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), cid))
    out = get_client(cid)
    _event("client.updated", out)
    return out


def create_matter(d: dict) -> dict:
    cid = _resolve_client(d.get("client_id") or d.get("client_uid"))
    if not (d.get("name") or "").strip():
        raise Invalid("name is required")
    mid = db.execute("INSERT INTO matters(client_id,name,number,client_matter_id,rate_cents,active) VALUES(?,?,?,?,?,?)",
                     (cid, d["name"].strip(), d.get("number"), d.get("client_matter_id"),
                      d.get("rate_cents", _cents(d.get("rate"))), int(d.get("active", True))))
    out = get_matter(mid)
    _event("matter.created", out)
    return out


def update_matter(mid: int, d: dict) -> dict:
    cur = db.query("SELECT * FROM matters WHERE id=?", (mid,), one=True)
    if not cur:
        raise NotFound(f"matter {mid}")
    if "rate" in d and "rate_cents" not in d:
        d["rate_cents"] = _cents(d["rate"])
    if "client_id" in d or "client_uid" in d:
        d["client_id"] = _resolve_client(d.get("client_id") or d.get("client_uid"))
    fields = {k: d[k] for k in ("client_id", "name", "number", "client_matter_id", "rate_cents", "active") if k in d}
    if "active" in fields:
        fields["active"] = int(bool(fields["active"]))
    if fields:
        db.execute(f"UPDATE matters SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), mid))
    out = get_matter(mid)
    _event("matter.updated", out)
    return out


def _tenths(d: dict) -> int:
    if d.get("tenths") is not None:
        t = int(d["tenths"])
    elif d.get("hours") is not None:
        t = int(round(float(d["hours"]) * 10))
    elif d.get("minutes") is not None:
        t = -(-int(d["minutes"]) // 6)  # round up to the next tenth
    else:
        raise Invalid("tenths, hours or minutes is required")
    if not 1 <= t <= 240:
        raise Invalid("time must be between 0.1 and 24.0 hours")
    return t


def _date(v) -> str:
    if not v:
        return dt.date.today().isoformat()
    try:
        return dt.date.fromisoformat(str(v)[:10]).isoformat()
    except ValueError:
        raise Invalid("work_date must be YYYY-MM-DD")


def _resolve_user(d: dict) -> int | None:
    """Whose time this is. UI users log their own time unless they may edit everyone's; the API may name anyone."""
    from . import accounts
    me = accounts.me()
    ref = d.get("user_id") or d.get("user_uid")
    if ref in (None, ""):
        if me:
            return me["id"]
        return d.get("_default_user_id")
    row = db.query("SELECT id FROM users WHERE (id=? OR uid=?) AND active=1", (ref if isinstance(ref, int) else -1, str(ref)), one=True)
    if not row:
        raise Invalid(f"unknown timekeeper {ref}")
    if me and row["id"] != me["id"] and not accounts.can("time.edit_all", me):
        raise Forbidden("you can only log your own time")
    return row["id"]


def _may_touch(entry: dict) -> None:
    from . import accounts
    me = accounts.me()
    if me and entry.get("user_id") != me["id"] and not accounts.can("time.edit_all", me):
        raise Forbidden("you can only change your own time entries")


def create_entry(d: dict) -> dict:
    cid = _resolve_client(d.get("client_id") or d.get("client_uid"))
    mid = _resolve_matter(d.get("matter_id") or d.get("matter_uid"), cid)
    user_id = _resolve_user(d)
    narrative = (d.get("narrative") or "").strip()
    if not narrative:
        raise Invalid("narrative is required")
    tenths = _tenths(d)
    rate = d["rate_cents"] if d.get("rate_cents") is not None else (
        _cents(d["rate"]) if d.get("rate") is not None else billing.resolve_rate(cid, mid, user_id))
    email_id = d.get("email_id")
    if email_id:
        from . import accounts
        me = accounts.me()
        owner = db.query("SELECT user_id FROM emails WHERE id=?", (email_id,), one=True)
        if not owner or (me and owner["user_id"] != me["id"]):
            raise Invalid("unknown email")
    tid = db.execute(
        "INSERT INTO time_entries(user_id,email_id,client_id,matter_id,work_date,tenths,rate_cents,narrative,dictation_raw,"
        "task_code,activity_code) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, email_id, cid, mid, _date(d.get("work_date")), tenths, rate, narrative, crypto.enc(d.get("dictation_raw")),
         (d.get("task_code") or None), (d.get("activity_code") or None)))
    if email_id:
        db.execute("UPDATE emails SET status='logged', client_id=COALESCE(client_id,?), matter_id=COALESCE(matter_id,?) "
                   "WHERE id=?", (cid, mid, email_id))
    out = get_entry(tid)
    _event("time_entry.created", out)
    return out


def update_entry(tid: int, d: dict) -> dict:
    cur = db.query("SELECT * FROM time_entries WHERE id=?", (tid,), one=True)
    if not cur:
        raise NotFound(f"time entry {tid}")
    _may_touch(cur)
    if cur["invoice_id"]:
        raise Conflict("Entry is on an invoice; void the invoice first")
    user_id = _resolve_user(d) if ("user_id" in d or "user_uid" in d) and (d.get("user_id") or d.get("user_uid")) else cur["user_id"]
    cid = _resolve_client(d.get("client_id") or d.get("client_uid")) if ("client_id" in d or "client_uid" in d) else cur["client_id"]
    mid = (_resolve_matter(d.get("matter_id") or d.get("matter_uid"), cid)
           if ("matter_id" in d or "matter_uid" in d) else (cur["matter_id"] if cid == cur["client_id"] else None))
    tenths = _tenths(d) if any(k in d for k in ("tenths", "hours", "minutes")) else cur["tenths"]
    narrative = d["narrative"].strip() if d.get("narrative") is not None else cur["narrative"]
    if not narrative:
        raise Invalid("narrative is required")
    if d.get("rate_cents") is not None:
        rate = d["rate_cents"]
    elif d.get("rate") is not None:
        rate = _cents(d["rate"])
    elif cid != cur["client_id"] or mid != cur["matter_id"] or user_id != cur["user_id"]:
        rate = billing.resolve_rate(cid, mid, user_id)
    else:
        rate = cur["rate_cents"]
    db.execute("UPDATE time_entries SET user_id=?,client_id=?,matter_id=?,work_date=?,tenths=?,rate_cents=?,narrative=?,"
               "task_code=?,activity_code=? WHERE id=?",
               (user_id, cid, mid, _date(d.get("work_date") or cur["work_date"]), tenths, rate, narrative,
                d["task_code"] or None if "task_code" in d else cur["task_code"],
                d["activity_code"] or None if "activity_code" in d else cur["activity_code"], tid))
    out = get_entry(tid)
    _event("time_entry.updated", out)
    return out


def delete_entry(tid: int) -> None:
    cur = db.query("SELECT * FROM time_entries WHERE id=?", (tid,), one=True)
    if not cur:
        raise NotFound(f"time entry {tid}")
    _may_touch(cur)
    if cur["invoice_id"]:
        raise Conflict("Entry is on an invoice; void the invoice first")
    if on_hold(cur["client_id"], cur["matter_id"]):
        raise Conflict("Client or matter is on legal hold; records cannot be deleted")
    db.execute("DELETE FROM time_entries WHERE id=?", (tid,))
    if cur["email_id"] and not db.query("SELECT 1 FROM time_entries WHERE email_id=?", (cur["email_id"],), one=True):
        db.execute("UPDATE emails SET status='new' WHERE id=?", (cur["email_id"],))
    _event("time_entry.deleted", {"id": tid, "uid": cur["uid"]}, client_id=cur["client_id"], tenths=cur["tenths"],
           work_date=cur["work_date"])


def create_invoice(client_id: int, matter_id: int | None, start: str, end: str) -> dict:
    try:
        iid = billing.create_invoice(client_id, matter_id, start, end)
    except ValueError as ex:
        raise Invalid(str(ex))
    # Keep an exact copy of the bill as rendered (RPC 1.15-style "copies of all bills rendered"), so later
    # edits, voids or rate changes never alter what the client received.
    lines = [entry_out(t) for t in db.query(ENTRY_SQL + " WHERE t.invoice_id=? ORDER BY t.work_date, t.id", (iid,))]
    import json as _json
    db.execute("UPDATE invoices SET html_snapshot=?, ledes_snapshot=?, lines_snapshot=? WHERE id=?",
               (billing.invoice_html(iid), billing.invoice_ledes(iid), _json.dumps(lines), iid))
    out = get_invoice(iid, lines=True)
    _event("invoice.created", out, number=out["number"], total=out["total"])
    return out


def void_invoice(iid: int, reason: str | None = None) -> None:
    """Voiding never deletes: the invoice and its snapshot stay on record marked VOID; its time returns to unbilled."""
    inv = db.query("SELECT * FROM invoices WHERE id=?", (iid,), one=True)
    if not inv:
        raise NotFound(f"invoice {iid}")
    if inv["status"] == "void":
        raise Conflict("invoice is already void")
    entry_ids = [r["id"] for r in db.query("SELECT id FROM time_entries WHERE invoice_id=?", (iid,))]
    billing.void_invoice(iid, reason)
    _event("invoice.voided", {"id": iid, "uid": inv["uid"], "number": inv["number"], "released_entry_ids": entry_ids},
           reason=reason)
