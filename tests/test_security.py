import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import os, sys, tempfile, json, subprocess, sqlite3, time, io
DB = tempfile.mktemp(suffix=".db")
os.environ.update(DB_PATH=DB, APP_PASSWORD="correct horse battery staple", SECRET_KEY="k" * 64, COOKIE_SECURE="1",
                  DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1", DISABLE_WEBHOOK_WORKER="1", IMAP_USER="jane@smithlaw.com")
os.environ.pop("DATA_KEY", None); os.environ.pop("DATA_KEY_FILE", None)
sys.path.insert(0, ROOT)

# 1. refuses to start without a password
r = subprocess.run([sys.executable, "-I", "-c", f"import sys;sys.path.insert(0,{ROOT!r});from fastapi.testclient import TestClient;"
                    "from app.main import app\nwith TestClient(app): pass"], env={**os.environ, "APP_PASSWORD": "", "DB_PATH": tempfile.mktemp()},
                   capture_output=True, text=True)
assert r.returncode != 0 and "APP_PASSWORD is required" in r.stderr, r.stderr[-400:]
print("1 refuses to start without password ✓")

from fastapi.testclient import TestClient
from app.main import app
from app import db, imap_sync, audit, retention, security, crypto, services


def _bill(c, body):
    """Draft, then issue, as the invoice screen does."""
    r = c.post("/api/invoices", json=body)
    if r.status_code == 200:
        assert c.post(f"/api/invoices/{r.json()['id']}/issue", json={}).status_code == 200
    return r

_STORE = lambda e, uid=1: imap_sync.store(e, uid)

def login(c):
    assert c.post("/api/login", json={"password": "correct horse battery staple"}).status_code == 200

with TestClient(app, base_url="https://briefhour.test") as c:
    # 3. lockout
    for i in range(5):
        assert c.post("/api/login", json={"password": "nope"}).status_code == 401
    r = c.post("/api/login", json={"password": "correct horse battery staple"}); assert r.status_code == 429, r.text
    security.clear_fails("testclient"); db.execute("UPDATE users SET failed_logins=0, locked_until=NULL")
    login(c)
    print("3 lockout after 5 failures ✓")

    # 2. encryption at rest
    raw = (b"From: Bob <bob@acme.com>\nTo: jane@smithlaw.com\nSubject: Merger\nDate: Tue, 15 Dec 2026 10:00:00 -0500\n"
           b"Message-ID: <x1@acme>\n\nTOP SECRET settlement figure 4.2M\n")
    _STORE(imap_sync.parse_message(raw, "INBOX", 1, "jane@smithlaw.com", "inbox"))
    db.execute("PRAGMA wal_checkpoint(FULL)")
    blob = open(DB, "rb").read() + (open(DB + "-wal", "rb").read() if os.path.exists(DB + "-wal") else b"")
    assert b"settlement figure" not in blob, "plaintext body on disk"
    eid = c.get("/api/emails").json()[0]["id"]
    assert "settlement figure 4.2M" in c.get(f"/api/emails/{eid}").json()["body_text"]
    w = c.post("/api/webhooks", json={"url": "https://hooks.example.com/x", "events": ["*"]}).json()
    assert db.query("SELECT secret FROM webhooks", one=True)["secret"].startswith("enc:v1:")
    db.set_setting("ms_refresh_token", crypto.enc("rt-secret"))
    assert "rt-secret" not in db.get_setting("ms_refresh_token")
    assert os.path.exists(os.path.join(os.path.dirname(DB), "keys", "data.key"))
    assert oct(os.stat(os.path.join(os.path.dirname(DB), "keys", "data.key")).st_mode)[-3:] == "600"
    print("2 email bodies, webhook secrets, tokens encrypted at rest ✓")

    # 7. headers
    r = c.get("/api/status")
    for h in ("content-security-policy", "x-frame-options", "x-content-type-options", "referrer-policy", "strict-transport-security"):
        assert h in r.headers, h
    assert r.headers["cache-control"] == "no-store" and "script-src 'self';" in r.headers["content-security-policy"]
    assert "cdn.jsdelivr.net" in c.get("/api/v1/docs").headers["content-security-policy"]
    assert "unsafe-inline" not in c.get("/").headers["content-security-policy"].split("script-src")[1].split(";")[0]
    print("7 security headers + CSP + no-store ✓")

    # 8. origin check
    assert c.post("/api/clients", json={"name": "X"}, headers={"Origin": "https://evil.example"}).status_code == 403
    assert c.post("/api/clients", json={"name": "Acme"}, headers={"Origin": "https://briefhour.test"}).status_code == 200
    print("8 cross-site writes blocked ✓")

    # 10. invoices immutable, soft void
    cid = db.query("SELECT id FROM clients WHERE name='Acme'", one=True)["id"]
    t1 = c.post("/api/entries", json={"client_id": cid, "tenths": 5, "work_date": "2026-12-10", "narrative": "Draft merger agreement.", "email_id": eid}).json()["id"]
    inv = _bill(c, {"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    c.delete(f"/api/invoices/{inv}?reason=wrong rate")
    il = c.get("/api/invoices").json(); assert il[0]["status"] == "void" and il[0]["void_reason"] == "wrong rate"
    c.put(f"/api/entries/{t1}", json={"client_id": cid, "tenths": 5, "work_date": "2026-12-10", "narrative": "Revise merger agreement."})
    old = c.get(f"/invoices/{inv}.html").text
    assert "Draft merger agreement." in old and "VOID" in old and "Revise" not in old
    inv2 = _bill(c, {"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    nums = [i["number"] for i in c.get("/api/invoices").json()]; assert len(set(nums)) == 2, nums
    assert c.delete(f"/api/invoices/{inv}").status_code == 409  # already void
    print("10 bills kept exactly as issued; void keeps record; numbers never reused ✓")

    # 11. legal hold
    t2 = c.post("/api/entries", json={"client_id": cid, "tenths": 2, "work_date": "2026-12-12", "narrative": "Call."}).json()["id"]
    assert c.post("/api/legal-hold", json={"entity": "client", "id": cid, "on": True}).status_code == 400  # reason required
    assert c.post("/api/legal-hold", json={"entity": "client", "id": cid, "on": True, "reason": "Litigation hold letter 12/1"}).status_code == 200
    assert c.delete(f"/api/entries/{t2}").status_code == 409
    assert c.post(f"/api/privacy/erase-client/{cid}?dry_run=false").status_code == 409
    db.execute("UPDATE emails SET sent_at='2020-01-01T00:00:00+00:00', status='logged'")
    assert retention.run(dry_run=True)["actions"][0]["count"] == 0  # held → not purged
    c.post("/api/legal-hold", json={"entity": "client", "id": cid, "on": False})
    print("11 legal hold blocks deletion, purge and erasure ✓")

    # 12. retention
    for i, (st, days) in enumerate([("ignored", 400), ("new", 400), ("new", 5)]):
        m = (f"From: n{i}@news.com\nTo: jane@smithlaw.com\nSubject: S{i}\nDate: Tue, 15 Dec 2026 10:00:00 -0500\n"
             f"Message-ID: <r{i}@n>\n\nbody {i}\n").encode()
        _STORE(imap_sync.parse_message(m, "INBOX", 10 + i, "jane@smithlaw.com", "inbox"))
        db.execute("UPDATE emails SET status=?, sent_at=datetime('now', ?) WHERE message_id=?", (st, f"-{days} days", f"<r{i}@n>"))
    db.execute("UPDATE time_entries SET dictation_raw=?, created_at=datetime('now','-60 days') WHERE id=?", (crypto.enc("um so I called"), t2))
    dry = retention.run(dry_run=True); print("   preview:", [(a["what"], a["count"]) for a in dry["actions"] if a["count"]])
    got = {a["what"]: a["count"] for a in retention.run(dry_run=False)["actions"]}
    assert got["email bodies (logged / not billable)"] >= 1 and got["email bodies (never reviewed)"] == 1 and got["not-billable emails (whole record)"] == 1
    assert got["raw dictation transcripts"] == 1
    assert db.query("SELECT body_text FROM emails WHERE id=?", (eid,), one=True)["body_text"] is None
    assert db.query("SELECT COUNT(*) n FROM emails WHERE message_id='<r0@n>'", one=True)["n"] == 0
    assert db.query("SELECT body_text FROM emails WHERE message_id='<r2@n>'", one=True)["body_text"]  # recent kept
    assert c.get(f"/api/emails/{eid}").json()["subject"] == "Merger"  # metadata kept for billing support
    print("12 retention schedule purges bodies/dictation/ignored mail, keeps billing support ✓")

    # 13. billing retention: never automatic, typed confirmation
    old_t = services.create_entry({"client_id": cid, "tenths": 3, "work_date": "2015-03-01", "narrative": "Old work."})["id"]
    el = retention.billing_eligible(); assert el["time_entries"] == 1, el
    assert c.post("/api/retention/destroy-billing", json={"confirm": "yes"}).status_code == 400
    assert c.post("/api/retention/destroy-billing", json={"confirm": el["cutoff"]}).status_code == 200
    assert not db.query("SELECT 1 FROM time_entries WHERE id=?", (old_t,), one=True)
    print("13 expired billing records only destroyed on typed confirmation ✓")

    # 14. erasure
    _STORE(imap_sync.parse_message(b"From: bob@acme.com\nTo: jane@smithlaw.com\nSubject: Personal\nDate: Tue, 15 Dec 2026 10:00:00 -0500\nMessage-ID: <p1@a>\n\nmy medical info\n", "INBOX", 50, "jane@smithlaw.com", "inbox"))
    db.execute("UPDATE emails SET client_id=? WHERE message_id='<p1@a>'", (cid,))
    c.post("/api/rules", json={"pattern": "acme.com", "client_id": cid})
    plan = c.post(f"/api/privacy/erase-client/{cid}?dry_run=true").json(); print("   erase plan:", plan)
    assert plan["kept_invoices"] == 2 and plan["kept_until"].startswith("2033")
    done = c.post(f"/api/privacy/erase-client/{cid}?dry_run=false").json()
    assert not db.query("SELECT 1 FROM emails WHERE message_id='<p1@a>'", one=True)
    assert not db.query("SELECT 1 FROM match_rules WHERE client_id=?", (cid,), one=True)
    assert db.query("SELECT COUNT(*) n FROM invoices WHERE client_id=?", (cid,), one=True)["n"] == 2
    print("14 client erasure removes content, keeps legally required billing ✓")

    # 9. token expiry
    tok = c.post("/api/tokens", json={"name": "t", "scopes": ["read"], "expires_days": 1}).json()
    H = {"Authorization": "Bearer " + tok["token"]}
    assert c.get("/api/v1/clients", headers=H).status_code == 200
    db.execute("UPDATE api_tokens SET expires_at='2020-01-01T00:00:00Z' WHERE id=?", (tok["id"],))
    assert c.get("/api/v1/clients", headers=H).status_code == 401
    assert c.post("/api/tokens", json={"name": "t", "scopes": ["read"], "expires_days": 99999}).status_code == 400
    print("9 API tokens expire ✓")

    # 17. upload limits
    os.environ["MAX_AUDIO_MB"] = "0"
    assert c.post("/api/transcribe", files={"audio": ("a.webm", b"xx", "audio/webm")}).status_code == 413
    assert c.post("/api/transcribe", files={"audio": ("a.exe", b"xx", "application/octet-stream")}).status_code == 400
    os.environ.pop("MAX_AUDIO_MB")
    print("17 upload type/size limits ✓")

    # 15. audit trail
    v = c.get("/api/audit/verify").json(); assert v["ok"] and v["checked"] > 20, v
    acts = {r["action"] for r in db.query("SELECT action FROM audit_log")}
    for a in ("login.failed", "login.locked_out", "login.succeeded", "email.viewed", "invoice.created", "invoice.voided",
              "legal_hold.placed", "retention.run", "retention.billing_destroyed", "privacy.client_erased", "api_token.created", "webhook.created"):
        assert a in acts, a
    actors = {r["actor"] for r in db.query("SELECT actor FROM audit_log")}; assert any(a.startswith("user:jane@") for a in actors) and any(a.startswith("api:t#") for a in actors), actors
    conn = sqlite3.connect(DB)
    for sql in ("UPDATE audit_log SET actor='x' WHERE id=1", "DELETE FROM audit_log WHERE id=1"):
        try:
            conn.execute(sql); raise SystemExit("audit log was modifiable")
        except sqlite3.IntegrityError as ex:
            assert "append-only" in str(ex)
    conn.execute("DROP TRIGGER audit_no_update"); conn.execute("UPDATE audit_log SET action='login.succeeded' WHERE action='login.failed'"); conn.commit(); conn.close()
    v = audit.verify(); assert not v["ok"] and v["reason"] == "row contents changed", v
    chk = {i["key"]: i for i in security.checklist()}; assert chk["audit"]["level"] == "critical" and not chk["data_key"]["ok"]
    print("15 audit trail append-only + tamper detected ✓")

    # 6. sign out everywhere / 5. idle timeout
    assert c.get("/api/status").status_code == 200
    real = security.time.time
    security.time.time = lambda: real() + 31 * 60
    assert c.get("/api/status").status_code == 401
    security.time.time = real
    login(c)
    c2 = TestClient(app, base_url="https://briefhour.test"); login(c2)
    assert c.post("/api/logout-everywhere").status_code == 200
    assert c2.get("/api/status").status_code == 401
    print("5/6 idle timeout + sign out everywhere ✓")

    # 16. encrypted backup
    login(c)
    assert c.post("/api/backup", json={"passphrase": "short"}).status_code == 400
    b = c.post("/api/backup", json={"passphrase": "a long backup passphrase"})
    assert b.status_code == 200 and b.content.startswith(b"P1BK1") and b"Merger" not in b.content
    z = security.open_backup(b.content, "a long backup passphrase"); assert set(z.namelist()) == {"briefhour.db", "data.key", "manifest.json"}
    try:
        security.open_backup(b.content, "wrong passphrase!!"); raise SystemExit("wrong passphrase accepted")
    except ValueError:
        pass
    tmp = tempfile.mkdtemp(); open(tmp + "/x.db", "wb").write(z.read("briefhour.db"))
    assert sqlite3.connect(tmp + "/x.db").execute("SELECT COUNT(*) FROM invoices").fetchone()[0] == 2
    print("16 encrypted backup round-trip ✓")
print("ALL OK")
