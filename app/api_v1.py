"""Briefhour REST API v1 — for moving time, clients, matters and invoices to other systems.

Auth:      Authorization: Bearer bh_…   (create tokens in Settings → API tokens)
Scopes:    read (GET), write (POST/PATCH/DELETE), emails (email metadata/bodies)
Sync:      every list supports ?updated_since=<ISO time> and cursor paging; /changes returns everything changed
           since a point in time, including deletions, plus the next `since` to store.
Writes:    send Idempotency-Key on POST to make retries safe.
Docs:      /api/v1/docs (interactive) and /api/v1/openapi.json
"""
import base64
import datetime as dt
import hashlib
import json
import secrets

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field

from . import billing, db, disputes, export, receivables, reports, services

api = FastAPI(title="Briefhour API", version="1", docs_url="/docs", redoc_url=None, openapi_url="/openapi.json",
              description=__doc__)
SCOPES = {"read", "write", "emails"}


# ---------------------------------------------------------------- tokens

def hash_token(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def create_token(name: str, scopes: list[str], expires_days: int | None = 365, user_id: int | None = None) -> dict:
    bad = set(scopes) - SCOPES
    if bad or not scopes:
        raise ValueError(f"scopes must be a non-empty subset of {sorted(SCOPES)}")
    if expires_days is not None and not 1 <= expires_days <= 3650:
        raise ValueError("expires_days must be between 1 and 3650 (or null for no expiry)")
    tok = "bh_" + secrets.token_urlsafe(32)
    exp = ((dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=expires_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
           if expires_days else None)
    tid = db.execute("INSERT INTO api_tokens(name,prefix,token_hash,scopes,expires_at,user_id) VALUES(?,?,?,?,?,?)",
                     (name.strip() or "token", tok[:10], hash_token(tok), " ".join(sorted(set(scopes))), exp, user_id))
    return {"id": tid, "token": tok, "prefix": tok[:10], "scopes": sorted(set(scopes)), "expires_at": exp}


class Caller:
    def __init__(self, row):
        self.id, self.name, self.scopes = row["id"], row["name"], set(row["scopes"].split())
        self.user_id = row["user_id"]  # the admin who created it: default timekeeper, and whose mailbox "emails" reads

    def need(self, scope: str):
        if scope not in self.scopes:
            raise HTTPException(403, f"token lacks the '{scope}' scope")


def caller(authorization: str = Header(None, description="Bearer bh_…")) -> Caller:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "missing bearer token")
    row = db.query("SELECT t.* FROM api_tokens t LEFT JOIN users u ON u.id=t.user_id WHERE token_hash=? AND revoked_at IS NULL "
                   "AND (t.user_id IS NULL OR u.active=1) "
                   "AND (expires_at IS NULL OR expires_at > strftime('%Y-%m-%dT%H:%M:%SZ','now'))",
                   (hash_token(authorization[7:].strip()),), one=True)
    if not row:
        raise HTTPException(401, "invalid or revoked token")
    db.execute("UPDATE api_tokens SET last_used_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?", (row["id"],))
    return Caller(row)


def reader(c: Caller = Depends(caller)) -> Caller:
    c.need("read")
    return c


def writer(c: Caller = Depends(caller)) -> Caller:
    c.need("write")
    return c


# ---------------------------------------------------------------- errors

_CODES = {400: "invalid", 401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict", 422: "invalid"}


@api.exception_handler(HTTPException)
async def _http_err(request: Request, ex: HTTPException):
    return JSONResponse({"error": {"code": _CODES.get(ex.status_code, "error"), "message": ex.detail}}, ex.status_code)


@api.exception_handler(services.NotFound)
async def _nf(request, ex):
    return JSONResponse({"error": {"code": "not_found", "message": str(ex)}}, 404)


@api.exception_handler(services.Conflict)
async def _cf(request, ex):
    return JSONResponse({"error": {"code": "conflict", "message": str(ex)}}, 409)


@api.exception_handler(services.Forbidden)
async def _fb(request, ex):
    return JSONResponse({"error": {"code": "forbidden", "message": str(ex)}}, 403)


@api.exception_handler(services.Invalid)
async def _iv(request, ex):
    return JSONResponse({"error": {"code": "invalid", "message": str(ex)}}, 400)


# ---------------------------------------------------------------- paging

def _enc(ts: str, i: int) -> str:
    return base64.urlsafe_b64encode(f"{ts}|{i}".encode()).decode().rstrip("=")


def _dec(c: str) -> tuple[str, int]:
    try:
        ts, i = base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)).decode().rsplit("|", 1)
        return ts, int(i)
    except Exception:
        raise HTTPException(400, "bad cursor")


def _norm_since(s: str | None) -> str | None:
    if not s:
        return None
    try:
        d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "updated_since must be an ISO 8601 timestamp")
    if d.tzinfo:
        d = d.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return d.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def page(base_sql: str, alias: str, where: list[str], args: list, shape, limit: int, cursor: str | None,
         updated_since: str | None) -> dict:
    where, args = list(where), list(args)
    if updated_since:
        where.append(f"{alias}.updated_at > ?"); args.append(_norm_since(updated_since))
    if cursor:
        ts, i = _dec(cursor)
        where.append(f"({alias}.updated_at > ? OR ({alias}.updated_at = ? AND {alias}.id > ?))"); args += [ts, ts, i]
    sql = base_sql + (" WHERE " + " AND ".join(where) if where else "") + f" ORDER BY {alias}.updated_at, {alias}.id LIMIT ?"
    rows = db.query(sql, args + [limit + 1])
    more = len(rows) > limit
    rows = rows[:limit]
    return {"data": [shape(r) for r in rows], "has_more": more,
            "next_cursor": _enc(rows[-1]["updated_at"], rows[-1]["id"]) if more else None}


Limit = Query(100, ge=1, le=500)


# ---------------------------------------------------------------- idempotency

def _idem_get(key: str | None, c: Caller):
    if not key:
        return None
    row = db.query("SELECT * FROM idempotency_keys WHERE key=? AND token_id=?", (key, c.id), one=True)
    return JSONResponse(json.loads(row["response"]), row["status"], headers={"Idempotent-Replayed": "true"}) if row else None


def _idem_put(key: str | None, c: Caller, status: int, body) -> JSONResponse:
    if key:
        db.execute("INSERT OR IGNORE INTO idempotency_keys(key,token_id,status,response) VALUES(?,?,?,?)",
                   (key, c.id, status, json.dumps(body)))
        db.execute("DELETE FROM idempotency_keys WHERE created_at < datetime('now','-1 day')")
    return JSONResponse(body, status)


# ---------------------------------------------------------------- meta

@api.get("/", summary="API info and who you are")
def meta(c: Caller = Depends(caller)):
    return {"api": "briefhour", "version": 1, "app_version": export.VERSION, "token": {"name": c.name, "scopes": sorted(c.scopes)},
            "server_time": dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "currency": services.currency(),
            "resources": ["/clients", "/matters", "/timekeepers", "/time-entries", "/expenses", "/invoices", "/emails", "/changes",
                          "/deleted", "/export"]}


# ---------------------------------------------------------------- clients

class ClientIn(BaseModel):
    name: str | None = None
    code: str | None = None
    rate: float | None = Field(None, description="Hourly rate in currency units")
    rate_cents: int | None = None
    billing_email: str | None = None
    address: str | None = None
    active: bool | None = None


@api.get("/clients", summary="List clients")
def list_clients(active: bool | None = None, updated_since: str | None = None, cursor: str | None = None,
                 limit: int = Limit, c: Caller = Depends(reader)):
    w, a = ([], [])
    if active is not None:
        w.append("c.active=?"); a.append(int(active))
    return page("SELECT c.* FROM clients c", "c", w, a, services.client_out, limit, cursor, updated_since)


@api.get("/clients/{cid}")
def get_client(cid: int, c: Caller = Depends(reader)):
    return services.get_client(cid)


@api.post("/clients", status_code=201)
def post_client(body: ClientIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    return _idem_get(idempotency_key, c) or _idem_put(idempotency_key, c, 201,
                                                      services.create_client(body.model_dump(exclude_none=True)))


@api.patch("/clients/{cid}")
def patch_client(cid: int, body: ClientIn, c: Caller = Depends(writer)):
    return services.update_client(cid, body.model_dump(exclude_unset=True))


# ---------------------------------------------------------------- matters

class MatterIn(BaseModel):
    client_id: int | None = None
    client_uid: str | None = None
    name: str | None = None
    number: str | None = None
    client_matter_id: str | None = None
    rate: float | None = None
    rate_cents: int | None = None
    active: bool | None = None


@api.get("/matters", summary="List matters")
def list_matters(client_id: int | None = None, active: bool | None = None, updated_since: str | None = None,
                 cursor: str | None = None, limit: int = Limit, c: Caller = Depends(reader)):
    w, a = [], []
    if client_id:
        w.append("m.client_id=?"); a.append(client_id)
    if active is not None:
        w.append("m.active=?"); a.append(int(active))
    return page(services.MATTER_SQL, "m", w, a, services.matter_out, limit, cursor, updated_since)


@api.get("/matters/{mid}")
def get_matter(mid: int, c: Caller = Depends(reader)):
    return services.get_matter(mid)


@api.post("/matters", status_code=201)
def post_matter(body: MatterIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    return _idem_get(idempotency_key, c) or _idem_put(idempotency_key, c, 201,
                                                      services.create_matter(body.model_dump(exclude_none=True)))


@api.patch("/matters/{mid}")
def patch_matter(mid: int, body: MatterIn, c: Caller = Depends(writer)):
    return services.update_matter(mid, body.model_dump(exclude_unset=True))


# ---------------------------------------------------------------- time entries

class EntryIn(BaseModel):
    user_id: int | None = Field(None, description="Timekeeper (see /timekeepers); defaults to the token's owner")
    user_uid: str | None = None
    client_id: int | None = None
    client_uid: str | None = None
    matter_id: int | None = None
    matter_uid: str | None = None
    work_date: str | None = Field(None, description="YYYY-MM-DD; defaults to today")
    tenths: int | None = Field(None, description="Time in tenths of an hour (3 = 0.3h). Or send hours or minutes.")
    hours: float | None = None
    minutes: int | None = Field(None, description="Rounded up to the next tenth")
    narrative: str | None = None
    task_code: str | None = None
    activity_code: str | None = None
    rate: float | None = Field(None, description="Override; defaults to matter → client → default rate")
    rate_cents: int | None = None


@api.get("/time-entries", summary="List time entries")
def list_entries(client_id: int | None = None, matter_id: int | None = None, user_id: int | None = None, start: str | None = None,
                 end: str | None = None, billed: bool | None = None, invoice_id: int | None = None,
                 updated_since: str | None = None, cursor: str | None = None, limit: int = Limit,
                 c: Caller = Depends(reader)):
    w, a = [], []
    for col, v in (("t.client_id", client_id), ("t.matter_id", matter_id), ("t.invoice_id", invoice_id), ("t.user_id", user_id)):
        if v:
            w.append(f"{col}=?"); a.append(v)
    if start:
        w.append("t.work_date>=?"); a.append(start)
    if end:
        w.append("t.work_date<=?"); a.append(end)
    if billed is not None:
        w.append("i.status='issued'" if billed else "(i.id IS NULL OR i.status='draft')")
    return page(services.ENTRY_SQL, "t", w, a, services.entry_out, limit, cursor, updated_since)


@api.get("/time-entries/{tid}")
def get_entry(tid: int, c: Caller = Depends(reader)):
    return services.get_entry(tid)


@api.post("/time-entries", status_code=201, summary="Create a time entry (e.g. from a phone system or calendar)")
def post_entry(body: EntryIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    d = body.model_dump(exclude_none=True)
    d["_default_user_id"] = c.user_id
    return _idem_get(idempotency_key, c) or _idem_put(idempotency_key, c, 201, services.create_entry(d))


@api.patch("/time-entries/{tid}", summary="Update an unbilled entry")
def patch_entry(tid: int, body: EntryIn, c: Caller = Depends(writer)):
    return services.update_entry(tid, body.model_dump(exclude_unset=True))


@api.delete("/time-entries/{tid}", status_code=204, summary="Delete an unbilled entry")
def delete_entry(tid: int, c: Caller = Depends(writer)):
    services.delete_entry(tid)
    return Response(status_code=204)


# ---------------------------------------------------------------- expenses

class ExpenseIn(BaseModel):
    user_id: int | None = Field(None, description="Who paid or recorded it; defaults to the token's owner")
    client_id: int | None = None
    client_uid: str | None = None
    matter_id: int | None = None
    matter_uid: str | None = None
    expense_date: str | None = Field(None, description="YYYY-MM-DD; defaults to today")
    code: str | None = Field(None, description="UTBMS expense code, E101 to E124 (E112 = court fees)")
    description: str | None = None
    quantity: float | None = None
    unit: float | None = Field(None, description="Price per unit. Or send amount for a single item.")
    unit_cents: int | None = None
    amount: float | None = None


@api.get("/expenses", summary="List expenses")
def list_expenses(client_id: int | None = None, matter_id: int | None = None, start: str | None = None, end: str | None = None,
                  billed: bool | None = None, updated_since: str | None = None, cursor: str | None = None, limit: int = Limit,
                  c: Caller = Depends(reader)):
    w, a = [], []
    for col, v in (("x.client_id=?", client_id), ("x.matter_id=?", matter_id), ("x.expense_date>=?", start), ("x.expense_date<=?", end)):
        if v:
            w.append(col); a.append(v)
    if billed is not None:
        w.append("i.status='issued'" if billed else "(i.id IS NULL OR i.status='draft')")
    return page(services.EXPENSE_SQL, "x", w, a, services.expense_out, limit, cursor, updated_since)


@api.get("/expenses/{xid}")
def get_expense(xid: int, c: Caller = Depends(reader)):
    return services.get_expense(xid)


@api.post("/expenses", status_code=201)
def post_expense(body: ExpenseIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    d = {**body.model_dump(exclude_none=True), "_default_user_id": c.user_id}
    return _idem_get(idempotency_key, c) or _idem_put(idempotency_key, c, 201, services.create_expense(d))


@api.patch("/expenses/{xid}", summary="Update an unbilled expense")
def patch_expense(xid: int, body: ExpenseIn, c: Caller = Depends(writer)):
    return services.update_expense(xid, body.model_dump(exclude_unset=True))


@api.delete("/expenses/{xid}", status_code=204, summary="Delete an unbilled expense")
def delete_expense(xid: int, c: Caller = Depends(writer)):
    services.delete_expense(xid)
    return Response(status_code=204)


# ---------------------------------------------------------------- invoices

class InvoiceIn(BaseModel):
    client_id: int
    matter_id: int | None = None
    start: str
    end: str
    override: str | None = Field(None, description="Reason for billing despite the client's blocking billing rules")


def _not_draft(inv: dict) -> dict:
    if inv["status"] == "draft":
        raise services.NotFound(f"invoice {inv['id']}")
    return inv


@api.get("/invoices", summary="List invoices (issued and void; drafts are internal to the app)")
def list_invoices(client_id: int | None = None, updated_since: str | None = None, cursor: str | None = None,
                  limit: int = Limit, c: Caller = Depends(reader)):
    w, a = (["i.status!='draft'"], [])
    if client_id:
        w.append("i.client_id=?"); a.append(client_id)
    return page(services.INVOICE_SQL, "i", w, a, services.invoice_out, limit, cursor, updated_since)


@api.get("/invoices/{iid}", summary="Invoice with its lines")
def get_invoice(iid: int, c: Caller = Depends(reader)):
    return _not_draft(services.get_invoice(iid, lines=True))


@api.get("/invoices/{iid}/ledes", response_class=PlainTextResponse, summary="LEDES 1998B")
def get_invoice_ledes(iid: int, c: Caller = Depends(reader)):
    _not_draft(services.get_invoice(iid, lines=False))
    return PlainTextResponse(billing.stored_ledes(iid))


@api.get("/invoices/{iid}/html", response_class=HTMLResponse, summary="Printable invoice")
def get_invoice_html(iid: int, c: Caller = Depends(reader)):
    _not_draft(services.get_invoice(iid, lines=False))
    return HTMLResponse(billing.stored_html(iid))


@api.post("/invoices", status_code=201, summary="Bill a client's unbilled time and expenses for a period (issued at once)")
def post_invoice(body: InvoiceIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    return _idem_get(idempotency_key, c) or _idem_put(
        idempotency_key, c, 201, services.create_invoice(body.client_id, body.matter_id, body.start, body.end, body.override))


@api.delete("/invoices/{iid}", status_code=204,
            summary="Void an invoice (kept on record as VOID; its time returns to unbilled)")
def delete_invoice(iid: int, reason: str | None = None, c: Caller = Depends(writer)):
    services.void_invoice(iid, reason)
    return Response(status_code=204)


# ---------------------------------------------------------------- flat fees and payments

class FeeIn(BaseModel):
    matter_id: int | None = None
    matter_uid: str | None = None
    user_id: int | None = Field(None, description="Timekeeper shown on LEDES; defaults to the token's owner")
    fee_date: str | None = Field(None, description="YYYY-MM-DD; billed once a bill's period covers it. Defaults to today")
    description: str
    amount: float | None = None
    amount_cents: int | None = None
    task_code: str | None = None


@api.get("/flat-fees", summary="List flat fees")
def list_fees(client_id: int | None = None, matter_id: int | None = None, billed: bool | None = None, updated_since: str | None = None,
              cursor: str | None = None, limit: int = Limit, c: Caller = Depends(reader)):
    w, a = [], []
    for col, v in (("x.client_id=?", client_id), ("x.matter_id=?", matter_id)):
        if v:
            w.append(col); a.append(v)
    if billed is not None:
        w.append("i.status='issued'" if billed else "(i.id IS NULL OR i.status='draft')")
    return page(services.FEE_SQL, "x", w, a, services.fee_out, limit, cursor, updated_since)


@api.post("/flat-fees", status_code=201)
def post_fee(body: FeeIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    d = {**body.model_dump(exclude_none=True), "_default_user_id": c.user_id}
    return _idem_get(idempotency_key, c) or _idem_put(idempotency_key, c, 201, services.create_fee(d))


@api.delete("/flat-fees/{fid}", status_code=204, summary="Delete an unbilled flat fee")
def delete_fee(fid: int, c: Caller = Depends(writer)):
    services.delete_fee(fid)
    return Response(status_code=204)


class PaymentIn(BaseModel):
    invoice_id: int
    amount: float | None = Field(None, description="Leave out amount and amount_cents to settle the whole balance")
    amount_cents: int | None = None
    kind: str = Field("payment", description="payment or writeoff (a write-off needs a note)")
    paid_date: str | None = Field(None, description="YYYY-MM-DD; defaults to today")
    method: str | None = Field(None, description="check, card, ach, wire, cash or other")
    reference: str | None = Field(None, description="Check or transaction number. Never a card number")
    note: str | None = None


@api.get("/payments", summary="List payments and write-offs, including reversed ones")
def list_payments(client_id: int | None = None, invoice_id: int | None = None, updated_since: str | None = None, cursor: str | None = None,
                  limit: int = Limit, c: Caller = Depends(reader)):
    w, a = [], []
    for col, v in (("i.client_id=?", client_id), ("p.invoice_id=?", invoice_id)):
        if v:
            w.append(col); a.append(v)
    return page(receivables.PAYMENT_SQL, "p", w, a, receivables.payment_out, limit, cursor, updated_since)


@api.post("/payments", status_code=201, summary="Record a payment (e.g. from your payment processor)")
def post_payment(body: PaymentIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    if (r := _idem_get(idempotency_key, c)):
        return r
    d = body.model_dump()
    if d["amount_cents"] is None and d["amount"] is not None:
        d["amount_cents"] = services._cents(d["amount"])
    return _idem_put(idempotency_key, c, 201, receivables.record([d])[0])


@api.delete("/payments/{pid}", summary="Reverse a payment (kept on record, no longer counted)")
def delete_payment(pid: int, reason: str, c: Caller = Depends(writer)):
    return receivables.reverse(pid, reason)


class CutIn(BaseModel):
    line_type: str = Field("invoice", description="fee, flat_fee, expense, or invoice for a cut to the whole bill")
    line_id: int | None = Field(None, description="The line's id on the invoice")
    amount: float | None = Field(None, description="Leave out amount and amount_cents to cut the whole line")
    amount_cents: int | None = None
    reason: str = Field("other", description=", ".join(disputes.REASONS))
    client_note: str | None = None
    response: str | None = None


class DisputeIn(BaseModel):
    invoice_id: int
    kind: str = Field("reduced", description="reduced or rejected (the whole bill was sent back)")
    notice_date: str | None = None
    respond_by: str | None = None
    reference: str | None = None
    reason: str | None = Field(None, description="For a rejected bill")
    note: str | None = None
    items: list[CutIn] = []


@api.get("/disputes", summary="Bills clients rejected or reduced")
def list_disputes(client_id: int | None = None, invoice_id: int | None = None, status: str | None = None, updated_since: str | None = None,
                  cursor: str | None = None, limit: int = Limit, c: Caller = Depends(reader)):
    w, a = [], []
    for col, v in (("i.client_id=?", client_id), ("d.invoice_id=?", invoice_id), ("d.status=?", status)):
        if v:
            w.append(col); a.append(v)
    return page(disputes.SQL, "d", w, a, disputes.out, limit, cursor, updated_since)


@api.post("/disputes", status_code=201, summary="Record a rejection or reduction (e.g. from an e-billing system)")
def post_dispute(body: DisputeIn, idempotency_key: str | None = Header(None), c: Caller = Depends(writer)):
    return _idem_get(idempotency_key, c) or _idem_put(idempotency_key, c, 201, disputes.open_(body.model_dump()))


@api.get("/reports/work", summary="What became of time worked in a period, by person, client or matter")
def get_work_report(start: str | None = None, end: str | None = None, by: str = "person", c: Caller = Depends(reader)):
    return reports.work(start, end, by)


@api.get("/receivables", summary="What each client owes, by days past due")
def get_receivables(c: Caller = Depends(reader)):
    return receivables.aging()


# ---------------------------------------------------------------- emails (metadata)

@api.get("/timekeepers", summary="People who record time (ids for time-entry user_id)")
def list_timekeepers(c: Caller = Depends(reader)):
    return {"data": [{"id": u["id"], "uid": u["uid"], "name": u["name"], "email": u["email"], "role": u["role"],
                      "timekeeper_id": u["timekeeper_id"], "classification": u["timekeeper_class"],
                      "rate_cents": u["rate_cents"], "active": bool(u["active"]), "updated_at": u["updated_at"]}
                     for u in db.query("SELECT * FROM users ORDER BY name COLLATE NOCASE")]}


@api.get("/emails", summary="Email metadata from the token owner's own mailbox (requires the 'emails' scope)")
def list_emails(status: str | None = Query(None, pattern="^(new|logged|ignored)$"), client_id: int | None = None,
                folder: str | None = None, after_id: int = 0, include_body: bool = False, limit: int = Limit,
                c: Caller = Depends(caller)):
    c.need("emails")
    w, a = ["e.id > ?", "e.user_id = ?"], [after_id, c.user_id or -1]
    if status:
        w.append("e.status=?"); a.append(status)
    if client_id:
        w.append("e.client_id=?"); a.append(client_id)
    if folder:
        w.append("e.folder=?"); a.append(folder)
    cols = ("e.id, e.message_id, e.folder, e.direction, e.thread_key, e.from_addr, e.from_name, e.to_addrs, e.cc_addrs, "
            "e.subject, e.sent_at, e.word_count, e.status, e.client_id, c.uid client_uid, e.matter_id, m.uid matter_uid"
            + (", e.body_text" if include_body else ", e.snippet"))
    rows = db.query(f"SELECT {cols} FROM emails e LEFT JOIN clients c ON c.id=e.client_id LEFT JOIN matters m ON "
                    f"m.id=e.matter_id WHERE {' AND '.join(w)} ORDER BY e.id LIMIT ?", a + [limit + 1])
    more = len(rows) > limit
    rows = rows[:limit]
    from . import audit, crypto
    for r in rows:
        crypto.dec_row(r, "body_text", "snippet")
    audit.log("email.listed_via_api", count=len(rows), include_body=include_body)
    return {"data": rows, "has_more": more, "next_after_id": rows[-1]["id"] if more else None}


# ---------------------------------------------------------------- sync helpers

@api.get("/deleted", summary="Records deleted since a time")
def deleted(since: str = Query(..., description="ISO 8601"), c: Caller = Depends(reader)):
    return {"data": db.query("SELECT entity, entity_id id, uid, deleted_at FROM deleted_records WHERE deleted_at > ? "
                             "ORDER BY deleted_at, id", (_norm_since(since),))}


@api.get("/changes", summary="Everything changed since a time (store next_since for the next call)")
def changes(since: str | None = Query(None, description="ISO 8601; omit for a full snapshot"), limit: int = Query(1000, ge=1, le=5000),
            c: Caller = Depends(reader)):
    # Take the high-water mark *before* reading so nothing written during the read is skipped next time.
    mark = db.query(f"SELECT {db._NOW} t", one=True)["t"]
    s = _norm_since(since) or "0000"
    out, truncated = {}, False
    for key, sql, alias, shape in (("clients", "SELECT c.* FROM clients c", "c", services.client_out),
                                   ("matters", services.MATTER_SQL, "m", services.matter_out),
                                   ("time_entries", services.ENTRY_SQL, "t", services.entry_out),
                                   ("expenses", services.EXPENSE_SQL, "x", services.expense_out),
                                   ("flat_fees", services.FEE_SQL, "x", services.fee_out),
                                   ("payments", receivables.PAYMENT_SQL, "p", receivables.payment_out),
                                   ("disputes", disputes.SQL, "d", disputes.out),
                                   ("invoices", services.INVOICE_SQL + " WHERE i.status!='draft'", "i", services.invoice_out)):
        rows = db.query(f"{sql} {'AND' if ' WHERE ' in sql[-30:] else 'WHERE'} {alias}.updated_at > ? AND {alias}.updated_at <= ? ORDER BY {alias}.updated_at, "
                        f"{alias}.id LIMIT ?", (s, mark, limit + 1))
        truncated |= len(rows) > limit
        out[key] = [shape(r) for r in rows[:limit]]
    out["deleted"] = db.query("SELECT entity, entity_id id, uid, deleted_at FROM deleted_records "
                              "WHERE deleted_at > ? AND deleted_at <= ? ORDER BY deleted_at", (s, mark))
    if truncated:
        # fall back to the oldest last-row timestamp so the next call continues where this one stopped
        lasts = [v[-1]["updated_at"] for k, v in out.items() if k != "deleted" and len(v) == limit]
        # step back 1 ms so rows sharing the boundary timestamp are re-sent rather than skipped (upsert by uid)
        b = dt.datetime.strptime(min(lasts), "%Y-%m-%dT%H:%M:%S.%fZ") - dt.timedelta(milliseconds=1)
        mark = b.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return {"since": since, "next_since": mark, "truncated": truncated, **out}


# ---------------------------------------------------------------- export

@api.get("/export", summary="Download an export (json, csv, xlsx, zip, ledes, or a preset)")
def export_endpoint(format: str = Query("json", pattern="^(json|csv|xlsx|zip|ledes|preset)$"),
                    entity: str = Query("time_entries"), preset: str | None = None, client_id: int | None = None,
                    matter_id: int | None = None, start: str | None = None, end: str | None = None,
                    billed: str | None = Query(None, pattern="^(billed|unbilled)$"), updated_since: str | None = None,
                    c: Caller = Depends(reader)):
    f = {"client_id": client_id, "matter_id": matter_id, "start": start, "end": end, "billed": billed,
         "updated_since": _norm_since(updated_since)}
    from . import audit
    audit.log("export.downloaded", format=format, entity=entity, preset=preset, **{k: v for k, v in f.items() if v})
    return render_export(format, entity, preset, f)


def render_export(fmt: str, entity: str, preset: str | None, f: dict) -> Response:
    stamp = dt.date.today().isoformat()
    if fmt == "json":
        return Response(export.to_json(f), media_type="application/json",
                        headers={"Content-Disposition": f'attachment; filename="briefhour-{stamp}.json"'})
    if fmt == "csv":
        if entity not in export.ENTITIES:
            raise HTTPException(400, f"entity must be one of {export.ENTITIES}")
        return Response(export.to_csv(export.dataset(entity, f)), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="briefhour-{entity}-{stamp}.csv"'})
    if fmt == "xlsx":
        return Response(export.to_xlsx(f), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="briefhour-{stamp}.xlsx"'})
    if fmt == "zip":
        return Response(export.to_zip(f), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="briefhour-export-{stamp}.zip"'})
    if fmt == "ledes":
        return Response(export.ledes_bundle(f), media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="briefhour-ledes-{stamp}.txt"'})
    if fmt == "preset":
        try:
            body, _name = export.preset_csv(preset or "", f)
        except KeyError:
            raise HTTPException(404, f"unknown preset '{preset}'")
        return Response(body, media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="briefhour-{preset}-{stamp}.csv"'})
    raise HTTPException(400, "unknown format")
