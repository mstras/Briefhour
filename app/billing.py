"""Invoices: creation, printable HTML, LEDES 1998B and CSV export."""
import csv
import datetime as dt
import io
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


def _next_number() -> str:
    year = dt.date.today().year
    row = db.query("SELECT number FROM invoices WHERE number LIKE ? ORDER BY number DESC LIMIT 1",
                   (f"{year}-%",), one=True)
    seq = int(row["number"].split("-")[1]) + 1 if row else 1
    return f"{year}-{seq:04d}"


def create_invoice(client_id: int, matter_id: int | None, start: str, end: str) -> int:
    where = "client_id=? AND invoice_id IS NULL AND work_date BETWEEN ? AND ?"
    args = [client_id, start, end]
    if matter_id:
        where += " AND matter_id=?"
        args.append(matter_id)
    entries = db.query(f"SELECT * FROM time_entries WHERE {where}", args)
    if not entries:
        raise ValueError("No unbilled time for that client and period.")
    total = sum(db.amount_cents(e["tenths"], e["rate_cents"]) for e in entries)
    conn = db.connect()
    try:
        cur = conn.execute(
            "INSERT INTO invoices(number,client_id,matter_id,issued_date,period_start,period_end,total_cents) "
            "VALUES(?,?,?,?,?,?,?)",
            (_next_number(), client_id, matter_id, dt.date.today().isoformat(), start, end, total))
        inv_id = cur.lastrowid
        # Claim only time that is still unbilled: if another invoice took any of it meanwhile, cancel this one.
        claimed = sum(conn.execute("UPDATE time_entries SET invoice_id=? WHERE id=? AND invoice_id IS NULL",
                                   (inv_id, e["id"])).rowcount for e in entries)
        if claimed != len(entries):
            conn.rollback()
            raise ValueError("Some of this time was just billed on another invoice. Refresh and try again.")
        conn.commit()
        return inv_id
    finally:
        conn.close()


def void_invoice(inv_id: int, reason: str | None = None) -> None:
    conn = db.connect()
    try:
        conn.execute("UPDATE time_entries SET invoice_id=NULL WHERE invoice_id=?", (inv_id,))
        conn.execute("UPDATE invoices SET status='void', voided_at=strftime('%Y-%m-%dT%H:%M:%SZ','now'), void_reason=? "
                     "WHERE id=?", (reason, inv_id))
        conn.commit()
    finally:
        conn.close()


_VOID_BANNER = ('<div style="position:fixed;top:40%;left:0;right:0;text-align:center;font:bold 120px sans-serif;'
                'color:rgba(180,35,24,.18);transform:rotate(-20deg);pointer-events:none">VOID</div>')


def stored_html(inv_id: int) -> str:
    """The bill exactly as issued (snapshot), watermarked if voided. Falls back to live rendering for old rows."""
    inv = db.query("SELECT status, html_snapshot FROM invoices WHERE id=?", (inv_id,), one=True)
    if not inv:
        raise KeyError(inv_id)
    html = inv["html_snapshot"] or invoice_html(inv_id)
    if inv["status"] == "void":
        html = html.replace("<body>", "<body>" + _VOID_BANNER, 1)
    return html


def stored_ledes(inv_id: int) -> str:
    inv = db.query("SELECT ledes_snapshot FROM invoices WHERE id=?", (inv_id,), one=True)
    if not inv:
        raise KeyError(inv_id)
    return inv["ledes_snapshot"] or invoice_ledes(inv_id)


def invoice_data(inv_id: int) -> dict:
    inv = db.query("SELECT * FROM invoices WHERE id=?", (inv_id,), one=True)
    if not inv:
        raise KeyError(inv_id)
    client = db.query("SELECT * FROM clients WHERE id=?", (inv["client_id"],), one=True)
    lines = db.query(
        "SELECT t.*, m.name matter_name, m.number matter_number, m.client_matter_id, "
        "u.name tk_name, u.timekeeper_id tk_id, u.timekeeper_class tk_class "
        "FROM time_entries t LEFT JOIN matters m ON m.id=t.matter_id LEFT JOIN users u ON u.id=t.user_id "
        "WHERE t.invoice_id=? ORDER BY t.work_date, t.id", (inv_id,))
    f = firm()
    for ln in lines:
        ln["amount_cents"] = db.amount_cents(ln["tenths"], ln["rate_cents"])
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
        t["tenths"] += ln["tenths"]
        t["cents"] += ln["amount_cents"]
    return {"inv": inv, "client": client, "lines": lines, "groups": groups, "firm": f,
            "total_tenths": sum(l["tenths"] for l in lines), "timekeepers": list(tks.values()),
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
    return str(s or "").replace("|", "/").replace("[]", "").replace("\n", " ").strip()


def invoice_ledes(inv_id: int) -> str:
    d = invoice_data(inv_id)
    inv, client, f = d["inv"], d["client"], d["firm"]
    ymd = lambda s: s.replace("-", "")
    out = ["LEDES1998B[]", "|".join(LEDES_FIELDS) + "[]"]
    for i, ln in enumerate(d["lines"], 1):
        row = [
            ymd(inv["issued_date"]), inv["number"], client["code"] or client["id"],
            ln["matter_number"] or ln["matter_id"] or "", f"{inv['total_cents'] / 100:.2f}",
            ymd(inv["period_start"]), ymd(inv["period_end"]), "Legal services", i,
            "F", f"{ln['tenths'] / 10:.1f}", "0.00", f"{ln['amount_cents'] / 100:.2f}",
            ymd(ln["work_date"]), ln["task_code"] or "", "", ln["activity_code"] or "",
            ln["tk_id"], ln["narrative"], f["law_firm_id"], f"{ln['rate_cents'] / 100:.2f}",
            ln["tk_name"], ln["tk_class"], ln["client_matter_id"] or "",
        ]
        out.append("|".join(_ledes_clean(v) for v in row) + "[]")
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
