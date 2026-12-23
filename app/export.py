"""Exports for moving data to other systems: JSON, CSV, Excel, ZIP bundle, LEDES, and custom-column CSV presets.
All formats are built from the same public record shapes as the REST API (services.*_out)."""
import csv
import datetime as dt
import io
import json
import os
import re
import zipfile

from . import billing, db, disputes, receivables, services

ENTITIES = ["clients", "matters", "time_entries", "expenses", "flat_fees", "invoices", "invoice_lines", "payments", "disputes", "rules"]
VERSION = (open(os.path.join(os.path.dirname(__file__), "..", "VERSION")).read().strip()
           if os.path.exists(os.path.join(os.path.dirname(__file__), "..", "VERSION")) else "dev")


# ---------------------------------------------------------------- data

def _entries_where(f: dict) -> tuple[str, list]:
    where, args = [], []
    if f.get("client_id"):
        where.append("t.client_id=?"); args.append(int(f["client_id"]))
    if f.get("matter_id"):
        where.append("t.matter_id=?"); args.append(int(f["matter_id"]))
    if f.get("start"):
        where.append("t.work_date>=?"); args.append(f["start"])
    if f.get("end"):
        where.append("t.work_date<=?"); args.append(f["end"])
    if f.get("billed") == "unbilled":
        where.append("(i.id IS NULL OR i.status='draft')")
    elif f.get("billed") == "billed":
        where.append("i.status='issued'")
    if f.get("invoice_id"):
        where.append("t.invoice_id=?"); args.append(int(f["invoice_id"]))
    if f.get("updated_since"):
        where.append("t.updated_at>?"); args.append(f["updated_since"])
    return (" WHERE " + " AND ".join(where)) if where else "", args


def dataset(entity: str, f: dict | None = None) -> list[dict]:
    f = f or {}
    if entity == "clients":
        w, a = ("WHERE id=?", [int(f["client_id"])]) if f.get("client_id") else ("", [])
        return [services.client_out(c) for c in db.query(f"SELECT * FROM clients {w} ORDER BY name COLLATE NOCASE", a)]
    if entity == "matters":
        w, a = ("WHERE m.client_id=?", [int(f["client_id"])]) if f.get("client_id") else ("", [])
        return [services.matter_out(m) for m in db.query(f"{services.MATTER_SQL} {w} ORDER BY c.name, m.name", a)]
    if entity == "time_entries":
        w, a = _entries_where(f)
        return [services.entry_out(t) for t in db.query(f"{services.ENTRY_SQL}{w} ORDER BY t.work_date, t.id", a)]
    if entity == "expenses":
        w, a = _entries_where(f)
        w = w.replace("t.work_date", "x.expense_date").replace("t.", "x.")
        return [services.expense_out(x) for x in db.query(f"{services.EXPENSE_SQL}{w} ORDER BY x.expense_date, x.id", a)]
    if entity == "flat_fees":
        w, a = _entries_where(f)
        w = w.replace("t.work_date", "x.fee_date").replace("t.", "x.")
        return [services.fee_out(x) for x in db.query(f"{services.FEE_SQL}{w} ORDER BY x.fee_date, x.id", a)]
    if entity == "payments":
        where, a = ["1=1"], []
        for col, k in (("i.client_id=?", "client_id"), ("p.paid_date>=?", "start"), ("p.paid_date<=?", "end")):
            if f.get(k):
                where.append(col); a.append(f[k])
        return [receivables.payment_out(p) for p in db.query(f"{receivables.PAYMENT_SQL} WHERE {' AND '.join(where)} ORDER BY p.paid_date, p.id", a)]
    if entity == "disputes":     # one row per cut line; a rejected bill is one row
        where, a = ["d.outcome IS NOT 'withdrawn'"], []
        for col, k in (("i.client_id=?", "client_id"), ("d.notice_date>=?", "start"), ("d.notice_date<=?", "end")):
            if f.get(k):
                where.append(col); a.append(f[k])
        out = []
        for d in (disputes.out(d) for d in db.query(f"{disputes.SQL} WHERE {' AND '.join(where)} ORDER BY d.notice_date, d.id", a)):
            head = {k: d[k] for k in ("uid", "invoice_uid", "invoice_number", "client_id", "client_name", "kind", "status", "outcome", "notice_date", "respond_by",
                                      "appealed_date", "closed_date", "reference", "note")}
            m = lambda c: None if c is None else f"{c / 100:.2f}"
            for x in d["items"] or [{"line_type": "invoice", "work_date": None, "description": "Whole bill", "reason": d["reason"], "amount_cents": d["cut_cents"],
                                     "recovered_cents": None, "client_note": None, "response": None}]:
                out.append({**head, **{k: x[k] for k in ("line_type", "work_date", "description", "reason", "client_note", "response")},
                            "cut": m(x["amount_cents"]), "recovered": m(x["recovered_cents"]), "currency": d["currency"]})
        return out
    if entity == "invoices":
        where, a = ["i.status!='draft'"], []
        if f.get("client_id"):
            where.append("i.client_id=?"); a.append(int(f["client_id"]))
        if f.get("start"):
            where.append("i.issued_date>=?"); a.append(f["start"])
        if f.get("end"):
            where.append("i.issued_date<=?"); a.append(f["end"])
        w = (" WHERE " + " AND ".join(where)) if where else ""
        return [services.invoice_out(i) for i in db.query(f"{services.INVOICE_SQL}{w} ORDER BY i.number", a)]
    if entity == "invoice_lines":
        out = []  # from each bill's issued snapshot, so lines match what the client received
        for inv in dataset("invoices", f):
            full = services.get_invoice(inv["id"], lines=True)
            head = {"invoice_number": inv["number"], "invoice_uid": inv["uid"], "invoice_status": inv["status"]}
            for r in full["lines"]:
                out.append({"line_type": "fee", **r, **head})
            for x in full["flat_fees"]:
                out.append({**head, "line_type": "flat_fee", "work_date": x["fee_date"], "narrative": x["description"],
                            **{k: x[k] for k in ("uid", "client_id", "client_name", "client_code", "matter_id", "matter_name", "matter_number",
                                                 "task_code", "amount_cents", "amount", "currency")}})
            for x in full["expenses"]:
                out.append({**head, "line_type": "expense", "work_date": x["expense_date"], "narrative": x["description"],
                            "expense_code": x["code"], "quantity": x["quantity"], "rate_cents": x["unit_cents"], "rate": x["unit"],
                            **{k: x[k] for k in ("uid", "client_id", "client_name", "client_code", "matter_id", "matter_name", "matter_number",
                                                 "amount_cents", "amount", "currency")}})
            if inv["discount_cents"]:   # so the lines always add up to the invoice total
                out.append({**head, "line_type": "discount", "work_date": inv["issued_date"], "narrative": inv["discount_note"] or "Courtesy discount",
                            "client_id": inv["client_id"], "client_name": inv["client_name"], "client_code": inv["client_code"],
                            "amount_cents": -inv["discount_cents"], "amount": f"-{inv['discount']}", "currency": inv["currency"]})
            if inv["share_percent"] is not None:
                cut = inv["total_cents"] + inv["discount_cents"] - sum(x["amount_cents"] for k in ("lines", "flat_fees", "expenses") for x in full[k])
                out.append({**head, "line_type": "split_adjustment", "work_date": inv["issued_date"], "narrative": f"Share of {inv['share_percent']:g}%",
                            "client_id": inv["client_id"], "client_name": inv["client_name"], "client_code": inv["client_code"],
                            "amount_cents": cut, "amount": f"{cut / 100:.2f}", "currency": inv["currency"]})
        return out
    if entity == "rules":
        return [{"id": r["id"], "uid": r["uid"], "pattern": r["pattern"], "client_id": r["client_id"],
                 "client_name": r["client_name"], "matter_id": r["matter_id"], "matter_name": r["matter_name"],
                 "updated_at": r["updated_at"]}
                for r in db.query("SELECT r.*, c.name client_name, m.name matter_name FROM match_rules r "
                                  "JOIN clients c ON c.id=r.client_id LEFT JOIN matters m ON m.id=r.matter_id ORDER BY pattern")]
    raise ValueError(f"unknown entity {entity}")


def _meta() -> dict:
    f = billing.firm()
    return {"format": "briefhour-export", "schema_version": 1, "app_version": VERSION,
            "exported_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "currency": services.currency(),
            "firm": {k: f[k] for k in ("name", "address", "email", "phone", "law_firm_id")},
            "timekeeper": {"id": f["timekeeper_id"], "name": f["timekeeper_name"], "classification": f["timekeeper_class"]}}


def to_json(f: dict | None = None, entities: list[str] | None = None) -> str:
    out = _meta()
    out["filters"] = {k: v for k, v in (f or {}).items() if v}
    for e in entities or ENTITIES:
        out[e] = dataset(e, f)
    return json.dumps(out, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------- flat formats

def flatten(rec: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in rec.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(flatten(v, key + "."))
        elif isinstance(v, list):
            out[key] = json.dumps(v, ensure_ascii=False)
        else:
            out[key] = v
    return out


_NUMERIC = re.compile(r"^-?\d+(\.\d+)?$")


def safe_cell(v):
    """Neutralise spreadsheet formula injection (email text can start with '=', '+', '@' …)."""
    if isinstance(v, str) and v and (v[0] in "=+@\t\r" or (v[0] == "-" and not _NUMERIC.match(v))):
        return "'" + v
    return v


def to_csv(rows: list[dict], columns: list[str] | None = None, headers: list[str] | None = None,
           delimiter: str = ",", safe: bool = True) -> str:
    flat = [flatten(r) for r in rows]
    cols = columns or list(dict.fromkeys(k for r in flat for k in r))   # rows of one export can differ (fees, expenses)
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\r\n")
    w.writerow(headers or cols)
    for r in flat:
        w.writerow([safe_cell(r.get(c)) if safe else r.get(c) for c in cols])
    return "\ufeff" + buf.getvalue()  # BOM so Excel opens UTF-8 (accents, €) correctly


_NUMBER_FIELDS = {"hours", "amount", "rate", "total", "total_hours", "paid", "balance", "disputed", "cut", "recovered"}
_DATE_FIELDS = {"work_date", "issued_date", "period_start", "period_end", "due_date", "paid_date", "fee_date", "expense_date"}


def to_xlsx(f: dict | None = None, entities: list[str] | None = None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    wb.remove(wb.active)
    ws = wb.create_sheet("About")
    meta = _meta()
    for k, v in [("Exported", meta["exported_at"]), ("Firm", meta["firm"]["name"]), ("Currency", meta["currency"]),
                 ("Briefhour", meta["app_version"]), ("Filters", json.dumps({k: v for k, v in (f or {}).items() if v}))]:
        ws.append([k, v])
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 14, 60
    for e in entities or ENTITIES:
        rows = [flatten(r) for r in dataset(e, f)]
        ws = wb.create_sheet(e[:31])
        if not rows:
            ws.append(["(no rows)"])
            continue
        cols = list(dict.fromkeys(k for r in rows for k in r))
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="1F5FBF")
        for r in rows:
            vals = []
            for c in cols:
                v = r.get(c)
                if c in _NUMBER_FIELDS and isinstance(v, str) and _NUMERIC.match(v):
                    v = float(v)
                elif c in _DATE_FIELDS and isinstance(v, str) and len(v) == 10:
                    v = dt.date.fromisoformat(v)
                vals.append(v)
            ws.append(vals)
            for cell in ws[ws.max_row]:
                if isinstance(cell.value, str):
                    cell.data_type = "s"  # never let text become a formula
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for i, c in enumerate(cols, 1):
            ws.column_dimensions[get_column_letter(i)].width = min(60, max(10, len(c) + 2,
                *(len(str(r.get(c) or ""))*0.9 for r in rows[:200])))
            if c in _NUMBER_FIELDS:
                for cell in ws[get_column_letter(i)][1:]:
                    cell.number_format = "0.0" if "hours" in c else "#,##0.00"
            if c in _DATE_FIELDS:
                for cell in ws[get_column_letter(i)][1:]:
                    cell.number_format = "yyyy-mm-dd"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_zip(f: dict | None = None) -> bytes:
    """Everything another system (or a lawyer switching tools) needs, in one file."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("briefhour.json", to_json(f))
        for e in ENTITIES:
            z.writestr(f"csv/{e}.csv", to_csv(dataset(e, f)))
        invs = dataset("invoices", f)
        for i in invs:
            safe = re.sub(r"[^\w.-]", "_", i["number"])
            if i["status"] != "void":
                z.writestr(f"ledes/{safe}.txt", billing.stored_ledes(i["id"]))
            z.writestr(f"invoices/{safe}{'-VOID' if i['status'] == 'void' else ''}.html", billing.stored_html(i["id"]))
        if f and f.get("client_id"):  # client data package: include email metadata (never bodies)
            from . import crypto
            em = db.query("SELECT id, message_id, folder, direction, from_addr, from_name, to_addrs, cc_addrs, subject, "
                          "sent_at, status, matter_id FROM emails WHERE client_id=? ORDER BY sent_at", (int(f["client_id"]),))
            z.writestr("csv/emails.csv", to_csv(em))
        z.writestr("README.txt", (
            "Briefhour export\n\n"
            "briefhour.json      every record, nested, schema_version 1 (same shapes as the REST API)\n"
            "csv/*.csv          one file per entity, UTF-8 with BOM, nested fields flattened with dots\n"
            "ledes/*.txt        LEDES 1998B, one file per invoice\n"
            "invoices/*.html    printable invoices\n\n"
            "Money: *_cents are integers; amount/rate/total are decimal strings. Time: tenths of an hour.\n"
            "uid fields are stable UUIDs; use them to match records across systems.\n"))
    return buf.getvalue()


def ledes_bundle(f: dict | None = None) -> str:
    """All matching invoices in one LEDES 1998B file (single header)."""
    invs = [i for i in dataset("invoices", f) if i["status"] != "void"]
    lines, header = [], None
    for i in invs:
        parts = billing.stored_ledes(i["id"]).strip().split("\r\n")
        header = header or parts[:2]
        lines += parts[2:]
    return "\r\n".join((header or ["LEDES1998B[]", "|".join(billing.LEDES_FIELDS) + "[]"]) + lines) + "\r\n"


# ---------------------------------------------------------------- custom column presets

BUILTIN_PRESETS = {
    "timesheet": {
        "name": "Simple timesheet", "entity": "time_entries", "date_format": "%m/%d/%Y", "time": "hours",
        "columns": [["work_date", "Date"], ["client_name", "Client"], ["matter_name", "Matter"], ["hours", "Hours"],
                    ["rate", "Rate"], ["amount", "Amount"], ["narrative", "Description"], ["timekeeper.name", "Timekeeper"],
                    ["invoice_number", "Invoice"]]},
    "accounting": {
        "name": "Accounting import (one row per billed line)", "entity": "invoice_lines", "date_format": "%Y-%m-%d",
        "time": "hours",
        "columns": [["invoice_number", "InvoiceNo"], ["client_name", "Customer"], ["work_date", "ServiceDate"],
                    ["narrative", "Description"], ["hours", "Qty"], ["rate", "Rate"], ["amount", "Amount"],
                    ["matter_number", "Class"]]},
    "minutes": {
        "name": "Time in minutes (payroll / practice tools)", "entity": "time_entries", "date_format": "%Y-%m-%d",
        "time": "minutes",
        "columns": [["uid", "ExternalId"], ["work_date", "Date"], ["client_code", "ClientCode"], ["client_name", "Client"],
                    ["matter_number", "MatterNo"], ["minutes", "Minutes"], ["narrative", "Notes"], ["task_code", "Task"],
                    ["activity_code", "Activity"], ["billed", "Billed"]]},
}


def presets() -> dict:
    try:
        custom = json.loads(db.get_setting("export_presets") or "{}")
    except json.JSONDecodeError:
        custom = {}
    return {**BUILTIN_PRESETS, **custom}


def save_presets(custom: dict) -> None:
    for key, p in custom.items():
        if not re.fullmatch(r"[a-z0-9_-]{1,40}", key):
            raise ValueError(f"preset key '{key}' must be lowercase letters, digits, - or _")
        if p.get("entity") not in ENTITIES:
            raise ValueError(f"preset '{key}': entity must be one of {ENTITIES}")
        if not p.get("columns"):
            raise ValueError(f"preset '{key}': columns are required")
    db.set_setting("export_presets", json.dumps(custom))


def _fmt_time(r: dict, mode: str):
    t = r.get("tenths") or 0
    return {"hours": f"{t / 10:.1f}", "minutes": t * 6, "hh:mm": f"{t * 6 // 60}:{t * 6 % 60:02d}"}.get(mode, f"{t / 10:.1f}")


def preset_csv(key: str, f: dict | None = None) -> tuple[str, str]:
    p = presets().get(key)
    if not p:
        raise KeyError(key)
    rows = []
    for r in dataset(p["entity"], f):
        flat = flatten(r)
        for k in list(flat):
            if k in _DATE_FIELDS and flat[k] and p.get("date_format"):
                flat[k] = dt.date.fromisoformat(flat[k]).strftime(p["date_format"])
        if "tenths" in r and p.get("time"):
            flat["hours"] = _fmt_time(r, p["time"]) if p["time"] != "minutes" else flat["hours"]
        if isinstance(flat.get("billed"), bool):
            flat["billed"] = "Yes" if flat["billed"] else "No"
        rows.append(flat)
    cols = [c[0] for c in p["columns"]]
    heads = [c[1] if len(c) > 1 else c[0] for c in p["columns"]]
    return to_csv(rows, cols, heads, p.get("delimiter", ",")), p["name"]
