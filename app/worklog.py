"""Ways to catch time as it happens or soon after: running timers, and sent email or meetings that were never logged."""
import datetime as dt
import math
import re

from . import accounts, audit, billing, crypto, db, matching, services

# ---------------------------------------------------------------- timers (kept on the server: closing the browser is fine)

_SEL = ("SELECT t.*, c.name client_name, m.name matter_name FROM timers t LEFT JOIN clients c ON c.id=t.client_id "
        "LEFT JOIN matters m ON m.id=t.matter_id ")


def _now() -> int:
    return int(dt.datetime.now(dt.timezone.utc).timestamp())


def _shape(t: dict) -> dict:
    secs = t["seconds"] + (max(0, _now() - t["started_at"]) if t["started_at"] else 0)
    return {"id": t["id"], "client_id": t["client_id"], "matter_id": t["matter_id"], "client_name": t["client_name"],
            "matter_name": t["matter_name"], "note": t["note"] or "", "running": bool(t["started_at"]), "seconds": secs,
            "tenths": max(1, min(240, math.ceil(secs / 360))), "work_date": t["work_date"]}


def timers() -> list[dict]:
    return [_shape(t) for t in db.query(_SEL + "WHERE t.user_id=? ORDER BY t.started_at IS NULL, t.id DESC", (accounts.me()["id"],))]


def _mine(tid: int) -> dict:
    t = db.query(_SEL + "WHERE t.id=? AND t.user_id=?", (tid, accounts.me()["id"]), one=True)
    if not t:
        raise services.NotFound(f"timer {tid}")
    return t


def pause_all(except_id: int = 0) -> None:
    """One person can only be doing one thing: starting a timer pauses any other."""
    db.execute("UPDATE timers SET seconds=seconds+MAX(0, ?-started_at), started_at=NULL WHERE user_id=? AND started_at IS NOT NULL "
               "AND id!=?", (_now(), accounts.me()["id"], except_id))


def _refs(d: dict) -> tuple:
    if not d.get("client_id"):
        return None, None
    cid = services._resolve_client(d["client_id"])
    return cid, services._resolve_matter(d.get("matter_id"), cid)


def start_new(d: dict) -> dict:
    if len(timers()) >= 20:
        raise services.Invalid("You have 20 timers already. Save or discard some first.")
    cid, mid = _refs(d)
    pause_all()
    tid = db.execute("INSERT INTO timers(user_id,client_id,matter_id,note,started_at,work_date) VALUES(?,?,?,?,?,?)",
                     (accounts.me()["id"], cid, mid, (d.get("note") or "")[:2000], _now(), services._date(d.get("work_date"))))
    return _shape(_mine(tid))


def set_running(tid: int, on: bool) -> dict:
    t = _mine(tid)
    if on and not t["started_at"]:
        pause_all(tid)
        db.execute("UPDATE timers SET started_at=? WHERE id=? AND started_at IS NULL", (_now(), tid))
    elif not on:
        db.execute("UPDATE timers SET seconds=seconds+MAX(0, ?-started_at), started_at=NULL WHERE id=? AND started_at IS NOT NULL",
                   (_now(), tid))
    return _shape(_mine(tid))


def update(tid: int, d: dict) -> dict:
    t = _mine(tid)
    if "client_id" in d or "matter_id" in d:
        cid, mid = _refs({"client_id": d.get("client_id", t["client_id"]), "matter_id": d.get("matter_id")})
        db.execute("UPDATE timers SET client_id=?, matter_id=? WHERE id=?", (cid, mid, tid))
    if "note" in d:
        db.execute("UPDATE timers SET note=? WHERE id=?", ((d["note"] or "")[:2000], tid))
    return _shape(_mine(tid))


def save(tid: int, d: dict) -> dict:
    """Turn a timer into a time entry. The timer is removed first, so saving twice can't log it twice."""
    t = set_running(tid, False)
    d = {**d, "tenths": d.get("tenths") or t["tenths"], "work_date": d.get("work_date") or t["work_date"]}
    d.pop("user_id", None)
    row = _mine(tid)
    if not _take(tid):
        raise services.Conflict("That timer was already saved")
    try:
        return services.create_entry(d)
    except Exception:   # e.g. a missing client: put the timer back exactly as it was
        db.execute("INSERT INTO timers(id,user_id,client_id,matter_id,note,seconds,work_date) VALUES(?,?,?,?,?,?,?)",
                   tuple(row[k] for k in ("id", "user_id", "client_id", "matter_id", "note", "seconds", "work_date")))
        raise


def _take(tid: int) -> bool:
    conn = db.connect()
    try:
        n = conn.execute("DELETE FROM timers WHERE id=? AND user_id=?", (tid, accounts.me()["id"])).rowcount
        conn.commit()
        return n == 1
    finally:
        conn.close()


def discard(tid: int) -> None:
    _mine(tid)
    _take(tid)


# ---------------------------------------------------------------- missed time

def suggest_tenths(word_count: int, direction: str) -> int:
    # ~200 wpm to read; writing is slower (~40 wpm composing). 0.1 minimum.
    minutes = (word_count or 0) / (40 if direction == "out" else 200)
    return max(1, min(30, math.ceil(minutes / 6)))


def _zone(tz: str | None):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(tz) if tz else dt.timezone.utc
    except Exception:
        return dt.timezone.utc


def _names(addrs: str) -> str:
    out = []
    for a in [x.strip() for x in (addrs or "").split(",") if x.strip()]:
        n = re.sub(r"<[^>]*>", "", a).strip(' "')
        if not n or "@" in n:
            n = re.sub(r"[._]+", " ", a.strip("<> ").split("<")[-1].split("@")[0]).title()
        if n not in out:
            out.append(n)
    return out[0] + (f" and {len(out) - 1} other{'s' if len(out) > 2 else ''}" if len(out) > 1 else "") if out else ""


def missed(days: int = 7, tz: str | None = None) -> dict:
    """Sent email (one suggestion per conversation per day) and past meetings with no time logged.
    Only the signed-in person's own mailbox and calendar."""
    uid, zone = accounts.me()["id"], _zone(tz)
    since = dt.datetime.now(zone).date() - dt.timedelta(days=max(0, min(days, 90)) - 1)
    lo = (dt.datetime.combine(since, dt.time(), dt.timezone.utc) - dt.timedelta(days=2)).isoformat()
    rows = db.query("SELECT e.id,e.subject,e.sent_at,e.from_addr,e.to_addrs,e.cc_addrs,e.word_count,e.thread_key,e.client_id,e.matter_id,"
                    "c.name client_name,m.name matter_name FROM emails e LEFT JOIN clients c ON c.id=e.client_id "
                    "LEFT JOIN matters m ON m.id=e.matter_id WHERE e.user_id=? AND e.direction='out' AND e.status='new' "
                    "AND e.sent_at>=? ORDER BY e.sent_at", (uid, lo))
    groups: dict[tuple, dict] = {}
    for e in rows:
        when = dt.datetime.fromisoformat(e["sent_at"].replace("Z", "+00:00"))
        when = (when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)).astimezone(zone)
        if when.date() < since:
            continue
        if not matching.counterparties("out", e["from_addr"] or "", e["to_addrs"] or "", e["cc_addrs"] or ""):
            continue   # sent only to colleagues or yourself
        key = (when.date().isoformat(), e["thread_key"] or f"#{e['id']}", e["client_id"], e["matter_id"])
        g = groups.setdefault(key, {"date": key[0], "email_ids": [], "subject": e["subject"] or "(no subject)", "to": _names(e["to_addrs"]),
                                    "client_id": e["client_id"], "matter_id": e["matter_id"], "client_name": e["client_name"],
                                    "matter_name": e["matter_name"], "words": 0, "thread": e["thread_key"], "times": []})
        g["times"].append(when.astimezone(dt.timezone.utc).isoformat())
        g["email_ids"].append(e["id"])
        g["words"] += e["word_count"] or 0
    out = []
    for g in groups.values():
        subj = re.sub(r"^\s*((re|fw|fwd)\s*:\s*)+", "", g["subject"], flags=re.I).strip()
        already = db.query("SELECT COALESCE(SUM(t.tenths),0) n FROM time_entries t WHERE t.work_date=? AND t.user_id=? AND t.email_id IN "
                           "(SELECT id FROM emails WHERE user_id=? AND thread_key=? AND thread_key!='')",
                           (g["date"], uid, uid, g.pop("thread") or ""), one=True)["n"]
        g.update(tenths=suggest_tenths(g.pop("words"), "out"), already_tenths=already, count=len(g["email_ids"]),
                 narrative=f"Correspondence with {g['to'] or 'recipient'} re: {subj}.")
        g.update(kind="email", at=max(g.pop("times")))
        out.append(g)
    out += _meetings(uid, zone, since)
    out.sort(key=lambda g: (g["date"], g["at"]), reverse=True)
    return {"days": days, "since": since.isoformat(), "items": out, "tenths": sum(g["tenths"] for g in out)}


def _meetings(uid: int, zone, since: dt.date) -> list[dict]:
    out = []
    for e in db.query("SELECT e.*, c.name client_name, m.name matter_name FROM calendar_events e LEFT JOIN clients c ON c.id=e.client_id "
                      "LEFT JOIN matters m ON m.id=e.matter_id WHERE e.user_id=? AND e.status='new' AND e.start_at>=?",
                      (uid, (since - dt.timedelta(days=2)).isoformat())):
        a, b = (dt.datetime.fromisoformat(e[k].replace("Z", "+00:00")) for k in ("start_at", "end_at"))
        day = a.astimezone(zone).date()
        if day < since or b > dt.datetime.now(dt.timezone.utc):
            continue
        title, people = (crypto.dec(e["title"]) or "").strip() or "(no title)", crypto.dec(e["people"]) or ""
        names = _names(people)
        already = db.query("SELECT COALESCE(SUM(tenths),0) n FROM time_entries WHERE user_id=? AND work_date=? AND client_id=?",
                           (uid, day.isoformat(), e["client_id"]), one=True)["n"] if e["client_id"] else 0
        out.append({"kind": "meeting", "event_id": e["id"], "email_ids": [], "date": day.isoformat(), "at": a.isoformat(), "subject": title, "to": names,
                    "start": a.isoformat(), "end": b.isoformat(), "count": 1, "client_id": e["client_id"], "matter_id": e["matter_id"],
                    "client_name": e["client_name"], "matter_name": e["matter_name"], "tenths": max(1, min(240, math.ceil((b - a).total_seconds() / 360))),
                    "already_tenths": already, "narrative": f"Meeting with {names} re: {title}." if names else f"Attend {title}."})
    return out


def _claim_event(eid: int, status: str) -> None:
    conn = db.connect()
    try:
        n = conn.execute("UPDATE calendar_events SET status=? WHERE id=? AND user_id=? AND status='new'", (status, eid, accounts.me()["id"])).rowcount
        conn.commit()
    finally:
        conn.close()
    if n != 1:
        raise services.Conflict("That meeting was already dealt with. Refresh the list.")


def _claim(ids: list[int], status: str) -> None:
    """Mark these emails, all or none, only if they're yours and still unlogged."""
    if not ids or len(ids) > 200:
        raise services.Invalid("no emails given")
    ids = list(dict.fromkeys(ids))
    conn = db.connect()
    try:
        n = conn.execute(f"UPDATE emails SET status=? WHERE user_id=? AND status='new' AND id IN ({','.join('?' * len(ids))})",
                         (status, accounts.me()["id"], *ids)).rowcount
        if n != len(ids):
            conn.rollback()
            raise services.Conflict("Some of that email was already dealt with. Refresh the list.")
        conn.commit()
    finally:
        conn.close()


def log_missed(d: dict) -> dict:
    ids, eid = list(dict.fromkeys(d.pop("email_ids", None) or [])), d.pop("event_id", None)
    if eid:
        d.pop("user_id", None)
        _claim_event(eid, "logged")
        try:
            out = services.create_entry(d)
        except Exception:
            db.execute("UPDATE calendar_events SET status='new' WHERE id=?", (eid,))
            raise
        db.execute("UPDATE calendar_events SET logged_entry_id=? WHERE id=?", (out["id"], eid))
        return out
    _claim(ids, "logged")
    try:
        d.pop("user_id", None)
        out = services.create_entry({**d, "email_id": ids[0]})
    except Exception:
        db.execute(f"UPDATE emails SET status='new' WHERE id IN ({','.join('?' * len(ids))})", ids)
        raise
    db.execute(f"UPDATE emails SET logged_entry_id=? WHERE id IN ({','.join('?' * len(ids))})", (out["id"], *ids))
    return out


def dismiss_missed(ids: list[int], event_id: int | None = None) -> None:
    if event_id:
        _claim_event(event_id, "ignored")
        audit.log("calendar.marked_not_billable")
        return
    _claim(ids, "ignored")
    audit.log("email.marked_not_billable", count=len(ids))
