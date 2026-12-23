"""Google / Gmail sign-in for IMAP (SASL XOAUTH2) using the OAuth2 authorization-code flow with PKCE.
One sign-in per user mailbox; refresh tokens are stored encrypted on that mailbox.

Google's device-code flow does not allow Gmail scopes, so this uses a browser redirect back to Briefhour:
  /api/oauth/google/start  → Google consent screen → /api/oauth/google/callback (same signed-in user only)

Setup (once per firm): in Google Cloud, create a project, enable the Gmail API, configure the OAuth consent screen as
"Internal" (Workspace), create an OAuth client of type "Web application" with the redirect URI
<PUBLIC_URL>/api/oauth/google/callback, then enter the client ID and secret in Settings → Mail setup (or set GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET).
"""
import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, crypto, db

log = logging.getLogger("google_oauth")
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
MAIL_SCOPE = "https://mail.google.com/"          # the only Google scope that allows IMAP
SCOPE = f"openid email {MAIL_SCOPE}"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
FLOW_TTL = 600

_flows: dict[str, dict] = {}      # state → {"mailbox_id", "user_id", "verifier", "redirect_uri", "exp"}
_tokens: dict[int, dict] = {}     # mailbox_id → {"access", "exp"}
_lock = threading.Lock()


def client_id() -> str:
    return config.get("GOOGLE_CLIENT_ID")


def client_secret() -> str:
    return config.get("GOOGLE_CLIENT_SECRET")


def configured() -> bool:
    return bool(client_id() and client_secret())


def redirect_uri(base: str) -> str:
    """PUBLIC_URL wins over the request's own address, so a proxy can't change what is sent to Google."""
    return (config.get("PUBLIC_URL") or base).rstrip("/") + "/api/oauth/google/callback"


def is_google(mb: dict | None) -> bool:
    return bool(mb) and (mb.get("auth") or "").lower() == "xoauth2_google"


def status(mb: dict | None, base: str = "") -> dict:
    return {"enabled": is_google(mb), "allowed": config.method_allowed("xoauth2_google"), "configured": configured(),
            "connected": bool(mb and mb.get("google_refresh_token")),
            "redirect_uri": redirect_uri(base) if base or config.get("PUBLIC_URL") else None}


def _post(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:
            return {"error": f"http_{e.code}"}


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _prune() -> None:
    now = time.time()
    for k in [k for k, v in _flows.items() if v["exp"] < now]:
        _flows.pop(k, None)


def start(mb: dict, user_id: int, base: str) -> str:
    """Begin a sign-in for this user's mailbox; returns the Google URL to send the browser to."""
    if not config.method_allowed("xoauth2_google"):
        raise RuntimeError(config.method_off_message("xoauth2_google"))
    if not configured():
        raise RuntimeError("Google sign-in is not set up yet: an administrator needs to add the Google client in Settings → Mail setup.")
    if not is_google(mb):
        raise RuntimeError("Save your mailbox with sign-in set to Google first.")
    verifier = _b64url(secrets.token_bytes(48))
    state = secrets.token_urlsafe(32)
    ruri = redirect_uri(base)
    with _lock:
        _prune()
        for k in [k for k, v in _flows.items() if v["mailbox_id"] == mb["id"]]:
            _flows.pop(k, None)   # only the newest sign-in for a mailbox stays valid
        _flows[state] = {"mailbox_id": mb["id"], "user_id": user_id, "verifier": verifier,
                         "redirect_uri": ruri, "exp": time.time() + FLOW_TTL}
    params = {"client_id": client_id(), "redirect_uri": ruri, "response_type": "code", "scope": SCOPE,
              "access_type": "offline", "prompt": "consent", "state": state,
              "code_challenge": _b64url(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
    if mb.get("username"):
        params["login_hint"] = mb["username"]
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def _claims(id_token: str) -> dict:
    """The ID token comes straight from Google's token endpoint over TLS, so its claims can be read without
    checking the signature (OpenID Connect Core 3.1.3.7). Audience and issuer are still checked."""
    try:
        payload = id_token.split(".")[1]
        c = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except Exception:
        raise RuntimeError("Google returned an unreadable sign-in token.")
    if c.get("aud") != client_id() or c.get("iss") not in ISSUERS:
        raise RuntimeError("Google sign-in token was not issued for this app.")
    return c


def finish(state: str, code: str, user_id: int) -> dict:
    """Complete a sign-in. The state must belong to the same signed-in user who started it."""
    with _lock:
        flow = _flows.pop(state or "", None)
    if not flow or flow["exp"] < time.time():
        raise RuntimeError("This Google sign-in link has expired or was already used. Start again from My account.")
    if flow["user_id"] != user_id:
        raise RuntimeError("This Google sign-in was started by a different Briefhour user.")
    mb = db.query("SELECT * FROM mailboxes WHERE id=? AND user_id=?", (flow["mailbox_id"], user_id), one=True)
    if not is_google(mb):
        raise RuntimeError("Your mailbox is no longer set to Google sign-in.")
    t = _post(TOKEN_URL, {"grant_type": "authorization_code", "code": code, "redirect_uri": flow["redirect_uri"],
                          "client_id": client_id(), "client_secret": client_secret(), "code_verifier": flow["verifier"]})
    if "access_token" not in t:
        raise RuntimeError("Google sign-in failed: " + str(t.get("error_description") or t.get("error") or "no token")[:200])
    granted = set((t.get("scope") or "").split())
    if MAIL_SCOPE not in granted:
        _revoke(t.get("refresh_token") or t["access_token"])
        raise RuntimeError("Google sign-in didn't include mail access. Start again and tick \"Read, compose, send and "
                           "permanently delete all your email from Gmail\" — Briefhour still only reads, read-only.")
    c = _claims(t.get("id_token") or "")
    email = (c.get("email") or "").strip().lower()
    if not email or not c.get("email_verified"):
        _revoke(t.get("refresh_token") or t["access_token"])
        raise RuntimeError("Google didn't confirm the account's email address.")
    want = (mb.get("username") or "").strip().lower()
    if want and want != email:
        _revoke(t.get("refresh_token") or t["access_token"])
        raise RuntimeError(f"You signed in to Google as {email}, but this mailbox is {want}. "
                           "Sign in with the matching account, or change the mailbox address first.")
    if not t.get("refresh_token"):
        raise RuntimeError("Google didn't return a long-lived sign-in. Remove Briefhour from your Google account's "
                           "third-party access and try again.")
    _save(mb["id"], t)
    if not want:
        db.execute("UPDATE mailboxes SET username=? WHERE id=?", (email, mb["id"]))
    db.execute("UPDATE mailboxes SET last_error=NULL WHERE id=?", (mb["id"],))
    return {"email": email}


def _save(mailbox_id: int, t: dict) -> None:
    with _lock:
        _tokens[mailbox_id] = {"access": t["access_token"], "exp": time.time() + int(t.get("expires_in", 3600)) - 120}
    if t.get("refresh_token"):
        db.execute("UPDATE mailboxes SET google_refresh_token=? WHERE id=?", (crypto.enc(t["refresh_token"]), mailbox_id))


def _revoke(token: str | None) -> None:
    if token:
        try:
            _post(REVOKE_URL, {"token": token})
        except Exception:
            log.warning("Google token revocation failed")


def disconnect(mb: dict, revoke: bool = True) -> None:
    rt = crypto.dec(mb.get("google_refresh_token"))
    db.execute("UPDATE mailboxes SET google_refresh_token=NULL WHERE id=?", (mb["id"],))
    with _lock:
        _tokens.pop(mb["id"], None)
    # Google revokes everything this person granted at once, so leave it while their calendar still uses it
    if revoke and not db.query("SELECT 1 FROM calendar_sources WHERE user_id=? AND kind='google'", (mb["user_id"],), one=True):
        _revoke(rt)


def access_token(mb: dict) -> str:
    with _lock:
        tok = _tokens.get(mb["id"])
        if tok and time.time() < tok["exp"]:
            return tok["access"]
    rt = crypto.dec(mb.get("google_refresh_token"))
    if not rt:
        raise RuntimeError("Google account not connected (Settings → My account → Sign in with Google)")
    t = _post(TOKEN_URL, {"grant_type": "refresh_token", "client_id": client_id(), "client_secret": client_secret(),
                          "refresh_token": rt})
    if "access_token" not in t:
        err = t.get("error") or "?"
        if err == "invalid_grant":   # revoked, password changed, or expired (Testing-mode apps: 7 days)
            raise RuntimeError("Google sign-in expired or was revoked. Sign in with Google again (Settings → My account).")
        raise RuntimeError("Google token refresh failed: " + str(t.get("error_description") or err)[:200])
    _save(mb["id"], t)
    return t["access_token"]


def xoauth2(user: str, token: str) -> bytes:
    return f"user={user}\x01auth=Bearer {token}\x01\x01".encode()
