"""IMAP folder handling, written against Outlook/Exchange, Microsoft 365, Gmail and Dovecot.

- LIST parsing incl. literals, quoted names, NIL delimiters
- RFC 3501 modified UTF-7 decoding (Outlook folder names with accents, emoji, "&" etc.)
- special-use flags (RFC 6154) plus Outlook's localisable system folder names
- folder-name placeholders: FOLDER_PATTERN="Clients/{client}/{matter}" maps folders to clients/matters
"""
import base64
import datetime as dt
import os
import re

from . import config, db

# ---------- modified UTF-7 ----------

def decode_mutf7(s: str) -> str:
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "&":
            j = s.find("-", i)
            if j == -1:
                out.append(s[i:])
                break
            if j == i + 1:
                out.append("&")
            else:
                b64 = s[i + 1:j].replace(",", "/")
                b64 += "=" * (-len(b64) % 4)
                try:
                    out.append(base64.b64decode(b64).decode("utf-16-be"))
                except Exception:
                    out.append(s[i:j + 1])
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def encode_mutf7(s: str) -> str:
    out, buf = [], []

    def flush():
        if buf:
            b = base64.b64encode("".join(buf).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append("&" + b + "-")
            buf.clear()

    for ch in s:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def quote(name: str) -> str:
    """Quote a raw (already mUTF-7) mailbox name for SELECT/STATUS."""
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


# ---------- LIST parsing ----------

_LIST_RE = re.compile(r'^\((?P<flags>[^)]*)\)\s+(?P<delim>"(?:[^"\\]|\\.)*"|NIL)\s*(?P<name>.*)$', re.I)


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return re.sub(r"\\(.)", r"\1", s[1:-1])
    return s


def parse_list(data) -> list[dict]:
    """Parse imaplib's LIST response (strings, bytes, or (header, literal) tuples)."""
    out = []
    for item in data or []:
        if item is None:
            continue
        literal = None
        if isinstance(item, tuple):
            head, literal = item[0], item[1]
        else:
            head = item
        head = head.decode("utf-8", "replace") if isinstance(head, bytes) else head
        m = _LIST_RE.match(head.strip())
        if not m:
            continue
        flags = [f.lower() for f in m.group("flags").split()]
        delim = None if m.group("delim").upper() == "NIL" else _unquote(m.group("delim"))
        if literal is not None:
            raw = literal.decode("utf-8", "replace") if isinstance(literal, bytes) else literal
        else:
            raw = _unquote(m.group("name"))
        if not raw:
            continue
        path = decode_mutf7(raw)
        if delim and delim != "/":
            path = path.replace(delim, "/")
        out.append({"raw_name": raw, "path": path, "delimiter": delim, "flags": flags,
                     "selectable": "\\noselect" not in flags and "\\nonexistent" not in flags})
    return out


# ---------- classification ----------

_SENT = {"sent", "sent items", "sent messages", "sent mail", "[gmail]/sent mail", "inbox/sent", "inbox/sent items",
         "gesendete elemente", "éléments envoyés", "elementos enviados", "posta inviata", "verzonden items"}
_DRAFTS = {"drafts", "[gmail]/drafts", "inbox/drafts", "entwürfe", "brouillons", "borradores", "bozze", "concepten"}
_JUNK = {"junk", "junk email", "junk e-mail", "spam", "[gmail]/spam", "inbox/junk", "junk-e-mail", "courrier indésirable",
         "correo no deseado", "posta indesiderata", "ongewenste e-mail"}
_TRASH = {"trash", "deleted items", "deleted messages", "[gmail]/trash", "[gmail]/bin", "bin", "inbox/trash",
          "gelöschte elemente", "éléments supprimés", "elementos eliminados", "posta eliminata", "verwijderde items"}
_ARCHIVE = {"archive", "archives", "[gmail]/all mail", "inbox/archive", "archiv"}
# Exchange exposes non-mail stores and housekeeping folders over IMAP; never bill from these.
_SYSTEM_PREFIXES = ("calendar", "contacts", "tasks", "notes", "journal", "outbox", "conversation history",
                    "sync issues", "rss feeds", "rss subscriptions", "scheduled", "snoozed", "clutter",
                    "[gmail]/important", "[gmail]/starred", "[gmail]/chats", "files", "social activity notifications",
                    "yammer root", "externalcontacts", "personmetadata", "quick step settings")


def classify(path: str, flags: list[str]) -> str:
    f = set(flags)
    p = path.strip().lower()
    if p == "inbox":
        return "inbox"
    if "\\sent" in f or p in _SENT:
        return "sent"
    if "\\drafts" in f or p in _DRAFTS:
        return "drafts"
    if "\\junk" in f or p in _JUNK:
        return "junk"
    if "\\trash" in f or p in _TRASH:
        return "trash"
    if "\\all" in f or "\\archive" in f or p in _ARCHIVE:
        return "archive"
    if p.startswith(_SYSTEM_PREFIXES) or "\\flagged" in f or "\\important" in f:
        return "system"
    return "other"


# ---------- folder-name placeholders ----------

_SEP_TRIM = " -_.:|·–—"


def _seg_regex(seg: str) -> str:
    r = re.escape(seg)
    r = r.replace(re.escape("{client}"), r"(?P<client>[^/]+?)")
    r = r.replace(re.escape("{matter}"), r"(?P<matter>[^/]+?)")
    r = r.replace(re.escape("{*}"), r"[^/]+?")
    return r


def compile_patterns(spec: str | None = None) -> list[re.Pattern]:
    """FOLDER_PATTERN may hold several patterns separated by ';'. Each is tried with and without the matter part,
    and with or without a leading Inbox/ (Outlook users often nest client folders under the Inbox)."""
    spec = spec if spec is not None else config.get("FOLDER_PATTERN")
    out = []
    for pat in [p.strip().strip("/") for p in spec.split(";") if p.strip()]:
        if "{client}" not in pat:
            continue
        segs = pat.split("/")
        variants = [segs]
        mi = next((i for i, s in enumerate(segs) if "{matter}" in s), None)
        if mi is not None:
            head = segs[:mi]
            if "{client}" in segs[mi]:  # e.g. "{client} - {matter}" → also accept "{client}"
                head = head + [segs[mi].split("{matter}")[0].rstrip(_SEP_TRIM)]
            if any("{client}" in s for s in head):
                variants.append(head)
        for v in variants:
            body = "/".join(_seg_regex(s) for s in v)
            # deeper subfolders (e.g. .../Correspondence) belong to the same client/matter
            out.append(re.compile(r"^(?:inbox/)?" + body + r"(?:/.*)?$", re.I))
    return out


def match_path(path: str, patterns: list[re.Pattern] | None = None) -> tuple[str | None, str | None]:
    for rx in patterns if patterns is not None else compile_patterns():
        m = rx.match(path)
        if m:
            gd = m.groupdict()
            client = (gd.get("client") or "").strip(_SEP_TRIM) or None
            matter = (gd.get("matter") or "").strip(_SEP_TRIM) or None
            if client:
                return client, matter
    return None, None


def _auto_create() -> bool:
    return config.get("FOLDER_AUTO_CREATE") == "1"


def resolve(client_name: str, matter_name: str | None) -> tuple[int | None, int | None]:
    """Find (or create) the client/matter a folder name refers to. Matches name or code, case-insensitive."""
    c = db.query("SELECT id FROM clients WHERE lower(name)=lower(?) OR lower(code)=lower(?)",
                 (client_name, client_name), one=True)
    if not c:
        if not _auto_create():
            return None, None
        cid = db.execute("INSERT INTO clients(name) VALUES(?)", (client_name,))
    else:
        cid = c["id"]
    mid = None
    if matter_name:
        m = db.query("SELECT id FROM matters WHERE client_id=? AND (lower(name)=lower(?) OR lower(number)=lower(?))",
                     (cid, matter_name, matter_name), one=True)
        if m:
            mid = m["id"]
        elif _auto_create():
            mid = db.execute("INSERT INTO matters(client_id,name) VALUES(?,?)", (cid, matter_name))
    return cid, mid


# ---------- sync decision ----------

def explicit_folders(mode: str | None = None) -> list[str] | None:
    v = (mode if mode is not None else os.environ.get("IMAP_FOLDERS", "auto")).strip()
    if not v or v.lower() == "auto":
        return None
    return [f.strip().lower() for f in v.split(",") if f.strip()]


def should_sync(f: dict, folders_mode: str | None = None) -> bool:
    if not f["selectable"]:
        return False
    if f["sync"] is not None:
        return bool(f["sync"])
    explicit = explicit_folders(folders_mode)
    if explicit is not None:
        return f["path"].lower() in explicit or f["raw_name"].lower() in explicit
    if f["special"] in ("inbox", "sent"):
        return True
    if f["special"] in ("drafts", "junk", "trash", "system", "archive"):
        return False
    return bool(f["client_id"])  # client/matter folders (by pattern or manual mapping)


def refresh(listing: list[dict], user_id: int) -> list[dict]:
    """Upsert one user's folder list and (re)apply placeholder mapping. Returns all of that user's folders."""
    pats = compile_patterns()
    now = dt.datetime.now().isoformat(timespec="seconds")
    for f in listing:
        special = classify(f["path"], f["flags"])
        existing = db.query("SELECT * FROM folders WHERE user_id=? AND raw_name=?", (user_id, f["raw_name"]), one=True)
        cid = mid = None
        src = existing["map_source"] if existing else None
        if src == "manual":
            cid, mid = existing["client_id"], existing["matter_id"]
        elif special == "other":
            cname, mname = match_path(f["path"], pats)
            if cname:
                cid, mid = resolve(cname, mname)
                src = "pattern" if cid else None
            else:
                src = None
        if existing:
            db.execute("UPDATE folders SET path=?, delimiter=?, flags=?, special=?, selectable=?, client_id=?, matter_id=?, "
                       "map_source=?, last_seen=? WHERE id=?",
                       (f["path"], f["delimiter"], " ".join(f["flags"]), special, int(f["selectable"]), cid, mid, src,
                        now, existing["id"]))
        else:
            db.execute("INSERT INTO folders(user_id,raw_name,path,delimiter,flags,special,selectable,client_id,matter_id,"
                       "map_source,last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (user_id, f["raw_name"], f["path"], f["delimiter"], " ".join(f["flags"]), special, int(f["selectable"]),
                        cid, mid, src, now))
    return db.query("SELECT * FROM folders WHERE user_id=? ORDER BY path COLLATE NOCASE", (user_id,))


def remap_stored() -> dict:
    """Re-apply the folder pattern to every folder already known (all users), without contacting any mail server.
    Manual mappings are left alone. Not-yet-billed emails in folders that gained or changed a mapping are re-tagged."""
    pats = compile_patterns()
    changed = retagged = 0
    for f in db.query("SELECT * FROM folders WHERE special='other' AND COALESCE(map_source,'') != 'manual'"):
        cname, mname = match_path(f["path"], pats)
        cid, mid = resolve(cname, mname) if cname else (None, None)
        src = "pattern" if cid else None
        if (cid, mid, src) == (f["client_id"], f["matter_id"], f["map_source"]):
            continue
        db.execute("UPDATE folders SET client_id=?, matter_id=?, map_source=? WHERE id=?", (cid, mid, src, f["id"]))
        changed += 1
        if cid:
            retagged += apply_mapping_to_emails(f["path"], f["user_id"])
    return {"folders": changed, "emails": retagged}


def mapping_for(path: str, user_id: int) -> tuple[int | None, int | None]:
    f = db.query("SELECT client_id, matter_id FROM folders WHERE user_id=? AND path=?", (user_id, path), one=True)
    return (f["client_id"], f["matter_id"]) if f else (None, None)


def apply_mapping_to_emails(folder_path: str, user_id: int) -> int:
    """After a folder's mapping changes, re-tag its not-yet-billed emails."""
    cid, mid = mapping_for(folder_path, user_id)
    if not cid:
        return 0
    conn = db.connect()
    try:
        cur = conn.execute("UPDATE emails SET client_id=?, matter_id=? WHERE user_id=? AND folder=? AND status='new'",
                           (cid, mid, user_id, folder_path))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()
