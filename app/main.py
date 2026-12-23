import datetime as dt
import json
import hmac
import logging
import os
import secrets
import tempfile
import time
import re
import urllib.parse
from contextlib import asynccontextmanager

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.middleware.sessions import SessionMiddleware

from . import accounts, ai, api_v1, audit, billing, calendars, crypto, disputes, guidelines, receivables, reports, retention, security, db, bill_rules, branding, config, dictation, export, folders, google_oauth, imap_sync, matching, ms_oauth, services, webhooks, worklog

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
DEV_NO_AUTH = os.environ.get("ALLOW_NO_PASSWORD") == "1"  # local testing only: act as the first administrator
STATIC = os.path.join(os.path.dirname(__file__), "static")


@asynccontextmanager
async def lifespan(app):
    db.init()
    first_start = not db.query("SELECT 1 FROM users LIMIT 1", one=True)
    if first_start and not os.environ.get("APP_PASSWORD") and not DEV_NO_AUTH:
        raise RuntimeError("APP_PASSWORD is required on first start to create the administrator account "
                           "(with ADMIN_EMAIL). Briefhour holds privileged client email. "
                           "Set ALLOW_NO_PASSWORD=1 only for local testing.")
    accounts.bootstrap()
    crypto.key_bytes()
    audit.log("app.started", actor="system")
    if os.environ.get("DISABLE_RETENTION_JOB") != "1":
        retention.start_daily()
    if os.environ.get("DISABLE_POLLER") != "1":
        imap_sync.start_background()
        calendars.start_background()
    if os.environ.get("DISABLE_WEBHOOK_WORKER") != "1":
        webhooks.start_worker()
    yield


# The UI's internal API is not a public contract; integrations use /api/v1 (token auth, documented, versioned).
app = FastAPI(title="Briefhour", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# Authorization: first matching rule wins; anything not listed requires "admin" (deny by default).
# None = any signed-in user. "a|b" = either permission.
ROUTE_RULES = [
    (r"^/api/me(/|$)", None, None),
    (r"^/api/(status|settings|timekeepers)$", "GET", None),
    (r"^/api/(emails|folders|sync|ai/suggest|oauth/(ms|google))(/|$)", None, "inbox"),
    (r"^/api/(transcribe|polish)$", None, "inbox|time.own"),
    (r"^/api/entries\.csv$", "GET", "export"),
    (r"^/api/entries(/|$)", "GET", "time.own|time.view_all"),
    (r"^/api/entries(/|$)", None, "time.own|time.edit_all"),
    (r"^/api/(missed|calendar)(/|$)", None, "inbox"),
    (r"^/api/ai/guidelines$", None, "clients.manage"),
    (r"^/api/(fees|payments|receivables|disputes)(/|$)", None, "invoices"),
    (r"^/api/reports(/|$|\.csv$)", "GET", "reports"),
    (r"^/api/timers(/|$)", None, "time.own"),
    (r"^/api/expenses(/|$)", "GET", "time.own|time.view_all"),
    (r"^/api/expenses(/|$)", None, "time.own|time.edit_all"),
    (r"^/api/ai/review$", None, "time.own|time.view_all"),
    (r"^/api/clients$", "GET", "clients.view"),
    (r"^/api/(clients|matters|rules)(/|$)", None, "clients.manage"),
    (r"^/api/invoices(/|$)", None, "invoices"),
    (r"^/invoices/", "GET", "invoices"),
    (r"^/api/export/presets$", "GET", "export"),
    (r"^/api/export$", "GET", "export"),
    (r"^/api/legal-hold$", None, "legal_hold"),
]
_RULES = [(re.compile(rx), m, perm) for rx, m, perm in ROUTE_RULES]
PUBLIC = {"/api/login", "/api/login/mfa", "/api/health", "/api/branding", "/api/branding/logo"}
SETUP_ALLOWED = ("/api/me", "/api/logout")  # reachable while a password change / MFA enrollment is pending


def required_perm(method: str, path: str) -> str | None:
    for rx, m, perm in _RULES:
        if rx.search(path) and (m is None or m == method):
            return perm
    return "admin"


def _deny(code: int, detail: str, reason: str | None = None) -> JSONResponse:
    return JSONResponse({"detail": detail, **({"code": reason} if reason else {})}, status_code=code)


@app.middleware("http")
async def guard(request: Request, call_next):
    # The path the router will use. Never request.url here: it is rebuilt from the client's Host header, so a forged
    # Host could make a protected address look public (CVE-2026-48710).
    p = request.scope["path"]
    audit.ip_var.set(request.client.host if request.client else None)
    if p.startswith("/api/v1"):
        tok = (request.headers.get("authorization") or "")[7:].strip()
        row = db.query("SELECT t.id, t.name, u.email FROM api_tokens t LEFT JOIN users u ON u.id=t.user_id "
                       "WHERE token_hash=?", (api_v1.hash_token(tok),), one=True) if tok else None
        audit.actor_var.set(f"api:{row['name']}#{row['id']}" + (f" ({row['email']})" if row and row["email"] else "")
                            if row else "api:anonymous")
        resp = await call_next(request)
        if not p.startswith(("/api/v1/docs", "/api/v1/openapi")):
            # access log for integrations: method, path and outcome (query values are not recorded)
            audit.log("api.request", method=request.method, path=p, status=resp.status_code,
                      params=sorted(request.query_params.keys()) or None)
    else:
        audit.actor_var.set("anonymous")
        protected = p.startswith("/api/") or p.startswith("/invoices/")
        resp = None
        if protected and request.method in ("POST", "PUT", "PATCH", "DELETE") and not security.origin_ok(request.headers):
            resp = _deny(403, "cross-site request blocked")
        elif protected and p not in PUBLIC:
            user = None
            if DEV_NO_AUTH and not db.query("SELECT 1 FROM users WHERE password_hash IS NOT NULL", one=True):
                user = db.query("SELECT * FROM users WHERE role='admin' AND active=1 ORDER BY id LIMIT 1", one=True)
            else:
                user = accounts.session_user(request.session, request.headers.get("x-background") == "1")
                if not user and request.session.get("uid"):
                    request.session.clear()
                    audit.log("session.expired")
            if not user:
                resp = _deny(401, "login required")
            else:
                accounts.current.set(user)
                audit.actor_var.set(f"user:{user['email']}")
                setup = not p.startswith(SETUP_ALLOWED)
                if user["must_change_password"] and setup:
                    resp = _deny(403, "Choose a new password to continue.", "password_change")
                elif accounts.mfa_required() and not user["mfa_enabled"] and setup:
                    resp = _deny(403, "Set up two-factor authentication to continue.", "mfa_enroll")
                else:
                    need = required_perm(request.method, p)
                    if need and not any(accounts.can(x, user) for x in need.split("|")):
                        audit.log("access.denied", method=request.method, path=p)
                        resp = _deny(403, "You don't have permission for this.")
        if resp is None:
            resp = await call_next(request)
        elif p == "/api/oauth/google/callback":
            # a browser landing back from Google gets the app with a message, not a bare JSON error
            msg = ("Sign in to Briefhour, then start Google sign-in again." if resp.status_code == 401
                   else "Google sign-in couldn't be finished for this account.")
            resp = RedirectResponse("/?" + urllib.parse.urlencode({"google_error": msg}), status_code=303)
    security.apply_headers(p, resp.headers)
    return resp


# added after the auth middleware so it wraps it (session is available inside)
app.add_middleware(SessionMiddleware, secret_key=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
                   max_age=14 * 86400, same_site="lax",
                   https_only=os.environ.get("COOKIE_SECURE", "1") == "1")


# ---------- auth / meta ----------
class Login(BaseModel):
    email: str = ""
    password: str


def _me_payload(u: dict) -> dict:
    mb = imap_sync.mailbox_for(u["id"])
    return {**accounts.public(u), "perms": sorted(accounts.perms(u)), "roles": accounts.ROLE_LABELS,
            "require_mfa": accounts.mfa_required(), "mailbox": imap_sync.mailbox_status(mb),
            "recovery_codes_left": db.query("SELECT COUNT(*) n FROM recovery_codes WHERE user_id=? AND used_at IS NULL",
                                            (u["id"],), one=True)["n"]}


@app.post("/api/login")
def login(body: Login, request: Request):
    ip = request.client.host if request.client else "?"
    wait = security.locked_for(ip)
    if wait:
        audit.log("login.locked_out", email=body.email)
        raise HTTPException(429, f"Too many attempts. Try again in {wait // 60 + 1} minutes.")
    email = body.email.strip().lower()
    if not email and db.query("SELECT COUNT(*) n FROM users", one=True)["n"] == 1:
        email = db.query("SELECT email FROM users", one=True)["email"]  # single-user installs upgraded from 0.1
    u, err = accounts.authenticate(email, body.password)
    if err:
        security.record_fail(ip)
        audit.log("login.failed", email=email, reason=err)
        if err == "locked":
            raise HTTPException(429, "This account is temporarily locked after repeated failures. Try again later.")
        raise HTTPException(401, "Wrong email or password")
    security.clear_fails(ip)
    audit.actor_var.set(f"user:{u['email']}")
    if u["mfa_enabled"]:
        request.session.clear()
        request.session.update(mfa_uid=u["id"], mfa_at=time.time())
        audit.log("login.password_ok_mfa_pending")
        return {"mfa_required": True}
    accounts.start_session(request.session, u)
    audit.log("login.succeeded")
    return {"ok": True, "me": _me_payload(accounts.get(u["id"]))}


class MfaIn(BaseModel):
    code: str


@app.post("/api/login/mfa")
def login_mfa(body: MfaIn, request: Request):
    uid, at = request.session.get("mfa_uid"), request.session.get("mfa_at", 0)
    if not uid or time.time() - at > 300:
        request.session.clear()
        raise HTTPException(401, "Sign-in expired; enter your password again.")
    u = accounts.get(uid)
    audit.actor_var.set(f"user:{u['email']}")
    ip = request.client.host if request.client else "?"
    if security.locked_for(ip):
        raise HTTPException(429, "Too many attempts. Try again later.")
    step = accounts.totp_verify(crypto.dec(u["mfa_secret"]), body.code, u["mfa_last_counter"])
    if step is not None:
        db.execute("UPDATE users SET mfa_last_counter=? WHERE id=?", (step, uid))
    elif accounts.use_recovery_code(uid, body.code.strip()):
        audit.log("mfa.recovery_code_used")
    else:
        security.record_fail(ip)
        audit.log("login.mfa_failed")
        raise HTTPException(401, "That code didn't match. Try the current code from your app, or a recovery code.")
    accounts.start_session(request.session, accounts.get(uid))
    audit.log("login.succeeded", mfa=True)
    return {"ok": True, "me": _me_payload(accounts.get(uid))}


@app.post("/api/logout")
def logout(request: Request):
    request.session.clear()
    audit.log("logout")
    return {"ok": True}


@app.post("/api/logout-everywhere")
def logout_everywhere(request: Request):
    """Admin: sign every user out of every device."""
    security.bump_epoch()
    request.session.clear()
    audit.log("session.revoked_all")
    return {"ok": True}


# ---------- my account ----------
@app.get("/api/me")
def me_get():
    return _me_payload(accounts.me())


class PasswordIn(BaseModel):
    current: str
    new: str


@app.post("/api/me/password")
def me_password(body: PasswordIn, request: Request):
    u = accounts.me()
    if not accounts.verify_password(body.current, u["password_hash"]):
        audit.log("password.change_failed")
        raise HTTPException(400, "Current password is wrong.")
    try:
        accounts.set_password(u["id"], body.new)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    accounts.start_session(request.session, accounts.get(u["id"]))  # other devices are signed out
    audit.log("password.changed")
    return {"ok": True}


@app.post("/api/me/sign-out-everywhere")
def me_sign_out_everywhere(request: Request):
    u = accounts.me()
    db.execute("UPDATE users SET session_epoch=session_epoch+1 WHERE id=?", (u["id"],))
    request.session.clear()
    audit.log("session.revoked_own")
    return {"ok": True}


@app.post("/api/me/mfa/start")
def me_mfa_start():
    u = accounts.me()
    if u["mfa_enabled"]:
        raise HTTPException(409, "Two-factor authentication is already on.")
    secret = accounts.new_totp_secret()
    db.execute("UPDATE users SET mfa_secret=?, mfa_last_counter=NULL WHERE id=?", (crypto.enc(secret), u["id"]))
    uri = accounts.otpauth_uri(secret, u["email"])
    return {"secret": secret, "uri": uri, "qr": accounts.qr_svg(uri)}


@app.post("/api/me/mfa/confirm")
def me_mfa_confirm(body: MfaIn, request: Request):
    u = accounts.me()
    if u["mfa_enabled"] or not u["mfa_secret"]:
        raise HTTPException(409, "Start setup first.")
    step = accounts.totp_verify(crypto.dec(u["mfa_secret"]), body.code, None)
    if step is None:
        raise HTTPException(400, "That code didn't match. Check the time on your phone and try the next code.")
    db.execute("UPDATE users SET mfa_enabled=1, mfa_last_counter=?, session_epoch=session_epoch+1 WHERE id=?", (step, u["id"]))
    codes = accounts.new_recovery_codes(u["id"])
    accounts.start_session(request.session, accounts.get(u["id"]))
    audit.log("mfa.enabled")
    return {"ok": True, "recovery_codes": codes}


class ConfirmIn(BaseModel):
    password: str
    code: str | None = None


@app.post("/api/me/mfa/disable")
def me_mfa_disable(body: ConfirmIn):
    u = accounts.me()
    if accounts.mfa_required():
        raise HTTPException(403, "Your firm requires two-factor authentication.")
    if not accounts.verify_password(body.password, u["password_hash"]):
        raise HTTPException(400, "Password is wrong.")
    db.execute("UPDATE users SET mfa_enabled=0, mfa_secret=NULL, mfa_last_counter=NULL WHERE id=?", (u["id"],))
    db.execute("DELETE FROM recovery_codes WHERE user_id=?", (u["id"],))
    audit.log("mfa.disabled")
    return {"ok": True}


@app.post("/api/me/recovery-codes")
def me_recovery_codes(body: ConfirmIn):
    u = accounts.me()
    if not u["mfa_enabled"]:
        raise HTTPException(409, "Turn on two-factor authentication first.")
    if not accounts.verify_password(body.password, u["password_hash"]):
        raise HTTPException(400, "Password is wrong.")
    audit.log("mfa.recovery_codes_regenerated")
    return {"recovery_codes": accounts.new_recovery_codes(u["id"])}


class MailboxIn(BaseModel):
    host: str | None = None
    port: int = 993
    username: str | None = None
    auth: str = "password"
    password: str | None = None       # write-only; omit to keep the stored one
    folders_mode: str = "auto"
    since_days: int = 14
    active: bool = True


@app.get("/api/me/mailbox")
def me_mailbox(request: Request):
    u = accounts.me()
    mb = imap_sync.mailbox_for(u["id"])
    out = {"host": "", "port": 993, "username": u["email"], "auth": "password", "folders_mode": "auto", "since_days": 14,
           "active": True, "password_set": False}
    if mb:
        out.update({k: mb[k] for k in ("host", "port", "username", "auth", "folders_mode", "since_days")},
                   active=bool(mb["active"]), password_set=bool(mb["password_enc"]))
    return {**out, "status": imap_sync.mailbox_status(mb), "microsoft": ms_oauth.status(mb),
            "google": google_oauth.status(mb, _base_url(request)), "can_inbox": accounts.can("inbox")}


AUTH_HOSTS = {"password": "", "xoauth2_ms": "outlook.office365.com", "xoauth2_google": "imap.gmail.com"}
AUTH_LABELS = {"password": "Password / app password", "xoauth2_ms": "Microsoft 365 / Outlook (OAuth2)",
               "xoauth2_google": "Google / Gmail (OAuth2)"}


def _base_url(request: Request) -> str:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


@app.put("/api/me/mailbox")
def me_mailbox_put(body: MailboxIn):
    u = accounts.me()
    if body.auth not in AUTH_HOSTS:
        raise HTTPException(400, "auth must be password, xoauth2_ms or xoauth2_google")
    if not config.method_allowed(body.auth):
        raise HTTPException(400, config.method_off_message(body.auth))
    if not 1 <= body.since_days <= 365 or not 1 <= body.port <= 65535:
        raise HTTPException(400, "invalid port or sync window")
    host = (body.host or "").strip() or AUTH_HOSTS[body.auth]
    mb = imap_sync.mailbox_for(u["id"])
    if mb and mb.get("google_refresh_token") and (body.auth != "xoauth2_google" or
            (body.username or "").strip().lower() != (mb["username"] or "").strip().lower()):
        google_oauth.disconnect(mb)   # a Google sign-in belongs to one address; don't carry it to another
        audit.log("mailbox.google_disconnected", reason="mailbox address or sign-in method changed")
    pw = crypto.enc(body.password) if body.password else (mb["password_enc"] if mb else None)
    vals = (host, body.port, (body.username or "").strip(), body.auth, pw, body.folders_mode.strip() or "auto",
            body.since_days, int(body.active))
    if mb:
        db.execute("UPDATE mailboxes SET host=?, port=?, username=?, auth=?, password_enc=?, folders_mode=?, since_days=?, "
                   "active=? WHERE id=?", (*vals, mb["id"]))
    else:
        db.execute("INSERT INTO mailboxes(host,port,username,auth,password_enc,folders_mode,since_days,active,user_id) "
                   "VALUES(?,?,?,?,?,?,?,?,?)", (*vals, u["id"]))
    audit.log("mailbox.updated", host=host, username=body.username, auth=body.auth, password_changed=bool(body.password))
    return {"ok": True}


@app.post("/api/me/mailbox/test")
async def me_mailbox_test():
    mb = imap_sync.mailbox_for(accounts.me()["id"])
    if not mb:
        raise HTTPException(400, "Save your mailbox settings first.")
    def probe():
        M = imap_sync.connect(mb)
        try:
            return len(imap_sync.list_folders(M))
        finally:
            M.logout()
    try:
        n = await run_in_threadpool(probe)
    except Exception as ex:
        raise HTTPException(502, f"Could not connect: {ex}")
    return {"ok": True, "folders": n}


# ---------- users (admin) ----------
class UserIn(BaseModel):
    email: str
    name: str
    role: str = "attorney"
    timekeeper_id: str | None = None
    timekeeper_class: str | None = None
    rate: float | None = None


class UserPatch(BaseModel):
    name: str | None = None
    role: str | None = None
    active: bool | None = None
    timekeeper_id: str | None = None
    timekeeper_class: str | None = None
    rate: float | None = None


@app.get("/api/users")
def users_list():
    rows = db.query("SELECT * FROM users ORDER BY active DESC, name COLLATE NOCASE")
    mbs = {m["user_id"]: m for m in db.query("SELECT * FROM mailboxes")}
    return {"users": [{**accounts.public(u), "mailbox": imap_sync.mailbox_status(mbs.get(u["id"]))} for u in rows],
            "roles": accounts.ROLE_LABELS, "role_perms": {r: sorted(p) for r, p in accounts.ROLES.items()},
            "classes": accounts.TK_CLASSES, "require_mfa": accounts.mfa_required()}


@app.post("/api/users")
def users_create(body: UserIn):
    try:
        u, temp = accounts.create_user(body.email, body.name, body.role, timekeeper_id=body.timekeeper_id,
                                       timekeeper_class=body.timekeeper_class, rate_cents=_cents(body.rate))
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    audit.log("user.created", "user", u["id"], email=u["email"], role=u["role"])
    return {"user": accounts.public(u), "temporary_password": temp}


def _guard_last_admin(uid: int, role: str | None, active: bool | None) -> None:
    u = accounts.get(uid)
    if u["role"] == "admin" and u["active"] and ((role and role != "admin") or active is False) and accounts.active_admins() <= 1:
        raise HTTPException(409, "Keep at least one active administrator.")


@app.patch("/api/users/{uid}")
def users_patch(uid: int, body: UserPatch):
    u = accounts.get(uid)
    if not u:
        raise HTTPException(404)
    d = body.model_dump(exclude_unset=True)
    if "role" in d and d["role"] not in accounts.ROLES:
        raise HTTPException(400, "unknown role")
    _guard_last_admin(uid, d.get("role"), d.get("active"))
    if "rate" in d:
        d["rate_cents"] = _cents(d.pop("rate"))
    if "active" in d:
        d["active"] = int(d["active"])
    if d:
        bump = ", session_epoch=session_epoch+1" if ("role" in d or d.get("active") == 0) else ""
        db.execute(f"UPDATE users SET {', '.join(f'{k}=?' for k in d)}{bump} WHERE id=?", (*d.values(), uid))
    audit.log("user.updated", "user", uid, **d)
    return {"user": accounts.public(accounts.get(uid))}


@app.post("/api/users/{uid}/reset-password")
def users_reset_password(uid: int):
    if not accounts.get(uid):
        raise HTTPException(404)
    temp = accounts.temp_password()
    db.execute("UPDATE users SET password_hash=?, must_change_password=1, failed_logins=0, locked_until=NULL, "
               "session_epoch=session_epoch+1 WHERE id=?", (accounts.hash_password(temp), uid))
    audit.log("user.password_reset", "user", uid)
    return {"temporary_password": temp}


@app.post("/api/users/{uid}/reset-mfa")
def users_reset_mfa(uid: int):
    db.execute("UPDATE users SET mfa_enabled=0, mfa_secret=NULL, mfa_last_counter=NULL, session_epoch=session_epoch+1 "
               "WHERE id=?", (uid,))
    db.execute("DELETE FROM recovery_codes WHERE user_id=?", (uid,))
    audit.log("user.mfa_reset", "user", uid)
    return {"ok": True}


@app.post("/api/users/{uid}/sign-out")
def users_sign_out(uid: int):
    db.execute("UPDATE users SET session_epoch=session_epoch+1 WHERE id=?", (uid,))
    audit.log("user.signed_out", "user", uid)
    return {"ok": True}


@app.post("/api/users/{uid}/unlock")
def users_unlock(uid: int):
    db.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (uid,))
    audit.log("user.unlocked", "user", uid)
    return {"ok": True}


class RequireMfaIn(BaseModel):
    on: bool


@app.put("/api/security/require-mfa")
def require_mfa(body: RequireMfaIn):
    if body.on and not accounts.me()["mfa_enabled"]:
        raise HTTPException(409, "Turn on two-factor authentication for your own account first.")
    db.set_setting("require_mfa", "1" if body.on else "0")
    audit.log("security.require_mfa", on=body.on)
    return {"ok": True}


@app.get("/api/timekeepers")
def timekeepers():
    return db.query("SELECT id, name, timekeeper_id, timekeeper_class, role FROM users WHERE active=1 "
                    "AND role IN ('admin','attorney','paralegal') ORDER BY name COLLATE NOCASE")


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/status")
def status():
    u = accounts.me()
    st = imap_sync.mailbox_status(imap_sync.mailbox_for(u["id"]))
    return {"imap": st, "ai": ai.status(), "whisper_model": os.environ.get("WHISPER_MODEL", "base.en"),
            "me": {"id": u["id"], "name": u["name"], "role": u["role"], "perms": sorted(accounts.perms(u))}}


@app.get("/api/settings")
def settings():
    e = os.environ.get
    mb = imap_sync.mailbox_for(accounts.me()["id"])
    return {
        "mail": {"host": mb["host"] if mb else "", "user": mb["username"] if mb else "",
                 "auth": AUTH_LABELS.get(mb["auth"] if mb else "password", "Password / app password"),
                 "folders_mode": mb["folders_mode"] if mb else "auto", "since_days": mb["since_days"] if mb else 14,
                 "poll_seconds": imap_sync.interval(), "sync": imap_sync.mailbox_status(mb)},
        "microsoft": ms_oauth.status(mb),
        "google": google_oauth.status(mb),
        "is_admin": accounts.can("admin"),
        "folders": {"pattern": config.get("FOLDER_PATTERN"),
                    "auto_create": config.get("FOLDER_AUTO_CREATE") == "1"},
        "ai": {**ai.status(), "ack_phrase": ai.ACK_PHRASE, "providers": ai.PROVIDERS},
    }


# ---------- Microsoft 365 sign-in ----------
def _my_mailbox() -> dict:
    mb = imap_sync.mailbox_for(accounts.me()["id"])
    if not mb:
        raise HTTPException(400, "Set up your mailbox first (Settings → My account).")
    return mb


@app.post("/api/oauth/ms/start")
def ms_start():
    try:
        return ms_oauth.start(_my_mailbox())
    except HTTPException:
        raise
    except Exception as ex:
        raise HTTPException(400, str(ex))


@app.get("/api/oauth/ms/status")
def ms_status():
    return ms_oauth.status(imap_sync.mailbox_for(accounts.me()["id"]))


@app.post("/api/oauth/ms/disconnect")
def ms_disconnect():
    ms_oauth.disconnect(_my_mailbox())
    audit.log("mailbox.microsoft_disconnected")
    return {"ok": True}


# ---------- Branding ----------
class MailSetupIn(BaseModel):
    values: dict[str, str | None] = {}
    clear: list[str] = []


@app.get("/api/branding")
def branding_public():
    """Public: the sign-in page shows the firm's name, logo and color."""
    return branding.public()


@app.get("/api/branding/logo")
def branding_logo():
    lg = branding.logo()
    if not lg:
        raise HTTPException(404, "no logo")
    data, ctype = lg
    return Response(data, media_type=ctype, headers={"Content-Disposition": 'inline; filename="logo"'})


@app.get("/api/admin/branding")
def branding_get():
    return {"fields": [f for f in config.describe() if f["section"] == "branding"], **branding.public()}


@app.put("/api/admin/branding")
def branding_put(body: MailSetupIn):
    if any(config.FIELDS.get(k, {}).get("section") != "branding" for k in list(body.values) + body.clear):
        raise HTTPException(400, "Only branding settings can be changed here")
    try:
        changed = config.set_many(body.values, body.clear)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    if changed:
        audit.log("settings.branding_changed", keys=changed)
    return {**branding_get(), "changed": changed}


@app.post("/api/admin/branding/logo")
async def branding_logo_put(logo: UploadFile = File(...)):
    data = await logo.read(branding.MAX_BYTES + 1)
    try:
        ver = branding.set_logo(data)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    audit.log("settings.branding_logo_changed", bytes=len(data))
    return branding_get()


@app.delete("/api/admin/branding/logo")
def branding_logo_delete():
    if branding.clear_logo():
        audit.log("settings.branding_logo_removed")
    return branding_get()


# ---------- Mail setup (firm-wide, administrators) ----------
def _mail_setup_view(request: Request) -> dict:
    base = _base_url(request)
    return {"fields": config.describe(),
            "google_redirect_uri": google_oauth.redirect_uri(base),
            "google_redirect_fixed": bool(config.get("PUBLIC_URL")),
            "mailboxes": {"microsoft": db.query("SELECT COUNT(*) n FROM mailboxes WHERE ms_refresh_token IS NOT NULL", one=True)["n"],
                          "google": db.query("SELECT COUNT(*) n FROM mailboxes WHERE google_refresh_token IS NOT NULL", one=True)["n"]},
            "using": {a: db.query("SELECT COUNT(*) n FROM mailboxes m JOIN users u ON u.id=m.user_id "
                                  "WHERE m.auth=? AND u.active=1", (a,), one=True)["n"] for a in ("xoauth2_ms", "xoauth2_google")}}


@app.get("/api/admin/mail-setup")
def mail_setup_get(request: Request):
    return _mail_setup_view(request)


@app.put("/api/admin/mail-setup")
def mail_setup_put(body: MailSetupIn, request: Request):
    try:
        changed = config.set_many(body.values, body.clear)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    out = _mail_setup_view(request)
    if changed:
        audit.log("settings.mail_setup_changed", keys=changed)   # names only, never values
    if {"FOLDER_PATTERN", "FOLDER_AUTO_CREATE"} & set(changed):
        out["remapped"] = folders.remap_stored()
    out["changed"] = changed
    return out


# ---------- Google / Gmail sign-in ----------
@app.post("/api/oauth/google/start")
def google_start(request: Request):
    try:
        url = google_oauth.start(_my_mailbox(), accounts.me()["id"], _base_url(request))
    except HTTPException:
        raise
    except Exception as ex:
        raise HTTPException(400, str(ex))
    audit.log("mailbox.google_signin_started")
    return {"url": url}


@app.get("/api/oauth/google/callback")
def google_callback(state: str = "", code: str = "", error: str = ""):
    """Google sends the browser back here. The session cookie (SameSite=Lax) rides along on this top-level
    navigation, so the sign-in is only accepted for the same Briefhour user who started it."""
    if error:
        msg = "Google sign-in was cancelled." if error == "access_denied" else f"Google sign-in failed ({error[:60]})."
        audit.log("mailbox.google_signin_failed", error=error[:60])
        return RedirectResponse("/?" + urllib.parse.urlencode({"google_error": msg}), status_code=303)
    if state.startswith("cal-"):
        try:
            email = calendars.google_finish(state, code, accounts.me()["id"])
        except Exception as ex:
            audit.log("calendar.google_signin_failed", error=str(ex)[:120])
            return RedirectResponse("/?" + urllib.parse.urlencode({"google_error": str(ex)}), status_code=303)
        audit.log("calendar.connected", kind="google", email=email)
        calendars.sync_user(accounts.me()["id"])
        return RedirectResponse("/?google=calendar", status_code=303)
    try:
        r = google_oauth.finish(state, code, accounts.me()["id"])
    except Exception as ex:
        audit.log("mailbox.google_signin_failed", error=str(ex)[:120])
        return RedirectResponse("/?" + urllib.parse.urlencode({"google_error": str(ex)}), status_code=303)
    audit.log("mailbox.google_connected", email=r["email"])
    return RedirectResponse("/?google=connected", status_code=303)


@app.post("/api/oauth/google/disconnect")
def google_disconnect():
    google_oauth.disconnect(_my_mailbox())
    audit.log("mailbox.google_disconnected")
    return {"ok": True}


# ---------- calendar (your own, read-only) ----------
class IcsIn(BaseModel):
    url: str


@app.get("/api/calendar")
def calendar_status():
    return calendars.status(accounts.me()["id"])


@app.post("/api/calendar/microsoft")
def calendar_ms():
    try:
        return calendars.ms_start(accounts.me()["id"])
    except RuntimeError as ex:
        raise HTTPException(400, str(ex))


@app.post("/api/calendar/google")
def calendar_google(request: Request):
    try:
        return {"url": calendars.google_start(accounts.me()["id"], _base_url(request))}
    except RuntimeError as ex:
        raise HTTPException(400, str(ex))


@app.post("/api/calendar/link")
def calendar_link(body: IcsIn):
    try:
        calendars.ics_connect(accounts.me()["id"], body.url)
    except (RuntimeError, ValueError) as ex:
        raise HTTPException(400, str(ex))
    audit.log("calendar.connected", kind="ics")
    return calendars.status(accounts.me()["id"])


@app.post("/api/calendar/sync")
def calendar_sync():
    calendars.sync_user(accounts.me()["id"])
    return calendars.status(accounts.me()["id"])


@app.delete("/api/calendar")
def calendar_disconnect():
    calendars.disconnect(accounts.me()["id"])
    audit.log("calendar.disconnected")
    return {"ok": True}


# ---------- folders ----------
@app.get("/api/folders")
def list_folders():
    uid = accounts.me()["id"]
    mb = imap_sync.mailbox_for(uid)
    rows = db.query("SELECT f.*, c.name client_name, m.name matter_name FROM folders f "
                    "LEFT JOIN clients c ON c.id=f.client_id LEFT JOIN matters m ON m.id=f.matter_id "
                    "WHERE f.user_id=? ORDER BY f.path COLLATE NOCASE", (uid,))
    counts = {r["folder"]: r for r in db.query(
        "SELECT folder, SUM(status='new') new, COUNT(*) total FROM emails WHERE user_id=? GROUP BY folder", (uid,))}
    for r in rows:
        c = counts.get(r["path"], {})
        r["new"], r["total"] = c.get("new") or 0, c.get("total") or 0
        r["syncing"] = folders.should_sync(r, mb["folders_mode"] if mb else None)
    known = {r["path"] for r in rows}
    for path, c in counts.items():  # emails from folders not (yet) listed, e.g. before the first LIST
        if path not in known:
            rows.append({"id": None, "path": path, "special": "other", "new": c["new"], "total": c["total"],
                         "syncing": True, "selectable": 1, "client_id": None, "matter_id": None, "map_source": None})
    return rows


@app.post("/api/folders/refresh")
async def refresh_folders():
    try:
        rows = await run_in_threadpool(imap_sync.refresh_folders, accounts.me()["id"])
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
    f = db.query("SELECT * FROM folders WHERE id=? AND user_id=?", (fid, accounts.me()["id"]), one=True)
    if not f:
        raise HTTPException(404)
    sent = p.model_dump(exclude_unset=True)
    if p.clear_mapping:
        db.execute("UPDATE folders SET client_id=NULL, matter_id=NULL, map_source=NULL WHERE id=?", (fid,))
    elif "client_id" in sent:
        db.execute("UPDATE folders SET client_id=?, matter_id=?, map_source='manual' WHERE id=?",
                   (p.client_id, p.matter_id if p.client_id else None, fid))
    audit.log("folder.updated", "folder", fid, path=f["path"], **{k: v for k, v in sent.items()})
    if p.reset_sync:
        db.execute("UPDATE folders SET sync=NULL WHERE id=?", (fid,))
    elif p.sync is not None:
        db.execute("UPDATE folders SET sync=? WHERE id=?", (int(p.sync), fid))
    return {"ok": True, "retagged": folders.apply_mapping_to_emails(f["path"], f["user_id"])}


@app.post("/api/sync")
async def sync_now():
    try:
        n = await run_in_threadpool(imap_sync.sync_user, accounts.me()["id"])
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
        "WHERE invoice_id IS NULL AND (matter_id IS NULL OR matter_id NOT IN (SELECT id FROM matters WHERE flat_fee=1)) GROUP BY client_id")}
    owed = {c["client_id"]: c for c in receivables.aging()["clients"]} if accounts.can("invoices") else {}
    fees = {r["client_id"]: r["n"] for r in db.query("SELECT client_id, SUM(amount_cents) n FROM fees WHERE invoice_id IS NULL GROUP BY client_id")}
    for m in matters:
        m["split"] = [{"client_id": s["client_id"], "percent": s["bp"] / 100} for s in json.loads(m["split"])] if m["split"] else []
    exp = {r["client_id"]: r["n"] for r in db.query("SELECT client_id, SUM(amount_cents) n FROM expenses WHERE invoice_id IS NULL GROUP BY client_id")}
    for c in clients:
        c["matters"] = [m for m in matters if m["client_id"] == c["id"]]
        c["rules"] = [r for r in rules if r["client_id"] == c["id"]]
        u = unbilled.get(c["id"], {})
        c["unbilled_tenths"] = u.get("tenths") or 0
        c["unbilled_cents"] = round(u.get("cents") or 0)
        c["unbilled_expense_cents"] = exp.get(c["id"], 0)
        c["unbilled_fee_cents"] = fees.get(c["id"], 0)
        c["owed_cents"], c["overdue_cents"] = (owed.get(c["id"], {}).get(k, 0) for k in ("balance_cents", "overdue_cents"))
        c["billing_rules"] = {**bill_rules.DEFAULTS, **json.loads(c["billing_rules"])} if c.get("billing_rules") else None
    return clients


def _svc(fn, *a, **k):
    try:
        return fn(*a, **k)
    except services.NotFound as ex:
        raise HTTPException(404, str(ex))
    except services.Conflict as ex:
        raise HTTPException(409, str(ex))
    except services.Invalid as ex:
        raise HTTPException(400, str(ex))
    except services.Forbidden as ex:
        raise HTTPException(403, str(ex))


@app.post("/api/clients")
def create_client(c: ClientIn):
    return {"id": _svc(services.create_client, c.model_dump())["id"]}


@app.put("/api/clients/{cid}")
def update_client(cid: int, c: ClientIn):
    _svc(services.update_client, cid, {**c.model_dump(), "rate_cents": _cents(c.rate)})
    return {"ok": True}


@app.put("/api/clients/{cid}/billing-rules")
def put_billing_rules(cid: int, body: dict):
    return _svc(services.set_billing_rules, cid, body)


class MatterIn(BaseModel):
    client_id: int
    name: str
    number: str | None = None
    client_matter_id: str | None = None
    rate: float | None = None
    active: bool = True


@app.post("/api/matters")
def create_matter(m: MatterIn):
    return {"id": _svc(services.create_matter, m.model_dump())["id"]}


@app.put("/api/matters/{mid}")
def update_matter(mid: int, m: MatterIn):
    _svc(services.update_matter, mid, {**m.model_dump(), "rate_cents": _cents(m.rate)})
    return {"ok": True}


@app.put("/api/matters/{mid}/billing")
def matter_billing(mid: int, body: dict):
    d = {k: body[k] for k in ("flat_fee", "split") if k in body}
    if not isinstance(d.get("split") or [], list) or not all(isinstance(x, dict) for x in d.get("split") or []):
        raise HTTPException(400, "split must be a list")
    try:
        return _svc(services.set_matter_billing, mid, d)
    except (TypeError, ValueError):
        raise HTTPException(400, "Each payer needs a percentage")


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
    where, args = ["e.user_id=?"], [accounts.me()["id"]]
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
    rows = db.query(sql, args + [min(limit, 500), offset])
    for r in rows:
        r["snippet"] = crypto.dec(r["snippet"])
    return rows


@app.get("/api/emails/{eid}")
def get_email(eid: int):
    e = db.query(f"SELECT {EMAIL_COLS}, e.cc_addrs, e.body_text FROM emails e "
                 "LEFT JOIN clients c ON c.id=e.client_id LEFT JOIN matters m ON m.id=e.matter_id "
                 "WHERE e.id=? AND e.user_id=?", (eid, accounts.me()["id"]), one=True)
    if not e:
        raise HTTPException(404)
    crypto.dec_row(e, "body_text", "snippet")
    audit.log("email.viewed", "email", eid)
    e["suggested_tenths"] = worklog.suggest_tenths(e["word_count"], e["direction"])
    e["counterparties"] = matching.counterparties(e["direction"], e["from_addr"] or "", e["to_addrs"] or "", e["cc_addrs"] or "")
    e["thread"] = db.query("SELECT id, subject, sent_at, from_addr, direction, status FROM emails "
                           "WHERE user_id=? AND thread_key=? AND thread_key!='' AND id!=? ORDER BY sent_at",
                           (accounts.me()["id"], e["thread_key"], eid))
    e["entries"] = db.query("SELECT * FROM time_entries WHERE email_id=? ORDER BY id", (eid,))
    return e


class EmailPatch(BaseModel):
    client_id: int | None = None
    matter_id: int | None = None
    status: str | None = None
    remember: str | None = None  # an address or @domain to save as a rule


@app.patch("/api/emails/{eid}")
def patch_email(eid: int, p: EmailPatch):
    if not db.query("SELECT 1 FROM emails WHERE id=? AND user_id=?", (eid, accounts.me()["id"]), one=True):
        raise HTTPException(404)
    fields = p.model_dump(exclude_unset=True)
    remember = fields.pop("remember", None)
    if fields.get("status") not in (None, "new", "logged", "ignored"):
        raise HTTPException(400, "bad status")
    if fields:
        db.execute(f"UPDATE emails SET {', '.join(f'{k}=?' for k in fields)} WHERE id=?", (*fields.values(), eid))
    retagged = 0
    if remember and p.client_id:
        if not accounts.can("clients.manage"):
            raise HTTPException(403, "Only users who manage clients can save sender rules.")
        create_rule(RuleIn(pattern=remember, client_id=p.client_id, matter_id=p.matter_id))
        retagged = matching.rematch_unassigned()
    return {"ok": True, "retagged": retagged}


# ---------- dictation ----------
@app.post("/api/transcribe")
def transcribe(audio: UploadFile = File(...), email_id: int | None = Form(None), polish: bool = Form(True)):
    suffix = os.path.splitext(audio.filename or "")[1] or ".webm"
    if suffix.lower() not in (".webm", ".m4a", ".mp4", ".ogg", ".wav", ".mp3", ".aac"):
        raise HTTPException(400, "unsupported audio type")
    data = audio.file.read(security.env_int("MAX_AUDIO_MB", 25) * 1024 * 1024 + 1)
    if len(data) > security.env_int("MAX_AUDIO_MB", 25) * 1024 * 1024:
        raise HTTPException(413, "recording too large")
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:  # audio is deleted as soon as it's transcribed
        tmp.write(data)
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
        e = db.query("SELECT e.subject, c.name FROM emails e LEFT JOIN clients c ON c.id=e.client_id "
                     "WHERE e.id=? AND e.user_id=?", (email_id, accounts.me()["id"]), one=True) or {}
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
    e = crypto.dec_row(db.query("SELECT * FROM emails WHERE id=? AND user_id=?", (eid, accounts.me()["id"]), one=True),
                       "body_text", "snippet")
    if not e:
        raise HTTPException(404)
    audit.log("ai.suggest", "email", eid, provider=ai.provider())
    thread = db.query("SELECT COUNT(*) n FROM emails WHERE user_id=? AND thread_key=? AND thread_key!='' AND id!=?",
                      (e["user_id"], e["thread_key"], eid), one=True)["n"]
    try:
        return ai.suggest_for_email(e, thread, list_clients())
    except ai.AIError as ex:
        raise HTTPException(502, str(ex))


class ReviewIn(BaseModel):
    user_id: int | None = None
    client_id: int | None = None
    start: str | None = None
    end: str | None = None


@app.post("/api/ai/review")
def ai_review(body: ReviewIn):
    _ai_guard()
    rows = _entries(True, body.client_id, body.start, body.end, body.user_id)
    try:
        return ai.review_entries(rows)
    except ai.AIError as ex:
        raise HTTPException(502, str(ex))


@app.post("/api/ai/guidelines")
async def ai_guidelines(file: UploadFile | None = File(None), text: str = Form("")):
    """Propose billing rules from a client's guidelines. Nothing is saved here."""
    _ai_guard()
    data = await file.read(guidelines.MAX_BYTES + 1) if file else text.encode()
    try:
        out = await run_in_threadpool(lambda: guidelines.propose(guidelines.text_of(data, "")))
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    except ai.AIError as ex:
        raise HTTPException(502, str(ex))
    audit.log("ai.guidelines", provider=ai.provider(), rules=len(out["found"]))
    return out


# ---------- time entries ----------
class EntryIn(BaseModel):
    user_id: int | None = None   # timekeeper; defaults to you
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


ENTRY_SQL = ("SELECT t.*, c.name client_name, m.name matter_name, COALESCE(m.flat_fee,0) flat_fee, i.number invoice_number, i.status invoice_status, "
             "CASE WHEN e.user_id=? THEN e.subject END email_subject, u.name user_name, u.timekeeper_id tk_id "
             "FROM time_entries t JOIN clients c ON c.id=t.client_id LEFT JOIN matters m ON m.id=t.matter_id "
             "LEFT JOIN invoices i ON i.id=t.invoice_id LEFT JOIN emails e ON e.id=t.email_id "
             "LEFT JOIN users u ON u.id=t.user_id")


def _entries(unbilled: bool, client_id: int | None, start: str | None, end: str | None, user_id: int | None = None):
    me = accounts.me()
    where, args = [], [me["id"]]
    if not accounts.can("time.view_all", me):
        user_id = me["id"]  # people who may only see their own time
    if user_id:
        where.append("t.user_id=?"); args.append(user_id)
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
def list_entries(unbilled: bool = False, client_id: int | None = None, start: str | None = None, end: str | None = None,
                 user_id: int | None = None):
    rows, rules = _entries(unbilled, client_id, start, end, user_id), {}
    for r in rows:
        r["amount_cents"] = db.amount_cents(r["tenths"], r["rate_cents"])
        r["flat_fee"] = bool(r["flat_fee"]) and not r["invoice_id"]
        if not r["invoice_id"] and not r["flat_fee"]:
            cr = rules.setdefault(r["client_id"], bill_rules.get(r["client_id"]))
            r["issues"] = [] if bill_rules.is_default(cr) else bill_rules.check_entry(r, cr)
    return rows


@app.get("/api/entries.csv")
def entries_csv(unbilled: bool = False, client_id: int | None = None, start: str | None = None, end: str | None = None,
                user_id: int | None = None):
    return Response(billing.entries_csv(_entries(unbilled, client_id, start, end, user_id)), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="time-entries.csv"'})


def _entry_dict(e: EntryIn) -> dict:
    d = e.model_dump()
    if e.rate is None:
        d.pop("rate")
    return d


@app.post("/api/entries")
def create_entry(e: EntryIn):
    r = _svc(services.create_entry, _entry_dict(e))
    return {"id": r["id"], "issues": r["issues"]}


@app.post("/api/entries/check")
def check_entry(d: dict):
    """Client-rule problems for time that isn't saved yet, so they show while typing."""
    try:
        cid, tenths = int(d["client_id"]), int(d.get("tenths") or 0)
        mid = int(d["matter_id"]) if d.get("matter_id") else None
        day = services._date(d.get("work_date"))
    except (KeyError, TypeError, ValueError, services.Invalid):
        return {"issues": []}
    me = accounts.me()["id"]
    return {"issues": bill_rules.check_entry({
        "client_id": cid, "tenths": tenths, "rate_cents": billing.resolve_rate(cid, mid, me), "narrative": str(d.get("narrative") or ""),
        "task_code": d.get("task_code"), "activity_code": d.get("activity_code"), "work_date": day, "user_id": me})}


@app.put("/api/entries/{tid}")
def update_entry(tid: int, e: EntryIn):
    d = _entry_dict(e)
    d.pop("email_id", None)
    d.pop("dictation_raw", None)
    return {"ok": True, "issues": _svc(services.update_entry, tid, d)["issues"]}


@app.delete("/api/entries/{tid}")
def delete_entry(tid: int):
    _svc(services.delete_entry, tid)
    return {"ok": True}


# ---------- missed time ----------
class MissedIn(BaseModel):
    email_ids: list[int] = []
    event_id: int | None = None
    client_id: int
    matter_id: int | None = None
    work_date: str
    tenths: int
    narrative: str
    task_code: str | None = None
    activity_code: str | None = None


@app.get("/api/missed")
def missed(days: int = 7, tz: str | None = None):
    return worklog.missed(days, tz)


@app.post("/api/missed/log")
def missed_log(body: MissedIn):
    r = _svc(worklog.log_missed, body.model_dump())
    return {"id": r["id"], "issues": r["issues"]}


@app.post("/api/missed/dismiss")
def missed_dismiss(body: dict):
    if isinstance(body.get("event_id"), int):
        _svc(worklog.dismiss_missed, [], body["event_id"])
        return {"ok": True}
    ids = body.get("email_ids")
    if not isinstance(ids, list) or not all(isinstance(x, int) for x in ids):
        raise HTTPException(400, "email_ids must be a list of ids")
    _svc(worklog.dismiss_missed, ids)
    return {"ok": True}


# ---------- timers ----------
class TimerIn(BaseModel):
    client_id: int | None = None
    matter_id: int | None = None
    note: str | None = None
    work_date: str | None = None


class TimerSave(BaseModel):
    client_id: int
    matter_id: int | None = None
    work_date: str | None = None
    tenths: int | None = None
    narrative: str
    task_code: str | None = None
    activity_code: str | None = None


@app.get("/api/timers")
def list_timers():
    return worklog.timers()


@app.post("/api/timers")
def new_timer(body: TimerIn):
    return _svc(worklog.start_new, body.model_dump())


@app.patch("/api/timers/{tid}")
def edit_timer(tid: int, body: TimerIn):
    return _svc(worklog.update, tid, body.model_dump(exclude_unset=True))


@app.post("/api/timers/{tid}/start")
def start_timer(tid: int):
    return _svc(worklog.set_running, tid, True)


@app.post("/api/timers/{tid}/pause")
def pause_timer(tid: int):
    return _svc(worklog.set_running, tid, False)


@app.post("/api/timers/{tid}/save")
def save_timer(tid: int, body: TimerSave):
    r = _svc(worklog.save, tid, body.model_dump())
    return {"id": r["id"], "issues": r["issues"]}


@app.delete("/api/timers/{tid}")
def delete_timer(tid: int):
    _svc(worklog.discard, tid)
    return {"ok": True}


# ---------- expenses ----------
class ExpenseIn(BaseModel):
    user_id: int | None = None
    client_id: int
    matter_id: int | None = None
    expense_date: str | None = None
    code: str
    description: str
    quantity: float = 1
    unit: float


@app.get("/api/expenses")
def list_expenses(unbilled: bool = False, client_id: int | None = None, start: str | None = None, end: str | None = None,
                  user_id: int | None = None):
    me = accounts.me()
    if not accounts.can("time.view_all", me):
        user_id = me["id"]
    where, args = ["x.invoice_id IS NULL"] if unbilled else [], []
    for col, v in (("x.client_id=?", client_id), ("x.user_id=?", user_id), ("x.expense_date>=?", start), ("x.expense_date<=?", end)):
        if v:
            where.append(col); args.append(v)
    rows = db.query(services.EXPENSE_SQL + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY x.expense_date DESC, x.id DESC", args)
    return {"codes": billing.EXPENSE_CODES, "expenses": [
        {**services.expense_out(r), "issues": bill_rules.check_expense(r) if not r["invoice_id"] else []} for r in rows]}


@app.post("/api/expenses")
def create_expense(body: ExpenseIn):
    r = _svc(services.create_expense, body.model_dump())
    return {"id": r["id"], "issues": r["issues"]}


@app.put("/api/expenses/{xid}")
def update_expense(xid: int, body: ExpenseIn):
    return {"ok": True, "issues": _svc(services.update_expense, xid, body.model_dump())["issues"]}


@app.delete("/api/expenses/{xid}")
def delete_expense(xid: int):
    _svc(services.delete_expense, xid)
    return {"ok": True}


# ---------- invoices ----------
class InvoiceIn(BaseModel):
    client_id: int
    matter_id: int | None = None
    start: str
    end: str


class DraftLine(BaseModel):
    id: int
    billed_hours: float | None = None
    no_charge: bool | None = None
    narrative: str | None = None


class DraftEdit(BaseModel):
    lines: list[DraftLine] = []
    remove_entries: list[int] = []
    remove_expenses: list[int] = []
    remove_fees: list[int] = []
    discount: float | None = None
    discount_note: str | None = None


class IssueIn(BaseModel):
    override: str | None = None


@app.get("/api/invoices")
def list_invoices():
    rows = db.query("SELECT i.id, i.number, i.client_id, i.matter_id, i.issued_date, i.due_date, i.reminded_at, i.period_start, i.period_end, "
                    "i.total_cents, i.status, i.split_of, i.share_bp, i.void_reason, c.name client_name, m.name matter_name, "
                    f"{receivables._SETTLED} settled_cents, {services.DISPUTED} disputed_cents FROM invoices i JOIN clients c ON c.id=i.client_id "
                    "LEFT JOIN matters m ON m.id=i.matter_id ORDER BY i.status='draft' DESC, i.id DESC")
    for r in rows:
        r.update(receivables.state(r))
        r["share_percent"] = r.pop("share_bp") / 100 if r["share_bp"] is not None else None
    return rows


@app.post("/api/invoices")
def create_invoice(body: InvoiceIn):
    """The screen always starts with a draft; nothing goes out until it's issued."""
    d = _svc(services.create_draft, body.client_id, body.matter_id, body.start, body.end)
    return {"id": d["id"], "left_out": d.get("left_out") or []}


@app.get("/api/invoices/{iid}")
def get_draft(iid: int):
    return _svc(services.get_draft, iid)


@app.patch("/api/invoices/{iid}")
def edit_draft(iid: int, body: DraftEdit):
    return _svc(services.update_draft, iid, body.model_dump(exclude_unset=True))


@app.post("/api/invoices/{iid}/issue")
def issue_draft(iid: int, body: IssueIn):
    r = _svc(services.issue_draft, iid, body.override)
    return {"id": r["id"], "number": r["number"], "issued": r["issued"]}


@app.delete("/api/invoices/{iid}")
def void_invoice(iid: int, reason: str | None = None):
    inv = db.query("SELECT status FROM invoices WHERE id=?", (iid,), one=True)
    if inv and inv["status"] == "draft":
        _svc(services.discard_draft, iid)
    else:
        _svc(services.void_invoice, iid, reason)
    return {"ok": True}


# ---------- flat fees ----------
class FeeIn(BaseModel):
    matter_id: int
    fee_date: str | None = None
    description: str
    amount: float
    task_code: str | None = None


@app.get("/api/fees")
def list_fees(matter_id: int | None = None):
    return [services.fee_out(x) for x in db.query(services.FEE_SQL + (" WHERE x.matter_id=?" if matter_id else "") + " ORDER BY x.fee_date, x.id",
                                                  (matter_id,) if matter_id else ())]


@app.post("/api/fees")
def create_fee(body: FeeIn):
    return {"id": _svc(services.create_fee, body.model_dump())["id"]}


@app.delete("/api/fees/{fid}")
def delete_fee(fid: int):
    _svc(services.delete_fee, fid)
    return {"ok": True}


# ---------- payments ----------
class PaymentIn(BaseModel):
    invoice_ids: list[int]
    amount: float | None = None     # leave out to settle each invoice's whole balance
    kind: str = "payment"
    paid_date: str | None = None
    method: str | None = None
    reference: str | None = None
    note: str | None = None


@app.get("/api/receivables")
def get_receivables():
    return receivables.aging()


@app.get("/api/receivables/{cid}/reminder")
def get_reminder(cid: int):
    return _svc(receivables.reminder, cid)


@app.post("/api/receivables/{cid}/reminded")
def post_reminded(cid: int):
    return _svc(receivables.mark_reminded, cid)


@app.get("/api/payments")
def list_payments(invoice_id: int):
    return receivables.for_invoice(invoice_id)


@app.post("/api/payments")
def create_payment(body: PaymentIn):
    d = body.model_dump()
    ids = list(dict.fromkeys(d.pop("invoice_ids")))
    amt = d.pop("amount")
    if amt is not None and len(ids) != 1:
        raise HTTPException(400, "An amount applies to one invoice at a time")
    return _svc(receivables.record, [{**d, "invoice_id": i, "amount_cents": _cents(amt)} for i in ids])


@app.delete("/api/payments/{pid}")
def reverse_payment(pid: int, reason: str = ""):
    return _svc(receivables.reverse, pid, reason)


# ---------- rejected and reduced bills ----------
class CutIn(BaseModel):
    line_type: str = "invoice"
    line_id: int | None = None
    amount: float | None = None
    reason: str = "other"
    client_note: str | None = None
    response: str | None = None


class DisputeIn(BaseModel):
    invoice_id: int
    kind: str = "reduced"
    notice_date: str | None = None
    respond_by: str | None = None
    reference: str | None = None
    reason: str | None = None
    note: str | None = None
    items: list[CutIn] = []


class ResponseIn(BaseModel):
    id: int
    response: str | None = None


class DisputeEdit(BaseModel):
    respond_by: str | None = None
    note: str | None = None
    items: list[ResponseIn] = []


class RecoveredIn(BaseModel):
    id: int
    amount: float = 0


class SettleIn(BaseModel):
    recovered: list[RecoveredIn] = []


@app.get("/api/disputes")
def list_disputes(status: str | None = None, invoice_id: int | None = None):
    return {"reasons": disputes.REASONS, "disputes": disputes.listing(status, invoice_id)}


@app.get("/api/disputes/lines")
def dispute_lines(invoice_id: int):
    return _svc(disputes.billed_lines, invoice_id)


@app.post("/api/disputes")
def open_dispute(body: DisputeIn):
    return _svc(disputes.open_, body.model_dump())


@app.patch("/api/disputes/{did}")
def edit_dispute(did: int, body: DisputeEdit):
    return _svc(disputes.update, did, body.model_dump(exclude_unset=True))


@app.get("/api/disputes/{did}/letter")
def dispute_letter(did: int):
    return _svc(disputes.letter, did)


@app.post("/api/disputes/{did}/appealed")
def dispute_appealed(did: int):
    return _svc(disputes.appealed, did)


@app.post("/api/disputes/{did}/settle")
def dispute_settle(did: int, body: SettleIn):
    return _svc(disputes.settle, did, {r.id: _cents(r.amount) for r in body.recovered})


@app.post("/api/disputes/{did}/resubmitted")
def dispute_resubmitted(did: int, due_date: str | None = None):
    return _svc(disputes.resubmitted, did, due_date)


@app.post("/api/disputes/{did}/rebill")
def dispute_rebill(did: int):
    return _svc(disputes.rebill, did)


@app.post("/api/disputes/{did}/withdraw")
def dispute_withdraw(did: int):
    return _svc(disputes.withdraw, did)


# ---------- reports ----------
@app.get("/api/reports")
def get_reports(start: str | None = None, end: str | None = None, by: str = "person"):
    return {"period": _svc(reports.period, start, end), "work": _svc(reports.work, start, end, by), "flat_fees": reports.flat_fees(),
            "cuts": _svc(reports.client_cuts, start, end)}


@app.get("/api/reports.csv")
def reports_csv(start: str | None = None, end: str | None = None, by: str = "person"):
    from . import export
    rows = _svc(reports.csv_rows, start, end, by)
    audit.log("report.exported", by=by)
    return Response(export.to_csv(rows), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="report-by-{by}.csv"'})


@app.get("/invoices/statement/{cid}", response_class=HTMLResponse)
def statement(cid: int):
    out = _svc(receivables.statement_html, cid)
    audit.log("client.statement_viewed", "client", cid)
    return out


@app.get("/invoices/{iid}.html", response_class=HTMLResponse)
def invoice_html(iid: int):
    try:
        audit.log("invoice.viewed", "invoice", iid)
        return billing.stored_html(iid)
    except KeyError:
        raise HTTPException(404)


@app.get("/invoices/{iid}.ledes")
def invoice_ledes(iid: int):
    try:
        num = db.query("SELECT number FROM invoices WHERE id=?", (iid,), one=True)["number"]
        audit.log("invoice.ledes_downloaded", "invoice", iid)
        return Response(billing.stored_ledes(iid), media_type="text/plain",
                        headers={"Content-Disposition": f'attachment; filename="invoice-{num}.txt"'})
    except (KeyError, TypeError):
        raise HTTPException(404)


# ---------- export (UI) ----------
@app.get("/api/export")
def export_download(format: str = "json", entity: str = "time_entries", preset: str | None = None,
                    client_id: int | None = None, matter_id: int | None = None, start: str | None = None,
                    end: str | None = None, billed: str | None = None):
    if format not in ("json", "csv", "xlsx", "zip", "ledes", "preset"):
        raise HTTPException(400, "unknown format")
    f = {"client_id": client_id, "matter_id": matter_id, "start": start, "end": end,
         "billed": billed if billed in ("billed", "unbilled") else None}
    audit.log("export.downloaded", format=format, entity=entity, preset=preset, **{k: v for k, v in f.items() if v})
    return api_v1.render_export(format, entity, preset, f)


@app.get("/api/export/presets")
def get_presets():
    builtin = set(export.BUILTIN_PRESETS)
    return {"presets": [{"key": k, "name": p["name"], "entity": p["entity"], "builtin": k in builtin}
                        for k, p in export.presets().items()],
            "custom": json.loads(db.get_setting("export_presets") or "{}"),
            "entities": export.ENTITIES, "example": export.BUILTIN_PRESETS["timesheet"]}


class PresetsIn(BaseModel):
    custom: dict


@app.put("/api/export/presets")
def put_presets(body: PresetsIn):
    try:
        export.save_presets(body.custom)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    audit.log("export.presets_saved", presets=list(body.custom))
    return {"ok": True}


# ---------- API tokens (UI) ----------
@app.get("/api/tokens")
def list_tokens():
    return db.query("SELECT t.id, t.name, prefix, scopes, t.created_at, last_used_at, revoked_at, expires_at, u.name owner "
                    "FROM api_tokens t LEFT JOIN users u ON u.id=t.user_id ORDER BY t.id DESC")


class TokenIn(BaseModel):
    name: str
    scopes: list[str]
    expires_days: int | None = 365


@app.post("/api/tokens")
def create_token(body: TokenIn):
    try:
        t = api_v1.create_token(body.name, body.scopes, body.expires_days, accounts.me()["id"])  # shown only now
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    audit.log("api_token.created", "api_token", t["id"], name=body.name, scopes=body.scopes, expires_at=t["expires_at"])
    return t


@app.delete("/api/tokens/{tid}")
def revoke_token(tid: int):
    db.execute("UPDATE api_tokens SET revoked_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=? AND revoked_at IS NULL", (tid,))
    audit.log("api_token.revoked", "api_token", tid)
    return {"ok": True}


# ---------- webhooks (UI) ----------
class WebhookIn(BaseModel):
    url: str
    events: list[str] = ["*"]
    active: bool = True


def _check_hook(w: WebhookIn):
    if not w.url.lower().startswith(("https://", "http://")):
        raise HTTPException(400, "URL must start with https:// (or http:// on a private network)")
    bad = [e for e in w.events if e != "*" and e not in webhooks.EVENTS]
    if bad:
        raise HTTPException(400, f"unknown events: {bad}")


@app.get("/api/webhooks")
def list_webhooks():
    hooks = db.query("SELECT id, url, events, active, created_at FROM webhooks ORDER BY id")
    stats = {r["webhook_id"]: r for r in db.query(
        "SELECT webhook_id, SUM(status='delivered') ok, SUM(status='failed') failed, SUM(status='pending') pending, "
        "MAX(created_at) last FROM webhook_deliveries GROUP BY webhook_id")}
    for h in hooks:
        h.update({k: stats.get(h["id"], {}).get(k) or 0 for k in ("ok", "failed", "pending")})
    return {"webhooks": hooks, "events": webhooks.EVENTS}


@app.post("/api/webhooks")
def create_webhook(w: WebhookIn):
    _check_hook(w)
    secret = webhooks.new_secret()
    wid = db.execute("INSERT INTO webhooks(url,secret,events,active) VALUES(?,?,?,?)",
                     (w.url.strip(), crypto.enc(secret), " ".join(w.events) or "*", int(w.active)))
    audit.log("webhook.created", "webhook", wid, url=w.url.strip(), events=w.events)
    return {"id": wid, "secret": secret}  # shown once


@app.put("/api/webhooks/{wid}")
def update_webhook(wid: int, w: WebhookIn):
    _check_hook(w)
    db.execute("UPDATE webhooks SET url=?, events=?, active=? WHERE id=?", (w.url.strip(), " ".join(w.events) or "*", int(w.active), wid))
    return {"ok": True}


@app.delete("/api/webhooks/{wid}")
def delete_webhook(wid: int):
    db.execute("DELETE FROM webhooks WHERE id=?", (wid,))
    audit.log("webhook.deleted", "webhook", wid)
    return {"ok": True}


@app.post("/api/webhooks/{wid}/test")
async def test_webhook(wid: int):
    n = webhooks.emit("ping", {"message": "Briefhour webhook test"}, only_webhook=wid)
    if not n:
        raise HTTPException(404, "webhook not found or inactive")
    await run_in_threadpool(webhooks.run_due)
    d = db.query("SELECT status, last_code, last_error FROM webhook_deliveries WHERE webhook_id=? ORDER BY id DESC LIMIT 1",
                 (wid,), one=True)
    return d


@app.get("/api/webhooks/{wid}/deliveries")
def webhook_deliveries(wid: int):
    return db.query("SELECT id, event_id, event, status, attempts, last_code, last_error, created_at, next_at, delivered_at "
                    "FROM webhook_deliveries WHERE webhook_id=? ORDER BY id DESC LIMIT 50", (wid,))


@app.post("/api/webhooks/deliveries/{did}/retry")
def retry_delivery(did: int):
    webhooks.redeliver(did)
    return {"ok": True}


# ---------- compliance: retention, holds, privacy requests, audit, backups ----------
@app.get("/api/compliance")
def compliance():
    return {"checklist": security.checklist(), "policy": retention.policy(),
            "retention_last_run": db.get_setting("retention_last_run"), "preview": retention.run(dry_run=True),
            "holds": db.query("SELECT 'client' entity, id, name, legal_hold_reason reason, legal_hold_at at FROM clients "
                              "WHERE legal_hold=1 UNION ALL SELECT 'matter', m.id, c.name || ' · ' || m.name, "
                              "m.legal_hold_reason, m.legal_hold_at FROM matters m JOIN clients c ON c.id=m.client_id "
                              "WHERE m.legal_hold=1"),
            "backup_last": db.get_setting("backup_last"), "session_idle_minutes": security.env_int("SESSION_IDLE_MINUTES", 30)}


@app.post("/api/retention/run")
def retention_run():
    return retention.run(dry_run=False)


class DestroyIn(BaseModel):
    confirm: str


@app.post("/api/retention/destroy-billing")
def retention_destroy(body: DestroyIn):
    try:
        return retention.destroy_expired_billing(body.confirm)
    except ValueError as ex:
        raise HTTPException(400, str(ex))


class HoldIn(BaseModel):
    entity: str
    id: int
    on: bool
    reason: str | None = None


@app.post("/api/legal-hold")
def legal_hold(body: HoldIn):
    if body.entity not in ("client", "matter"):
        raise HTTPException(400, "entity must be client or matter")
    try:
        retention.set_hold(body.entity, body.id, body.on, body.reason)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    return {"ok": True}


@app.post("/api/privacy/erase-client/{cid}")
def erase_client(cid: int, dry_run: bool = True):
    try:
        return retention.erase_client(cid, dry_run=dry_run)
    except KeyError:
        raise HTTPException(404)
    except PermissionError as ex:
        raise HTTPException(409, str(ex))


@app.get("/api/audit")
def audit_list(limit: int = 100, before_id: int | None = None, action: str = ""):
    w, a = [], []
    if before_id:
        w.append("id < ?"); a.append(before_id)
    if action:
        w.append("action LIKE ?"); a.append(action + "%")
    return db.query(f"SELECT id, at, actor, ip, action, entity, entity_id, detail FROM audit_log "
                    f"{'WHERE ' + ' AND '.join(w) if w else ''} ORDER BY id DESC LIMIT ?", a + [min(limit, 500)])


@app.get("/api/audit/verify")
def audit_verify():
    return audit.verify()


@app.get("/api/audit.csv")
def audit_csv():
    audit.log("audit.exported")
    rows = db.query("SELECT id, at, actor, ip, action, entity, entity_id, detail, prev_hash, hash FROM audit_log ORDER BY id")
    return Response(export.to_csv(rows), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="briefhour-audit-log.csv"'})


class BackupIn(BaseModel):
    passphrase: str


@app.post("/api/backup")
def backup(body: BackupIn):
    try:
        blob = security.make_backup(body.passphrase)
    except ValueError as ex:
        raise HTTPException(400, str(ex))
    audit.log("backup.downloaded", size=len(blob))
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M")
    return Response(blob, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="briefhour-backup-{stamp}.bhbk"'})


app.mount("/api/v1", api_v1.api)


# ---------- static UI ----------
@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


app.mount("/static", StaticFiles(directory=STATIC), name="static")
