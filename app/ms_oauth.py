"""Microsoft 365 / Outlook.com sign-in for IMAP (SASL XOAUTH2) using the OAuth2 device authorization grant.
One sign-in per user mailbox; refresh tokens are stored encrypted on that mailbox and rotated automatically.

Setup (once per firm): register an app in Microsoft Entra ID, enable "Allow public client flows", add the delegated
permission IMAP.AccessAsUser.All (plus offline_access) and set MS_CLIENT_ID.
"""
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config, crypto, db

log = logging.getLogger("ms_oauth")
SCOPE = "offline_access https://outlook.office.com/IMAP.AccessAsUser.All"
_flows: dict[int, dict] = {}      # mailbox_id → device-code flow state
_tokens: dict[int, dict] = {}     # mailbox_id → {"access", "exp"}
_lock = threading.Lock()


def _tenant() -> str:
    # organizations = work/school (Microsoft 365); consumers = Outlook.com; common = both
    return config.get("MS_TENANT")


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


def is_ms(mb: dict | None) -> bool:
    return bool(mb) and (mb.get("auth") or "").lower() == "xoauth2_ms"


def status(mb: dict | None) -> dict:
    flow = _flows.get(mb["id"], {"state": "idle"}) if mb else {"state": "idle"}
    return {"enabled": is_ms(mb), "allowed": config.method_allowed("xoauth2_ms"), "client_id_set": bool(config.get("MS_CLIENT_ID")),
            "connected": bool(mb and mb.get("ms_refresh_token")), **flow}


def start(mb: dict) -> dict:
    if not config.method_allowed("xoauth2_ms"):
        raise RuntimeError(config.method_off_message("xoauth2_ms"))
    cid = config.get("MS_CLIENT_ID")
    if not cid:
        raise RuntimeError("Microsoft sign-in is not set up yet: an administrator needs to add the application ID in Settings → Mail setup.")
    r = _post("devicecode", {"client_id": cid, "scope": SCOPE})
    if "device_code" not in r:
        raise RuntimeError(r.get("error_description") or r.get("error") or "device code request failed")
    mid = mb["id"]
    flow = {"state": "pending", "user_code": r["user_code"], "verification_uri": r["verification_uri"],
            "message": r.get("message"), "expires_at": time.time() + int(r.get("expires_in", 900))}
    _flows[mid] = flow

    def poll():
        interval = int(r.get("interval", 5))
        while time.time() < flow["expires_at"] and _flows.get(mid) is flow:
            time.sleep(interval)
            t = _post("token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                "client_id": cid, "device_code": r["device_code"]})
            if "access_token" in t:
                _save(mid, t)
                _flows[mid] = {"state": "connected"}
                return
            err = t.get("error")
            if err == "slow_down":
                interval += 5
            elif err != "authorization_pending":
                _flows[mid] = {"state": "error", "error": t.get("error_description") or err}
                return
        if _flows.get(mid) is flow:
            _flows[mid] = {"state": "error", "error": "Code expired; start again."}

    threading.Thread(target=poll, daemon=True, name=f"ms-device-code-{mid}").start()
    return {k: flow[k] for k in ("user_code", "verification_uri", "message")}


def _save(mailbox_id: int, t: dict) -> None:
    with _lock:
        _tokens[mailbox_id] = {"access": t["access_token"], "exp": time.time() + int(t.get("expires_in", 3600)) - 120}
    if t.get("refresh_token"):
        db.execute("UPDATE mailboxes SET ms_refresh_token=? WHERE id=?", (crypto.enc(t["refresh_token"]), mailbox_id))


def disconnect(mb: dict) -> None:
    db.execute("UPDATE mailboxes SET ms_refresh_token=NULL WHERE id=?", (mb["id"],))
    _tokens.pop(mb["id"], None)
    _flows[mb["id"]] = {"state": "idle"}


def access_token(mb: dict) -> str:
    with _lock:
        tok = _tokens.get(mb["id"])
        if tok and time.time() < tok["exp"]:
            return tok["access"]
    rt = crypto.dec(mb.get("ms_refresh_token"))
    if not rt:
        raise RuntimeError("Microsoft account not connected (Settings → My account → Connect Microsoft account)")
    t = _post("token", {"grant_type": "refresh_token", "client_id": config.get("MS_CLIENT_ID"),
                        "refresh_token": rt, "scope": SCOPE})
    if "access_token" not in t:
        raise RuntimeError("Microsoft token refresh failed: " + (t.get("error_description") or t.get("error", "?"))[:200])
    _save(mb["id"], t)
    return t["access_token"]


def xoauth2(user: str, token: str) -> bytes:
    return f"user={user}\x01auth=Bearer {token}\x01\x01".encode()
