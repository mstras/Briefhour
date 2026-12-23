"""Records retention, legal holds and client erasure.

Defaults follow the strictest common US rule for billing records (7 years — e.g. New York, Colorado and New Jersey;
the ABA model rule says 5) and data-minimisation for everything else: Briefhour keeps only what billing needs.
Every value is configurable because the right period depends on your jurisdiction and practice area.

Nothing under legal hold is ever purged or erased. Billing records past their retention period are never destroyed
automatically — they are listed as eligible and destroyed only when a person confirms.
"""
import datetime as dt
import json
import logging
import os
import threading
import time

from . import audit, db

log = logging.getLogger("retention")


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def policy() -> dict:
    return {
        "billing_years": _int("RETAIN_BILLING_YEARS", 7),            # time entries + invoices, from the work/issue date
        "email_body_days": _int("RETAIN_EMAIL_BODY_DAYS", 90),       # body text of logged / not-billable emails
        "unreviewed_email_body_days": _int("RETAIN_UNREVIEWED_EMAIL_BODY_DAYS", 365),  # bodies never reviewed
        "ignored_email_days": _int("RETAIN_IGNORED_EMAIL_DAYS", 30),  # whole record of emails marked not billable
        "dictation_days": _int("RETAIN_DICTATION_DAYS", 30),          # raw dictation transcript (narrative is kept)
        "operational_log_days": _int("RETAIN_OPERATIONAL_LOG_DAYS", 90),  # webhook deliveries, idempotency keys
        "ai_log_days": _int("RETAIN_AI_LOG_DAYS", 365),
        "sync_tombstone_days": _int("RETAIN_SYNC_TOMBSTONE_DAYS", 365),
    }


_HOLD = ("NOT EXISTS (SELECT 1 FROM clients hc WHERE hc.id={a}.client_id AND hc.legal_hold=1) AND "
         "NOT EXISTS (SELECT 1 FROM matters hm WHERE hm.id={a}.matter_id AND hm.legal_hold=1)")


def _cut(days: int) -> str:
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")


def _billing_cutoff(years: int) -> str:
    t = dt.date.today()
    try:
        return t.replace(year=t.year - years).isoformat()
    except ValueError:  # 29 Feb
        return t.replace(year=t.year - years, day=28).isoformat()


def _plan(p: dict) -> list[tuple[str, str, str, list]]:
    """(label, count_sql, action_sql, args) — each action respects legal holds."""
    h = _HOLD.format(a="e")
    steps = []
    if p["email_body_days"] > 0:
        steps.append(("email bodies (logged / not billable)",
                      f"SELECT COUNT(*) FROM emails e WHERE e.status IN ('logged','ignored') AND e.sent_at < ? "
                      f"AND e.body_purged_at IS NULL AND {h}",
                      f"UPDATE emails SET body_text=NULL, snippet=NULL, body_purged_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                      f"WHERE id IN (SELECT e.id FROM emails e WHERE e.status IN ('logged','ignored') AND e.sent_at < ? "
                      f"AND e.body_purged_at IS NULL AND {h})", [_cut(p["email_body_days"])]))
    if p["unreviewed_email_body_days"] > 0:
        steps.append(("email bodies (never reviewed)",
                      f"SELECT COUNT(*) FROM emails e WHERE e.status='new' AND e.sent_at < ? AND e.body_purged_at IS NULL AND {h}",
                      f"UPDATE emails SET body_text=NULL, snippet=NULL, body_purged_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                      f"WHERE id IN (SELECT e.id FROM emails e WHERE e.status='new' AND e.sent_at < ? "
                      f"AND e.body_purged_at IS NULL AND {h})", [_cut(p["unreviewed_email_body_days"])]))
    if p["ignored_email_days"] > 0:
        steps.append(("not-billable emails (whole record)",
                      f"SELECT COUNT(*) FROM emails e WHERE e.status='ignored' AND e.sent_at < ? AND {h} "
                      f"AND NOT EXISTS (SELECT 1 FROM time_entries t WHERE t.email_id=e.id)",
                      f"DELETE FROM emails WHERE id IN (SELECT e.id FROM emails e WHERE e.status='ignored' AND e.sent_at < ? "
                      f"AND {h} AND NOT EXISTS (SELECT 1 FROM time_entries t WHERE t.email_id=e.id))",
                      [_cut(p["ignored_email_days"])]))
    hc = _HOLD.format(a="e")   # calendar copies are re-read for 90 days, so keep them slightly longer than that
    steps.append(("calendar copies", f"SELECT COUNT(*) FROM calendar_events e WHERE e.end_at < ? AND {hc}",
                  f"DELETE FROM calendar_events WHERE id IN (SELECT e.id FROM calendar_events e WHERE e.end_at < ? AND {hc})", [_cut(100)]))
    if p["dictation_days"] > 0:
        ht = _HOLD.format(a="t")
        steps.append(("raw dictation transcripts",
                      f"SELECT COUNT(*) FROM time_entries t WHERE t.dictation_raw IS NOT NULL AND t.created_at < ? AND {ht}",
                      f"UPDATE time_entries SET dictation_raw=NULL WHERE id IN (SELECT t.id FROM time_entries t "
                      f"WHERE t.dictation_raw IS NOT NULL AND t.created_at < ? AND {ht})",
                      [_cut(p["dictation_days"]).replace("T", " ")]))
    if p["operational_log_days"] > 0:
        c = _cut(p["operational_log_days"]).replace("T", " ")
        steps.append(("webhook delivery log", "SELECT COUNT(*) FROM webhook_deliveries WHERE status!='pending' AND created_at < ?",
                      "DELETE FROM webhook_deliveries WHERE status!='pending' AND created_at < ?", [c]))
        steps.append(("API idempotency keys", "SELECT COUNT(*) FROM idempotency_keys WHERE created_at < ?",
                      "DELETE FROM idempotency_keys WHERE created_at < ?", [c]))
    if p["ai_log_days"] > 0:
        c = _cut(p["ai_log_days"]).replace("T", " ")
        steps.append(("AI usage log", "SELECT COUNT(*) FROM ai_log WHERE at < ?", "DELETE FROM ai_log WHERE at < ?", [c]))
    if p["sync_tombstone_days"] > 0:
        c = _cut(p["sync_tombstone_days"])
        steps.append(("API deletion tombstones", "SELECT COUNT(*) FROM deleted_records WHERE deleted_at < ?",
                      "DELETE FROM deleted_records WHERE deleted_at < ?", [c]))
    return steps


def run(dry_run: bool = True, actor: str | None = None) -> dict:
    p = policy()
    out = {"policy": p, "dry_run": dry_run, "actions": [], "billing_eligible": billing_eligible(p)}
    conn = db.connect()
    try:
        for label, count_sql, action_sql, args in _plan(p):
            n = conn.execute(count_sql, args).fetchone()[0]
            if n and not dry_run:
                conn.execute(action_sql, args)
            out["actions"].append({"what": label, "count": n})
        if not dry_run:
            conn.commit()
    finally:
        conn.close()
    if not dry_run:
        db.set_setting("retention_last_run", dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
        audit.log("retention.run", actor=actor, **{a["what"]: a["count"] for a in out["actions"] if a["count"]})
    return out


def billing_eligible(p: dict | None = None) -> dict:
    """Billing records older than the retention period (not on hold). Reported, never auto-destroyed."""
    p = p or policy()
    cut = _billing_cutoff(p["billing_years"])
    h = _HOLD.format(a="t")
    entries = db.query(f"SELECT COUNT(*) n FROM time_entries t WHERE t.work_date < ? AND {h} AND "
                       f"(t.invoice_id IS NULL OR t.invoice_id IN (SELECT id FROM invoices WHERE issued_date < ?))",
                       (cut, cut), one=True)["n"]
    hi = _HOLD.format(a="i")
    invoices = db.query(f"SELECT COUNT(*) n FROM invoices i WHERE i.issued_date < ? AND {hi}", (cut,), one=True)["n"]
    hx = _HOLD.format(a="x")
    expenses = db.query(f"SELECT COUNT(*) n FROM expenses x WHERE x.expense_date < ? AND {hx} AND "
                        f"(x.invoice_id IS NULL OR x.invoice_id IN (SELECT id FROM invoices WHERE issued_date < ?))",
                        (cut, cut), one=True)["n"]
    fees = db.query(f"SELECT COUNT(*) n FROM fees x WHERE x.fee_date < ? AND {hx} AND "
                    f"(x.invoice_id IS NULL OR x.invoice_id IN (SELECT id FROM invoices WHERE issued_date < ?))", (cut, cut), one=True)["n"]
    return {"cutoff": cut, "time_entries": entries, "invoices": invoices, "expenses": expenses, "flat_fees": fees}


def destroy_expired_billing(confirm: str, actor: str | None = None) -> dict:
    """Permanently delete billing records older than the retention period. Requires confirm == cutoff date."""
    p = policy()
    elig = billing_eligible(p)
    if confirm != elig["cutoff"]:
        raise ValueError(f"type the cutoff date {elig['cutoff']} to confirm permanent destruction")
    cut = elig["cutoff"]
    conn = db.connect()
    try:
        h, hi = _HOLD.format(a="t"), _HOLD.format(a="i")
        conn.execute(f"DELETE FROM time_entries WHERE id IN (SELECT t.id FROM time_entries t WHERE t.work_date < ? AND {h} "
                     f"AND (t.invoice_id IS NULL OR t.invoice_id IN (SELECT id FROM invoices WHERE issued_date < ?)))",
                     (cut, cut))
        hx = _HOLD.format(a="x")
        conn.execute(f"DELETE FROM expenses WHERE id IN (SELECT x.id FROM expenses x WHERE x.expense_date < ? AND {hx} "
                     f"AND (x.invoice_id IS NULL OR x.invoice_id IN (SELECT id FROM invoices WHERE issued_date < ?)))", (cut, cut))
        conn.execute(f"DELETE FROM fees WHERE id IN (SELECT x.id FROM fees x WHERE x.fee_date < ? AND {hx} "
                     f"AND (x.invoice_id IS NULL OR x.invoice_id IN (SELECT id FROM invoices WHERE issued_date < ?)))", (cut, cut))
        # payments go with their invoice
        conn.execute(f"DELETE FROM invoices WHERE id IN (SELECT i.id FROM invoices i WHERE i.issued_date < ? AND {hi} "
                     f"AND NOT EXISTS (SELECT 1 FROM time_entries t WHERE t.invoice_id=i.id) "
                     f"AND NOT EXISTS (SELECT 1 FROM expenses x WHERE x.invoice_id=i.id) "
                     f"AND NOT EXISTS (SELECT 1 FROM fees x WHERE x.invoice_id=i.id))", (cut,))
        conn.commit()
    finally:
        conn.close()
    audit.log("retention.billing_destroyed", actor=actor, cutoff=cut, **{k: v for k, v in elig.items() if k != "cutoff"})
    return elig


# ---------------------------------------------------------------- legal hold

def set_hold(entity: str, eid: int, on: bool, reason: str | None) -> None:
    table = {"client": "clients", "matter": "matters"}[entity]
    if on and not (reason or "").strip():
        raise ValueError("a reason is required to place a legal hold")
    db.execute(f"UPDATE {table} SET legal_hold=?, legal_hold_reason=?, legal_hold_at=? WHERE id=?",
               (int(on), reason if on else None, dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds") if on else None,
                eid))
    audit.log("legal_hold.placed" if on else "legal_hold.released", entity, eid, reason=reason)


# ---------------------------------------------------------------- client erasure (privacy requests)

def erase_client(cid: int, dry_run: bool = True, actor: str | None = None) -> dict:
    """Remove a client's personal content while keeping records the law requires (billing, until retention ends).
    GDPR Art. 17(3)(b)/(e) and US state privacy laws allow keeping data needed for legal obligations or claims."""
    c = db.query("SELECT * FROM clients WHERE id=?", (cid,), one=True)
    if not c:
        raise KeyError(cid)
    held = c["legal_hold"] or db.query("SELECT 1 FROM matters WHERE client_id=? AND legal_hold=1", (cid,), one=True)
    if held:
        raise PermissionError("client or one of its matters is on legal hold; erasure is blocked until the hold is released")
    plan = {
        "email_bodies_purged": db.query("SELECT COUNT(*) n FROM emails WHERE client_id=? AND body_purged_at IS NULL", (cid,), one=True)["n"],
        "emails_deleted": db.query("SELECT COUNT(*) n FROM emails e WHERE client_id=? AND NOT EXISTS "
                                   "(SELECT 1 FROM time_entries t WHERE t.email_id=e.id)", (cid,), one=True)["n"],
        "dictation_cleared": db.query("SELECT COUNT(*) n FROM time_entries WHERE client_id=? AND dictation_raw IS NOT NULL", (cid,), one=True)["n"],
        "email_rules_deleted": db.query("SELECT COUNT(*) n FROM match_rules WHERE client_id=?", (cid,), one=True)["n"],
        "kept_billing_entries": db.query("SELECT COUNT(*) n FROM time_entries WHERE client_id=?", (cid,), one=True)["n"],
        "kept_invoices": db.query("SELECT COUNT(*) n FROM invoices WHERE client_id=?", (cid,), one=True)["n"],
        "kept_expenses": db.query("SELECT COUNT(*) n FROM expenses WHERE client_id=?", (cid,), one=True)["n"],
        "kept_flat_fees": db.query("SELECT COUNT(*) n FROM fees WHERE client_id=?", (cid,), one=True)["n"],
        "calendar_copies_deleted": db.query("SELECT COUNT(*) n FROM calendar_events WHERE client_id=?", (cid,), one=True)["n"],
        "kept_until": None,
    }
    last = db.query("SELECT MAX(d) d FROM (SELECT MAX(work_date) d FROM time_entries WHERE client_id=? "
                    "UNION SELECT MAX(issued_date) FROM invoices WHERE client_id=? "
                    "UNION SELECT MAX(expense_date) FROM expenses WHERE client_id=? UNION SELECT MAX(fee_date) FROM fees WHERE client_id=?)", (cid,) * 4, one=True)["d"]
    if last:
        y = policy()["billing_years"]
        ld = dt.date.fromisoformat(last)
        plan["kept_until"] = ld.replace(year=ld.year + y).isoformat() if not (ld.month == 2 and ld.day == 29) else f"{ld.year + y}-02-28"
    plan["note"] = ("Billing records (time entries and issued invoices) are retained until the end of the retention "
                    "period because the law requires them; email content, dictation and sender rules are removed now.")
    if dry_run:
        return plan
    conn = db.connect()
    try:
        conn.execute("UPDATE emails SET body_text=NULL, snippet=NULL, body_purged_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                     "WHERE client_id=?", (cid,))
        conn.execute("DELETE FROM emails WHERE client_id=? AND id NOT IN (SELECT email_id FROM time_entries "
                     "WHERE email_id IS NOT NULL)", (cid,))
        conn.execute("UPDATE time_entries SET dictation_raw=NULL WHERE client_id=?", (cid,))
        conn.execute("DELETE FROM match_rules WHERE client_id=?", (cid,))
        conn.execute("DELETE FROM timers WHERE client_id=?", (cid,))
        conn.execute("DELETE FROM calendar_events WHERE client_id=?", (cid,))
        conn.execute("UPDATE folders SET client_id=NULL, matter_id=NULL, map_source=NULL WHERE client_id=?", (cid,))
        if not plan["kept_billing_entries"] and not plan["kept_invoices"] and not plan["kept_expenses"] and not plan["kept_flat_fees"] \
                and not any(s["client_id"] == cid for m in db.query("SELECT split FROM matters WHERE split IS NOT NULL") for s in json.loads(m["split"])):
            conn.execute("DELETE FROM matters WHERE client_id=?", (cid,))
            conn.execute("DELETE FROM clients WHERE id=?", (cid,))
            plan["client_record_deleted"] = True
        else:
            conn.execute("UPDATE clients SET billing_email=NULL, address=NULL WHERE id=?", (cid,))
        conn.commit()
    finally:
        conn.close()
    audit.log("privacy.client_erased", "client", cid, actor=actor, **{k: v for k, v in plan.items() if k != "note"})
    return plan


def start_daily() -> None:
    def loop():
        time.sleep(60)
        while True:
            try:
                run(dry_run=False, actor="system:retention")
            except Exception:
                log.exception("retention run failed")
            time.sleep(24 * 3600)

    threading.Thread(target=loop, daemon=True, name="retention").start()
