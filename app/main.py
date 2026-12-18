import datetime as dt
import hmac
import logging
import math
import os
import secrets
import tempfile
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import ai, billing, db, dictation, folders, imap_sync, matching, ms_oauth

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")
STATIC = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(app):
    db.init()
    if os.environ.get("DISABLE_POLLER") != "1":
        imap_sync.start_background()
    yield


app = FastAPI(title="PointOne", lifespan=lifespan)


@app.middleware("http")
async def require_login(request: Request, call_next):
    p = request.url.path
    protected = p.startswith("/api/") or p.startswith("/invoices/")
    if APP_PASSWORD and protected and p not in ("/api/login", "/api/health"):
        if not request.session.get("auth"):
            return JSONResponse({"detail": "login required"}, status_code=401)
    return await call_next(request)


# added after the auth middleware so it wraps it (session is available inside)
app.add_middleware(SessionMiddleware, secret_key=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
                   max_age=14 * 86400, same_site="lax",
                   https_only=os.environ.get("COOKIE_SECURE", "1") == "1")


# ---------- auth / meta ----------
class Login(BaseModel):
    password: str


@app.post("/api/login")
def login(body: Login, request: Request):
    if not APP_PASSWORD or hmac.compare_digest(body.password, APP_PASSWORD):
        request.session["auth"] = True
        return {"ok": True}
    raise HTTPException(401, "Wrong password")


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    return {"ok": True}


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/status")
def status():
    return {"imap": imap_sync.status, "ai": ai.status(),
            "whisper_model": os.environ.get("WHISPER_MODEL", "base.en"),
            "auth_required": bool(APP_PASSWORD)}


@app.get("/api/settings")
def settings():
    e = os.environ.get
    return {
        "mail": {"host": imap_sync._cfg()["host"], "user": e("IMAP_USER", ""),
                 "auth": "Microsoft 365 / Outlook (OAuth2)" if ms_oauth.enabled() else "Password / app password",
                 "folders_mode": e("IMAP_FOLDERS", "auto"), "since_days": e("IMAP_SINCE_DAYS", "14"),
                 "poll_seconds": e("IMAP_POLL_SECONDS", "120"), "sync": imap_sync.status},
        "microsoft": ms_oauth.status(),
        "folders": {"pattern": e("FOLDER_PATTERN", "Clients/{client}/{matter}"),
                    "auto_create": e("FOLDER_AUTO_CREATE", "1") == "1"},
        "ai": {**ai.status(), "ack_phrase": ai.ACK_PHRASE, "providers": ai.PROVIDERS},
    }


# ---------- Microsoft 365 sign-in ----------
@app.post("/api/oauth/ms/start")
def ms_start():
    try:
        return ms_oauth.start()
    except Exception as ex:
        raise HTTPException(400, str(ex))


@app.get("/api/oauth/ms/status")
def ms_status():
    return ms_oauth.status()


@app.post("/api/oauth/ms/disconnect")
def ms_disconnect():
    ms_oauth.disconnect()
    return {"ok": True}


# ---------- folders ----------
@app.get("/api/folders")
def list_folders():
    rows = db.query("SELECT f.*, c.name client_name, m.name matter_name FROM folders f "
                    "LEFT JOIN clients c ON c.id=f.client_id LEFT JOIN matters m ON m.id=f.matter_id "
                    "ORDER BY f.path COLLATE NOCASE")
    counts = {r["folder"]: r for r in db.query(
        "SELECT folder, SUM(status='new') new, COUNT(*) total FROM emails GROUP BY folder")}
    for r in rows:
        c = counts.get(r["path"], {})
        r["new"], r["total"] = c.get("new") or 0, c.get("total") or 0
        r["syncing"] = folders.should_sync(r)
    known = {r["path"] for r in rows}
    for path, c in counts.items():  # emails from folders not (yet) listed, e.g. before the first LIST
        if path not in known:
            rows.append({"id": None, "path": path, "special": "other", "new": c["new"], "total": c["total"],
                         "syncing": True, "selectable": 1, "client_id": None, "matter_id": None, "map_source": None})
    return rows


@app.post("/api/folders/refresh")
async def refresh_folders():
    try:
        rows = await run_in_threadpool(imap_sync.refresh_folders)
    except Exception as ex:
        raise HTTPException(502, f"Could not list folders: {ex}")
    return {"folders": len(rows)}


class FolderPatch(BaseModel):
    client_id: int | None = None
    matter_id: int | None = None
    sync: bool | None = None
    reset_sync: bool = False
    clear_mapping: bool = False


@app.patch("/api/folders/{fid}")
def patch_folder(fid: int, p: FolderPatch):
    f = db.query("SELECT * FROM folders WHERE id=?", (fid,), one=True)
    if not f:
        raise HTTPException(404)
    sent = p.model_dump(exclude_unset=True)
    if p.clear_mapping:
        db.execute("UPDATE folders SET client_id=NULL, matter_id=NULL, map_source=NULL WHERE id=?", (fid,))
    elif "client_id" in sent:
        db.execute("UPDATE folders SET client_id=?, matter_id=?, map_source='manual' WHERE id=?",
                   (p.client_id, p.matter_id if p.client_id else None, fid))
    if p.reset_sync:
        db.execute("UPDATE folders SET sync=NULL WHERE id=?", (fid,))
    elif p.sync is not None:
        db.execute("UPDATE folders SET sync=? WHERE id=?", (int(p.sync), fid))
    return {"ok": True, "retagged": folders.apply_mapping_to_emails(f["path"])}


@app.post("/api/sync")
async def sync_now():
    try:
        n = await run_in_threadpool(imap_sync.sync_once)
    except Exception as ex:
        raise HTTPException(502, f"IMAP sync failed: {ex}")
    return {"imported": n}


# ---------- clients / matters / rules ----------
class ClientIn(BaseModel):
    name: str
    code: str | None = None
    rate: float | None = None
    billing_email: str | None = None
    address: str | None = None
    active: bool = True


def _cents(v):
    return None if v in (None, "") else int(round(float(v) * 100))


@app.get("/api/clients")
def list_clients():
    clients = db.query("SELECT * FROM clients ORDER BY active DESC, name")
    matters = db.query("SELECT * FROM matters ORDER BY name")
    rules = db.query("SELECT * FROM match_rules ORDER BY pattern")
    unbilled = {r["client_id"]: r for r in db.query(
        "SELECT client_id, SUM(tenths) tenths, SUM(tenths*rate_cents/10.0) cents FROM time_entries "
        "WHERE invoice_id IS NULL GROUP BY client_id")}
    for c in clients:
        c["matters"] = [m for m in matters if m["client_id"] == c["id"]]
        c["rules"] = [r for r in rules if r["client_id"] == c["id"]]
        u = unbilled.get(c["id"], {})
        c["unbilled_tenths"] = u.get("tenths") or 0
        c["unbilled_cents"] = round(u.get("cents") or 0)
    return clients


@app.post("/api/clients")
def create_client(c: ClientIn):
    cid = db.execute("INSERT INTO clients(name,code,rate_cents,billing_email,address,active) VALUES(?,?,?,?,?,?)",
                     (c.name.strip(), c.code, _cents(c.rate), c.billing_email, c.address, int(c.active)))
    return {"id": cid}


@app.put("/api/clients/{cid}")
def update_client(cid: int, c: ClientIn):
    db.execute("UPDATE clients SET name=?,code=?,rate_cents=?,billing_email=?,address=?,active=? WHERE id=?",
               (c.name.strip(), c.code, _cents(c.rate), c.billing_email, c.address, int(c.active), cid))
    return {"ok": True}


class MatterIn(BaseModel):
    client_id: int
    name: str
    number: str | None = None
    client_matter_id: str | None = None
    rate: float | None = None
    active: bool = True


@app.post("/api/matters")
def create_matter(m: MatterIn):
    mid = db.execute("INSERT INTO matters(client_id,name,number,client_matter_id,rate_cents,active) VALUES(?,?,?,?,?,?)",
                     (m.client_id, m.name.strip(), m.number, m.client_matter_id, _cents(m.rate), int(m.active)))
    return {"id": mid}


@app.put("/api/matters/{mid}")
def update_matter(mid: int, m: MatterIn):
    db.execute("UPDATE matters SET client_id=?,name=?,number=?,client_matter_id=?,rate_cents=?,active=? WHERE id=?",
               (m.client_id, m.name.strip(), m.number, m.client_matter_id, _cents(m.rate), int(m.active), mid))
    return {"ok": True}


class RuleIn(BaseModel):
    pattern: str
    client_id: int
    matter_id: int | None = None


def _norm_pattern(p: str) -> str:
    p = p.strip().lower()
    return p if "@" in p else "@" + p


@app.post("/api/rules")
def create_rule(r: RuleIn):
    pat = _norm_pattern(r.pattern)
    db.execute("INSERT INTO match_rules(pattern,client_id,matter_id) VALUES(?,?,?) "
               "ON CONFLICT(pattern) DO UPDATE SET client_id=excluded.client_id, matter_id=excluded.matter_id",
               (pat, r.client_id, r.matter_id))
    return {"pattern": pat, "retagged": matching.rematch_unassigned()}


@app.delete("/api/rules/{rid}")
def delete_rule(rid: int):
    db.execute("DELETE FROM match_rules WHERE id=?", (rid,))
    return {"ok": True}


# ---------- emails ----------
EMAIL_COLS = ("e.id, e.folder, e.direction, e.from_addr, e.from_name, e.to_addrs, e.subject, e.sent_at, e.snippet, "
              "e.word_count, e.status, e.client_id, e.matter_id, e.thread_key, c.name client_name, m.name matter_name")


@app.get("/api/emails")
def list_emails(status: str = "new", client_id: int | None = None, folder: str = "", q: str = "",
                limit: int = 100, offset: int = 0):
    where, args = [], []
    if folder:
        where.append("e.folder=?"); args.append(folder)
    if status != "all":
        where.append("e.status=?"); args.append(status)
    if client_id:
        where.append("e.client_id=?"); args.append(client_id)
    if q:
        where.append("(e.subject LIKE ? OR e.from_addr LIKE ? OR e.from_name LIKE ? OR e.to_addrs LIKE ?)")
        args += [f"%{q}%"] * 4
    sql = (f"SELECT {EMAIL_COLS} FROM emails e LEFT JOIN clients c ON c.id=e.client_id "
           f"LEFT JOIN matters m ON m.id=e.matter_id {'WHERE ' + ' AND '.join(where) if where else ''} "
           "ORDER BY e.sent_at DESC LIMIT ? OFFSET ?")
    return db.query(sql, args + [min(limit, 500), offset])


def suggest_tenths(word_count: int, direction: str) -> int:
    # ~200 wpm to read; writing is slower (~40 wpm composing). 0.1 minimum.
    minutes = word_count / (40 if direction == "out" else 200)
    return max(1, min(30, math.ceil(minutes / 6)))


@app.get("/api/emails/{eid}")
def get_email(eid: int):
    e = db.query(f"SELECT {EMAIL_COLS}, e.cc_addrs, e.body_text FROM emails e "
                 "LEFT JOIN clients c ON c.id=e.client_id LEFT JOIN matters m ON m.id=e.matter_id WHERE e.id=?",
                 (eid,), one=True)
    if not e:
        raise HTTPException(404)
    e["suggested_tenths"] = suggest_tenths(e["word_count"], e["direction"])
    e["counterparties"] = matching.counterparties(e["direction"], e["from_addr"] or "", e["to_addrs"] or "", e["cc_addrs"] or "")
    e["thread"] = db.query("SELECT id, subject, sent_at, from_addr, direction, status FROM emails "
                           "WHERE thread_key=? AND thread_key!='' AND id!=? ORDER BY sent_at", (e["thread_key"], eid))
    e["entries"] = db.query("SELECT * FROM time_entries WHERE email_id=? ORDER BY id", (eid,))
    return e


class EmailPatch(BaseModel):
    client_id: int | None = None
    matter_id: int | None = None
    status: str | None = None
    remember: str | None = None  # an address or @domain to save as a rule


@app.patch("/api/emails/{eid}")
def patch_email(eid: int, p: EmailPatch):
    fields = p.model_dump(exclude_unset=True)
    remember = fields.pop("remember", None)
    if fields.get("status") not in (None, "new", "logged", "ignored"):
        raise HTTPException(400, "bad status")
    if fields:
        db.execute(f"UPDATE emails SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), eid))
    retagged = 0
    if remember and p.client_id:
        create_rule(RuleIn(pattern=remember, client_id=p.client_id, matter_id=p.matter_id))
        retagged = matching.rematch_unassigned()
    return {"ok": True, "retagged": retagged}


# ---------- dictation ----------
@app.post("/api/transcribe")
def transcribe(audio: UploadFile = File(...), email_id: int | None = Form(None), polish: bool = Form(True)):
    suffix = os.path.splitext(audio.filename or "")[1] or ".webm"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
        tmp.write(audio.file.read())
        tmp.flush()
        try:
            text = dictation.transcribe(tmp.name)
        except Exception as ex:
            raise HTTPException(500, f"Transcription failed: {ex}")
    if not polish:
        return {"text": text, "narrative": text, "tenths": dictation.spoken_tenths(text), "ai": False}
    return {"text": text, **_polish(text, email_id)}


class PolishIn(BaseModel):
    text: str
    email_id: int | None = None
    client_id: int | None = None


def _polish(text: str, email_id: int | None, client_id: int | None = None) -> dict:
    subject, client = "", ""
    if email_id:
        e = db.query("SELECT e.subject, c.name FROM emails e LEFT JOIN clients c ON c.id=e.client_id WHERE e.id=?",
                     (email_id,), one=True) or {}
        subject, client = e.get("subject") or "", e.get("name") or ""
    if client_id:
        client = (db.query("SELECT name FROM clients WHERE id=?", (client_id,), one=True) or {}).get("name", client)
    return dictation.polish(text, subject, client)


@app.post("/api/polish")
def polish(body: PolishIn):
    return _polish(body.text, body.email_id, body.client_id)


# ---------- AI ----------
def _ai_guard():
    if not ai.enabled():
        raise HTTPException(403, "AI is disabled: " + (ai.status()["disabled_reason"] or ""))


@app.post("/api/ai/suggest/{eid}")
def ai_suggest(eid: int):
    _ai_guard()
    e = db.query("SELECT * FROM emails WHERE id=?", (eid,), one=True)
    if not e:
        raise HTTPException(404)
    thread = db.query("SELECT COUNT(*) n FROM emails WHERE thread_key=? AND thread_key!='' AND id!=?",
                      (e["thread_key"], eid), one=True)["n"]
    try:
        return ai.suggest_for_email(e, thread, list_clients())
    except ai.AIError as ex:
        raise HTTPException(502, str(ex))


class ReviewIn(BaseModel):
    client_id: int | None = None
    start: str | None = None
    end: str | None = None


@app.post("/api/ai/review")
def ai_review(body: ReviewIn):
    _ai_guard()
    rows = _entries(True, body.client_id, body.start, body.end)
    try:
        return ai.review_entries(rows)
    except ai.AIError as ex:
        raise HTTPException(502, str(ex))


# ---------- time entries ----------
class EntryIn(BaseModel):
    client_id: int
    matter_id: int | None = None
    email_id: int | None = None
    work_date: str | None = None
    tenths: int
    narrative: str
    dictation_raw: str | None = None
    task_code: str | None = None
    activity_code: str | None = None
    rate: float | None = None  # override


ENTRY_SQL = ("SELECT t.*, c.name client_name, m.name matter_name, i.number invoice_number, e.subject email_subject "
             "FROM time_entries t JOIN clients c ON c.id=t.client_id LEFT JOIN matters m ON m.id=t.matter_id "
             "LEFT JOIN invoices i ON i.id=t.invoice_id LEFT JOIN emails e ON e.id=t.email_id")


def _entries(unbilled: bool, client_id: int | None, start: str | None, end: str | None):
    where, args = [], []
    if unbilled:
        where.append("t.invoice_id IS NULL")
    if client_id:
        where.append("t.client_id=?"); args.append(client_id)
    if start:
        where.append("t.work_date>=?"); args.append(start)
    if end:
        where.append("t.work_date<=?"); args.append(end)
    return db.query(f"{ENTRY_SQL} {'WHERE ' + ' AND '.join(where) if where else ''} ORDER BY t.work_date DESC, t.id DESC", args)


@app.get("/api/entries")
def list_entries(unbilled: bool = False, client_id: int | None = None, start: str | None = None, end: str | None = None):
    rows = _entries(unbilled, client_id, start, end)
    for r in rows:
        r["amount_cents"] = db.amount_cents(r["tenths"], r["rate_cents"])
    return rows


@app.get("/api/entries.csv")
def entries_csv(unbilled: bool = False, client_id: int | None = None, start: str | None = None, end: str | None = None):
    return Response(billing.entries_csv(_entries(unbilled, client_id, start, end)), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="time-entries.csv"'})


def _validate(e: EntryIn):
    if not e.narrative.strip():
        raise HTTPException(400, "Narrative is required")
    if not 1 <= e.tenths <= 240:
        raise HTTPException(400, "Time must be between 0.1 and 24.0 hours")


@app.post("/api/entries")
def create_entry(e: EntryIn):
    _validate(e)
    rate = _cents(e.rate) if e.rate is not None else billing.resolve_rate(e.client_id, e.matter_id)
    eid = db.execute(
        "INSERT INTO time_entries(email_id,client_id,matter_id,work_date,tenths,rate_cents,narrative,dictation_raw,"
        "task_code,activity_code) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (e.email_id, e.client_id, e.matter_id, e.work_date or dt.date.today().isoformat(), e.tenths, rate,
         e.narrative.strip(), e.dictation_raw, e.task_code or None, e.activity_code or None))
    if e.email_id:
        db.execute("UPDATE emails SET status='logged', client_id=COALESCE(client_id,?), matter_id=COALESCE(matter_id,?) "
                   "WHERE id=?", (e.client_id, e.matter_id, e.email_id))
    return {"id": eid}


@app.put("/api/entries/{tid}")
def update_entry(tid: int, e: EntryIn):
    _validate(e)
    cur = db.query("SELECT * FROM time_entries WHERE id=?", (tid,), one=True)
    if not cur:
        raise HTTPException(404)
    if cur["invoice_id"]:
        raise HTTPException(409, "Entry is on an invoice; void the invoice first")
    rate = _cents(e.rate) if e.rate is not None else billing.resolve_rate(e.client_id, e.matter_id)
    db.execute("UPDATE time_entries SET client_id=?,matter_id=?,work_date=?,tenths=?,rate_cents=?,narrative=?,"
               "task_code=?,activity_code=? WHERE id=?",
               (e.client_id, e.matter_id, e.work_date or cur["work_date"], e.tenths, rate, e.narrative.strip(),
                e.task_code or None, e.activity_code or None, tid))
    return {"ok": True}


@app.delete("/api/entries/{tid}")
def delete_entry(tid: int):
    cur = db.query("SELECT * FROM time_entries WHERE id=?", (tid,), one=True)
    if not cur:
        raise HTTPException(404)
    if cur["invoice_id"]:
        raise HTTPException(409, "Entry is on an invoice; void the invoice first")
    db.execute("DELETE FROM time_entries WHERE id=?", (tid,))
    if cur["email_id"] and not db.query("SELECT 1 FROM time_entries WHERE email_id=?", (cur["email_id"],), one=True):
        db.execute("UPDATE emails SET status='new' WHERE id=?", (cur["email_id"],))
    return {"ok": True}


# ---------- invoices ----------
class InvoiceIn(BaseModel):
    client_id: int
    matter_id: int | None = None
    start: str
    end: str


@app.get("/api/invoices")
def list_invoices():
    return db.query("SELECT i.*, c.name client_name, m.name matter_name FROM invoices i JOIN clients c ON c.id=i.client_id "
                    "LEFT JOIN matters m ON m.id=i.matter_id ORDER BY i.id DESC")


@app.post("/api/invoices")
def create_invoice(body: InvoiceIn):
    try:
        return {"id": billing.create_invoice(body.client_id, body.matter_id, body.start, body.end)}
    except ValueError as ex:
        raise HTTPException(400, str(ex))


@app.delete("/api/invoices/{iid}")
def void_invoice(iid: int):
    billing.void_invoice(iid)
    return {"ok": True}


@app.get("/invoices/{iid}.html", response_class=HTMLResponse)
def invoice_html(iid: int):
    try:
        return billing.invoice_html(iid)
    except KeyError:
        raise HTTPException(404)


@app.get("/invoices/{iid}.ledes")
def invoice_ledes(iid: int):
    try:
        num = db.query("SELECT number FROM invoices WHERE id=?", (iid,), one=True)["number"]
        return Response(billing.invoice_ledes(iid), media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="invoice-{num}.txt"'})
    except (KeyError, TypeError):
        raise HTTPException(404)


# ---------- static UI ----------
@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC), name="static")
