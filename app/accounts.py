"""Individual user accounts: roles and permissions, password hashing (scrypt), TOTP two-factor authentication,
recovery codes, per-user lockout and sessions, and migration from the single-password setup.

Roles (least privilege; deny by default):
  admin      everything, including users, security, retention, audit, integrations and backups
  attorney   own mailbox and time; sees all time; clients, invoices, exports, legal holds
  paralegal  own mailbox and own time; can view clients
  billing    no mailbox; sees and edits all time; clients, invoices, exports
Nobody — admins included — can read another user's mailbox.
"""
import base64
import contextvars
import datetime as dt
import hashlib
import hmac
import io
import os
import secrets
import struct
import time

from . import audit, crypto, db

PERMS = ["inbox", "time.own", "time.view_all", "time.edit_all", "clients.view", "clients.manage", "invoices",
         "reports", "export", "legal_hold", "admin"]
ROLES = {
    "admin": set(PERMS),
    "attorney": {"inbox", "time.own", "time.view_all", "clients.view", "clients.manage", "invoices", "reports", "export", "legal_hold"},
    "paralegal": {"inbox", "time.own", "clients.view"},
    "billing": {"time.view_all", "time.edit_all", "clients.view", "clients.manage", "invoices", "reports", "export"},
}
ROLE_LABELS = {"admin": "Administrator", "attorney": "Attorney", "paralegal": "Paralegal / staff", "billing": "Billing"}
TK_CLASSES = {"PT": "Partner", "AS": "Associate", "OC": "Of counsel", "PL": "Paralegal", "LA": "Legal assistant",
              "OT": "Other timekeeper"}

current = contextvars.ContextVar("current_user", default=None)


def me() -> dict | None:
    return current.get()


def perms(user: dict | None) -> set:
    return ROLES.get(user["role"], set()) if user else set()


def can(perm: str, user: dict | None = None) -> bool:
    u = user if user is not None else me()
    return perm in perms(u)


SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id                   INTEGER PRIMARY KEY,
    email                TEXT NOT NULL UNIQUE COLLATE NOCASE,
    name                 TEXT NOT NULL,
    role                 TEXT NOT NULL,
    password_hash        TEXT,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    password_changed_at  TEXT,
    mfa_secret           TEXT,              -- encrypted
    mfa_enabled          INTEGER NOT NULL DEFAULT 0,
    mfa_last_counter     INTEGER,
    timekeeper_id        TEXT,
    timekeeper_class     TEXT,
    rate_cents           INTEGER,
    active               INTEGER NOT NULL DEFAULT 1,
    session_epoch        INTEGER NOT NULL DEFAULT 1,
    failed_logins        INTEGER NOT NULL DEFAULT 0,
    locked_until         TEXT,
    last_login_at        TEXT,
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS recovery_codes (
    id        INTEGER PRIMARY KEY,
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    used_at   TEXT
);
CREATE TABLE IF NOT EXISTS mailboxes (
    id               INTEGER PRIMARY KEY,
    user_id          INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    host             TEXT,
    port             INTEGER NOT NULL DEFAULT 993,
    username         TEXT,
    auth             TEXT NOT NULL DEFAULT 'password',   -- password | xoauth2_ms | xoauth2_google
    password_enc     TEXT,
    ms_refresh_token TEXT,                                -- encrypted
    google_refresh_token TEXT,                            -- encrypted
    folders_mode     TEXT NOT NULL DEFAULT 'auto',
    since_days       INTEGER NOT NULL DEFAULT 14,
    active           INTEGER NOT NULL DEFAULT 1,
    last_run         TEXT,
    last_error       TEXT,
    imported         INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);
"""

# ---------------------------------------------------------------- passwords

COMMON = {"password", "password1", "password123", "123456789012", "qwertyuiopas", "changeme1234", "letmein12345",
          "welcome12345", "iloveyou1234", "administrator", "passwordpassword", "change-me", "briefhour", "pointone"}


def check_policy(pw: str, email: str = "") -> str | None:
    if len(pw) < 12:
        return "Use at least 12 characters (a passphrase of several words works well)."
    if len(pw) > 256:
        return "Password is too long."
    low = pw.lower()
    if low in COMMON or len(set(pw)) < 5:
        return "That password is too common or repetitive."
    if email and email.split("@")[0].lower() in low and len(email.split("@")[0]) >= 4:
        return "Don't include your email name in the password."
    return None


def hash_password(pw: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(pw.encode(), salt=salt, n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)
    return f"scrypt$32768$8$1${base64.b64encode(salt).decode()}${base64.b64encode(h).decode()}"


def verify_password(pw: str, stored: str | None) -> bool:
    if not stored:
        hashlib.scrypt(b"x", salt=b"0" * 16, n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024, dklen=32)  # equal timing
        return False
    try:
        _, n, r, p, salt, h = stored.split("$")
        calc = hashlib.scrypt(pw.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p),
                              maxmem=64 * 1024 * 1024, dklen=32)
        return hmac.compare_digest(calc, base64.b64decode(h))
    except Exception:
        return False


def temp_password() -> str:
    words = secrets.token_urlsafe(12).replace("-", "x").replace("_", "y")
    return f"{words[:4]}-{words[4:8]}-{words[8:12]}-{words[12:16]}"


# ---------------------------------------------------------------- TOTP (RFC 6238) + recovery codes

def new_totp_secret() -> str:
    return base64.b32encode(os.urandom(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    return f"{(struct.unpack('>I', mac[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_verify(secret: str, code: str, last_counter: int | None, now: float | None = None) -> int | None:
    """Return the matched time-step (to block replays), or None. Accepts ±1 step for clock drift."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != 6:
        return None
    step = int((now or time.time()) // 30)
    for c in (step - 1, step, step + 1):
        if (last_counter is None or c > last_counter) and hmac.compare_digest(_hotp(secret, c), code):
            return c
    return None


def totp_now(secret: str) -> str:  # used by tests
    return _hotp(secret, int(time.time() // 30))


def otpauth_uri(secret: str, email: str) -> str:
    from urllib.parse import quote
    return f"otpauth://totp/Briefhour:{quote(email)}?secret={secret}&issuer=Briefhour&digits=6&period=30"


def qr_svg(text: str) -> str | None:
    try:
        import qrcode
        import qrcode.image.svg
        img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
        buf = io.BytesIO()
        img.save(buf)
        return "data:image/svg+xml;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        return None


def _code_hash(code: str) -> str:
    return hashlib.sha256(code.replace("-", "").lower().encode()).hexdigest()


def new_recovery_codes(user_id: int) -> list[str]:
    codes = [f"{secrets.token_hex(2)}{secrets.token_hex(2)}-{secrets.token_hex(2)}{secrets.token_hex(2)}" for _ in range(10)]
    db.execute("DELETE FROM recovery_codes WHERE user_id=?", (user_id,))
    for c in codes:
        db.execute("INSERT INTO recovery_codes(user_id, code_hash) VALUES(?,?)", (user_id, _code_hash(c)))
    return codes


def use_recovery_code(user_id: int, code: str) -> bool:
    row = db.query("SELECT id FROM recovery_codes WHERE user_id=? AND code_hash=? AND used_at IS NULL",
                   (user_id, _code_hash(code)), one=True)
    if not row:
        return False
    db.execute("UPDATE recovery_codes SET used_at=datetime('now') WHERE id=?", (row["id"],))
    return True


def mfa_required() -> bool:
    return db.get_setting("require_mfa", "0") == "1" or os.environ.get("REQUIRE_MFA") == "1"


# ---------------------------------------------------------------- users

def public(u: dict) -> dict:
    return {"id": u["id"], "uid": u.get("uid"), "email": u["email"], "name": u["name"], "role": u["role"],
            "role_label": ROLE_LABELS.get(u["role"], u["role"]), "active": bool(u["active"]),
            "timekeeper_id": u["timekeeper_id"], "timekeeper_class": u["timekeeper_class"], "rate_cents": u["rate_cents"],
            "mfa_enabled": bool(u["mfa_enabled"]), "must_change_password": bool(u["must_change_password"]),
            "last_login_at": u["last_login_at"], "locked": bool(u["locked_until"] and u["locked_until"] > _now()),
            "created_at": u["created_at"]}


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get(uid: int) -> dict | None:
    return db.query("SELECT * FROM users WHERE id=?", (uid,), one=True)


def active_admins() -> int:
    return db.query("SELECT COUNT(*) n FROM users WHERE role='admin' AND active=1", one=True)["n"]


def create_user(email: str, name: str, role: str, password: str | None = None, *, must_change: bool = True,
                timekeeper_id: str | None = None, timekeeper_class: str | None = None, rate_cents: int | None = None) -> tuple[dict, str | None]:
    email = (email or "").strip().lower()
    if "@" not in email or len(email) > 254:
        raise ValueError("a valid email address is required")
    if role not in ROLES:
        raise ValueError(f"role must be one of {list(ROLES)}")
    if db.query("SELECT 1 FROM users WHERE email=?", (email,), one=True):
        raise ValueError("a user with that email already exists")
    temp = None
    if password is None:
        temp = password = temp_password()
    else:
        err = check_policy(password, email)
        if err:
            raise ValueError(err)
    uid = db.execute("INSERT INTO users(email,name,role,password_hash,must_change_password,password_changed_at,"
                     "timekeeper_id,timekeeper_class,rate_cents) VALUES(?,?,?,?,?,?,?,?,?)",
                     (email, (name or email).strip(), role, hash_password(password), int(must_change), _now(),
                      timekeeper_id or None, timekeeper_class or None, rate_cents))
    return get(uid), temp


def set_password(uid: int, new: str, must_change: bool = False) -> None:
    u = get(uid)
    err = check_policy(new, u["email"])
    if err:
        raise ValueError(err)
    if verify_password(new, u["password_hash"]):
        raise ValueError("choose a password different from the current one")
    db.execute("UPDATE users SET password_hash=?, must_change_password=?, password_changed_at=?, "
               "session_epoch=session_epoch+1 WHERE id=?", (hash_password(new), int(must_change), _now(), uid))


# ---------------------------------------------------------------- login & sessions

LOCK_AFTER, LOCK_MINUTES = 5, 15


def authenticate(email: str, password: str) -> tuple[dict | None, str | None]:
    """Returns (user, error). Same error for unknown email and wrong password."""
    u = db.query("SELECT * FROM users WHERE email=?", ((email or "").strip().lower(),), one=True)
    if u and u["locked_until"] and u["locked_until"] > _now():
        return None, "locked"
    if not u or not u["active"] or not verify_password(password, u["password_hash"]):
        if u:
            fails = u["failed_logins"] + 1
            lock = ((dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=LOCK_MINUTES)).strftime("%Y-%m-%dT%H:%M:%SZ")
                    if fails >= LOCK_AFTER else None)
            db.execute("UPDATE users SET failed_logins=?, locked_until=? WHERE id=?", (0 if lock else fails, lock, u["id"]))
        return None, "invalid"
    db.execute("UPDATE users SET failed_logins=0, locked_until=NULL WHERE id=?", (u["id"],))
    return u, None


def start_session(sess: dict, u: dict) -> None:
    from .security import session_epoch
    now = time.time()
    sess.clear()
    sess.update(uid=u["id"], uepoch=u["session_epoch"], epoch=session_epoch(), iat=now, seen=now)
    db.execute("UPDATE users SET last_login_at=? WHERE id=?", (_now(), u["id"]))


def session_user(sess: dict, background: bool) -> dict | None:
    from .security import env_int, session_epoch
    uid = sess.get("uid")
    if not uid:
        return None
    u = get(uid)
    now = time.time()
    if (not u or not u["active"] or sess.get("uepoch") != u["session_epoch"] or sess.get("epoch") != session_epoch()):
        return None
    idle = env_int("SESSION_IDLE_MINUTES", 30) * 60
    if idle and now - sess.get("seen", 0) > idle:
        return None
    if now - sess.get("iat", 0) > env_int("SESSION_MAX_HOURS", 12) * 3600:
        return None
    if not background and now - sess.get("seen", 0) > 30:
        sess["seen"] = now
    return u


# ---------------------------------------------------------------- bootstrap / migration

def bootstrap() -> dict | None:
    """First start (or upgrade from the single-password version): create the first administrator from the
    environment, give them the existing mailbox settings, and assign existing emails, folders and time to them."""
    if db.query("SELECT 1 FROM users LIMIT 1", one=True):
        return None
    e = os.environ.get
    pw = e("APP_PASSWORD", "")
    email = (e("ADMIN_EMAIL") or e("IMAP_USER") or "admin@briefhour.local").strip().lower()
    hashed = hash_password(pw) if pw else None
    weak = bool(pw and check_policy(pw, email))  # existing deployments keep working, but must choose a better one
    uid = db.execute("INSERT INTO users(email,name,role,password_hash,must_change_password,password_changed_at,"
                     "timekeeper_id,timekeeper_class) VALUES(?,?,?,?,?,?,?,?)",
                     (email, e("ADMIN_NAME") or e("TIMEKEEPER_NAME") or "Administrator", "admin", hashed,
                      int(weak), _now(), e("TIMEKEEPER_ID") or None, e("TIMEKEEPER_CLASS", "PT")))
    if e("IMAP_HOST") or e("IMAP_AUTH", "password").lower() in ("xoauth2_ms", "microsoft", "m365", "outlook"):
        ms = e("IMAP_AUTH", "password").lower() in ("xoauth2_ms", "microsoft", "m365", "outlook")
        db.execute("INSERT INTO mailboxes(user_id,host,port,username,auth,password_enc,ms_refresh_token,folders_mode,since_days) "
                   "VALUES(?,?,?,?,?,?,?,?,?)",
                   (uid, e("IMAP_HOST") or ("outlook.office365.com" if ms else ""), int(e("IMAP_PORT", "993")),
                    e("IMAP_USER", ""), "xoauth2_ms" if ms else "password", crypto.enc(e("IMAP_PASSWORD") or None),
                    db.get_setting("ms_refresh_token"), e("IMAP_FOLDERS", "auto"), int(e("IMAP_SINCE_DAYS", "14"))))
        db.set_setting("ms_refresh_token", None)
    mb = db.query("SELECT id FROM mailboxes WHERE user_id=?", (uid,), one=True)
    for table in ("emails", "folders", "time_entries", "api_tokens"):
        db.execute(f"UPDATE {table} SET user_id=? WHERE user_id IS NULL", (uid,))
    if mb:
        db.execute("UPDATE imap_state SET mailbox_id=? WHERE mailbox_id IS NULL", (mb["id"],))
    audit.log("user.bootstrapped", "user", uid, actor="system", email=email)
    return get(uid)
