"""Bills a client rejects or reduces: what was cut and why, the appeal, and how it ended.

rejected  the whole bill came back (wrong format, missing codes…). Resubmit it as it is, or fix and rebill.
reduced   the client won't pay part of it. Appeal, then settle: what they agree to pay stays owed, the rest is written off.

One open dispute per invoice. The issued invoice itself never changes; a write-off made here can be reversed, which reopens
the dispute. Briefhour sends nothing: it prepares the wording and a person sends it."""
import datetime as dt

from . import accounts, audit, billing, config, db, receivables, services

REASONS = {"rate": "Rate too high", "block_billing": "Block billing", "vague": "Vague description", "excessive": "Too much time", "staffing": "Staffing or duplicate attendance",
           "not_allowed": "Work or expense not covered", "late": "Billed too late", "missing_code": "Missing or wrong code", "duplicate": "Duplicate charge",
           "format": "File or format problem", "other": "Other"}
SQL = ("SELECT d.*, i.number invoice_number, i.uid invoice_uid, i.client_id, i.total_cents, i.status invoice_status, c.uid client_uid, c.name client_name, "
       "m.name matter_name, u.name user_name FROM disputes d JOIN invoices i ON i.id=d.invoice_id JOIN clients c ON c.id=i.client_id "
       "LEFT JOIN matters m ON m.id=i.matter_id LEFT JOIN users u ON u.id=d.user_id")


def out(d: dict) -> dict:
    items = db.query("SELECT * FROM dispute_items WHERE dispute_id=? ORDER BY id", (d["id"],))
    cut = sum(x["amount_cents"] for x in items)
    done = d["status"] == "closed" and d["outcome"] == "settled"
    back = sum(x["recovered_cents"] or 0 for x in items) if done else None
    left = (dt.date.fromisoformat(d["respond_by"]) - dt.date.today()).days if d["respond_by"] and d["status"] == "open" else None
    return {"id": d["id"], "uid": d["uid"], "invoice_id": d["invoice_id"], "invoice_uid": d["invoice_uid"], "invoice_number": d["invoice_number"],
            "client_id": d["client_id"], "client_uid": d["client_uid"], "client_name": d["client_name"], "matter_name": d["matter_name"],
            "kind": d["kind"], "status": d["status"], "outcome": d["outcome"], "notice_date": d["notice_date"], "respond_by": d["respond_by"],
            "days_to_respond": left, "appealed_date": d["appealed_date"], "closed_date": d["closed_date"], "reference": d["reference"], "reason": d["reason"],
            "note": d["note"], "recorded_by": d["user_name"], "cut_cents": d["total_cents"] if d["kind"] == "rejected" else cut,
            "recovered_cents": back, "written_off_cents": cut - back if done else None, "currency": services.currency(),
            "items": [{"id": x["id"], "line_type": x["line_type"], "line_id": x["line_id"], "description": x["description"], "work_date": x["work_date"],
                       "amount_cents": x["amount_cents"], "reason": x["reason"], "reason_label": REASONS[x["reason"]], "client_note": x["client_note"],
                       "response": x["response"], "recovered_cents": x["recovered_cents"]} for x in items],
            "created_at": services.iso(d["created_at"]), "updated_at": d["updated_at"]}


def get(did: int) -> dict:
    d = db.query(SQL + " WHERE d.id=?", (did,), one=True)
    if not d:
        raise services.NotFound(f"dispute {did}")
    return out(d)


def listing(status: str | None = None, invoice_id: int | None = None) -> list[dict]:
    w, a = ["d.outcome IS NOT 'withdrawn'"], []
    if status == "open":
        w.append("d.status!='closed'")
    elif status == "closed":
        w.append("d.status='closed'")
    if invoice_id:
        w.append("d.invoice_id=?"); a.append(invoice_id)
    return [out(d) for d in db.query(f"{SQL} WHERE {' AND '.join(w)} ORDER BY d.status='closed', d.respond_by IS NULL, d.respond_by, d.id DESC", a)]


def billed_lines(iid: int) -> list[dict]:
    """What can be cut on this invoice, each with this payer's share of it as the most that can come off."""
    inv = services.get_invoice(iid, lines=True)
    share = (inv["share_percent"] or 100) / 100
    rows = [("fee", x["id"], x["work_date"], x["narrative"], x["amount_cents"], x.get("user_name"), x["hours"]) for x in inv["lines"] if x["amount_cents"]]
    rows += [("flat_fee", x["id"], x["fee_date"], x["description"], x["amount_cents"], None, None) for x in inv["flat_fees"]]
    rows += [("expense", x["id"], x["expense_date"], x["description"], x["amount_cents"], None, None) for x in inv["expenses"]]
    return [{"line_type": t, "line_id": i, "work_date": d, "description": s, "max_cents": min(a, int(a * share + 0.9999)), "who": w, "hours": h}
            for t, i, d, s, a, w, h in rows]


def _text(v, n: int = 500) -> str | None:
    return (str(v).strip()[:n] or None) if v is not None else None


def _reason(v) -> str:
    v = v or "other"
    if v not in REASONS:
        raise services.Invalid(f"reason must be one of: {', '.join(REASONS)}")
    return v


def _day(v, label: str) -> str | None:
    if not v:
        return None
    try:
        return dt.date.fromisoformat(str(v)).isoformat()
    except ValueError:
        raise services.Invalid(f"{label} must be a date (YYYY-MM-DD)")


def open_(d: dict) -> dict:
    kind, iid = d.get("kind") or "reduced", d["invoice_id"]
    if kind not in ("reduced", "rejected"):
        raise services.Invalid("kind must be reduced or rejected")
    inv = services.get_invoice(iid)
    if inv["status"] == "draft":
        raise services.NotFound(f"invoice {iid}")
    if inv["status"] != "issued":
        raise services.Conflict(f"Invoice {inv['number']} is void")
    notice = _day(d.get("notice_date"), "The notice date") or dt.date.today().isoformat()
    by = _day(d.get("respond_by"), "The deadline")
    if notice > (dt.date.today() + dt.timedelta(days=1)).isoformat():
        raise services.Invalid("The notice date is in the future")
    if by and by < notice:
        raise services.Invalid("The deadline is before the notice date")
    items = []
    if kind == "reduced":
        lines, seen = {(x["line_type"], x["line_id"]): x for x in billed_lines(iid)}, set()
        for x in d.get("items") or []:
            key = (x.get("line_type") or "invoice", x.get("line_id"))
            cents = x["amount_cents"] if x.get("amount_cents") is not None else services._cents(x.get("amount"))
            if key[0] == "invoice":
                key, ln = ("invoice", None), {"max_cents": inv["total_cents"], "description": "Whole bill", "work_date": None}
            elif key in lines:
                ln = lines[key]
                cents = ln["max_cents"] if cents is None else cents
            else:
                raise services.Invalid("That line isn't on this invoice")
            if key in seen:
                raise services.Invalid("Each line can be cut once")
            seen.add(key)
            if not cents or cents <= 0:
                raise services.Invalid("Each cut must be above zero")
            if cents > ln["max_cents"]:
                raise services.Invalid(f"A cut of ${cents / 100:,.2f} is more than the ${ln['max_cents'] / 100:,.2f} billed on that line")
            items.append((*key, ln["work_date"], (ln["description"] or "")[:500], cents, _reason(x.get("reason")), _text(x.get("client_note")), _text(x.get("response"), 2000)))
        if not items:
            raise services.Invalid("Choose at least one line the client cut")
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        i = conn.execute(f"SELECT i.*, {receivables._SETTLED} settled FROM invoices i WHERE i.id=?", (iid,)).fetchone()
        bal = i["total_cents"] - i["settled"] if i["status"] == "issued" else 0
        if conn.execute("SELECT 1 FROM disputes WHERE invoice_id=? AND status!='closed'", (iid,)).fetchone():
            raise services.Conflict(f"Invoice {i['number']} already has an open dispute")
        if bal <= 0:
            raise services.Conflict(f"Nothing is owed on invoice {i['number']}")
        if kind == "rejected" and i["settled"]:
            raise services.Conflict("The client has already paid part of this bill, so record what they cut instead")
        if sum(x[4] for x in items) > bal:
            raise services.Invalid(f"The cuts add up to more than the ${bal / 100:,.2f} still owed. If the client paid the rest already, check that payment first.")
        did = conn.execute("INSERT INTO disputes(invoice_id,kind,notice_date,respond_by,reference,reason,note,user_id) VALUES(?,?,?,?,?,?,?,?)",
                           (iid, kind, notice, by, _text(d.get("reference"), 100), _reason(d.get("reason")) if kind == "rejected" else None,
                            _text(d.get("note"), 2000), (accounts.me() or {}).get("id"))).lastrowid
        conn.executemany("INSERT INTO dispute_items(dispute_id,line_type,line_id,work_date,description,amount_cents,reason,client_note,response) "
                         "VALUES(?,?,?,?,?,?,?,?,?)", [(did, *x) for x in items])
        conn.execute("UPDATE invoices SET status=status WHERE id=?", (iid,))
        conn.commit()
    finally:
        conn.close()
    r = get(did)
    services._event("dispute.opened", r, invoice=r["invoice_number"], kind=kind, cut_cents=r["cut_cents"])
    return r


def _live(did: int, kind: str | None = None) -> dict:
    d = get(did)
    if d["status"] == "closed":
        raise services.Conflict("That dispute is already closed")
    if kind and d["kind"] != kind:
        raise services.Conflict("That applies only to a bill that was " + ("sent back whole" if kind == "rejected" else "reduced"))
    return d


def update(did: int, d: dict) -> dict:
    """Deadline, note and your response to each cut. Amounts are fixed: withdraw and record again to change them."""
    cur = _live(did)
    writes = []
    if "respond_by" in d:
        writes.append(("UPDATE disputes SET respond_by=? WHERE id=?", (_day(d["respond_by"], "The deadline"), did)))
    if "note" in d:
        writes.append(("UPDATE disputes SET note=? WHERE id=?", (_text(d["note"], 2000), did)))
    ids = {x["id"] for x in cur["items"]}
    for x in d.get("items") or []:
        if x.get("id") not in ids:
            raise services.Invalid("That line isn't part of this dispute")
        writes.append(("UPDATE dispute_items SET response=? WHERE id=?", (_text(x.get("response"), 2000), x["id"])))
    for sql, a in writes:
        db.execute(sql, a)
    db.execute("UPDATE disputes SET status=status WHERE id=?", (did,))
    return get(did)


def letter(did: int) -> dict:
    """Appeal wording for a person to check and send."""
    d = _live(did, "reduced")
    f, c = billing.firm(), db.query("SELECT billing_email FROM clients WHERE id=?", (d["client_id"],), one=True)
    rows = []
    for x in d["items"]:
        rows.append(f"- {x['work_date'] + ': ' if x['work_date'] else ''}{x['description']}\n  Reduced by ${x['amount_cents'] / 100:,.2f} ({x['reason_label'].lower()})"
                    + (f"\n  Our response: {x['response']}" if x["response"] else ""))
    ref = f" (your reference {d['reference']})" if d["reference"] else ""
    body = (f"Hello,\n\nWe received your notice of {d['notice_date']} reducing invoice {d['invoice_number']} by ${d['cut_cents'] / 100:,.2f}{ref}. "
            "We'd like to ask you to reconsider the following:\n\n" + "\n\n".join(rows)
            + f"\n\nPlease let us know if more detail would help.\n\nThank you,\n{f['name']}" + (f"\n{f['phone']}" if f["phone"] else ""))
    return {"to": c["billing_email"] or "", "subject": f"Appeal: invoice {d['invoice_number']} from {f['name']}", "body": body,
            "unanswered": sum(1 for x in d["items"] if not x["response"])}


def appealed(did: int, day: str | None = None) -> dict:
    _live(did, "reduced")
    db.execute("UPDATE disputes SET status='appealed', appealed_date=? WHERE id=? AND status!='closed'",
               (_day(day, "The appeal date") or dt.date.today().isoformat(), did))
    r = get(did)
    services._event("dispute.appealed", r, invoice=r["invoice_number"])
    return r


def _close(conn, did: int, outcome: str) -> None:
    n = conn.execute("UPDATE disputes SET status='closed', outcome=?, closed_date=? WHERE id=? AND status!='closed'",
                     (outcome, dt.date.today().isoformat(), did)).rowcount
    if not n:
        raise services.Conflict("That dispute was just closed by someone else")
    conn.execute("UPDATE invoices SET status=status WHERE id=(SELECT invoice_id FROM disputes WHERE id=?)", (did,))


def _closed(did: int) -> dict:
    r = get(did)
    services._event("dispute.closed", r, invoice=r["invoice_number"], outcome=r["outcome"], recovered_cents=r["recovered_cents"], written_off_cents=r["written_off_cents"])
    return r


def settle(did: int, recovered: dict[int, int] | None = None) -> dict:
    """recovered: {item id: cents the client agreed to pay after all}. Anything not recovered is written off."""
    d, recovered = _live(did, "reduced"), recovered or {}
    if set(recovered) - {x["id"] for x in d["items"]}:
        raise services.Invalid("That line isn't part of this dispute")
    for x in d["items"]:
        if not 0 <= recovered.get(x["id"], 0) <= x["amount_cents"]:
            raise services.Invalid("The amount recovered can't be more than was cut")
    off = d["cut_cents"] - sum(recovered.values())
    why = ", ".join(dict.fromkeys(x["reason_label"] for x in d["items"] if recovered.get(x["id"], 0) < x["amount_cents"]))
    pid = None
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        i = conn.execute(f"SELECT i.*, {receivables._SETTLED} settled FROM invoices i WHERE i.id=?", (d["invoice_id"],)).fetchone()
        if off > i["total_cents"] - i["settled"]:
            raise services.Conflict("Less is still owed on this invoice than the amount to write off. Check its payments.")
        _close(conn, did, "settled")
        conn.executemany("UPDATE dispute_items SET recovered_cents=? WHERE id=?", [(recovered.get(x["id"], 0), x["id"]) for x in d["items"]])
        if off:
            pid = conn.execute("INSERT INTO payments(invoice_id,kind,paid_date,amount_cents,note,user_id,dispute_id) VALUES(?,'writeoff',?,?,?,?,?)",
                               (d["invoice_id"], dt.date.today().isoformat(), off, f"Client reduction: {why}"[:500], (accounts.me() or {}).get("id"), did)).lastrowid
        conn.commit()
    finally:
        conn.close()
    if pid:
        p = receivables.get(pid)
        services._event("payment.recorded", p, invoice=p["invoice_number"], amount=p["amount"], kind="writeoff")
    return _closed(did)


def _simple_close(did: int, outcome: str, due: str | None = None) -> dict:
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        _close(conn, did, outcome)
        if due:
            conn.execute("UPDATE invoices SET due_date=? WHERE id=(SELECT invoice_id FROM disputes WHERE id=?)", (due, did))
        conn.commit()
    finally:
        conn.close()
    return _closed(did)


def resubmitted(did: int, due_date: str | None = None) -> dict:
    """The same bill was sent again, unchanged. It is owed again, from a new due date if one is given."""
    _live(did, "rejected")
    return _simple_close(did, "resubmitted", _day(due_date, "The due date"))


def withdraw(did: int) -> dict:
    """The client took it back, or it was recorded by mistake. Left out of lists and reports."""
    _live(did)
    return _simple_close(did, "withdrawn")


def rebill(did: int) -> dict:
    """Void a rejected bill and put the same work, with its write-downs, on a new draft to correct."""
    d = _live(did, "rejected")
    inv = db.query("SELECT * FROM invoices WHERE id=?", (d["invoice_id"],), one=True)
    ids = billing.split_set(inv)
    entries = {i: [r["id"] for r in db.query("SELECT id FROM time_entries WHERE invoice_id=?", (i,))] for i in ids}
    try:
        new = billing.rebill(ids, inv["split_of"] or inv["id"], f"Rejected by client, rebilled ({REASONS[d['reason']].lower()})")
    except ValueError as ex:
        raise services.Conflict(str(ex))
    for i in ids:
        r = db.query("SELECT id, uid, number FROM invoices WHERE id=?", (i,), one=True)
        services._event("invoice.voided", {**r, "released_entry_ids": entries[i]}, reason="Rejected by client, rebilled")
    audit.log("invoice.draft_created", "invoice", new, replaces=d["invoice_number"])
    _closed(did)
    return {"draft_id": new, "voided": len(ids)}
