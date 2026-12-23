"""Read-only calendar access, used for one thing: finding meetings with clients that have no time logged.

Three ways to connect, one calendar per person:
  microsoft  Microsoft Graph, delegated Calendars.Read (its own sign-in, separate from the mailbox)
  google     Google Calendar API, calendar.events.readonly (its own sign-in)
  ics        a private calendar link (Outlook "publish", Google "secret address in iCal format", Nextcloud…)

Only finished meetings from the last 90 days that involve someone outside the firm, or name a client or matter, are kept.
Private, declined, cancelled, free and all-day items are never stored. Titles and names are encrypted.
"""
import base64
import datetime as dt
import hashlib
import http.client
import ipaddress
import json
import logging
import os
import re
import secrets
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import accounts, audit, config, crypto, db, google_oauth, matching, ms_oauth

log = logging.getLogger("calendars")
WINDOW_DAYS = 90
MS_SCOPE = "offline_access https://graph.microsoft.com/Calendars.Read"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/calendar.events.readonly"
MAX_ICS = 10 * 1024 * 1024
_ms_flows: dict[int, dict] = {}        # user_id → device-code state
_google_flows: dict[str, dict] = {}    # state → {"user_id", "verifier", "redirect_uri", "exp"}
_lock = threading.Lock()


def source(user_id: int) -> dict | None:
    return db.query("SELECT * FROM calendar_sources WHERE user_id=?", (user_id,), one=True)


def status(user_id: int) -> dict:
    s = source(user_id)
    return {"connected": bool(s), "kind": s["kind"] if s else None, "label": s["label"] if s else None, "last_run": s["last_run"] if s else None,
            "last_error": s["last_error"] if s else None, "microsoft": {"available": config.method_allowed("xoauth2_ms") and bool(config.get("MS_CLIENT_ID")),
                                                                        **_ms_flows.get(user_id, {"state": "idle"})},
            "google": {"available": config.method_allowed("xoauth2_google") and google_oauth.configured()}}


def _connect(user_id: int, kind: str, secret: str, label: str) -> None:
    db.execute("INSERT INTO calendar_sources(user_id,kind,secret,label) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET "
               "kind=excluded.kind, secret=excluded.secret, label=excluded.label, last_run=NULL, last_error=NULL",
               (user_id, kind, crypto.enc(secret), label))
    db.execute("DELETE FROM calendar_events WHERE user_id=? AND status='new'", (user_id,))


def disconnect(user_id: int) -> None:
    s = source(user_id)
    _ms_flows.pop(user_id, None)
    if not s:
        return
    db.execute("DELETE FROM calendar_sources WHERE user_id=?", (user_id,))
    db.execute("DELETE FROM calendar_events WHERE user_id=? AND status='new'", (user_id,))
    # Google revokes everything the person granted the app at once, so keep the grant while their mailbox still uses it
    if s["kind"] == "google" and not db.query("SELECT 1 FROM mailboxes WHERE user_id=? AND google_refresh_token IS NOT NULL", (user_id,), one=True):
        google_oauth._revoke(crypto.dec(s["secret"]))


# ---------------------------------------------------------------- connecting

def ms_start(user_id: int) -> dict:
    if not config.method_allowed("xoauth2_ms"):
        raise RuntimeError("Microsoft sign-in is turned off by your administrator.")
    cid = config.get("MS_CLIENT_ID")
    if not cid:
        raise RuntimeError("Microsoft sign-in is not set up yet: an administrator needs to add the application ID in Settings → Mail setup.")
    r = ms_oauth._post("devicecode", {"client_id": cid, "scope": MS_SCOPE})
    if "device_code" not in r:
        raise RuntimeError(r.get("error_description") or r.get("error") or "device code request failed")
    flow = {"state": "pending", "user_code": r["user_code"], "verification_uri": r["verification_uri"]}
    until = time.time() + int(r.get("expires_in", 900))
    _ms_flows[user_id] = flow
    actor = audit.actor_var.get()

    def poll():
        interval = int(r.get("interval", 5))
        while time.time() < until and _ms_flows.get(user_id) is flow:
            time.sleep(interval)
            t = ms_oauth._post("token", {"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "client_id": cid, "device_code": r["device_code"]})
            if _ms_flows.get(user_id) is not flow:
                return   # disconnected or restarted meanwhile
            if t.get("refresh_token"):
                _connect(user_id, "microsoft", t["refresh_token"], "Microsoft 365 / Outlook.com")
                audit.log("calendar.connected", actor=actor, kind="microsoft")
                sync_user(user_id)
                _ms_flows[user_id] = {"state": "connected"}
                return
            if t.get("error") == "slow_down":
                interval += 5
            elif t.get("error") != "authorization_pending":
                _ms_flows[user_id] = {"state": "error", "error": (t.get("error_description") or t.get("error") or "sign-in failed")[:200]}
                return
        if _ms_flows.get(user_id) is flow:
            _ms_flows[user_id] = {"state": "error", "error": "Code expired; start again."}

    threading.Thread(target=poll, daemon=True, name=f"ms-calendar-{user_id}").start()
    return {k: flow[k] for k in ("user_code", "verification_uri")}


def google_start(user_id: int, base: str) -> str:
    if not config.method_allowed("xoauth2_google"):
        raise RuntimeError("Google sign-in is turned off by your administrator.")
    if not google_oauth.configured():
        raise RuntimeError("Google sign-in is not set up yet: an administrator needs to add the Google client in Settings → Mail setup.")
    verifier, state = google_oauth._b64url(secrets.token_bytes(48)), "cal-" + secrets.token_urlsafe(32)
    ruri = google_oauth.redirect_uri(base)
    with _lock:
        for k in [k for k, v in _google_flows.items() if v["exp"] < time.time() or v["user_id"] == user_id]:
            _google_flows.pop(k, None)
        _google_flows[state] = {"user_id": user_id, "verifier": verifier, "redirect_uri": ruri, "exp": time.time() + 600}
    p = {"client_id": google_oauth.client_id(), "redirect_uri": ruri, "response_type": "code", "scope": f"openid email {GOOGLE_SCOPE}",
         "access_type": "offline", "prompt": "consent", "state": state, "code_challenge_method": "S256",
         "code_challenge": google_oauth._b64url(hashlib.sha256(verifier.encode()).digest())}
    return google_oauth.AUTH_URL + "?" + urllib.parse.urlencode(p)


def google_finish(state: str, code: str, user_id: int) -> str:
    with _lock:
        flow = _google_flows.pop(state, None)
    if not flow or flow["exp"] < time.time():
        raise RuntimeError("This Google sign-in link has expired or was already used. Start again from My account.")
    if flow["user_id"] != user_id:
        raise RuntimeError("This Google sign-in was started by a different Briefhour user.")
    t = google_oauth._post(google_oauth.TOKEN_URL, {"grant_type": "authorization_code", "code": code, "redirect_uri": flow["redirect_uri"],
                                                    "client_id": google_oauth.client_id(), "client_secret": google_oauth.client_secret(),
                                                    "code_verifier": flow["verifier"]})
    if "access_token" not in t:
        raise RuntimeError("Google sign-in failed: " + str(t.get("error_description") or t.get("error") or "no token")[:200])
    if GOOGLE_SCOPE not in (t.get("scope") or "").split() or not t.get("refresh_token"):
        raise RuntimeError("Google sign-in didn't include calendar access. Start again and tick the calendar permission.")
    email = google_oauth._claims(t.get("id_token") or "").get("email") or "Google Calendar"
    _connect(user_id, "google", t["refresh_token"], email)
    return email


def ics_connect(user_id: int, url: str) -> None:
    url = re.sub(r"^webcals?://", "https://", (url or "").strip(), flags=re.I)
    events = list(_ics_events(url))   # check it works before saving it
    _connect(user_id, "ics", url, urllib.parse.urlsplit(url).hostname)
    _store(user_id, events)
    db.execute("UPDATE calendar_sources SET last_run=? WHERE user_id=?", (dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), user_id))


# ---------------------------------------------------------------- reading

def _get_json(url: str, token: str, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read())["error"].get("message") or ""
        except Exception:
            msg = ""
        raise RuntimeError(f"The calendar service answered {e.code}. {msg}"[:250])


def _window() -> tuple[dt.datetime, dt.datetime]:
    now = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    return now - dt.timedelta(days=WINDOW_DAYS), now


def _z(t: dt.datetime) -> str:
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ms_events(s: dict):
    t = ms_oauth._post("token", {"grant_type": "refresh_token", "client_id": config.get("MS_CLIENT_ID"),
                                 "refresh_token": crypto.dec(s["secret"]), "scope": MS_SCOPE})
    if "access_token" not in t:
        raise RuntimeError("Microsoft calendar sign-in has expired. Connect it again under My account.")
    if t.get("refresh_token"):
        db.execute("UPDATE calendar_sources SET secret=? WHERE user_id=? AND kind='microsoft'", (crypto.enc(t["refresh_token"]), s["user_id"]))
    lo, hi = _window()
    url = "https://graph.microsoft.com/v1.0/me/calendarView?" + urllib.parse.urlencode({
        "startDateTime": _z(lo), "endDateTime": _z(hi), "$top": 200,
        "$select": "id,subject,start,end,isAllDay,isCancelled,showAs,sensitivity,attendees,organizer,responseStatus"})
    for _ in range(50):
        r = _get_json(url, t["access_token"], {"Prefer": 'outlook.timezone="UTC"'})
        for e in r.get("value", []):
            if e.get("isAllDay") or e.get("isCancelled") or e.get("showAs") in ("free", "oof", "workingElsewhere") \
                    or e.get("sensitivity", "normal") != "normal" or (e.get("responseStatus") or {}).get("response") == "declined":
                continue
            who = [a.get("emailAddress") or {} for a in e.get("attendees") or [] if a.get("type") != "resource"] + [(e.get("organizer") or {}).get("emailAddress") or {}]
            yield {"id": e["id"], "title": e.get("subject") or "", "start": dt.datetime.fromisoformat(e["start"]["dateTime"][:19] + "+00:00"),
                   "end": dt.datetime.fromisoformat(e["end"]["dateTime"][:19] + "+00:00"), "people": [(p.get("name") or "", p.get("address") or "") for p in who]}
        url = r.get("@odata.nextLink")
        if not url:
            return
        if not url.startswith("https://graph.microsoft.com/"):
            raise RuntimeError("Unexpected address from the calendar service")


def _google_events(s: dict):
    t = google_oauth._post(google_oauth.TOKEN_URL, {"grant_type": "refresh_token", "client_id": google_oauth.client_id(),
                                                    "client_secret": google_oauth.client_secret(), "refresh_token": crypto.dec(s["secret"])})
    if "access_token" not in t:
        raise RuntimeError("Google calendar sign-in has expired or was revoked. Connect it again under My account.")
    lo, hi = _window()
    p = {"timeMin": _z(lo), "timeMax": _z(hi), "singleEvents": "true", "maxResults": 250}
    for _ in range(50):
        r = _get_json("https://www.googleapis.com/calendar/v3/calendars/primary/events?" + urllib.parse.urlencode(p), t["access_token"])
        for e in r.get("items", []):
            who = [a for a in e.get("attendees") or [] if not a.get("resource")]
            if e.get("status") == "cancelled" or "dateTime" not in (e.get("start") or {}) or "dateTime" not in (e.get("end") or {}) \
                    or e.get("transparency") == "transparent" or e.get("visibility") in ("private", "confidential") \
                    or e.get("eventType", "default") not in ("default", "fromGmail") or any(a.get("self") and a.get("responseStatus") == "declined" for a in who):
                continue
            who = who + [e.get("organizer") or {}]
            yield {"id": e["id"], "title": e.get("summary") or "", "start": dt.datetime.fromisoformat(e["start"]["dateTime"].replace("Z", "+00:00")),
                   "end": dt.datetime.fromisoformat(e["end"]["dateTime"].replace("Z", "+00:00")),
                   "people": [(a.get("displayName") or "", a.get("email") or "") for a in who]}
        if not r.get("nextPageToken"):
            return
        p["pageToken"] = r["nextPageToken"]


def _public_ip(host: str, port: int) -> str:
    """A person types this address, and the server fetches it: never let it reach the server's own network."""
    try:
        ips = list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
    except OSError:
        raise RuntimeError("That calendar address can't be found.")
    if os.environ.get("CALENDAR_ALLOW_PRIVATE") != "1":
        for ip in ips:
            a = ipaddress.ip_address(ip.split("%")[0])
            a = getattr(a, "ipv4_mapped", None) or a
            if not a.is_global or a.is_multicast:
                raise RuntimeError("That calendar is on a private network. An administrator can allow this with CALENDAR_ALLOW_PRIVATE=1.")
    return ips[0]


def _fetch(url: str) -> bytes:
    for _ in range(4):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "https" or not u.hostname or u.username:
            raise RuntimeError("The calendar link must start with https://")
        port = u.port or 443
        ip = _public_ip(u.hostname, port)
        conn = http.client.HTTPSConnection(u.hostname, port, timeout=30, context=ssl.create_default_context())
        # connect to the address just checked, not to whatever the name resolves to a moment later
        conn._create_connection = lambda _a, timeout=30, source=None, ip=ip, port=port: socket.create_connection((ip, port), timeout)
        try:
            conn.request("GET", (u.path or "/") + (f"?{u.query}" if u.query else ""), headers={"User-Agent": "Briefhour", "Accept": "text/calendar"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urllib.parse.urljoin(url, r.getheader("Location") or "")
                continue
            if r.status != 200:
                raise RuntimeError(f"The calendar link answered {r.status}. Copy it again from your calendar's settings.")
            data = r.read(MAX_ICS + 1)
        except (OSError, http.client.HTTPException):
            raise RuntimeError("That calendar address can't be reached.")
        finally:
            conn.close()
        if len(data) > MAX_ICS:
            raise RuntimeError("That calendar is too large (over 10 MB).")
        return data
    raise RuntimeError("That calendar link redirects too many times.")


def parse_ics(data: bytes):
    import icalendar
    import recurring_ical_events
    if b"BEGIN:VCALENDAR" not in data[:2000]:
        raise RuntimeError("That link isn't a calendar. Use the iCal (.ics) link, not the web page.")
    try:
        cal = icalendar.Calendar.from_ical(data)
        lo, hi = _window()
        found = recurring_ical_events.of(cal, skip_bad_series=True).between(lo, hi)
    except Exception:
        raise RuntimeError("That calendar couldn't be read.")
    own = matching._own_addresses()
    for e in found:
        try:
            start, end = e.decoded("DTSTART"), e.decoded("DTEND") if "DTEND" in e else e.decoded("DTSTART") + e.decoded("DURATION")
        except Exception:
            continue
        if not isinstance(start, dt.datetime) or str(e.get("TRANSP", "")).upper() == "TRANSPARENT" or str(e.get("STATUS", "")).upper() == "CANCELLED" \
                or str(e.get("CLASS", "PUBLIC")).upper() != "PUBLIC" or str(e.get("X-MICROSOFT-CDO-BUSYSTATUS", "")).upper() in ("FREE", "OOF"):
            continue
        att = e.get("ATTENDEE") or []
        att = att if isinstance(att, list) else [att]
        mail = lambda a: re.sub(r"^mailto:", "", str(a), flags=re.I).strip().lower()
        if any(mail(a) in own and str(a.params.get("PARTSTAT", "")).upper() == "DECLINED" for a in att):
            continue
        att = [a for a in att if str(a.params.get("CUTYPE", "")).upper() not in ("ROOM", "RESOURCE")] + ([e["ORGANIZER"]] if "ORGANIZER" in e else [])
        utc = lambda t: (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)
        start, end = utc(start), utc(end)
        yield {"id": f"{e.get('UID')}|{_z(start)}", "title": str(e.get("SUMMARY") or ""), "start": start, "end": end,
               "people": [(str(a.params.get("CN") or ""), mail(a)) for a in att]}


def _ics_events(url: str):
    return parse_ics(_fetch(url))


# ---------------------------------------------------------------- keeping what matters

def _named_in(title: str) -> tuple[int | None, int | None, bool]:
    """Client and matter named in a meeting title. The flag says whether any were, even if more than one client."""
    has = lambda n: n and len(n) >= 3 and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", title, re.I)
    ms = [m for m in db.query("SELECT m.id, m.client_id, m.name, m.number FROM matters m WHERE m.active=1") if has(m["number"]) or (has(m["name"]) and " " in m["name"])]
    cs = {c["id"] for c in db.query("SELECT id, name, code FROM clients WHERE active=1") if has(c["name"]) or (has(c["code"]) and re.search(rf"(?<!\w){re.escape(c['code'])}(?!\w)", title))}
    if cs:
        ms = [m for m in ms if m["client_id"] in cs]
    cs |= {m["client_id"] for m in ms}
    if len(cs) != 1:
        return None, None, bool(cs)
    return cs.pop(), ms[0]["id"] if len(ms) == 1 else None, True


def _store(user_id: int, events: list[dict]) -> int:
    lo, now = _window()
    keep, seen = [], set()
    for e in events:
        mins = (e["end"] - e["start"]).total_seconds() / 60
        if e["end"] > now or e["end"] < lo or not 1 <= mins <= 24 * 60:
            continue
        outside = matching.counterparties("out", "", ",".join(a for _, a in e["people"]), "")
        cid, mid, named = _named_in(e["title"])
        if not outside and not named:
            continue
        rc, rm = matching.match(outside)
        if rc and (not cid or cid == rc):
            cid, mid = rc, mid or rm
        names = list(dict.fromkeys(n or a for n, a in e["people"] if a.lower() in outside))
        keep.append((e["id"][:500], _z(e["start"]), _z(e["end"]), e["title"][:300], ", ".join(names)[:500], cid, mid))
        seen.add(e["id"][:500])
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        done = {(r[0], r[1]) for r in conn.execute("SELECT start_at, end_at FROM calendar_events WHERE user_id=? AND status!='new'", (user_id,))}
        for ext, start, end, title, people, cid, mid in keep:
            row = conn.execute("SELECT status FROM calendar_events WHERE user_id=? AND ext_id=?", (user_id, ext)).fetchone()
            if row and row["status"] != "new" or not row and (start, end) in done:
                continue   # already dealt with, possibly through a calendar connected earlier
            conn.execute("INSERT INTO calendar_events(user_id,ext_id,start_at,end_at,title,people,client_id,matter_id) VALUES(?,?,?,?,?,?,?,?) "
                         "ON CONFLICT(user_id,ext_id) DO UPDATE SET start_at=excluded.start_at, end_at=excluded.end_at, title=excluded.title, "
                         "people=excluded.people, client_id=excluded.client_id, matter_id=excluded.matter_id",
                         (user_id, ext, start, end, crypto.enc(title), crypto.enc(people), cid, mid))
        for r in conn.execute("SELECT id, ext_id FROM calendar_events WHERE user_id=? AND status='new'", (user_id,)).fetchall():
            if r["ext_id"] not in seen:   # moved, cancelled or made private since
                conn.execute("DELETE FROM calendar_events WHERE id=?", (r["id"],))
        conn.commit()
    finally:
        conn.close()
    return len(keep)


def sync_user(user_id: int) -> bool:
    s = source(user_id)
    if not s:
        return False
    err = None
    try:
        if s["kind"] in ("microsoft", "google") and not config.method_allowed({"microsoft": "xoauth2_ms", "google": "xoauth2_google"}[s["kind"]]):
            raise RuntimeError("This sign-in is turned off by your administrator.")
        read = {"microsoft": lambda: _ms_events(s), "google": lambda: _google_events(s), "ics": lambda: _ics_events(crypto.dec(s["secret"]))}[s["kind"]]
        _store(user_id, list(read()))
    except RuntimeError as ex:
        err = str(ex)
    except Exception as ex:
        log.warning("calendar sync failed: %s", type(ex).__name__)
        err = "The calendar couldn't be read. It will be tried again."
    db.execute("UPDATE calendar_sources SET last_run=?, last_error=? WHERE user_id=?",
               (dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), err, user_id))
    return err is None


def start_background() -> None:
    def loop():
        while True:
            time.sleep(1800)
            for r in db.query("SELECT s.user_id FROM calendar_sources s JOIN users u ON u.id=s.user_id WHERE u.active=1"):
                try:
                    sync_user(r["user_id"])
                except Exception:
                    log.exception("calendar sync")

    threading.Thread(target=loop, daemon=True, name="calendars").start()
