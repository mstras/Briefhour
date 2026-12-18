"""Microsoft 365 / Outlook.com sign-in for IMAP (SASL XOAUTH2) using the OAuth2 device authorization grant.

Setup: register an app in Microsoft Entra ID, enable "Allow public client flows", add the delegated permission
IMAP.AccessAsUser.All (plus offline_access), and set MS_CLIENT_ID. The attorney then clicks
Settings → Connect Microsoft account, opens the link and enters the code. The refresh token is kept in the
local database and rotated automatically.
"""
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import crypto, db

log = logging.getLogger("ms_oauth")
SCOPE = "offline_access https://outlook.office.com/IMAP.AccessAsUser.All"
_flow = {"state": "idle"}  # idle | pending | connected | error
_token = {"access": None, "exp": 0.0}
_lock = threading.Lock()


def _tenant() -> str:
    # organizations = work/school (Microsoft 365); consumers = Outlook.com; common = both
    return os.environ.get("MS_TENANT", "organizations")


def _post(path: str, data: dict) -> dict:
    url = f"https://login.microsoftonline.com/{_tenant()}/oauth2/v2.0/{path}"
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:
            return {"error": f"http_{e.code}"}


def enabled() -> bool:
    return os.environ.get("IMAP_AUTH", "password").lower() in ("xoauth2_ms", "microsoft", "m365", "outlook")


def connected() -> bool:
    return bool(db.get_setting("ms_refresh_token"))


def status() -> dict:
    return {"enabled": enabled(), "client_id_set": bool(os.environ.get("MS_CLIENT_ID")),
            "connected": connected(), "account": db.get_setting("ms_account"), **{k: v for k, v in _flow.items()}}


def start() -> dict:
    cid = os.environ.get("MS_CLIENT_ID")
    if not cid:
        raise RuntimeError("MS_CLIENT_ID is not set")
    r = _post("devicecode", {"client_id": cid, "scope": SCOPE})
    if "device_code" not in r:
        raise RuntimeError(r.get("error_description") or r.get("error") or "device code request failed")
    _flow.clear()
    _flow.update(state="pending", user_code=r["user_code"], verification_uri=r["verification_uri"],
                 message=r.get("message"), expires_at=time.time() + int(r.get("expires_in", 900)))

    def poll():
        interval = int(r.get("interval", 5))
        while time.time() < _flow.get("expires_at", 0) and _flow.get("state") == "pending":
            time.sleep(interval)
            t = _post("token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                "client_id": cid, "device_code": r["device_code"]})
            if "access_token" in t:
                _save(t)
                _flow.clear()
                _flow.update(state="connected")
                return
            err = t.get("error")
            if err == "slow_down":
                interval += 5
            elif err != "authorization_pending":
                _flow.clear()
                _flow.update(state="error", error=t.get("error_description") or err)
                return
        if _flow.get("state") == "pending":
            _flow.clear()
            _flow.update(state="error", error="Code expired; start again.")

    threading.Thread(target=poll, daemon=True, name="ms-device-code").start()
    return {k: _flow[k] for k in ("user_code", "verification_uri", "message")}


def _save(t: dict) -> None:
    with _lock:
        _token["access"] = t["access_token"]
        _token["exp"] = time.time() + int(t.get("expires_in", 3600)) - 120
        if t.get("refresh_token"):
            db.set_setting("ms_refresh_token", crypto.enc(t["refresh_token"]))


def disconnect() -> None:
    db.set_setting("ms_refresh_token", None)
    db.set_setting("ms_account", None)
    _token.update(access=None, exp=0)
    _flow.clear()
    _flow.update(state="idle")


def access_token() -> str:
    with _lock:
        if _token["access"] and time.time() < _token["exp"]:
            return _token["access"]
    rt = crypto.dec(db.get_setting("ms_refresh_token"))
    if not rt:
        raise RuntimeError("Microsoft account not connected (Settings → Connect Microsoft account)")
    t = _post("token", {"grant_type": "refresh_token", "client_id": os.environ.get("MS_CLIENT_ID", ""),
                        "refresh_token": rt, "scope": SCOPE})
    if "access_token" not in t:
        raise RuntimeError("Microsoft token refresh failed: " + (t.get("error_description") or t.get("error", "?"))[:200])
    _save(t)
    return t["access_token"]


def xoauth2(user: str, token: str) -> bytes:
    return f"user={user}\x01auth=Bearer {token}\x01\x01".encode()
