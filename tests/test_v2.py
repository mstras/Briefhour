import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import os, sys, tempfile, json, threading, re
from http.server import BaseHTTPRequestHandler, HTTPServer
os.environ.update(DB_PATH=tempfile.mktemp(suffix=".db"), APP_PASSWORD="", ALLOW_NO_PASSWORD="1", COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1",
                  IMAP_HOST="imap.test", IMAP_USER="jane@smithlaw.com", FIRM_DOMAINS="smithlaw.com",
                  FOLDER_PATTERN="Clients/{client}/{matter}; Matters/{client} - {matter}")
sys.path.insert(0, ROOT)
from app import folders as F

# ---------- 1. LIST parsing: Exchange / M365 style + Dovecot + literal ----------
EXCH = [
    b'(\\Marked \\HasChildren) "/" INBOX',
    b'(\\HasNoChildren \\Sent) "/" "Sent Items"',
    b'(\\HasNoChildren \\Drafts) "/" Drafts',
    b'(\\HasNoChildren \\Trash) "/" "Deleted Items"',
    b'(\\HasNoChildren \\Junk) "/" "Junk Email"',
    b'(\\HasNoChildren) "/" Archive',
    b'(\\HasChildren) "/" Calendar',
    b'(\\HasNoChildren) "/" "Calendar/Birthdays"',
    b'(\\HasNoChildren) "/" "Conversation History"',
    b'(\\HasNoChildren) "/" Outbox',
    b'(\\HasChildren) "/" Clients',
    b'(\\HasChildren) "/" "Clients/Acme Logistics"',
    b'(\\HasNoChildren) "/" "Clients/Acme Logistics/Warehouse lease"',
    b'(\\HasNoChildren) "/" "Clients/Acme Logistics/Warehouse lease/Correspondence"',
    b'(\\HasNoChildren) "/" "Clients/M&APw-ller GmbH"',
    (b'(\\HasNoChildren) "/" {31}', b'Clients/Rivera "Family" Trust'),
    b'(\\HasNoChildren) "/" "INBOX/Clients/Okafor &- Co/Estate"',
    b'(\\HasNoChildren) "/" "Matters/Delta Corp - Merger"',
    b'(\\Noselect \\HasChildren) "/" "Shared"',
    b'(\\HasNoChildren) "/" Newsletters',
]
lst = F.parse_list(EXCH)
paths = [f["path"] for f in lst]
print(paths)
assert "Clients/Müller GmbH" in paths and 'Clients/Rivera "Family" Trust' in paths and "INBOX/Clients/Okafor & Co/Estate" in paths
assert F.encode_mutf7("Clients/Müller GmbH") == "Clients/M&APw-ller GmbH" and F.encode_mutf7("A & B") == "A &- B"
assert F.decode_mutf7("&ZeVnLIqe-") == "日本語"
assert F.quote('Clients/Rivera "Family" Trust') == '"Clients/Rivera \\"Family\\" Trust"'
dov = F.parse_list([b'(\\HasNoChildren) "." INBOX.Clients.Beta Inc.Lease', b'(\\HasNoChildren) NIL Single'])
assert dov[0]["path"] == "INBOX/Clients/Beta Inc/Lease" and dov[1]["delimiter"] is None, dov
cls = {f["path"]: F.classify(f["path"], f["flags"]) for f in lst}
print(cls)
assert cls["INBOX"] == "inbox" and cls["Sent Items"] == "sent" and cls["Deleted Items"] == "trash" and cls["Junk Email"] == "junk"
assert cls["Calendar/Birthdays"] == "system" and cls["Conversation History"] == "system" and cls["Outbox"] == "system" and cls["Archive"] == "archive"
assert F.classify("Gesendete Elemente", []) == "sent"

# ---------- 2. placeholders ----------
pats = F.compile_patterns()
for p, want in [("Clients/Acme Logistics/Warehouse lease", ("Acme Logistics", "Warehouse lease")),
                ("Clients/Acme Logistics", ("Acme Logistics", None)),
                ("Clients/Acme Logistics/Warehouse lease/Correspondence", ("Acme Logistics", "Warehouse lease")),
                ("INBOX/Clients/Okafor & Co/Estate", ("Okafor & Co", "Estate")),
                ("Matters/Delta Corp - Merger", ("Delta Corp", "Merger")),
                ("Matters/Delta Corp", ("Delta Corp", None)),
                ("Clients", (None, None)), ("Newsletters", (None, None))]:
    got = F.match_path(p, pats); assert got == want, (p, got)
print("patterns ok")

# ---------- 3. full sync against a fake IMAP server ----------
from fastapi.testclient import TestClient
from app.main import app
from app import imap_sync, db

def msg(mid, frm, to, subj, body, date="Tue, 15 Dec 2026 10:00:00 -0500"):
    return f"From: {frm}\r\nTo: {to}\r\nSubject: {subj}\r\nDate: {date}\r\nMessage-ID: <{mid}>\r\nContent-Type: text/plain\r\n\r\n{body}\r\n".encode()

BOXES = {
    "INBOX": {1: msg("a1", "Bob Chen <bob@acmelogistics.com>", "jane@smithlaw.com", "Lease redlines", "Please review sections 4.2 and 11.\r\n\r\nFrom: Jane\r\nSent: Monday\r\nold"),
              2: msg("n1", "News <news@lawjournal.com>", "jane@smithlaw.com", "This week", "Stories")},
    "Sent Items": {7: msg("s1", "Jane Smith <jane@smithlaw.com>", "maria@gmail.com", "RE: Distribution", "Maria, the trust allows it. " * 30)},
    "Clients/Acme Logistics/Warehouse lease": {3: msg("c1", "Landlord <ll@realty.com>", "jane@smithlaw.com", "Counter", "Our counterproposal attached.")},
    "Clients/M&APw-ller GmbH": {4: msg("m1", "Hans <hans@mueller.de>", "jane@smithlaw.com", "Vertrag", "Bitte prüfen.")},
    "Junk Email": {9: msg("j1", "x@spam.com", "jane@smithlaw.com", "win", "spam")},
    "Calendar": {1: msg("cal", "x@y.com", "jane@smithlaw.com", "meeting", "cal")},
}
class FakeIMAP:
    def __init__(self): self.sel = None; self.readonly = None; self.untagged = {}
    def list(self, ref, pat): return "OK", EXCH
    def select(self, name, readonly=False):
        raw = re.sub(r'\\(.)', r'\1', name[1:-1]); self.readonly = readonly
        if raw not in BOXES: return "NO", [b"no"]
        self.sel = raw; self.untagged = {"UIDVALIDITY": [b"42"]}; return "OK", [str(len(BOXES[raw])).encode()]
    def response(self, k): return k, self.untagged.get(k, [None])
    def uid(self, cmd, *args):
        assert self.readonly, "must EXAMINE read-only"
        box = BOXES[self.sel]
        if cmd == "SEARCH":
            q = " ".join(a for a in args if a)
            m = re.match(r"UID (\d+):\*", q)
            uids = [u for u in box if (u >= int(m.group(1)) if m else True)] or ([max(box)] if m else [])
            return "OK", [" ".join(map(str, uids)).encode()]
        if cmd == "FETCH":
            assert "PEEK" in args[1], "must not set \\Seen"
            return "OK", [(f"{u} (UID {u} BODY[] {{{len(box[u])}}}".encode(), box[u]) for u in map(int, args[0].split(","))] + [b")"]
    def logout(self): pass
imap_sync.connect = lambda mb: FakeIMAP()

with TestClient(app) as c:
    n = imap_sync.sync_user(1)
    print("imported", n, imap_sync.mailbox_status(imap_sync.mailbox_for(1)))
    assert n == 5, n  # INBOX 2 + Sent 1 + 2 client folders; Junk & Calendar skipped
    fl = {f["path"]: f for f in c.get("/api/folders").json()}
    assert fl["Clients/Acme Logistics/Warehouse lease"]["client_name"] == "Acme Logistics" and fl["Clients/Acme Logistics/Warehouse lease"]["matter_name"] == "Warehouse lease"
    assert fl["Clients/Müller GmbH"]["client_name"] == "Müller GmbH"
    assert not fl["Junk Email"]["syncing"] and not fl["Calendar"]["syncing"] and fl["Sent Items"]["syncing"] and fl["INBOX"]["syncing"]
    assert fl["Shared"]["selectable"] == 0
    em = {e["subject"]: e for e in c.get("/api/emails?status=all").json()}
    assert em["Counter"]["client_name"] == "Acme Logistics" and em["Counter"]["matter_name"] == "Warehouse lease"
    assert em["RE: Distribution"]["direction"] == "out" and em["Lease redlines"]["client_name"] is None
    print("snippet:", em["Lease redlines"]["snippet"])
    assert "old" not in em["Lease redlines"]["snippet"]
    assert len(c.get("/api/emails?status=all&folder=Sent%20Items").json()) == 1
    # incremental: nothing new
    assert imap_sync.sync_user(1) == 0
    # attorney files the Inbox email into the client folder in Outlook -> re-tagged, no duplicate
    BOXES["Clients/Acme Logistics/Warehouse lease"][5] = BOXES["INBOX"].pop(1)
    assert imap_sync.sync_user(1) == 0
    e = [x for x in c.get("/api/emails?status=all").json() if x["subject"] == "Lease redlines"][0]
    assert e["folder"] == "Clients/Acme Logistics/Warehouse lease" and e["matter_name"] == "Warehouse lease", e
    # manual mapping of a non-pattern folder + toggle sync
    nid = fl["Newsletters"]["id"]
    rv = c.post("/api/clients", json={"name": "Rivera Family Trust"}).json()["id"]
    r = c.patch(f"/api/folders/{nid}", json={"client_id": rv, "sync": True}).json(); print("manual map:", r)
    f2 = {f["path"]: f for f in c.get("/api/folders").json()}["Newsletters"]
    assert f2["map_source"] == "manual" and f2["syncing"] and f2["client_name"] == "Rivera Family Trust"
    imap_sync.sync_user(1)
    f3 = {f["path"]: f for f in c.get("/api/folders").json()}["Newsletters"]
    assert f3["map_source"] == "manual" and f3["client_id"] == rv  # refresh keeps manual mapping
    assert c.patch(f"/api/folders/{fl['Junk Email']['id']}", json={"sync": True}).status_code == 200
    print("folders ok")

    # ---------- 4. AI guardrails + features against a fake OpenAI-compatible server ----------
    assert c.post(f"/api/ai/suggest/{e['id']}").status_code == 403  # disabled by default
    seen = []
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), body))
            sysmsg = body["messages"][0]["content"]
            if "pre-bill review" in sysmsg:
                ids = [int(x) for x in re.findall(r"\[(\d+)\]", body["messages"][1]["content"])]
                out = {"summary": "1 vague entry", "items": [{"id": ids[0], "issue": "vague", "note": "Says nothing", "suggested_narrative": "Review landlord counterproposal re: lease."}, {"id": 9999, "issue": "vague", "note": "bogus"}]}
            elif "dictated note" in sysmsg:
                out = {"narrative": "Telephone conference with client re: lease.", "tenths": 3}
            else:
                out = {"billable": True, "reason": "Client lease work", "client_id": 1, "matter_id": 1, "tenths": 2,
                       "narrative": "Review landlord redlines re: sections 4.2 and 11.", "task_code": "l120", "activity_code": "A104",
                       "summary": "Client asks for review of redlines."}
            data = json.dumps({"choices": [{"message": {"content": json.dumps(out)}}]}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
    srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    os.environ.update(AI_PROVIDER="openai_compatible", AI_BASE_URL=f"http://127.0.0.1:{srv.server_port}/v1", AI_MODEL="test-model", AI_API_KEY="sk-test")
    r = c.post(f"/api/ai/suggest/{e['id']}"); assert r.status_code == 403 and "AI_POLICY_ACK" in r.json()["detail"], r.text
    os.environ["AI_POLICY_ACK"] = "no-training-confirmed"
    st = c.get("/api/status").json()["ai"]; print("ai status:", st); assert st["enabled"] and st["redact"]
    from app import crypto
    raw_body = db.query("SELECT body_text FROM emails WHERE id=?", (e["id"],), one=True)["body_text"]
    assert raw_body.startswith("enc:v1:")  # stored encrypted
    db.execute("UPDATE emails SET body_text=? WHERE id=?", (crypto.enc(crypto.dec(raw_body) + " Call me at 973-555-1212 or bob.chen@acmelogistics.com acct 1234567890123"), e["id"]))
    s = c.post(f"/api/ai/suggest/{e['id']}").json(); print("suggest:", s)
    assert s["client_id"] == 1 and s["matter_id"] == 1 and s["task_code"] == "L120" and s["tenths"] == 2
    sent_text = json.dumps(seen[-1][2])
    assert "973-555-1212" not in sent_text and "bob.chen@acmelogistics.com" not in sent_text and "1234567890123" not in sent_text, sent_text[:500]
    assert seen[-1][1] == "Bearer sk-test" and seen[-1][2]["response_format"]["type"] == "json_object"
    p = c.post("/api/polish", json={"text": "um call with bob about the lease point three", "email_id": e["id"]}).json(); print("polish:", p)
    assert p["tenths"] == 3 and p["ai"]
    c.post("/api/entries", json={"client_id": 1, "matter_id": 1, "tenths": 2, "work_date": "2026-12-15", "narrative": "Attention to file."})
    rv_ = c.post("/api/ai/review", json={"client_id": 1}).json(); print("review:", rv_)
    assert len(rv_["items"]) == 1 and rv_["items"][0]["issue"] == "vague"
    st = c.get("/api/settings").json(); assert st["ai"]["calls_30d"] == 3, st["ai"]
    log = db.query("SELECT * FROM ai_log"); assert all("lease" not in json.dumps(l).lower() for l in log)  # no content logged
    os.environ["AI_PROVIDER"] = ""; os.environ.pop("OLLAMA_URL", None)
    p = c.post("/api/polish", json={"text": "um reviewed the redlines, about 20 minutes"}).json(); print("basic polish:", p)
    assert p["tenths"] == 4 and not p["ai"]
    assert c.get("/api/settings").status_code == 200 and c.get("/api/oauth/ms/status").json()["enabled"] is False
print("ALL OK")
