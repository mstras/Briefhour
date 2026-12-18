"""Read-only IMAP poller. Uses BODY.PEEK so nothing is marked read on the server."""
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

from . import db, matching

log = logging.getLogger("imap")
_lock = threading.Lock()
status = {"last_run": None, "last_error": None, "imported": 0}


def _cfg():
    return {
        "host": os.environ.get("IMAP_HOST", ""),
        "port": int(os.environ.get("IMAP_PORT", "993")),
        "user": os.environ.get("IMAP_USER", ""),
        "password": os.environ.get("IMAP_PASSWORD", ""),
        "folders": [f.strip() for f in os.environ.get("IMAP_FOLDERS", "INBOX").split(",") if f.strip()],
        "since_days": int(os.environ.get("IMAP_SINCE_DAYS", "14")),
        "interval": int(os.environ.get("IMAP_POLL_SECONDS", "120")),
    }


_SUBJ_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|sv)\s*(\[\d+\])?\s*:\s*)+", re.I)


def thread_key(subject: str) -> str:
    return _SUBJ_PREFIX.sub("", subject or "").strip().lower()[:200]


def _html_to_text(s: str) -> str:
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>", "\n", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", s)).strip()


def parse_message(raw: bytes, folder: str, uid: int | None, own_address: str) -> dict:
    msg = email.message_from_bytes(raw, policy=default_policy)
    body = ""
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        try:
            body = part.get_content()
        except Exception:  # bad charset etc.
            body = part.get_payload(decode=True).decode("utf-8", "replace") if part.get_payload(decode=True) else ""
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
    direction = "out" if from_addr.lower() == own_address.lower() else "in"
    # drop quoted replies from the snippet so the preview shows the new text
    fresh = re.split(r"\n\s*(On .+wrote:|-----Original Message-----|From: )", body, maxsplit=1)[0]
    return {
        "message_id": mid, "folder": folder, "uid": uid, "direction": direction,
        "thread_key": thread_key(subject), "from_addr": from_addr.lower(), "from_name": from_name,
        "to_addrs": ",".join(a.lower() for a in to), "cc_addrs": ",".join(a.lower() for a in cc),
        "subject": subject, "sent_at": sent.isoformat(timespec="seconds"),
        "snippet": re.sub(r"\s+", " ", fresh)[:240], "body_text": body,
        "word_count": len(fresh.split()),
    }


def store(e: dict) -> bool:
    cid, mid = matching.match(matching.counterparties(e["direction"], e["from_addr"], e["to_addrs"], e["cc_addrs"]))
    e = {**e, "client_id": cid, "matter_id": mid}
    cols = ",".join(e)
    rowid = db.execute(
        f"INSERT OR IGNORE INTO emails ({cols}) VALUES ({','.join('?' * len(e))})", tuple(e.values()))
    return bool(rowid)  # fresh connection: lastrowid is 0 when the insert was ignored


def _sync_folder(M: imaplib.IMAP4_SSL, folder: str, c: dict) -> int:
    typ, _ = M.select(f'"{folder}"', readonly=True)
    if typ != "OK":
        log.warning("cannot select %s", folder)
        return 0
    uv = int(re.search(rb"UIDVALIDITY (\d+)", M.status(f'"{folder}"', "(UIDVALIDITY)")[1][0]).group(1))
    state = db.query("SELECT * FROM imap_state WHERE folder=?", (folder,), one=True)
    if state and state["uidvalidity"] == uv:
        typ, data = M.uid("SEARCH", None, f"UID {state['last_uid'] + 1}:*")
    else:
        since = (dt.date.today() - dt.timedelta(days=c["since_days"])).strftime("%d-%b-%Y")
        typ, data = M.uid("SEARCH", None, f"SINCE {since}")
    uids = [int(u) for u in (data[0] or b"").split()]
    if state and state["uidvalidity"] == uv:
        uids = [u for u in uids if u > state["last_uid"]]  # "N:*" always returns the newest message
    n, last = 0, (state["last_uid"] if state and state["uidvalidity"] == uv else 0)
    for i in range(0, len(uids), 25):
        batch = uids[i:i + 25]
        typ, resp = M.uid("FETCH", ",".join(map(str, batch)), "(UID BODY.PEEK[])")
        for item in resp:
            if not isinstance(item, tuple):
                continue
            uid = int(re.search(rb"UID (\d+)", item[0]).group(1))
            n += store(parse_message(item[1], folder, uid, c["user"]))
            last = max(last, uid)
    db.execute("INSERT INTO imap_state(folder,uidvalidity,last_uid) VALUES(?,?,?) "
               "ON CONFLICT(folder) DO UPDATE SET uidvalidity=excluded.uidvalidity, last_uid=excluded.last_uid",
               (folder, uv, last))
    return n


def sync_once() -> int:
    c = _cfg()
    if not c["host"]:
        raise RuntimeError("IMAP_HOST is not set")
    with _lock:
        total = 0
        try:
            M = imaplib.IMAP4_SSL(c["host"], c["port"])
            M.login(c["user"], c["password"])
            try:
                for f in c["folders"]:
                    total += _sync_folder(M, f, c)
            finally:
                try:
                    M.logout()
                except Exception:
                    pass
            status.update(last_error=None)
        except Exception as ex:
            status.update(last_error=str(ex))
            log.exception("IMAP sync failed")
            raise
        finally:
            status.update(last_run=dt.datetime.now().isoformat(timespec="seconds"))
            status["imported"] += total
        log.info("imported %d messages", total)
        return total


def start_background() -> None:
    c = _cfg()
    if not c["host"]:
        log.warning("IMAP_HOST not set; poller disabled")
        return

    def loop():
        while True:
            try:
                sync_once()
            except Exception:
                pass
            time.sleep(c["interval"])

    threading.Thread(target=loop, daemon=True, name="imap-poller").start()
