"""Read-only IMAP poller. Uses EXAMINE + BODY.PEEK so nothing is marked read, moved or deleted."""
import datetime as dt
import email
import email.utils
import html
import imaplib
import logging
import os
import re
import threading
import time
from email.policy import default as default_policy

from . import crypto, db, folders, matching, ms_oauth

log = logging.getLogger("imap")
_lock = threading.Lock()
status = {"last_run": None, "last_error": None, "imported": 0, "folders_synced": 0}


def _cfg():
    host = os.environ.get("IMAP_HOST", "")
    if not host and ms_oauth.enabled():
        host = "outlook.office365.com"
    return {
        "host": host,
        "port": int(os.environ.get("IMAP_PORT", "993")),
        "user": os.environ.get("IMAP_USER", ""),
        "password": os.environ.get("IMAP_PASSWORD", ""),
        "since_days": int(os.environ.get("IMAP_SINCE_DAYS", "14")),
        "interval": int(os.environ.get("IMAP_POLL_SECONDS", "120")),
    }


def configured() -> bool:
    c = _cfg()
    return bool(c["host"] and c["user"])


_SUBJ_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|sv|wg|tr|rv|r)\s*(\[\d+\])?\s*:\s*)+", re.I)


def thread_key(subject: str) -> str:
    return _SUBJ_PREFIX.sub("", subject or "").strip().lower()[:200]


def _html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


# Reply/forward separators, including Outlook's ("From: … Sent: …", underscore rule) and Gmail/Apple ("On … wrote:")
_QUOTE_SPLIT = re.compile(
    r"\n\s*(On .{0,200}?wrote:|-{2,}\s*Original Message\s*-{2,}|_{10,}|From:\s.*\n\s*(Sent|Date):\s|Von:\s.*\n\s*Gesendet:\s|De :\s)",
    re.I)


def parse_message(raw: bytes, folder: str, uid: int | None, own_address: str, folder_special: str = "other") -> dict:
    msg = email.message_from_bytes(raw, policy=default_policy)
    body = ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        try:
            body = part.get_content()
        except Exception:  # bad charset etc.
            payload = part.get_payload(decode=True)
            body = payload.decode("utf-8", "replace") if payload else ""
        if part.get_content_type() == "text/html":
            body = _html_to_text(body)
    body = body.replace("\r\n", "\n").strip()[:100_000]

    from_name, from_addr = email.utils.parseaddr(str(msg.get("From", "")))
    to = [a for _, a in email.utils.getaddresses([str(v) for v in msg.get_all("To", [])])]
    cc = [a for _, a in email.utils.getaddresses([str(v) for v in msg.get_all("Cc", [])])]
    try:
        sent = email.utils.parsedate_to_datetime(str(msg.get("Date"))).astimezone(dt.timezone.utc)
    except Exception:
        sent = dt.datetime.now(dt.timezone.utc)
    subject = str(msg.get("Subject", "") or "")
    mid = str(msg.get("Message-ID", "") or "").strip() or f"<no-id-{folder}-{uid}-{sent.timestamp()}>"
    own = {a.strip().lower() for a in [own_address] + os.environ.get("OWN_ADDRESSES", "").split(",") if a.strip()}
    direction = "out" if folder_special == "sent" or from_addr.lower() in own else "in"
    fresh = _QUOTE_SPLIT.split("\n" + body, maxsplit=1)[0].strip()
    return {
        "message_id": mid, "folder": folder, "uid": uid, "direction": direction,
        "thread_key": thread_key(subject), "from_addr": from_addr.lower(), "from_name": from_name,
        "to_addrs": ",".join(a.lower() for a in to), "cc_addrs": ",".join(a.lower() for a in cc),
        "subject": subject, "sent_at": sent.isoformat(timespec="seconds"),
        "snippet": re.sub(r"\s+", " ", fresh)[:240], "body_text": body,
        "word_count": len(fresh.split()),
    }


def store(e: dict) -> bool:
    """Insert a message, or update where it lives if we already have it (e.g. filed from Inbox into a client folder).
    Folder mapping beats address rules: filing an email in a client folder is a deliberate choice."""
    fcid, fmid = folders.mapping_for(e["folder"])
    existing = db.query("SELECT id, folder, status, client_id FROM emails WHERE message_id=?", (e["message_id"],), one=True)
    if existing:
        if existing["folder"] == e["folder"]:
            return False
        old_mapped = folders.mapping_for(existing["folder"])[0] is not None
        if fcid or not old_mapped:  # don't let a copy in Inbox/All Mail override a client folder
            db.execute("UPDATE emails SET folder=?, uid=? WHERE id=?", (e["folder"], e["uid"], existing["id"]))
            if fcid and existing["status"] == "new":
                db.execute("UPDATE emails SET client_id=?, matter_id=? WHERE id=?", (fcid, fmid, existing["id"]))
        return False
    if fcid:
        cid, mid = fcid, fmid
    else:
        cid, mid = matching.match(matching.counterparties(e["direction"], e["from_addr"], e["to_addrs"], e["cc_addrs"]))
    row = {**e, "client_id": cid, "matter_id": mid,
           "body_text": crypto.enc(e["body_text"]), "snippet": crypto.enc(e["snippet"])}
    db.execute(f"INSERT OR IGNORE INTO emails ({','.join(row)}) VALUES ({','.join('?' * len(row))})", tuple(row.values()))
    return True


def connect() -> imaplib.IMAP4_SSL:
    c = _cfg()
    if not c["host"]:
        raise RuntimeError("IMAP_HOST is not set")
    M = imaplib.IMAP4_SSL(c["host"], c["port"], timeout=60)
    if ms_oauth.enabled():
        tok = ms_oauth.access_token()
        M.authenticate("XOAUTH2", lambda _: ms_oauth.xoauth2(c["user"], tok))
    else:
        M.login(c["user"], c["password"])
    return M


def list_folders(M: imaplib.IMAP4_SSL) -> list[dict]:
    typ, data = M.list('""', "*")
    if typ != "OK":
        raise RuntimeError(f"LIST failed: {data}")
    return folders.parse_list(data)


def _sync_folder(M: imaplib.IMAP4_SSL, f: dict, c: dict) -> int:
    typ, _ = M.select(folders.quote(f["raw_name"]), readonly=True)  # EXAMINE: read-only
    if typ != "OK":
        log.warning("cannot open %s", f["path"])
        return 0
    uv_resp = M.response("UIDVALIDITY")[1]
    uv = int(uv_resp[0]) if uv_resp and uv_resp[0] else 0
    state = db.query("SELECT * FROM imap_state WHERE folder=?", (f["raw_name"],), one=True)
    same = bool(state and state["uidvalidity"] == uv)
    if same:
        typ, data = M.uid("SEARCH", None, f"UID {state['last_uid'] + 1}:*")
    else:
        since = (dt.date.today() - dt.timedelta(days=c["since_days"])).strftime("%d-%b-%Y")
        typ, data = M.uid("SEARCH", None, "SINCE", since)
    uids = sorted(int(u) for u in (data[0] or b"").split()) if typ == "OK" and data else []
    last = state["last_uid"] if same else 0
    uids = [u for u in uids if u > last]  # "N:*" always returns the newest message
    n = 0
    for i in range(0, len(uids), 25):
        batch = uids[i:i + 25]
        typ, resp = M.uid("FETCH", ",".join(map(str, batch)), "(UID BODY.PEEK[])")
        for item in resp or []:
            if not isinstance(item, tuple):
                continue
            m = re.search(rb"UID (\d+)", item[0])
            if not m:
                continue
            uid = int(m.group(1))
            n += store(parse_message(item[1], f["path"], uid, c["user"], f["special"]))
            last = max(last, uid)
    db.execute("INSERT INTO imap_state(folder,uidvalidity,last_uid) VALUES(?,?,?) "
               "ON CONFLICT(folder) DO UPDATE SET uidvalidity=excluded.uidvalidity, last_uid=excluded.last_uid",
               (f["raw_name"], uv, last))
    return n


def refresh_folders() -> list[dict]:
    M = connect()
    try:
        return folders.refresh(list_folders(M))
    finally:
        try:
            M.logout()
        except Exception:
            pass


def sync_once() -> int:
    c = _cfg()
    if not c["host"]:
        raise RuntimeError("IMAP_HOST is not set")
    with _lock:
        total, nf = 0, 0
        try:
            M = connect()
            try:
                known = folders.refresh(list_folders(M))
                for f in known:
                    if not folders.should_sync(f):
                        continue
                    try:
                        total += _sync_folder(M, f, c)
                        nf += 1
                    except imaplib.IMAP4.error as ex:
                        log.warning("folder %s: %s", f["path"], ex)
            finally:
                try:
                    M.logout()
                except Exception:
                    pass
            status.update(last_error=None, folders_synced=nf)
        except Exception as ex:
            status.update(last_error=str(ex))
            log.exception("IMAP sync failed")
            raise
        finally:
            status.update(last_run=dt.datetime.now().isoformat(timespec="seconds"))
            status["imported"] += total
        log.info("imported %d messages from %d folders", total, nf)
        return total


def start_background() -> None:
    if not configured():
        log.warning("IMAP not configured; poller disabled")
        return
    interval = _cfg()["interval"]

    def loop():
        while True:
            try:
                sync_once()
            except Exception:
                pass
            time.sleep(interval)

    threading.Thread(target=loop, daemon=True, name="imap-poller").start()
