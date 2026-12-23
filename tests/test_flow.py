import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import os, sys, tempfile
os.environ.update(DB_PATH=tempfile.mktemp(suffix=".db"), APP_PASSWORD="a strong test passphrase", COOKIE_SECURE="0",
                  DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1", IMAP_USER="jane@smithlaw.com", FIRM_DOMAINS="smithlaw.com", DEFAULT_RATE="350",
                  FIRM_ADDRESS="1 Main St\\nTown, NJ")
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient
from app.main import app
from app import imap_sync


def _bill(c, body):
    """Draft, then issue, as the invoice screen does."""
    r = c.post("/api/invoices", json=body)
    if r.status_code == 200:
        assert c.post(f"/api/invoices/{r.json()['id']}/issue", json={}).status_code == 200
    return r

_STORE = lambda e, uid=1: imap_sync.store(e, uid)

RAW_IN = b"""From: Bob Client <bob@acme.com>
To: Jane Smith <jane@smithlaw.com>
Cc: carol@smithlaw.com
Subject: RE: Lease amendment | <draft>
Date: Mon, 14 Dec 2026 10:15:00 -0500
Message-ID: <a1@acme.com>
Content-Type: text/html; charset=utf-8

<p>Hi Jane,<br>Please review the attached <b>amendment</b> &amp; call me.</p><script>alert(1)</script>
<div>On Fri, Dec 11 Jane wrote:</div><div>old text</div>
"""
RAW_OUT = b"""From: Jane Smith <jane@smithlaw.com>
To: opposing@otherfirm.com, bob@acme.com
Subject: Lease amendment | <draft>
Date: Tue, 15 Dec 2026 09:00:00 -0500
Message-ID: <a2@smithlaw.com>
Content-Type: text/plain

""" + b"word " * 400

with TestClient(app) as c:
    assert c.get("/api/emails").status_code == 401
    assert c.post("/api/login", json={"password": "bad"}).status_code == 401
    assert c.post("/api/login", json={"password": "a strong test passphrase"}).status_code == 200

    e1 = imap_sync.parse_message(RAW_IN, "INBOX", 1, "jane@smithlaw.com")
    print("parsed:", e1["direction"], e1["thread_key"], "|", e1["snippet"])
    assert "alert" not in e1["body_text"] and e1["direction"] == "in"
    assert _STORE(e1) is True and _STORE(e1) is False  # dedupe
    e2 = imap_sync.parse_message(RAW_OUT, "Sent", 1, "jane@smithlaw.com")
    assert e2["direction"] == "out"
    _STORE(e2)

    cid = c.post("/api/clients", json={"name": "Acme Corp", "code": "ACME", "rate": 400}).json()["id"]
    mid = c.post("/api/matters", json={"client_id": cid, "name": "Warehouse lease", "number": "2026-017", "rate": 425}).json()["id"]
    r = c.post("/api/rules", json={"pattern": "acme.com", "client_id": cid, "matter_id": mid}).json()
    print("rule:", r); assert r["pattern"] == "@acme.com" and r["retagged"] == 2

    lst = c.get("/api/emails").json()
    assert all(x["client_name"] == "Acme Corp" for x in lst), lst
    d = c.get(f"/api/emails/{lst[0]['id']}").json()
    print("detail:", d["subject"], d["direction"], "suggest", d["suggested_tenths"], d["counterparties"], "thread", len(d["thread"]))

    p = c.post("/api/polish", json={"text": "um reviewed the lease amendment and uh called bob about the rent escalation", "email_id": d["id"]}).json()
    print("polish:", p)

    for em, t in ((lst[0]["id"], 3), (lst[1]["id"], 2)):
        assert c.post("/api/entries", json={"client_id": cid, "matter_id": mid, "email_id": em, "tenths": t,
                       "work_date": "2026-12-15", "narrative": "Review and respond re: lease amendment | draft", "task_code": "L120"}).status_code == 200
    assert c.get("/api/emails?status=new").json() == []
    c.post("/api/entries", json={"client_id": cid, "tenths": 5, "work_date": "2026-12-10", "narrative": "Telephone conference with client re: strategy."})
    ents = c.get("/api/entries?unbilled=true").json()
    print("entries:", [(e["tenths"], e["rate_cents"], e["amount_cents"]) for e in ents])
    assert c.post("/api/entries", json={"client_id": cid, "tenths": 0, "narrative": "x"}).status_code == 400

    inv = _bill(c, {"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    assert _bill(c, {"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).status_code == 400
    assert c.delete(f"/api/entries/{ents[0]['id']}").status_code == 409
    html = c.get(f"/invoices/{inv}.html").text
    assert "Acme Corp" in html and "Warehouse lease" in html
    open("/tmp/briefhour-invoice.html", "w").write(html)
    led = c.get(f"/invoices/{inv}.ledes").text
    print(led)
    lines = led.strip().split("\r\n")
    assert all(len(l[:-2].split("|")) == 24 for l in lines[1:])
    print("invoices:", c.get("/api/invoices").json()[0]["total_cents"])
    csv = c.get("/api/entries.csv").text; print(csv.splitlines()[0])
    c.delete(f"/api/invoices/{inv}")
    assert len(c.get("/api/entries?unbilled=true").json()) == 3
    print("clients:", [(x["name"], x["unbilled_tenths"], x["unbilled_cents"]) for x in c.get("/api/clients").json()])
    assert c.get("/").status_code == 200 and c.get("/static/app.js").status_code == 200
print("ALL OK")
