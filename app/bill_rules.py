"""Client billing rules (outside counsel guidelines), checked by plain rules on this server: no AI involved.

Time is always saved, so work is never lost; problems are shown at once. If a client's rules are set to "block",
a bill with unresolved problems can't be issued without a written reason, which goes in the audit trail.
"""
import json
import re

from . import db

DEFAULTS = {"mode": "warn", "max_tenths_entry": None, "max_tenths_day": None, "max_rate_cents": None, "min_words": None,
            "require_task_code": False, "require_activity_code": False, "no_block_billing": False, "no_vague": False,
            "max_age_days": None, "banned": [], "excluded_expenses": [], "notes": ""}
_INTS = {"max_tenths_entry": (1, 240), "max_tenths_day": (1, 240), "max_rate_cents": (1, 10_000_000), "min_words": (1, 50),
         "max_age_days": (1, 3650)}
_BOOLS = ("require_task_code", "require_activity_code", "no_block_billing", "no_vague")

_VERBS = ("review|revis|draft|prepar|research|analy[sz]|call|telephon|phon|confer|meet|met|discuss|correspond|email|e-mail|"
          "attend|negotiat|edit|finali[sz]|fil|serv|travel|appear|argu|investigat|summari[sz]|compil|respond|repl|read|wr[io]t|"
          "exchang|coordinat|participat|deliver|updat|redlin|interview|depos|submit")
_TASK = re.compile(rf"^(?:{_VERBS})\w*\b", re.I)
_VAGUE = re.compile(r"^(?:attention to|attend to|work(?:ed)? on|various|miscellaneous|misc\b|file review|review(?:ed)? file|"
                    r"legal services|case management|follow[- ]?up|continued work|general matters)", re.I)


def clean(d: dict) -> dict:
    out = dict(DEFAULTS)
    unknown = set(d) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"unknown rule: {', '.join(sorted(unknown))}")
    mode = d.get("mode") or "warn"
    if mode not in ("warn", "block"):
        raise ValueError("mode must be warn or block")
    out["mode"] = mode
    for k, (lo, hi) in _INTS.items():
        v = d.get(k)
        if v in (None, ""):
            continue
        if int(v) != v or not lo <= int(v) <= hi:
            raise ValueError(f"{k} is out of range")
        out[k] = int(v)
    for k in _BOOLS:
        out[k] = bool(d.get(k))
    for k in ("banned", "excluded_expenses"):
        vals = [str(x).strip() for x in (d.get(k) or []) if str(x).strip()]
        if len(vals) > 50 or any(len(x) > 80 for x in vals):
            raise ValueError("up to 50 phrases of 80 characters")
        out[k] = vals
    out["notes"] = str(d.get("notes") or "").strip()[:2000]
    return out


def is_default(r: dict) -> bool:
    return all(r[k] == v for k, v in DEFAULTS.items() if k != "mode")


def get(client_id: int) -> dict:
    row = db.query("SELECT billing_rules FROM clients WHERE id=?", (client_id,), one=True)
    try:
        return {**DEFAULTS, **json.loads(row["billing_rules"])} if row and row["billing_rules"] else dict(DEFAULTS)
    except ValueError:
        return dict(DEFAULTS)


def tasks_in(text: str) -> int:
    """How many separate tasks a narrative describes. "Review and revise motion" is one; "Draft motion; call client" is two."""
    parts = [p.strip(" .") for p in re.split(r";|,|\.\s|\band\b|&", text or "")]
    return sum(1 for p in parts if _TASK.match(p) and len(p.split()) > 1)


def check_entry(e: dict, rules: dict | None = None, today: str | None = None) -> list[dict]:
    """e: client_id, tenths, rate_cents, narrative, task_code, activity_code, work_date, user_id, id (if saved)."""
    r = rules if rules is not None else get(e["client_id"])
    out = []

    def add(code, msg):
        out.append({"code": code, "message": msg})
    text, t = (e.get("narrative") or "").strip(), e.get("tenths") or 0
    if r["max_tenths_entry"] and t > r["max_tenths_entry"]:
        add("entry_limit", f"{t / 10:.1f}h is over this client's {r['max_tenths_entry'] / 10:.1f}h limit for one entry")
    if r["max_tenths_day"] and e.get("work_date") and e.get("user_id"):
        other = db.query("SELECT COALESCE(SUM(COALESCE(billed_tenths, tenths)),0) n FROM time_entries WHERE client_id=? AND user_id=? "
                         "AND work_date=? AND id!=?", (e["client_id"], e["user_id"], e["work_date"], e.get("id") or 0), one=True)["n"]
        if other + t > r["max_tenths_day"]:
            add("day_limit", f"{(other + t) / 10:.1f}h that day is over this client's {r['max_tenths_day'] / 10:.1f}h daily limit")
    if r["max_rate_cents"] and (e.get("rate_cents") or 0) > r["max_rate_cents"]:
        add("rate_cap", f"Rate ${e['rate_cents'] / 100:,.2f} is over this client's ${r['max_rate_cents'] / 100:,.2f} cap")
    if r["require_task_code"] and not e.get("task_code"):
        add("task_code", "This client requires a task code")
    if r["require_activity_code"] and not e.get("activity_code"):
        add("activity_code", "This client requires an activity code")
    if text:
        if r["min_words"] and len(text.split()) < r["min_words"]:
            add("too_short", f"Narrative needs at least {r['min_words']} words")
        if r["no_block_billing"] and tasks_in(text) > 1:
            add("block_billing", "Looks like several tasks in one entry (block billing)")
        if r["no_vague"] and _VAGUE.match(text):
            add("vague", "Narrative is vague: say what was done and why")
        for p in r["banned"]:
            if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text, re.I):
                add("banned", f"This client doesn't accept “{p}”")
    if r["max_age_days"] and e.get("work_date"):
        import datetime as dt
        age = (dt.date.fromisoformat(today or dt.date.today().isoformat()) - dt.date.fromisoformat(e["work_date"])).days
        if age > r["max_age_days"]:
            add("too_old", f"Work is {age} days old; this client accepts up to {r['max_age_days']}")
    return out


def check_expense(x: dict, rules: dict | None = None) -> list[dict]:
    r = rules if rules is not None else get(x["client_id"])
    return ([{"code": "expense", "message": f"This client doesn't pay for {x['code']} expenses"}]
            if x.get("code") in r["excluded_expenses"] else [])
