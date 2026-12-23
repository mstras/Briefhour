"""What clients owe: payments against issued invoices, what's overdue, statements and reminder wording.

Payments are never edited or deleted. A mistake is reversed with a reason, so the history stays complete.
Briefhour never sends anything to a client: it prepares the reminder and a person sends it from their own email."""
import datetime as dt

from . import accounts, audit, billing, config, db, services

METHODS = ("check", "card", "ach", "wire", "cash", "other")
_SETTLED = "COALESCE((SELECT SUM(p.amount_cents) FROM payments p WHERE p.invoice_id=i.id AND p.reversed_at IS NULL),0)"


def due_date(inv: dict) -> str:
    """Bills issued before due dates existed are judged by today's setting."""
    return inv.get("due_date") or (dt.date.fromisoformat(inv["issued_date"]) + dt.timedelta(days=int(config.get("PAYMENT_DAYS")))).isoformat()


def state(inv: dict, today: str | None = None) -> dict:
    """inv needs total_cents, settled_cents, status, issued_date, due_date."""
    settled = inv.get("settled_cents") or 0
    bal = inv["total_cents"] - settled if inv["status"] == "issued" else 0
    due = due_date(inv)
    late = (dt.date.fromisoformat(today or dt.date.today().isoformat()) - dt.date.fromisoformat(due)).days
    st = None if inv["status"] != "issued" else "paid" if bal <= 0 else "overdue" if late > 0 else "partial" if settled else "open"
    return {"settled_cents": settled, "balance_cents": bal, "disputed_cents": min(max(bal, 0), inv.get("disputed_cents") or 0), "due_date": due, "payment_status": st, "days_overdue": max(0, late) if bal > 0 else 0}


def _open_rows(client_id: int | None = None) -> list[dict]:
    rows = db.query(f"SELECT i.*, c.name client_name, c.billing_email, m.name matter_name, {_SETTLED} settled_cents, {services.DISPUTED} disputed_cents FROM invoices i "
                    "JOIN clients c ON c.id=i.client_id LEFT JOIN matters m ON m.id=i.matter_id WHERE i.status='issued'"
                    + (" AND i.client_id=?" if client_id else "") + " ORDER BY i.issued_date, i.id", (client_id,) if client_id else ())
    return [r for r in ({**r, **state(r)} for r in rows) if r["balance_cents"] > 0]


BUCKETS = ("current", "1-30", "31-60", "61-90", "90+")


def _bucket(days: int) -> str:
    return BUCKETS[0 if days <= 0 else 1 if days <= 30 else 2 if days <= 60 else 3 if days <= 90 else 4]


def aging() -> dict:
    """Open balances by client, in the usual 30-day steps past due."""
    by: dict[int, dict] = {}
    total = dict.fromkeys(BUCKETS, 0)
    for r in _open_rows():
        c = by.setdefault(r["client_id"], {"client_id": r["client_id"], "client_name": r["client_name"], "email": r["billing_email"],
                                           "buckets": dict.fromkeys(BUCKETS, 0), "balance_cents": 0, "overdue_cents": 0,
                                           "disputed_cents": 0, "to_chase_cents": 0, "invoices": 0, "reminded_at": None})
        b = _bucket(r["days_overdue"])
        c["buckets"][b] += r["balance_cents"]
        total[b] += r["balance_cents"]
        c["balance_cents"] += r["balance_cents"]
        c["overdue_cents"] += r["balance_cents"] if r["days_overdue"] else 0
        c["disputed_cents"] += r["disputed_cents"]
        c["to_chase_cents"] += r["balance_cents"] - r["disputed_cents"] if r["days_overdue"] else 0
        c["invoices"] += 1
        c["reminded_at"] = max(filter(None, (c["reminded_at"], r["reminded_at"])), default=None)
    rows = sorted(by.values(), key=lambda c: (-c["overdue_cents"], -c["balance_cents"]))
    return {"buckets": list(BUCKETS), "clients": rows, "totals": total, "balance_cents": sum(total.values()),
            "overdue_cents": sum(c["overdue_cents"] for c in rows), "disputed_cents": sum(c["disputed_cents"] for c in rows)}


# ---------------------------------------------------------------- payments

PAYMENT_SQL = ("SELECT p.*, i.number invoice_number, i.uid invoice_uid, i.client_id, c.uid client_uid, c.name client_name, u.name user_name "
               "FROM payments p JOIN invoices i ON i.id=p.invoice_id JOIN clients c ON c.id=i.client_id LEFT JOIN users u ON u.id=p.user_id")


def payment_out(p: dict) -> dict:
    return {"id": p["id"], "uid": p["uid"], "invoice_id": p["invoice_id"], "invoice_uid": p["invoice_uid"], "invoice_number": p["invoice_number"],
            "client_id": p["client_id"], "client_uid": p["client_uid"], "client_name": p["client_name"], "kind": p["kind"],
            "paid_date": p["paid_date"], "amount_cents": p["amount_cents"], "amount": f"{p['amount_cents'] / 100:.2f}", "currency": services.currency(),
            "method": p["method"], "reference": p["reference"], "note": p["note"], "recorded_by": p["user_name"],
            "dispute_id": p["dispute_id"], "reversed": p["reversed_at"] is not None, "reversed_at": p["reversed_at"], "reverse_reason": p["reverse_reason"],
            "created_at": services.iso(p["created_at"]), "updated_at": p["updated_at"]}


def get(pid: int) -> dict:
    p = db.query(PAYMENT_SQL + " WHERE p.id=?", (pid,), one=True)
    if not p:
        raise services.NotFound(f"payment {pid}")
    return payment_out(p)


def for_invoice(iid: int) -> list[dict]:
    return [payment_out(p) for p in db.query(PAYMENT_SQL + " WHERE p.invoice_id=? ORDER BY p.paid_date, p.id", (iid,))]


def record(items: list[dict]) -> list[dict]:
    """items: [{invoice_id, amount_cents or None for the whole balance, kind, paid_date, method, reference, note}]. All or none."""
    if not items or len(items) > 500:
        raise services.Invalid("choose at least one invoice")
    me = (accounts.me() or {}).get("id")
    ids = []
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")   # so two people can't both record the last payment
        for d in items:
            kind, method = d.get("kind") or "payment", (d.get("method") or "").lower() or None
            if kind not in ("payment", "writeoff"):
                raise services.Invalid("kind must be payment or writeoff")
            if method and method not in METHODS:
                raise services.Invalid(f"method must be one of: {', '.join(METHODS)}")
            note = (d.get("note") or "").strip()[:500] or None
            if kind == "writeoff" and not note:
                raise services.Invalid("Give a reason for the write-off")
            day = services._date(d.get("paid_date"))
            i = conn.execute(f"SELECT i.*, {_SETTLED} settled, {services.DISPUTED} disputed FROM invoices i WHERE i.id=?", (d["invoice_id"],)).fetchone()
            if not i or i["status"] == "draft":
                raise services.NotFound(f"invoice {d['invoice_id']}")
            if i["status"] == "void":
                raise services.Conflict(f"Invoice {i['number']} is void")
            if day > (dt.date.today() + dt.timedelta(days=1)).isoformat():   # a day's grace for time zones
                raise services.Invalid("The payment date is in the future")
            bal = i["total_cents"] - i["settled"]
            amt = bal if d.get("amount_cents") is None else int(d["amount_cents"])
            if bal <= 0:
                raise services.Conflict(f"Invoice {i['number']} is already settled")
            if amt <= 0:
                raise services.Invalid("The amount must be above zero")
            if amt > bal:
                raise services.Invalid(f"That is more than the ${bal / 100:,.2f} still owed on invoice {i['number']}. Money paid in advance "
                                       "belongs in your trust account, which Briefhour doesn't track.")
            if amt > bal - min(bal, i["disputed"]):
                raise services.Conflict(f"${min(bal, i['disputed']) / 100:,.2f} of invoice {i['number']} is in dispute. Settle that under Disputes first; "
                                        "whatever the client agreed to pay can then be recorded.")
            ids.append(conn.execute("INSERT INTO payments(invoice_id,kind,paid_date,amount_cents,method,reference,note,user_id) VALUES(?,?,?,?,?,?,?,?)",
                                    (i["id"], kind, day, amt, method if kind == "payment" else None, (d.get("reference") or "").strip()[:100] or None,
                                     note, me)).lastrowid)
            conn.execute("UPDATE invoices SET status=status WHERE id=?", (i["id"],))   # its balance changed: refresh updated_at
        conn.commit()
    finally:
        conn.close()
    out = [get(p) for p in ids]
    for p in out:
        services._event("payment.recorded", p, invoice=p["invoice_number"], amount=p["amount"], kind=p["kind"])
    return out


def reverse(pid: int, reason: str | None) -> dict:
    reason = (reason or "").strip()[:500]
    if not reason:
        raise services.Invalid("Give a reason for reversing this payment")
    p = get(pid)
    conn = db.connect()
    try:
        n = conn.execute("UPDATE payments SET reversed_at=strftime('%Y-%m-%dT%H:%M:%SZ','now'), reverse_reason=? WHERE id=? AND reversed_at IS NULL",
                         (reason, pid)).rowcount
        if n and p["dispute_id"]:   # undoing a settlement: the dispute is open again
            if conn.execute("SELECT 1 FROM disputes WHERE invoice_id=? AND status!='closed'", (p["invoice_id"],)).fetchone():
                raise services.Conflict("This invoice has a newer open dispute. Close that one first.")
            conn.execute("UPDATE disputes SET status='open', outcome=NULL, closed_date=NULL WHERE id=?", (p["dispute_id"],))
            conn.execute("UPDATE dispute_items SET recovered_cents=NULL WHERE dispute_id=?", (p["dispute_id"],))
        conn.execute("UPDATE invoices SET status=status WHERE id=?", (p["invoice_id"],))
        conn.commit()
    finally:
        conn.close()
    if not n:
        raise services.Conflict("That payment was already reversed")
    out = get(pid)
    services._event("payment.reversed", out, invoice=out["invoice_number"], amount=out["amount"], reason=reason)
    return out


# ---------------------------------------------------------------- statements and reminders

def _client(cid: int) -> dict:
    c = db.query("SELECT * FROM clients WHERE id=?", (cid,), one=True)
    if not c:
        raise services.NotFound(f"client {cid}")
    return c


def statement_html(cid: int) -> str:
    rows = _open_rows(cid)
    b = dict.fromkeys(BUCKETS, 0)
    for r in rows:
        b[_bucket(r["days_overdue"])] += r["balance_cents"]
        r["pay_link"] = billing.payment_link(r["number"], r["balance_cents"])
    return billing._env.get_template("statement.html").render(client=_client(cid), firm=billing.firm(), rows=rows, buckets=b,
                                                              total=sum(b.values()), today=dt.date.today().isoformat())


def reminder(cid: int) -> dict:
    """Wording for a person to check and send. Lists overdue bills only."""
    c, f = _client(cid), billing.firm()
    # never chase what the client is disputing
    rows = [{**r, "balance_cents": r["balance_cents"] - r["disputed_cents"]} for r in _open_rows(cid) if r["days_overdue"] and r["balance_cents"] > r["disputed_cents"]]
    if not rows:
        raise services.Invalid("Nothing is overdue for this client, apart from any amounts in dispute")
    total = sum(r["balance_cents"] for r in rows)
    lines = []
    for r in rows:
        lines.append(f"Invoice {r['number']}, dated {r['issued_date']}: ${r['balance_cents'] / 100:,.2f}, due {r['due_date']}")
        if link := billing.payment_link(r["number"], r["balance_cents"]):
            lines.append(f"  Pay online: {link}")
    one = len(rows) == 1
    body = (f"Hello,\n\nOur records show {'an invoice' if one else f'{len(rows)} invoices'} past due for {c['name']}:\n\n" + "\n".join(lines)
            + ("" if one else f"\n\nTotal past due: ${total / 100:,.2f}")
            + "\n\nIf you've already sent payment, thank you, and please disregard this note. If you have a question about "
            + ("the bill" if one else "a bill") + f", just reply and we'll sort it out.\n\nThank you,\n{f['name']}"
            + (f"\n{f['phone']}" if f["phone"] else ""))
    subj = f"Past due: invoice {rows[0]['number']}" if one else f"Past due: {len(rows)} invoices"
    return {"to": c["billing_email"] or "", "subject": f"{subj} from {f['name']}", "body": body, "invoice_ids": [r["id"] for r in rows]}


def mark_reminded(cid: int) -> dict:
    ids = reminder(cid)["invoice_ids"]
    db.execute(f"UPDATE invoices SET reminded_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id IN ({','.join('?' * len(ids))})", ids)
    audit.log("invoice.reminder_prepared", "client", cid, invoices=len(ids))
    return {"ok": True}
