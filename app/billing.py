"""Invoices: draft → issued → (void), printable HTML, LEDES 1998B and CSV export.

A draft claims unbilled time and expenses so nobody else can bill them. On a draft, time can be written down or marked
"no charge"; the time as worked is never changed. Issuing gives the bill its number and freezes it."""
import csv
import datetime as dt
import io
import json
import os

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import branding, config, db

_env = Environment(loader=FileSystemLoader(os.path.join(os.path.dirname(__file__), "templates")),
                   autoescape=select_autoescape(["html"]))
_env.filters["money"] = lambda c: f"${(c or 0) / 100:,.2f}"
_env.filters["hours"] = lambda t: f"{(t or 0) / 10:.1f}"


def firm() -> dict:
    e = os.environ.get
    return {
        "name": config.get("FIRM_NAME"), "address": config.get("FIRM_ADDRESS").replace("\\n", "\n"),
        "email": config.get("FIRM_EMAIL"), "phone": config.get("FIRM_PHONE"),
        "law_firm_id": config.get("LAW_FIRM_ID"), "logo": branding.logo_data_uri(), "timekeeper_id": e("TIMEKEEPER_ID", "TK1"),
        "timekeeper_name": e("TIMEKEEPER_NAME", ""), "timekeeper_class": e("TIMEKEEPER_CLASS", "PT"),
        "payment_terms": config.get("PAYMENT_TERMS"),
    }


def resolve_rate(client_id: int, matter_id: int | None, user_id: int | None = None) -> int:
    """Matter rate → client rate → the timekeeper's standard rate → DEFAULT_RATE. (Per-entry overrides win over all.)"""
    if matter_id:
        m = db.query("SELECT rate_cents FROM matters WHERE id=?", (matter_id,), one=True)
        if m and m["rate_cents"]:
            return m["rate_cents"]
    c = db.query("SELECT rate_cents FROM clients WHERE id=?", (client_id,), one=True)
    if c and c["rate_cents"]:
        return c["rate_cents"]
    if user_id:
        u = db.query("SELECT rate_cents FROM users WHERE id=?", (user_id,), one=True)
        if u and u["rate_cents"]:
            return u["rate_cents"]
    return int(round(float(os.environ.get("DEFAULT_RATE", "300")) * 100))


EXPENSE_CODES = {
    "E101": "Copying", "E102": "Outside printing", "E103": "Word processing", "E104": "Facsimile", "E105": "Telephone",
    "E106": "Online research", "E107": "Delivery / messenger", "E108": "Postage", "E109": "Local travel", "E110": "Out-of-town travel",
    "E111": "Meals", "E112": "Court fees", "E113": "Subpoena fees", "E114": "Witness fees", "E115": "Deposition transcripts",
    "E116": "Trial transcripts", "E117": "Trial exhibits", "E118": "Litigation support vendors", "E119": "Experts",
    "E120": "Private investigators", "E121": "Arbitrators / mediators", "E122": "Local counsel", "E123": "Other professionals",
    "E124": "Other"}


def fee_cents(e: dict) -> int:
    """What a time entry is billed at: as worked unless written down on a draft."""
    t = e["tenths"] if e.get("billed_tenths") is None else e["billed_tenths"]
    return db.amount_cents(t, e["rate_cents"])


def totals(conn_or_none, inv_id: int) -> dict:
    q = (lambda s, a: [dict(r) for r in conn_or_none.execute(s, a)]) if conn_or_none else db.query
    fees = sum(fee_cents(e) for e in q("SELECT tenths, billed_tenths, rate_cents FROM time_entries WHERE invoice_id=?", (inv_id,)))
    fees += q("SELECT COALESCE(SUM(amount_cents),0) n FROM fees WHERE invoice_id=?", (inv_id,))[0]["n"]
    exp = q("SELECT COALESCE(SUM(amount_cents),0) n FROM expenses WHERE invoice_id=?", (inv_id,))[0]["n"]
    disc = q("SELECT discount_cents n FROM invoices WHERE id=?", (inv_id,))[0]["n"]
    return {"fees_cents": fees, "expenses_cents": exp, "discount_cents": disc, "total_cents": fees + exp - disc}


def split_of(matter_id: int | None) -> list[dict]:
    """Who pays a matter's bills: [{client_id, bp}], or [] when the client pays all of it."""
    m = db.query("SELECT split FROM matters WHERE id=?", (matter_id,), one=True) if matter_id else None
    return json.loads(m["split"]) if m and m["split"] else []


def shares(total: int, split: list[dict]) -> list[int]:
    """Divide a total so the parts add up exactly; odd cents go to the first payer."""
    out = [total * s["bp"] // 10000 for s in split]
    out[0] += total - sum(out)
    return out


def payment_link(number: str, cents: int) -> str:
    from urllib.parse import quote
    return config.get("PAYMENT_URL").replace("{number}", quote(number, safe="")).replace("{amount}", f"{cents / 100:.2f}")


# Time on a flat-fee matter is never billed by the hour. A split matter is billed on its own, never mixed with others.
_HOURLY = " AND (matter_id IS NULL OR matter_id NOT IN (SELECT id FROM matters WHERE flat_fee=1))"
_WHOLE = " AND (matter_id IS NULL OR matter_id NOT IN (SELECT id FROM matters WHERE split IS NOT NULL))"


def create_draft(client_id: int, matter_id: int | None, start: str, end: str) -> int:
    args = [client_id, start, end] + ([matter_id] if matter_id else [])
    mw = " AND matter_id=?" if matter_id else _WHOLE
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")   # one bill at a time: what we read is still unbilled when we claim it
        cur = conn.execute("INSERT INTO invoices(number,client_id,matter_id,issued_date,period_start,period_end,total_cents,status) "
                           "VALUES('DRAFT-'||lower(hex(randomblob(8))),?,?,?,?,?,0,'draft')",
                           (client_id, matter_id, dt.date.today().isoformat(), start, end))
        inv = cur.lastrowid
        n = conn.execute("UPDATE time_entries SET invoice_id=?, billed_tenths=NULL, billed_narrative=NULL WHERE client_id=? "
                         f"AND invoice_id IS NULL AND work_date BETWEEN ? AND ?{mw}{_HOURLY}", [inv] + args).rowcount
        n += conn.execute("UPDATE fees SET invoice_id=? WHERE client_id=? AND invoice_id IS NULL "
                          f"AND fee_date BETWEEN ? AND ?{mw}", [inv] + args).rowcount
        n += conn.execute("UPDATE expenses SET invoice_id=? WHERE client_id=? AND invoice_id IS NULL "
                          f"AND expense_date BETWEEN ? AND ?{mw}", [inv] + args).rowcount
        if not n:
            conn.rollback()
            raise ValueError("No unbilled time, flat fees or expenses for that client and period.")
        conn.execute("UPDATE invoices SET number='DRAFT-'||id, total_cents=? WHERE id=?", (totals(conn, inv)["total_cents"], inv))
        conn.commit()
        return inv
    finally:
        conn.close()


def number_draft(inv_id: int) -> list[int]:
    """Give a draft its number and mark it issued. For a split matter, also creates each other payer's invoice.
    Returns the issued invoice ids, or [] if someone else already issued it."""
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        inv = conn.execute("SELECT * FROM invoices WHERE id=? AND status='draft'", (inv_id,)).fetchone()
        if not inv:
            return []
        today = dt.date.today()
        last = conn.execute("SELECT MAX(CAST(substr(number,6) AS INTEGER)) FROM invoices WHERE number LIKE ?", (f"{today.year}-%",)).fetchone()[0] or 0
        due = (today + dt.timedelta(days=int(config.get("PAYMENT_DAYS")))).isoformat()
        row = conn.execute("SELECT split FROM matters WHERE id=?", (inv["matter_id"],)).fetchone() if inv["matter_id"] else None
        split = json.loads(row["split"]) if row and row["split"] else []
        total = totals(conn, inv_id)["total_cents"]
        parts = shares(total, split) if split else [total]
        conn.execute("UPDATE invoices SET status='issued', number=?, issued_date=?, due_date=?, total_cents=?, share_bp=? WHERE id=?",
                     (f"{today.year}-{last + 1:04d}", today.isoformat(), due, parts[0], split[0]["bp"] if split else None, inv_id))
        ids = [inv_id]
        for n, (s, cents) in enumerate(zip(split[1:], parts[1:]), 2):
            ids.append(conn.execute(
                "INSERT INTO invoices(number,client_id,matter_id,issued_date,due_date,period_start,period_end,total_cents,status,"
                "discount_cents,discount_note,split_of,share_bp,replaces_id) VALUES(?,?,?,?,?,?,?,?,'issued',?,?,?,?,?)",
                (f"{today.year}-{last + n:04d}", s["client_id"], inv["matter_id"], today.isoformat(), due, inv["period_start"],
                 inv["period_end"], cents, inv["discount_cents"], inv["discount_note"], inv_id, s["bp"],
                 (conn.execute("SELECT id FROM invoices WHERE split_of=? AND client_id=?", (inv["replaces_id"], s["client_id"])).fetchone() or [None])[0]
                 if inv["replaces_id"] else None)).lastrowid)
        conn.commit()
        return ids
    finally:
        conn.close()


def split_set(inv: dict) -> list[int]:
    """Every invoice issued together with this one (just itself when the bill isn't split)."""
    root = inv["split_of"] or inv["id"]
    return [r["id"] for r in db.query("SELECT id FROM invoices WHERE id=? OR split_of=? ORDER BY id", (root, root))]


_RELEASE = "UPDATE time_entries SET invoice_id=NULL, billed_tenths=NULL, billed_narrative=NULL WHERE invoice_id=?"


def discard_draft(inv_id: int) -> bool:
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT 1 FROM invoices WHERE id=? AND status='draft'", (inv_id,)).fetchone():
            return False
        conn.execute(_RELEASE, (inv_id,))
        conn.execute("UPDATE expenses SET invoice_id=NULL WHERE invoice_id=?", (inv_id,))
        conn.execute("UPDATE fees SET invoice_id=NULL WHERE invoice_id=?", (inv_id,))
        conn.execute("DELETE FROM invoices WHERE id=?", (inv_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def void_invoice(ids: list[int], reason: str | None = None) -> bool:
    """Void one bill, or a split bill's whole set. False if money was recorded against any of them meanwhile."""
    marks = ",".join("?" * len(ids))
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(f"SELECT 1 FROM payments WHERE reversed_at IS NULL AND invoice_id IN ({marks})", ids).fetchone():
            return False
        for i in ids:
            conn.execute(_RELEASE, (i,))
            conn.execute("UPDATE expenses SET invoice_id=NULL WHERE invoice_id=?", (i,))
            conn.execute("UPDATE fees SET invoice_id=NULL WHERE invoice_id=?", (i,))
        _mark_void(conn, ids, reason, "voided")
        conn.commit()
        return True
    finally:
        conn.close()


def _mark_void(conn, ids: list[int], reason: str | None, outcome: str) -> None:
    marks = ",".join("?" * len(ids))
    conn.execute(f"UPDATE invoices SET status='void', voided_at=strftime('%Y-%m-%dT%H:%M:%SZ','now'), void_reason=? WHERE id IN ({marks})", (reason, *ids))
    conn.execute(f"UPDATE disputes SET status='closed', outcome=?, closed_date=? WHERE status!='closed' AND invoice_id IN ({marks})",
                 (outcome, dt.date.today().isoformat(), *ids))


def rebill(ids: list[int], root: int, reason: str) -> int:
    """Void a bill (every payer's, if split) and move its work onto a new draft, keeping write-downs, wording and discount."""
    marks = ",".join("?" * len(ids))
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        inv = conn.execute("SELECT * FROM invoices WHERE id=? AND status='issued'", (root,)).fetchone()
        if not inv:
            raise ValueError("That bill is no longer active.")
        if conn.execute(f"SELECT 1 FROM payments WHERE reversed_at IS NULL AND invoice_id IN ({marks})", ids).fetchone():
            raise ValueError("Payments are recorded against this bill. Reverse them first.")
        if not inv["matter_id"] and conn.execute(
                "SELECT 1 FROM matters m WHERE m.split IS NOT NULL AND (EXISTS(SELECT 1 FROM time_entries t WHERE t.invoice_id=? AND t.matter_id=m.id) OR "
                "EXISTS(SELECT 1 FROM expenses x WHERE x.invoice_id=? AND x.matter_id=m.id) OR EXISTS(SELECT 1 FROM fees f WHERE f.invoice_id=? AND f.matter_id=m.id))",
                (root,) * 3).fetchone():
            raise ValueError("A matter on this bill now has several payers. Void the bill, then bill that matter separately.")
        new = conn.execute("INSERT INTO invoices(number,client_id,matter_id,issued_date,period_start,period_end,total_cents,status,discount_cents,discount_note,replaces_id) "
                           "VALUES('DRAFT-'||lower(hex(randomblob(8))),?,?,?,?,?,0,'draft',?,?,?)",
                           (inv["client_id"], inv["matter_id"], dt.date.today().isoformat(), inv["period_start"], inv["period_end"],
                            inv["discount_cents"], inv["discount_note"], root)).lastrowid
        for table in ("time_entries", "expenses", "fees"):
            conn.execute(f"UPDATE {table} SET invoice_id=? WHERE invoice_id=?", (new, root))
        _mark_void(conn, ids, reason, "rebilled")
        conn.execute("UPDATE invoices SET number='DRAFT-'||id, total_cents=? WHERE id=?", (totals(conn, new)["total_cents"], new))
        conn.commit()
        return new
    finally:
        conn.close()


_VOID_BANNER = ('<div style="position:fixed;top:40%;left:0;right:0;text-align:center;font:bold 120px sans-serif;'
                'color:rgba(180,35,24,.18);transform:rotate(-20deg);pointer-events:none">VOID</div>')


_DRAFT_BANNER = _VOID_BANNER.replace("180,35,24", "90,90,90").replace(">VOID<", ">DRAFT<")


def stored_html(inv_id: int) -> str:
    """The bill exactly as issued (snapshot), watermarked if voided. Falls back to live rendering for old rows."""
    inv = db.query("SELECT status, html_snapshot FROM invoices WHERE id=?", (inv_id,), one=True)
    if not inv:
        raise KeyError(inv_id)
    if inv["status"] == "draft":
        return invoice_html(inv_id).replace("<body>", "<body>" + _DRAFT_BANNER, 1)
    html = inv["html_snapshot"] or invoice_html(inv_id)
    if inv["status"] == "void":
        html = html.replace("<body>", "<body>" + _VOID_BANNER, 1)
    return html


def stored_ledes(inv_id: int) -> str:
    inv = db.query("SELECT status, ledes_snapshot FROM invoices WHERE id=?", (inv_id,), one=True)
    if not inv or inv["status"] == "draft":
        raise KeyError(inv_id)
    return inv["ledes_snapshot"] or invoice_ledes(inv_id)


def invoice_data(inv_id: int) -> dict:
    inv = db.query("SELECT * FROM invoices WHERE id=?", (inv_id,), one=True)
    if not inv:
        raise KeyError(inv_id)
    src = inv["split_of"] or inv_id      # a co-payer's bill shows the same work
    client = db.query("SELECT * FROM clients WHERE id=?", (inv["client_id"],), one=True)
    lines = db.query(
        "SELECT t.*, m.name matter_name, m.number matter_number, m.client_matter_id, "
        "u.name tk_name, u.timekeeper_id tk_id, u.timekeeper_class tk_class "
        "FROM time_entries t LEFT JOIN matters m ON m.id=t.matter_id LEFT JOIN users u ON u.id=t.user_id "
        "WHERE t.invoice_id=? ORDER BY t.work_date, t.id", (src,))
    f = firm()
    for ln in lines:
        # From here on "tenths" is what the client is billed; no-charge lines show the time worked at $0.
        ln["no_charge"] = ln["billed_tenths"] == 0
        ln["full_cents"] = db.amount_cents(ln["tenths"], ln["rate_cents"])
        ln["amount_cents"] = fee_cents(ln)
        ln["tenths"] = ln["billed_tenths"] or ln["tenths"]
        ln["narrative"] = ln["billed_narrative"] or ln["narrative"]
        ln["tk_name"] = ln["tk_name"] or f["timekeeper_name"]
        ln["tk_id"] = ln["tk_id"] or f["timekeeper_id"]
        ln["tk_class"] = ln["tk_class"] or f["timekeeper_class"]
        ln["tk_initials"] = "".join(w[0] for w in (ln["tk_name"] or "").split()[:3]).upper()
    groups: dict[str, list] = {}
    for ln in lines:
        groups.setdefault(ln["matter_name"] or "General", []).append(ln)
    tks = {}
    for ln in lines:
        t = tks.setdefault(ln["tk_name"] or "—", {"name": ln["tk_name"], "initials": ln["tk_initials"], "class": ln["tk_class"],
                                                   "tenths": 0, "cents": 0, "rate_cents": ln["rate_cents"]})
        t["tenths"] += 0 if ln["no_charge"] else ln["tenths"]
        t["cents"] += ln["amount_cents"]
    expenses = db.query("SELECT x.*, m.name matter_name, m.number matter_number, m.client_matter_id FROM expenses x "
                        "LEFT JOIN matters m ON m.id=x.matter_id WHERE x.invoice_id=? ORDER BY x.expense_date, x.id", (src,))
    for x in expenses:
        x["code_label"] = EXPENSE_CODES.get(x["code"], x["code"])
        x["qty"] = f"{x['quantity']:.2f}".rstrip("0").rstrip(".")
    flat = db.query("SELECT x.*, m.name matter_name, m.number matter_number, m.client_matter_id, u.name tk_name, u.timekeeper_id tk_id, "
                    "u.timekeeper_class tk_class FROM fees x JOIN matters m ON m.id=x.matter_id LEFT JOIN users u ON u.id=x.user_id "
                    "WHERE x.invoice_id=? ORDER BY x.fee_date, x.id", (src,))
    for x in flat:
        groups.setdefault(x["matter_name"], [])
        for k, v in (("tk_name", "timekeeper_name"), ("tk_id", "timekeeper_id"), ("tk_class", "timekeeper_class")):
            x[k] = x[k] or f[v]
    t = totals(None, src)
    due = inv["total_cents"] if inv["share_bp"] is not None else t["total_cents"]
    return {"inv": {**inv, "total_cents": due}, "client": client, "flat": flat, "full_cents": t["total_cents"],
            "share": f"{inv['share_bp'] / 100:g}%" if inv["share_bp"] is not None else None,
            "replaces": (db.query("SELECT number FROM invoices WHERE id=?", (inv["replaces_id"],), one=True) or {}).get("number") if inv["replaces_id"] else None,
            "due_date": inv["due_date"] if config.source("PAYMENT_DAYS") != "default" else None,
            "pay_link": payment_link(inv["number"], due) if inv["status"] == "issued" else "", "lines": lines, "groups": groups, "firm": f,
            "expenses": expenses, "fees_cents": t["fees_cents"], "expenses_cents": t["expenses_cents"],
            "total_tenths": sum(0 if l["no_charge"] else l["tenths"] for l in lines), "timekeepers": list(tks.values()),
            "multi_tk": len(tks) > 1}


def invoice_html(inv_id: int) -> str:
    return _env.get_template("invoice.html").render(**invoice_data(inv_id))


LEDES_FIELDS = [
    "INVOICE_DATE", "INVOICE_NUMBER", "CLIENT_ID", "LAW_FIRM_MATTER_ID", "INVOICE_TOTAL",
    "BILLING_START_DATE", "BILLING_END_DATE", "INVOICE_DESCRIPTION", "LINE_ITEM_NUMBER",
    "EXP/FEE/INV_ADJ_TYPE", "LINE_ITEM_NUMBER_OF_UNITS", "LINE_ITEM_ADJUSTMENT_AMOUNT",
    "LINE_ITEM_TOTAL", "LINE_ITEM_DATE", "LINE_ITEM_TASK_CODE", "LINE_ITEM_EXPENSE_CODE",
    "LINE_ITEM_ACTIVITY_CODE", "TIMEKEEPER_ID", "LINE_ITEM_DESCRIPTION", "LAW_FIRM_ID",
    "LINE_ITEM_UNIT_COST", "TIMEKEEPER_NAME", "TIMEKEEPER_CLASSIFICATION", "CLIENT_MATTER_ID",
]


def _ledes_clean(s) -> str:
    return str("" if s is None else s).replace("|", "/").replace("[]", "").replace("\n", " ").strip()


def invoice_ledes(inv_id: int) -> str:
    d = invoice_data(inv_id)
    inv, client, f = d["inv"], d["client"], d["firm"]
    ymd = lambda s: s.replace("-", "")
    out = ["LEDES1998B[]", "|".join(LEDES_FIELDS) + "[]"]
    n = 0

    def add(matter, kind, units, adj, total, date, task="", expense="", activity="", tk=("", "", ""), text="", cost=0, cmid=""):
        # LEDES 1998B: units x unit cost + adjustment = line total
        nonlocal n
        n += 1
        row = [ymd(inv["issued_date"]), inv["number"], client["code"] or client["id"], matter, f"{inv['total_cents'] / 100:.2f}",
               ymd(inv["period_start"]), ymd(inv["period_end"]), "Legal services", n, kind, units, f"{adj / 100:.2f}",
               f"{total / 100:.2f}", ymd(date), task, expense, activity, tk[0], text, f["law_firm_id"], f"{cost / 100:.2f}",
               tk[1], tk[2], cmid]
        out.append("|".join(_ledes_clean(v) for v in row) + "[]")
    for ln in d["lines"]:
        add(ln["matter_number"] or ln["matter_id"] or "", "F", f"{ln['tenths'] / 10:.1f}", -ln["full_cents"] if ln["no_charge"] else 0,
            ln["amount_cents"], ln["work_date"], ln["task_code"], "", ln["activity_code"], (ln["tk_id"], ln["tk_name"], ln["tk_class"]),
            ln["narrative"], ln["rate_cents"], ln["client_matter_id"])
    for x in d["flat"]:
        add(x["matter_number"] or x["matter_id"], "F", "1", 0, x["amount_cents"], x["fee_date"], x["task_code"], "", "",
            (x["tk_id"], x["tk_name"], x["tk_class"]), x["description"], x["amount_cents"], x["client_matter_id"])
    for x in d["expenses"]:
        add(x["matter_number"] or x["matter_id"] or "", "E", x["qty"], x["amount_cents"] - round(float(x["qty"]) * x["unit_cents"]),
            x["amount_cents"], x["expense_date"], "", x["code"], "", ("", "", ""), x["description"], x["unit_cents"], x["client_matter_id"])
    first = (d["lines"] or d["flat"] or d["expenses"] or [None])[0]
    if inv["discount_cents"]:
        add(first["matter_number"] or first["matter_id"] or "", "IF", "1", -inv["discount_cents"], -inv["discount_cents"],
            inv["issued_date"], text=inv["discount_note"] or "Courtesy discount", cmid=first["client_matter_id"])
    if d["share"] and inv["total_cents"] != d["full_cents"]:   # so the lines add up to what this payer owes
        cut = inv["total_cents"] - d["full_cents"]
        add(first["matter_number"] or first["matter_id"] or "", "IF", "1", cut, cut, inv["issued_date"],
            text=f"Shared matter: this invoice is for {d['share']}", cmid=first["client_matter_id"])
    return "\r\n".join(out) + "\r\n"


def entries_csv(rows: list[dict]) -> str:  # legacy simple CSV (UI "Export CSV")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "client", "matter", "hours", "rate", "amount", "narrative", "task_code",
                "activity_code", "invoice", "email_subject"])
    for r in rows:
        w.writerow([r["work_date"], r.get("client_name"), r.get("matter_name"), f"{r['tenths'] / 10:.1f}",
                    f"{r['rate_cents'] / 100:.2f}", f"{db.amount_cents(r['tenths'], r['rate_cents']) / 100:.2f}",
                    r["narrative"], r["task_code"] or "", r["activity_code"] or "",
                    r.get("invoice_number") or "", r.get("email_subject") or ""])
    return buf.getvalue()
