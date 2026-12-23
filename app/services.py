"""Shared write operations and the public (API / export) representation of each record.
Both the web UI and REST API go through here so webhooks fire the same way for both."""
import datetime as dt
import os

from . import audit, bill_rules, billing, crypto, db, webhooks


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
            "billing_rules": bill_rules.get(c["id"]) if c.get("billing_rules") else None,
            "created_at": iso(c["created_at"]), "updated_at": c["updated_at"]}


def matter_out(m: dict) -> dict:
    return {"id": m["id"], "uid": m["uid"], "client_id": m["client_id"], "client_uid": m.get("client_uid"),
            "client_name": m.get("client_name"), "name": m["name"], "number": m["number"],
            "client_matter_id": m["client_matter_id"], "rate_cents": m["rate_cents"], "rate": _money(m["rate_cents"]),
            "active": bool(m["active"]), "created_at": iso(m["created_at"]), "updated_at": m["updated_at"]}


MATTER_SQL = ("SELECT m.*, c.uid client_uid, c.name client_name FROM matters m JOIN clients c ON c.id=m.client_id")

ENTRY_SQL = ("SELECT t.*, c.uid client_uid, c.name client_name, c.code client_code, m.uid matter_uid, m.name matter_name, "
             "m.number matter_number, m.client_matter_id, i.uid invoice_uid, i.number invoice_number, i.status invoice_status, "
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
        "billed": t["invoice_id"] is not None and t.get("invoice_status") != "draft",
        "billed_tenths": t.get("billed_tenths"), "invoice_id": t["invoice_id"], "invoice_uid": t.get("invoice_uid"),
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


EXPENSE_SQL = ("SELECT x.*, c.uid client_uid, c.name client_name, c.code client_code, m.uid matter_uid, m.name matter_name, "
               "m.number matter_number, m.client_matter_id, i.uid invoice_uid, i.number invoice_number, i.status invoice_status, "
               "u.uid user_uid, u.name user_name FROM expenses x JOIN clients c ON c.id=x.client_id "
               "LEFT JOIN matters m ON m.id=x.matter_id LEFT JOIN users u ON u.id=x.user_id LEFT JOIN invoices i ON i.id=x.invoice_id")


def expense_out(x: dict) -> dict:
    return {"id": x["id"], "uid": x["uid"], "expense_date": x["expense_date"], "client_id": x["client_id"],
            "client_uid": x.get("client_uid"), "client_name": x.get("client_name"), "client_code": x.get("client_code"),
            "matter_id": x["matter_id"], "matter_uid": x.get("matter_uid"), "matter_name": x.get("matter_name"),
            "matter_number": x.get("matter_number"), "client_matter_id": x.get("client_matter_id"),
            "code": x["code"], "category": billing.EXPENSE_CODES.get(x["code"], x["code"]), "description": x["description"],
            "quantity": x["quantity"], "unit_cents": x["unit_cents"], "unit": _money(x["unit_cents"]),
            "amount_cents": x["amount_cents"], "amount": _money(x["amount_cents"]), "currency": currency(),
            "billed": x["invoice_id"] is not None and x.get("invoice_status") != "draft",
            "invoice_id": x["invoice_id"], "invoice_uid": x.get("invoice_uid"), "invoice_number": x.get("invoice_number"),
            "user_id": x["user_id"], "user_uid": x.get("user_uid"), "user_name": x.get("user_name"),
            "created_at": iso(x["created_at"]), "updated_at": x["updated_at"]}


def bill_line(t: dict) -> dict:
    """A time entry as it appears on a bill: billed time, amount and narrative, with what was worked alongside."""
    out, bt = entry_out(t), t.get("billed_tenths")
    out.update(line_type="fee", worked_tenths=t["tenths"], worked_amount=out["amount"], recorded_narrative=t["narrative"],
               no_charge=bt == 0, narrative=t.get("billed_narrative") or t["narrative"])
    shown = bt or t["tenths"]
    amt = billing.fee_cents(t)
    out.update(tenths=shown, hours=f"{shown / 10:.1f}", minutes=shown * 6, amount_cents=amt, amount=_money(amt))
    return out


def invoice_out(i: dict, lines: bool = False) -> dict:
    out = {"id": i["id"], "uid": i["uid"], "number": i["number"], "client_id": i["client_id"],
           "client_uid": i.get("client_uid"), "client_name": i.get("client_name"), "client_code": i.get("client_code"),
           "matter_id": i["matter_id"], "matter_uid": i.get("matter_uid"), "matter_name": i.get("matter_name"),
           "issued_date": i["issued_date"], "period_start": i["period_start"], "period_end": i["period_end"],
           "total_cents": i["total_cents"], "total": _money(i["total_cents"]), "currency": currency(),
           "line_count": i.get("line_count"), "total_hours": f"{(i.get('total_tenths') or 0) / 10:.1f}",
           "discount_cents": i.get("discount_cents") or 0, "discount": _money(i.get("discount_cents") or 0),
           "discount_note": i.get("discount_note"), "status": i.get("status") or "issued", "voided_at": i.get("voided_at"), "void_reason": i.get("void_reason"),
           "created_at": iso(i["created_at"]), "updated_at": i["updated_at"]}
    snap = None
    if i.get("lines_snapshot"):
        import json as _json
        snap = _json.loads(i["lines_snapshot"])
        out["line_count"] = len(snap)
        out["total_hours"] = f"{sum(0 if l.get('no_charge') else l['tenths'] for l in snap) / 10:.1f}"
    if lines:
        out["lines"] = snap if snap is not None else [
            bill_line(t) for t in db.query(ENTRY_SQL + " WHERE t.invoice_id=? ORDER BY t.work_date, t.id", (i["id"],))]
        import json as _json
        out["expenses"] = _json.loads(i["expenses_snapshot"]) if i.get("expenses_snapshot") else [
            expense_out(x) for x in db.query(EXPENSE_SQL + " WHERE x.invoice_id=? ORDER BY x.expense_date, x.id", (i["id"],))]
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


def set_billing_rules(cid: int, d: dict) -> dict:
    import json as _json
    get_client(cid)
    try:
        r = bill_rules.clean(d)
    except (ValueError, TypeError) as ex:
        raise Invalid(str(ex))
    db.execute("UPDATE clients SET billing_rules=? WHERE id=?", (None if bill_rules.is_default(r) else _json.dumps(r), cid))
    _event("client.updated", get_client(cid), billing_rules=True)
    return r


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


def _unlocked(row: dict, what: str) -> None:
    st = db.query("SELECT status, number FROM invoices WHERE id=?", (row["invoice_id"],), one=True)
    raise Conflict(f"{what} is on a draft bill; change it there or take it off the draft" if st and st["status"] == "draft" else
                   f"{what} is on an invoice; void the invoice first")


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
    return {**out, "issues": bill_rules.check_entry(out)}


def update_entry(tid: int, d: dict) -> dict:
    cur = db.query("SELECT * FROM time_entries WHERE id=?", (tid,), one=True)
    if not cur:
        raise NotFound(f"time entry {tid}")
    _may_touch(cur)
    if cur["invoice_id"]:
        _unlocked(cur, "Entry")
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
    return {**out, "issues": bill_rules.check_entry(out)}


def delete_entry(tid: int) -> None:
    cur = db.query("SELECT * FROM time_entries WHERE id=?", (tid,), one=True)
    if not cur:
        raise NotFound(f"time entry {tid}")
    _may_touch(cur)
    if cur["invoice_id"]:
        _unlocked(cur, "Entry")
    if on_hold(cur["client_id"], cur["matter_id"]):
        raise Conflict("Client or matter is on legal hold; records cannot be deleted")
    db.execute("DELETE FROM time_entries WHERE id=?", (tid,))
    if cur["email_id"] and not db.query("SELECT 1 FROM time_entries WHERE email_id=?", (cur["email_id"],), one=True):
        db.execute("UPDATE emails SET status='new' WHERE id=?", (cur["email_id"],))
    db.execute("UPDATE emails SET status='new', logged_entry_id=NULL WHERE logged_entry_id=?", (tid,))
    _event("time_entry.deleted", {"id": tid, "uid": cur["uid"]}, client_id=cur["client_id"], tenths=cur["tenths"],
           work_date=cur["work_date"])


# ---------------------------------------------------------------- expenses

def _expense_fields(d: dict, cur: dict | None = None) -> dict:
    cur = cur or {}
    code = (d.get("code", cur.get("code")) or "").strip().upper()
    if code not in billing.EXPENSE_CODES:
        raise Invalid("code must be a UTBMS expense code, E101 to E124")
    desc = (d.get("description", cur.get("description")) or "").strip()
    if not desc:
        raise Invalid("description is required")
    qty = float(d["quantity"]) if d.get("quantity") is not None else cur.get("quantity", 1.0)
    if d.get("unit_cents") is not None:
        unit = int(d["unit_cents"])
    elif d.get("unit") is not None:
        unit = _cents(d["unit"])
    elif d.get("amount") is not None:
        qty, unit = 1.0, _cents(d["amount"])
    else:
        unit = cur.get("unit_cents")
    if unit is None or not 0 < unit <= 100_000_000 or not 0 < qty <= 1_000_000:   # also refuses NaN
        raise Invalid("a quantity and unit price above zero are required")
    qty = round(qty, 2)
    amount = round(qty * unit)
    if not amount:
        raise Invalid("the amount comes to zero")
    return {"code": code, "description": desc[:500], "quantity": qty, "unit_cents": unit, "amount_cents": amount,
            "expense_date": _date(d.get("expense_date") or cur.get("expense_date"))}


def get_expense(xid: int) -> dict:
    x = db.query(EXPENSE_SQL + " WHERE x.id=?", (xid,), one=True)
    if not x:
        raise NotFound(f"expense {xid}")
    return expense_out(x)


def _expense_done(xid: int, event: str) -> dict:
    out = get_expense(xid)
    _event(event, out)
    return {**out, "issues": bill_rules.check_expense(out)}


def create_expense(d: dict) -> dict:
    cid = _resolve_client(d.get("client_id") or d.get("client_uid"))
    f = {**_expense_fields(d), "client_id": cid, "matter_id": _resolve_matter(d.get("matter_id") or d.get("matter_uid"), cid),
         "user_id": _resolve_user(d)}
    return _expense_done(db.execute(f"INSERT INTO expenses({','.join(f)}) VALUES({','.join('?' * len(f))})", tuple(f.values())),
                         "expense.created")


def _open_expense(xid: int) -> dict:
    cur = db.query("SELECT * FROM expenses WHERE id=?", (xid,), one=True)
    if not cur:
        raise NotFound(f"expense {xid}")
    _may_touch(cur)
    if cur["invoice_id"]:
        _unlocked(cur, "Expense")
    return cur


def update_expense(xid: int, d: dict) -> dict:
    cur = _open_expense(xid)
    f = _expense_fields(d, cur)
    f["client_id"] = _resolve_client(d.get("client_id") or d.get("client_uid")) if d.get("client_id") or d.get("client_uid") else cur["client_id"]
    f["matter_id"] = (_resolve_matter(d.get("matter_id") or d.get("matter_uid"), f["client_id"]) if "matter_id" in d or "matter_uid" in d
                      else cur["matter_id"] if f["client_id"] == cur["client_id"] else None)
    db.execute(f"UPDATE expenses SET {', '.join(f'{k}=?' for k in f)} WHERE id=? AND invoice_id IS NULL", (*f.values(), xid))
    return _expense_done(xid, "expense.updated")


def delete_expense(xid: int) -> None:
    cur = _open_expense(xid)
    if on_hold(cur["client_id"], cur["matter_id"]):
        raise Conflict("Client or matter is on legal hold; records cannot be deleted")
    db.execute("DELETE FROM expenses WHERE id=? AND invoice_id IS NULL", (xid,))
    _event("expense.deleted", {"id": xid, "uid": cur["uid"]}, client_id=cur["client_id"], amount_cents=cur["amount_cents"])


# ---------------------------------------------------------------- invoices: draft, issue, void

def _lines(iid: int) -> list[dict]:
    return [bill_line(t) for t in db.query(ENTRY_SQL + " WHERE t.invoice_id=? ORDER BY t.work_date, t.id", (iid,))]


def _draft(iid: int) -> dict:
    i = db.query("SELECT * FROM invoices WHERE id=?", (iid,), one=True)
    if not i:
        raise NotFound(f"invoice {iid}")
    if i["status"] != "draft":
        raise Conflict("This bill has already been issued. Void it to make changes.")
    return i


def bill_issues(iid: int, lines: list[dict] | None = None) -> dict:
    """Client-rule problems on a draft, by line id."""
    inv = db.query("SELECT client_id FROM invoices WHERE id=?", (iid,), one=True)
    rules = bill_rules.get(inv["client_id"])
    ent = {}
    for ln in lines if lines is not None else _lines(iid):
        if ln["no_charge"]:
            continue
        if found := bill_rules.check_entry(ln, rules):
            ent[ln["id"]] = found
    exp = {x["id"]: f for x in db.query("SELECT * FROM expenses WHERE invoice_id=?", (iid,)) if (f := bill_rules.check_expense(x, rules))}
    return {"mode": rules["mode"], "entries": ent, "expenses": exp, "count": sum(map(len, ent.values())) + sum(map(len, exp.values()))}


def get_draft(iid: int) -> dict:
    _draft(iid)
    out = get_invoice(iid, lines=True)
    return {**out, **{k: v for k, v in billing.totals(None, iid).items()}, "issues": bill_issues(iid, out["lines"])}


def create_draft(client_id: int, matter_id: int | None, start: str, end: str) -> dict:
    cid = _resolve_client(client_id)
    mid = _resolve_matter(matter_id, cid)
    if not start or not end or _date(start) > _date(end):
        raise Invalid("choose a start and end date")
    try:
        iid = billing.create_draft(cid, mid, _date(start), _date(end))
    except ValueError as ex:
        raise Invalid(str(ex))
    audit.log("invoice.draft_created", "invoice", iid, client_id=cid)
    return get_draft(iid)


def update_draft(iid: int, d: dict) -> dict:
    """d: lines [{id, billed_hours?, no_charge?, narrative?}], remove_entries, remove_expenses, discount, discount_note.
    Everything is checked first, then saved together."""
    _draft(iid)
    cur = {t["id"]: t for t in db.query("SELECT * FROM time_entries WHERE invoice_id=?", (iid,))}
    changed, writes = 0, []
    for ln in d.get("lines") or []:
        t = cur.get(ln.get("id"))
        if not t:
            raise Invalid("that line isn't on this bill")
        bt, bn = t["billed_tenths"], t["billed_narrative"]
        if ln.get("no_charge"):
            bt = 0
        elif ln.get("billed_hours") is not None:
            bt = int(round(float(ln["billed_hours"]) * 10))
            if not 1 <= bt <= t["tenths"]:
                raise Invalid(f"Billed time must be between 0.1 and the {t['tenths'] / 10:.1f} hours worked. To bill nothing, use No charge.")
            bt = None if bt == t["tenths"] else bt
        elif ln.get("no_charge") is False and bt == 0:
            bt = None
        if ln.get("narrative") is not None:
            text = ln["narrative"].strip()
            if not text:
                raise Invalid("narrative is required")
            bn = None if text == t["narrative"] else text
        if (bt, bn) != (t["billed_tenths"], t["billed_narrative"]):
            writes.append(("UPDATE time_entries SET billed_tenths=?, billed_narrative=? WHERE id=? AND invoice_id=?", (bt, bn, t["id"], iid)))
            changed += 1
    for tid in d.get("remove_entries") or []:
        writes.append(("UPDATE time_entries SET invoice_id=NULL, billed_tenths=NULL, billed_narrative=NULL WHERE id=? AND invoice_id=?", (tid, iid)))
    for xid in d.get("remove_expenses") or []:
        writes.append(("UPDATE expenses SET invoice_id=NULL WHERE id=? AND invoice_id=?", (xid, iid)))
    if "discount" in d and d["discount"] is not None:
        c = _cents(d["discount"]) or 0
        if c < 0:
            raise Invalid("a discount can't be negative")
        writes.append(("UPDATE invoices SET discount_cents=? WHERE id=?", (c, iid)))
    if "discount_note" in d:
        writes.append(("UPDATE invoices SET discount_note=? WHERE id=?", ((d["discount_note"] or "").strip()[:200] or None, iid)))
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM invoices WHERE id=? AND status='draft'", (iid,)).fetchone():
            raise Conflict("This bill was just issued by someone else.")
        for sql, args in writes:
            conn.execute(sql, args)
        t = billing.totals(conn, iid)
        if t["discount_cents"] > t["fees_cents"]:
            raise Invalid("The discount is larger than the fees on this bill")
        conn.execute("UPDATE invoices SET total_cents=? WHERE id=?", (t["total_cents"], iid))
        conn.commit()
    finally:
        conn.close()
    audit.log("invoice.draft_edited", "invoice", iid, lines_changed=changed, removed=len(d.get("remove_entries") or []) + len(d.get("remove_expenses") or []),
              **({"discount": t["discount_cents"]} if "discount" in d else {}))
    return get_draft(iid)


def discard_draft(iid: int) -> None:
    _draft(iid)
    if not billing.discard_draft(iid):
        raise Conflict("This bill was just issued by someone else.")
    audit.log("invoice.draft_discarded", "invoice", iid)


def issue_draft(iid: int, override: str | None = None) -> dict:
    _draft(iid)
    lines = _lines(iid)
    if not lines and not db.query("SELECT 1 FROM expenses WHERE invoice_id=?", (iid,), one=True):
        raise Invalid("This bill is empty")
    issues = bill_issues(iid, lines)
    override = (override or "").strip()
    if issues["mode"] == "block" and issues["count"] and not override:
        raise Conflict(f"{issues['count']} line problem(s) break this client's billing rules. Fix them, or issue anyway with a reason.")
    if not billing.number_draft(iid):
        raise Conflict("This bill was just issued by someone else.")
    # Keep an exact copy of the bill as rendered (RPC 1.15-style "copies of all bills rendered"), so later
    # edits, voids or rate changes never alter what the client received.
    import json as _json
    exp = [expense_out(x) for x in db.query(EXPENSE_SQL + " WHERE x.invoice_id=? ORDER BY x.expense_date, x.id", (iid,))]
    db.execute("UPDATE invoices SET html_snapshot=?, ledes_snapshot=?, lines_snapshot=?, expenses_snapshot=? WHERE id=?",
               (billing.invoice_html(iid), billing.invoice_ledes(iid), _json.dumps(_lines(iid)), _json.dumps(exp), iid))
    out = get_invoice(iid, lines=True)
    _event("invoice.created", out, number=out["number"], total=out["total"],
           **({"rule_problems": issues["count"], "override_reason": override[:300]} if issues["count"] and override else {}))
    return out


def create_invoice(client_id: int, matter_id: int | None, start: str, end: str, override: str | None = None) -> dict:
    """Bill straight away (the API's one-step path). A refusal leaves nothing behind."""
    d = create_draft(client_id, matter_id, start, end)
    try:
        return issue_draft(d["id"], override)
    except Exception:
        billing.discard_draft(d["id"])
        raise


def void_invoice(iid: int, reason: str | None = None) -> None:
    """Voiding never deletes: the invoice and its snapshot stay on record marked VOID; its time returns to unbilled."""
    inv = db.query("SELECT * FROM invoices WHERE id=?", (iid,), one=True)
    if not inv:
        raise NotFound(f"invoice {iid}")
    if inv["status"] == "void":
        raise Conflict("invoice is already void")
    if inv["status"] == "draft":
        raise Conflict("That is a draft; discard it instead")
    entry_ids = [r["id"] for r in db.query("SELECT id FROM time_entries WHERE invoice_id=?", (iid,))]
    billing.void_invoice(iid, reason)
    _event("invoice.voided", {"id": iid, "uid": inv["uid"], "number": inv["number"], "released_entry_ids": entry_ids},
           reason=reason)
