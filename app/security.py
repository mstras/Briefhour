"""Login protection, session lifetime, security headers, startup self-checks and encrypted backups."""
import base64
import datetime as dt
import hmac
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import zipfile

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from . import audit, crypto, db

WEAK_PASSWORDS = {"", "change-me", "changeme", "password", "admin", "briefhour", "pointone", "secret", "123456", "12345678"}


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# ---------------------------------------------------------------- login throttling

_fails: dict[str, list[float]] = {}
_flock = threading.Lock()
MAX_FAILS, WINDOW, LOCK_SECONDS = 5, 15 * 60, 15 * 60


def locked_for(ip: str) -> int:
    with _flock:
        now = time.time()
        recent = [t for t in _fails.get(ip, []) if now - t < WINDOW]
        _fails[ip] = recent
        if len(recent) >= MAX_FAILS:
            return int(LOCK_SECONDS - (now - recent[-1])) + 1
        return 0


def record_fail(ip: str) -> None:
    with _flock:
        _fails.setdefault(ip, []).append(time.time())


def clear_fails(ip: str) -> None:
    with _flock:
        _fails.pop(ip, None)


def check_password(given: str) -> bool:
    expected = os.environ.get("APP_PASSWORD", "")
    return bool(expected) and hmac.compare_digest(given.encode(), expected.encode())


# ---------------------------------------------------------------- sessions

def session_epoch() -> str:
    return db.get_setting("session_epoch", "1")


def bump_epoch() -> None:
    """Sign out every browser at once (e.g. a lost laptop)."""
    db.set_setting("session_epoch", str(int(session_epoch()) + 1))


def session_valid(sess: dict, background: bool) -> bool:
    if not sess.get("auth"):
        return False
    now = time.time()
    if sess.get("epoch") != session_epoch():
        return False
    idle = env_int("SESSION_IDLE_MINUTES", 30) * 60
    if idle and now - sess.get("seen", 0) > idle:
        return False
    if now - sess.get("iat", 0) > env_int("SESSION_MAX_HOURS", 12) * 3600:
        return False
    if not background and now - sess.get("seen", 0) > 30:  # background polling doesn't count as activity
        sess["seen"] = now
    return True


def start_session(sess: dict) -> None:
    now = time.time()
    sess.clear()
    sess.update(auth=True, iat=now, seen=now, epoch=session_epoch())


# ---------------------------------------------------------------- headers

CSP_APP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
           "connect-src 'self'; media-src 'self' blob:; font-src 'self'; object-src 'none'; base-uri 'none'; "
           "form-action 'self'; frame-ancestors 'none'")
# FastAPI's interactive docs load Swagger UI from jsDelivr and use an inline bootstrap script.
CSP_DOCS = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")


def apply_headers(path: str, headers) -> None:
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=(), payment=(), usb=()"
    headers["Cross-Origin-Opener-Policy"] = "same-origin"
    headers["Content-Security-Policy"] = CSP_DOCS if path.startswith("/api/v1/docs") else CSP_APP
    if os.environ.get("COOKIE_SECURE", "1") == "1":
        headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    if path.startswith("/api/") or path.startswith("/invoices/"):
        headers["Cache-Control"] = "no-store"  # privileged data must not sit in browser or proxy caches
        headers["Pragma"] = "no-cache"


def origin_ok(headers) -> bool:
    """Defence in depth against cross-site requests (cookies are already SameSite=Lax)."""
    origin = headers.get("origin")
    if not origin:
        return True
    host = headers.get("x-forwarded-host") or headers.get("host") or ""
    o = origin.split("://", 1)[-1].rstrip("/")
    trusted = {t.strip().split("://", 1)[-1].rstrip("/") for t in os.environ.get("TRUSTED_ORIGINS", "").split(",") if t.strip()}
    return o == host.split(",")[0].strip() or o in trusted


# ---------------------------------------------------------------- self-check

def checklist() -> list[dict]:
    e = os.environ.get
    out = []

    def add(key, ok, title, detail, level="warn"):
        out.append({"key": key, "ok": bool(ok), "level": "ok" if ok else level, "title": title, "detail": detail})

    from . import accounts
    users = db.query("SELECT * FROM users WHERE active=1")
    no_pw = [u for u in users if not u["password_hash"]]
    add("accounts", users and not no_pw, "Individual sign-in for everyone",
        f"{len(users)} active account(s), each with its own password." if not no_pw else
        "Some accounts have no password (test mode). Anyone who can reach the app can read client email.", "critical")
    admins_no_mfa = [u["email"] for u in users if u["role"] == "admin" and not u["mfa_enabled"]]
    add("admin_mfa", not admins_no_mfa, "Administrators use two-factor authentication",
        "All administrators have two-factor on." if not admins_no_mfa else f"Without two-factor: {', '.join(admins_no_mfa)}.",
        "critical")
    nomfa = [u for u in users if not u["mfa_enabled"]]
    add("require_mfa", accounts.mfa_required(), "Two-factor required for everyone",
        "Everyone must use an authenticator app." if accounts.mfa_required() else
        f"Optional today; {len(nomfa)} of {len(users)} account(s) without it. Turn on 'Require two-factor' in Users.")
    add("bootstrap_pw", not e("APP_PASSWORD"), "Setup password removed from configuration",
        "APP_PASSWORD is only used to create the first administrator. Remove it from .env now that accounts exist."
        if e("APP_PASSWORD") else "Not present.", "info")
    add("secret_key", e("SECRET_KEY") and e("SECRET_KEY") != "generate-with-openssl-rand-hex-32", "Persistent session key",
        "SECRET_KEY keeps sessions valid across restarts and must be secret.")
    add("https", e("COOKIE_SECURE", "1") == "1", "HTTPS-only cookies",
        "COOKIE_SECURE=1: the session cookie is never sent over plain HTTP. Serve Briefhour only over TLS.", "critical")
    crypto.key_bytes()
    add("data_key", crypto.key_source in ("file", "env"), "Encryption key kept apart from the data",
        "Email bodies, dictation and secrets are encrypted with AES-256-GCM. "
        + ("The key comes from " + ("a secret file." if crypto.key_source == "file" else "the environment.")
           if crypto.key_source in ("file", "env") else
           "The key was generated next to the database; set DATA_KEY_FILE so a copied database can't be read."))
    idle = env_int("SESSION_IDLE_MINUTES", 30)
    add("idle", 0 < idle <= 60, "Automatic sign-out when idle", f"Signed out after {idle or 'no'} minutes without activity.")
    last = db.get_setting("retention_last_run")
    add("retention", last and (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last)).days < 2,
        "Retention schedule running", f"Last run: {last or 'never'}.")
    from . import config
    if config.get("GOOGLE_CLIENT_ID"):
        pu = config.get("PUBLIC_URL")
        add("google_redirect", pu.startswith("https://"), "Google sign-in returns to a fixed HTTPS address",
            f"Google sends users back to {pu.rstrip('/')}/api/oauth/google/callback." if pu.startswith("https://") else
            "Set Briefhour's public https:// address in Settings → Mail setup so Google's redirect can't be steered by request headers.")
    v = audit.verify()
    add("audit", v["ok"], "Audit trail intact", f"{v['checked']} entries verified." if v["ok"] else
        f"Chain broken at entry {v.get('broken_at')}: {v.get('reason')}. Investigate (ABA Formal Op. 483).", "critical")
    lb = db.get_setting("backup_last")
    add("backup", lb and (dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(lb)).days <= 7,
        "Recent encrypted backup", f"Last backup: {lb or 'never'}. Keep an off-site copy.")
    from . import ai
    a = ai.status()
    add("ai", (not a["enabled"]) or a["local"], "AI stays on your server",
        "AI is off or uses an internal model." if (not a["enabled"]) or a["local"] else
        f"AI sends redacted text to {a['provider_label']}. Confirm its no-training terms and client consent.", "info")
    noexp = db.query("SELECT COUNT(*) n FROM api_tokens WHERE revoked_at IS NULL AND expires_at IS NULL", one=True)["n"]
    add("tokens", noexp == 0, "API tokens expire", f"{noexp} active token(s) never expire." if noexp else "All active tokens expire.", "info")
    return out


# ---------------------------------------------------------------- encrypted backups

MAGIC = b"P1BK1"   # unchanged since the app was called PointOne, so older backups still restore


def _kdf(passphrase: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(passphrase.encode())


def make_backup(passphrase: str) -> bytes:
    if len(passphrase) < 12:
        raise ValueError("use a passphrase of at least 12 characters")
    with tempfile.TemporaryDirectory() as tmp:
        snap = os.path.join(tmp, "briefhour.db")
        src = sqlite3.connect(db.DB_PATH)
        dst = sqlite3.connect(snap)
        src.backup(dst)  # consistent online snapshot
        src.close()
        dst.close()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(snap, "briefhour.db")
            z.writestr("data.key", base64.b64encode(crypto.key_bytes()).decode())
            z.writestr("manifest.json", json.dumps({
                "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "format": 1, "note": "Restore with: python -m app.security restore <file> <target-dir>"}))
    salt, nonce = os.urandom(16), os.urandom(12)
    ct = AESGCM(_kdf(passphrase, salt)).encrypt(nonce, buf.getvalue(), MAGIC)
    db.set_setting("backup_last", dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"))
    return MAGIC + salt + nonce + ct


def open_backup(blob: bytes, passphrase: str) -> zipfile.ZipFile:
    if not blob.startswith(MAGIC):
        raise ValueError("not a Briefhour backup")
    salt, nonce, ct = blob[5:21], blob[21:33], blob[33:]
    try:
        data = AESGCM(_kdf(passphrase, salt)).decrypt(nonce, ct, MAGIC)
    except Exception:
        raise ValueError("wrong passphrase or damaged file")
    return zipfile.ZipFile(io.BytesIO(data))


def _cli():
    import getpass
    import sys
    if len(sys.argv) != 4 or sys.argv[1] != "restore":
        print("usage: python -m app.security restore <backup file> <target-dir>")
        sys.exit(2)
    z = open_backup(open(sys.argv[2], "rb").read(), getpass.getpass("Backup passphrase: "))
    os.makedirs(os.path.join(sys.argv[3], "keys"), exist_ok=True)
    with open(os.path.join(sys.argv[3], "briefhour.db"), "wb") as f:
        f.write(z.read(next(n for n in ("briefhour.db", "pointone.db") if n in z.namelist())))
    key_path = os.path.join(sys.argv[3], "keys", "data.key")
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(z.read("data.key").decode())
    print(f"Restored to {sys.argv[3]}. Point DB_PATH there and use {key_path} as DATA_KEY_FILE (or move it to your secret store).")


if __name__ == "__main__":
    _cli()
