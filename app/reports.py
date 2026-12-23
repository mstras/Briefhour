"""Reports for partners. Two views, and they answer different questions:

  period()  what happened between two dates, by the date it happened: time worked, bills issued, money received
  work()    what became of the time worked between two dates: written down, billed, cut by the client, collected

Money received on a bill is shared across its lines in proportion to what each still carries, so people, clients and matters
add up to what was actually paid. Drafts count as unbilled. Voided bills don't count."""
import datetime as dt
from collections import defaultdict

from . import billing, db, disputes, services


def _dates(start: str | None, end: str | None) -> tuple[str, str]:
    today = dt.date.today()
    try:
        s = dt.date.fromisoformat(start) if start else today.replace(month=1, day=1)
        e = dt.date.fromisoformat(end) if end else today
    except ValueError:
        raise services.Invalid("Dates must look like 2026-01-31")
    if s > e:
        raise services.Invalid("The start date is after the end date")
    if (e - s).days > 3700:
        raise services.Invalid("Choose a period of ten years or less")
    return s.isoformat(), e.isoformat()


def _pct(a: float, b: float) -> float | None:
    return round(100 * a / b, 1) if b else None


def period(start: str | None = None, end: str | None = None) -> dict:
    s, e = _dates(start, end)
    months: dict[str, dict] = {}
    y, m = int(s[:4]), int(s[5:7])
    while (key := f"{y}-{m:02d}") <= e[:7]:
        months[key] = {"month": key, "tenths": 0, "issued_cents": 0, "collected_cents": 0, "written_off_cents": 0}
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    for sql, col in (("SELECT substr(work_date,1,7) k, SUM(tenths) n FROM time_entries WHERE work_date BETWEEN ? AND ? GROUP BY k", "tenths"),
                     ("SELECT substr(issued_date,1,7) k, SUM(total_cents) n FROM invoices WHERE status='issued' AND issued_date BETWEEN ? AND ? GROUP BY k", "issued_cents"),
                     ("SELECT substr(p.paid_date,1,7) k, SUM(p.amount_cents) n FROM payments p WHERE p.kind='payment' AND p.reversed_at IS NULL AND p.paid_date BETWEEN ? AND ? GROUP BY k", "collected_cents"),
                     ("SELECT substr(p.paid_date,1,7) k, SUM(p.amount_cents) n FROM payments p WHERE p.kind='writeoff' AND p.reversed_at IS NULL AND p.paid_date BETWEEN ? AND ? GROUP BY k", "written_off_cents")):
        for r in db.query(sql, (s, e)):
            months[r["k"]][col] = r["n"]
    cols = ("tenths", "issued_cents", "collected_cents", "written_off_cents")
    return {"start": s, "end": e, "months": list(months.values()), "totals": {c: sum(r[c] for r in months.values()) for c in cols}}


def _bill_shares(roots: list[int]) -> dict[int, dict]:
    """For each bill (all payers of a split bill together): how much of each line was billed after discount, cut and collected."""
    out = {}
    for root in roots:
        ids = [r["id"] for r in db.query("SELECT id FROM invoices WHERE id=? OR split_of=?", (root, root))]
        marks = ",".join("?" * len(ids))
        inv = db.query("SELECT * FROM invoices WHERE id=?", (root,), one=True)
        total = db.query(f"SELECT SUM(total_cents) n FROM invoices WHERE id IN ({marks})", ids, one=True)["n"] or 0
        paid = db.query(f"SELECT COALESCE(SUM(amount_cents),0) n FROM payments WHERE kind='payment' AND reversed_at IS NULL AND invoice_id IN ({marks})", ids, one=True)["n"]
        fees = sum(billing.fee_cents(t) for t in db.query("SELECT tenths, billed_tenths, rate_cents FROM time_entries WHERE invoice_id=?", (root,)))
        fees += db.query("SELECT COALESCE(SUM(amount_cents),0) n FROM fees WHERE invoice_id=?", (root,), one=True)["n"]
        cuts: dict[tuple, int] = defaultdict(int)
        for x in db.query(f"SELECT x.line_type, x.line_id, SUM(x.amount_cents-x.recovered_cents) n FROM dispute_items x JOIN disputes d ON d.id=x.dispute_id "
                          f"WHERE d.outcome='settled' AND d.status='closed' AND x.line_type!='invoice' AND d.invoice_id IN ({marks}) GROUP BY 1, 2", ids):
            cuts[(x["line_type"], x["line_id"])] = x["n"]
        base = total - sum(cuts.values())
        out[root] = {"fee_factor": 1 - (inv["discount_cents"] or 0) / fees if fees else 1, "cuts": cuts, "paid": paid / base if base > 0 else 0}
    return out


GROUPS = {"person": "By person", "client": "By client", "matter": "By matter"}
_COLS = ("tenths", "flat_tenths", "worked_cents", "unbilled_cents", "billed_at_rate_cents", "written_down_cents", "billed_cents", "client_cut_cents", "collected_cents")


def work(start: str | None = None, end: str | None = None, by: str = "person") -> dict:
    s, e = _dates(start, end)
    if by not in GROUPS:
        raise services.Invalid(f"group by one of: {', '.join(GROUPS)}")
    rows = db.query("SELECT t.id, t.tenths, t.rate_cents, t.billed_tenths, t.invoice_id, t.user_id, t.client_id, t.matter_id, i.status, u.name user_name, "
                    "c.name client_name, m.name matter_name, COALESCE(m.flat_fee,0) flat FROM time_entries t JOIN clients c ON c.id=t.client_id "
                    "LEFT JOIN matters m ON m.id=t.matter_id LEFT JOIN users u ON u.id=t.user_id LEFT JOIN invoices i ON i.id=t.invoice_id "
                    "WHERE t.work_date BETWEEN ? AND ?", (s, e))
    bills = _bill_shares(sorted({r["invoice_id"] for r in rows if r["status"] == "issued"}))
    acc: dict = {}
    total = dict.fromkeys(_COLS, 0.0)
    for r in rows:
        key, name, sub = {"person": (r["user_id"], r["user_name"] or "Not assigned", None), "client": (r["client_id"], r["client_name"], None),
                          "matter": ((r["client_id"], r["matter_id"]), r["matter_name"] or "No matter", r["client_name"])}[by]
        g = acc.setdefault(key, {"name": name, "client_name": sub, **dict.fromkeys(_COLS, 0.0)})
        worth, add = db.amount_cents(r["tenths"], r["rate_cents"]), {"tenths": r["tenths"]}
        if r["status"] == "issued":
            b = bills[r["invoice_id"]]
            net = billing.fee_cents(r) * b["fee_factor"]
            cut = min(b["cuts"].get(("fee", r["id"]), 0), net)
            add.update(worked_cents=worth, billed_at_rate_cents=worth, billed_cents=net, written_down_cents=worth - net, client_cut_cents=cut,
                       collected_cents=(net - cut) * b["paid"])
        elif r["flat"]:
            add["flat_tenths"] = r["tenths"]      # covered by a flat fee: see flat_fees()
        else:
            add.update(worked_cents=worth, unbilled_cents=worth)
        for k, v in add.items():
            g[k] += v
            total[k] += v

    def finish(g: dict) -> dict:
        g = {k: round(v) if k in _COLS else v for k, v in g.items()}
        g["billed_percent"] = _pct(g["billed_cents"], g["billed_at_rate_cents"])
        g["collected_percent"] = _pct(g["collected_cents"], g["billed_cents"])
        return g
    out = sorted((finish(g) for g in acc.values()), key=lambda g: (-g["worked_cents"], -g["tenths"], g["name"].lower()))
    return {"start": s, "end": e, "by": by, "rows": out, "total": finish({"name": "Total", "client_name": None, **total})}


def flat_fees() -> list[dict]:
    """Every flat-fee matter to date: what the fee works out to per hour, against what the hours would have cost."""
    out = []
    for m in db.query("SELECT m.id, m.name, c.name client_name, "
                      "(SELECT COALESCE(SUM(amount_cents),0) FROM fees f WHERE f.matter_id=m.id) fee, "
                      "(SELECT COALESCE(SUM(f.amount_cents),0) FROM fees f JOIN invoices i ON i.id=f.invoice_id WHERE f.matter_id=m.id AND i.status='issued') billed, "
                      "(SELECT COALESCE(SUM(t.tenths),0) FROM time_entries t WHERE t.matter_id=m.id AND t.invoice_id IS NULL) tenths, "
                      "(SELECT COALESCE(SUM(t.tenths*t.rate_cents/10.0),0) FROM time_entries t WHERE t.matter_id=m.id AND t.invoice_id IS NULL) worth "
                      "FROM matters m JOIN clients c ON c.id=m.client_id WHERE m.flat_fee=1 ORDER BY c.name, m.name"):
        out.append({"matter_id": m["id"], "name": m["name"], "client_name": m["client_name"], "fee_cents": m["fee"], "billed_cents": m["billed"], "tenths": m["tenths"],
                    "hourly_value_cents": round(m["worth"]), "effective_rate_cents": round(m["fee"] * 10 / m["tenths"]) if m["tenths"] else None,
                    "difference_cents": m["fee"] - round(m["worth"])})
    return out


def client_cuts(start: str | None = None, end: str | None = None) -> dict:
    """Why clients cut or rejected bills, for notices received in the period."""
    s, e = _dates(start, end)
    by: dict[str, dict] = {}
    for r in db.query("SELECT x.reason, COUNT(*) n, SUM(x.amount_cents) cut, SUM(CASE WHEN d.status='closed' THEN x.recovered_cents ELSE 0 END) back, "
                      "SUM(CASE WHEN d.status!='closed' THEN x.amount_cents ELSE 0 END) pending FROM dispute_items x JOIN disputes d ON d.id=x.dispute_id "
                      "WHERE d.kind='reduced' AND (d.outcome IS NULL OR d.outcome='settled') AND d.notice_date BETWEEN ? AND ? GROUP BY x.reason", (s, e)):
        by[r["reason"]] = {"reason": r["reason"], "label": disputes.REASONS[r["reason"]], "lines": r["n"], "cut_cents": r["cut"], "recovered_cents": r["back"],
                           "pending_cents": r["pending"], "written_off_cents": r["cut"] - r["back"] - r["pending"]}
    rej = db.query("SELECT reason, COUNT(*) n FROM disputes WHERE kind='rejected' AND outcome IS NOT 'withdrawn' AND notice_date BETWEEN ? AND ? GROUP BY reason ORDER BY n DESC", (s, e))
    issued = db.query("SELECT COUNT(*) n FROM invoices WHERE split_of IS NULL AND status!='draft' AND issued_date BETWEEN ? AND ?", (s, e), one=True)["n"]
    return {"reasons": sorted(by.values(), key=lambda r: -r["cut_cents"]), "rejected": [{"label": disputes.REASONS[r["reason"]], "bills": r["n"]} for r in rej],
            "rejected_count": sum(r["n"] for r in rej), "issued_count": issued}


def csv_rows(start: str | None, end: str | None, by: str) -> list[dict]:
    d = work(start, end, by)
    f = lambda c: f"{c / 100:.2f}"
    return [{**({"client": g["client_name"] or ""} if by == "matter" else {}), by: g["name"], "hours": f"{g['tenths'] / 10:.1f}", "flat_fee_hours": f"{g['flat_tenths'] / 10:.1f}",
             "worked_value": f(g["worked_cents"]), "not_yet_billed": f(g["unbilled_cents"]), "written_down": f(g["written_down_cents"]), "billed": f(g["billed_cents"]),
             "billed_percent": g["billed_percent"], "client_cuts": f(g["client_cut_cents"]), "collected": f(g["collected_cents"]), "collected_percent": g["collected_percent"]}
            for g in [*d["rows"], d["total"]]]
