import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import json, os, sqlite3, subprocess, sys, tempfile, time

DB = tempfile.mktemp(suffix=".db")
os.environ.update(DB_PATH=DB, APP_PASSWORD="first admin passphrase", ADMIN_EMAIL="jane@smithlaw.com", ADMIN_NAME="Jane Smith",
                  SECRET_KEY="k" * 64, COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1",
                  DISABLE_WEBHOOK_WORKER="1", FIRM_DOMAINS="smithlaw.com", DEFAULT_RATE="300", TIMEKEEPER_ID="JS")
for k in ("IMAP_HOST", "IMAP_USER", "ALLOW_NO_PASSWORD"):
    os.environ.pop(k, None)
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient
from app.main import app
from app import accounts, db, imap_sync, security, audit, crypto


def _bill(c, body):
    """Draft, then issue, as the invoice screen does."""
    r = c.post("/api/invoices", json=body)
    if r.status_code == 200:
        assert c.post(f"/api/invoices/{r.json()['id']}/issue", json={}).status_code == 200
    return r


ADMIN_PW = "first admin passphrase"


def client():
    return TestClient(app, base_url="http://briefhour.test")


def login(c, email, pw, code=None):
    r = c.post("/api/login", json={"email": email, "password": pw})
    assert r.status_code == 200, r.text
    if r.json().get("mfa_required"):
        r = c.post("/api/login/mfa", json={"code": code})
        assert r.status_code == 200, r.text
    return r.json()


def reset_ip():
    security._fails.clear()


with client() as admin:
    login(admin, "jane@smithlaw.com", ADMIN_PW)
    me = admin.get("/api/me").json()
    assert me["role"] == "admin" and "admin" in me["perms"] and me["timekeeper_id"] == "JS"
    print("1 first administrator created from the environment ✓")

    # 2. create users
    mk = lambda **b: admin.post("/api/users", json=b).json()
    att = mk(email="bob@smithlaw.com", name="Bob Lee", role="attorney", timekeeper_id="BL", timekeeper_class="AS", rate=400)
    par = mk(email="pat@smithlaw.com", name="Pat Kim", role="paralegal", timekeeper_id="PK", timekeeper_class="PL", rate=150)
    bil = mk(email="bill@smithlaw.com", name="Billie Ray", role="billing")
    assert att["temporary_password"] and att["user"]["must_change_password"]
    assert admin.post("/api/users", json={"email": "bob@smithlaw.com", "name": "x", "role": "attorney"}).status_code == 400
    assert admin.post("/api/users", json={"email": "x@y.com", "name": "x", "role": "god"}).status_code == 400
    A, P, B = att["user"]["id"], par["user"]["id"], bil["user"]["id"]
    print("2 admin creates attorney / paralegal / billing with temporary passwords ✓")

    # 3. forced password change
    bob = client()
    login(bob, "bob@smithlaw.com", att["temporary_password"])
    r = bob.get("/api/entries"); assert r.status_code == 403 and r.json()["code"] == "password_change", r.text
    assert bob.post("/api/me/password", json={"current": att["temporary_password"], "new": "short"}).status_code == 400
    assert bob.post("/api/me/password", json={"current": "wrong", "new": "bob's new long passphrase"}).status_code == 400
    assert bob.post("/api/me/password", json={"current": att["temporary_password"], "new": "bob's new long passphrase"}).status_code == 200
    assert bob.get("/api/entries").status_code == 200
    pat, bill = client(), client()
    for c, u, pw in ((pat, "pat@smithlaw.com", par["temporary_password"]), (bill, "bill@smithlaw.com", bil["temporary_password"])):
        login(c, u, pw)
        assert c.post("/api/me/password", json={"current": pw, "new": f"zebra quartz lamp {len(u)}"}).status_code == 200
    print("3 temporary passwords must be changed before anything else ✓")

    # 4. MFA with replay protection and recovery codes
    st = bob.post("/api/me/mfa/start").json(); assert st["qr"].startswith("data:image/svg+xml") and st["uri"].startswith("otpauth://")
    assert bob.post("/api/me/mfa/confirm", json={"code": "000000"}).status_code == 400
    rc = bob.post("/api/me/mfa/confirm", json={"code": accounts.totp_now(st["secret"])}).json()["recovery_codes"]
    assert len(rc) == 10
    assert db.query("SELECT mfa_secret FROM users WHERE id=?", (A,), one=True)["mfa_secret"].startswith("enc:v1:")
    bob2 = client()
    r = bob2.post("/api/login", json={"email": "bob@smithlaw.com", "password": "bob's new long passphrase"}).json(); assert r == {"mfa_required": True}
    assert bob2.get("/api/entries").status_code == 401  # half-signed-in sessions get nothing
    assert bob2.post("/api/login/mfa", json={"code": "123456"}).status_code == 401
    reset_ip()
    used = accounts.totp_now(st["secret"])
    bob2.post("/api/login", json={"email": "bob@smithlaw.com", "password": "bob's new long passphrase"})
    # the code used at enrollment is already spent (replay) unless the time-step rolled over
    if db.query("SELECT mfa_last_counter c FROM users WHERE id=?", (A,), one=True)["c"] == int(time.time() // 30):
        assert bob2.post("/api/login/mfa", json={"code": used}).status_code == 401
        reset_ip()
        bob2.post("/api/login", json={"email": "bob@smithlaw.com", "password": "bob's new long passphrase"})
    assert bob2.post("/api/login/mfa", json={"code": rc[0]}).status_code == 200
    reset_ip()
    bob3 = client(); bob3.post("/api/login", json={"email": "bob@smithlaw.com", "password": "bob's new long passphrase"})
    assert bob3.post("/api/login/mfa", json={"code": rc[0]}).status_code == 401  # recovery codes are single-use
    reset_ip()
    print("4 TOTP two-factor: enrollment, replay blocked, single-use recovery codes ✓")

    # 5. mailboxes are private
    def mail(uid, mid, subj, body):
        raw = (f"From: Carl Client <carl@acme.com>\nTo: jane@smithlaw.com, bob@smithlaw.com\nSubject: {subj}\n"
               f"Date: Tue, 15 Dec 2026 10:00:00 -0500\nMessage-ID: <{mid}>\n\n{body}\n").encode()
        return imap_sync.store(imap_sync.parse_message(raw, "INBOX", None, "x@smithlaw.com", "inbox"), uid)
    assert mail(1, "same@acme", "Merger", "for both") and mail(A, "same@acme", "Merger", "for both")  # one copy each
    mail(A, "only-bob@acme", "Bob's matter", "privileged to Bob")
    bob_emails = bob.get("/api/emails").json(); jane_emails = admin.get("/api/emails").json()
    assert {e["subject"] for e in bob_emails} == {"Merger", "Bob's matter"} and {e["subject"] for e in jane_emails} == {"Merger"}
    bob_private = [e for e in bob_emails if e["subject"] == "Bob's matter"][0]["id"]
    assert admin.get(f"/api/emails/{bob_private}").status_code == 404  # not even the admin
    assert admin.patch(f"/api/emails/{bob_private}", json={"status": "ignored"}).status_code == 404
    assert pat.get("/api/emails").json() == []
    assert bill.get("/api/emails").status_code == 403  # billing role has no inbox
    print("5 each user sees only their own mailbox; admins can't read others' email ✓")

    # 6. permissions on time
    cid = admin.post("/api/clients", json={"name": "Acme"}).json()["id"]
    assert pat.post("/api/clients", json={"name": "Nope"}).status_code == 403
    t_bob = bob.post("/api/entries", json={"client_id": cid, "tenths": 3, "work_date": "2026-12-10", "narrative": "Review merger agreement.",
                                          "email_id": bob_private}).json()["id"]
    assert bob.post("/api/entries", json={"client_id": cid, "tenths": 1, "narrative": "x", "email_id": jane_emails[0]["id"]}).status_code == 400
    t_pat = pat.post("/api/entries", json={"client_id": cid, "tenths": 5, "work_date": "2026-12-11", "narrative": "Organize closing binder."}).json()["id"]
    assert pat.post("/api/entries", json={"client_id": cid, "tenths": 5, "narrative": "x", "user_id": A}).status_code == 403
    assert [e["id"] for e in pat.get("/api/entries").json()] == [t_pat]
    assert {e["id"] for e in bob.get("/api/entries").json()} == {t_bob, t_pat}  # attorneys see all time
    assert bob.put(f"/api/entries/{t_pat}", json={"client_id": cid, "tenths": 9, "narrative": "x"}).status_code == 403
    assert pat.delete(f"/api/entries/{t_bob}").status_code == 403
    assert bill.put(f"/api/entries/{t_pat}", json={"client_id": cid, "tenths": 6, "narrative": "Organize closing binder."}).status_code == 200
    t_bill = bill.post("/api/entries", json={"client_id": cid, "tenths": 2, "work_date": "2026-12-12", "narrative": "Call with client.",
                                            "user_id": A}).json()["id"]  # billing may enter time for a timekeeper
    assert db.query("SELECT user_id FROM time_entries WHERE id=?", (t_bill,), one=True)["user_id"] == A
    assert pat.get("/api/invoices").status_code == 403 and pat.get("/api/export?format=json").status_code == 403
    assert bob.get("/api/users").status_code == 403 and bob.get("/api/audit").status_code == 403
    assert pat.post("/api/legal-hold", json={"entity": "client", "id": cid, "on": True, "reason": "x"}).status_code == 403
    assert bob.get(f"/api/entries?user_id={P}").json()[0]["id"] == t_pat
    print("6 roles enforced: own time vs everyone's, clients, invoices, exports, admin areas ✓")

    # 7. per-timekeeper rates, invoice and LEDES
    rates = {e["id"]: e["rate_cents"] for e in bill.get("/api/entries").json()}
    assert rates[t_bob] == 40000 and rates[t_pat] == 15000, rates
    inv = _bill(bill, {"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    html = bill.get(f"/invoices/{inv}.html").text
    assert "Timekeeper summary" in html and "Pat Kim" in html and "Bob Lee" in html
    led = bill.get(f"/invoices/{inv}.ledes").text.strip().split("\r\n")[2:]
    tk = sorted({(l.split("|")[17], l.split("|")[21], l.split("|")[22]) for l in led})
    assert tk == [("BL", "Bob Lee", "AS"), ("PK", "Pat Kim", "PL")], tk
    print("7 timekeeper rates, per-line LEDES timekeepers, invoice timekeeper summary ✓")

    # 8. require MFA for everyone
    assert admin.put("/api/security/require-mfa", json={"on": True}).status_code == 409  # admin must have it first
    s2 = admin.post("/api/me/mfa/start").json()
    admin.post("/api/me/mfa/confirm", json={"code": accounts.totp_now(s2["secret"])})
    assert admin.put("/api/security/require-mfa", json={"on": True}).status_code == 200
    r = pat.get("/api/entries"); assert r.status_code == 403 and r.json()["code"] == "mfa_enroll"
    assert pat.get("/api/me").status_code == 200
    admin.put("/api/security/require-mfa", json={"on": False})
    print("8 'require two-factor' forces enrollment before anything else ✓")

    # 9/10. last admin, deactivation, lockout
    assert admin.patch("/api/users/1", json={"role": "attorney"}).status_code == 409
    assert admin.patch(f"/api/users/{P}", json={"active": False}).status_code == 200
    assert pat.get("/api/me").status_code == 401
    r = client().post("/api/login", json={"email": "pat@smithlaw.com", "password": "zebra quartz lamp 16"}); assert r.status_code == 401
    admin.patch(f"/api/users/{P}", json={"active": True})
    reset_ip()
    for i in range(5):
        client().post("/api/login", json={"email": "bill@smithlaw.com", "password": "nope nope nope"})
        reset_ip()
    r = client().post("/api/login", json={"email": "bill@smithlaw.com", "password": "zebra quartz lamp 17"})
    assert r.status_code == 429 and "locked" in r.text
    assert admin.post(f"/api/users/{B}/unlock").status_code == 200
    reset_ip()
    login(client(), "bill@smithlaw.com", "zebra quartz lamp 17")
    tmp = admin.post(f"/api/users/{B}/reset-password").json()["temporary_password"]
    assert bill.get("/api/me").status_code == 401  # reset signs them out
    assert admin.post(f"/api/users/{A}/reset-mfa").status_code == 200 and not accounts.get(A)["mfa_enabled"]
    print("9/10 last-admin guard, deactivation ends sessions, per-account lockout, resets ✓")

    # 11. API: token owner is default timekeeper; can name others; emails only own mailbox
    tok = admin.post("/api/tokens", json={"name": "Practice mgmt", "scopes": ["read", "write", "emails"]}).json()
    H = {"Authorization": "Bearer " + tok["token"]}
    api = client()
    tks = api.get("/api/v1/timekeepers", headers=H).json()["data"]; assert {t["timekeeper_id"] for t in tks} >= {"JS", "BL", "PK"}
    e1 = api.post("/api/v1/time-entries", headers=H, json={"client_id": cid, "minutes": 12, "narrative": "Phone call."}).json()
    assert e1["user_id"] == 1 and e1["timekeeper"]["id"] == "JS"
    pk_uid = [t["uid"] for t in tks if t["timekeeper_id"] == "PK"][0]
    e2 = api.post("/api/v1/time-entries", headers=H, json={"client_id": cid, "minutes": 30, "narrative": "Filing.", "user_uid": pk_uid}).json()
    assert e2["timekeeper"]["name"] == "Pat Kim" and e2["rate"] == "150.00"
    em = api.get("/api/v1/emails", headers=H).json()["data"]; assert {x["subject"] for x in em} == {"Merger"}
    assert api.get(f"/api/v1/time-entries?user_id={P}", headers=H).json()["data"][0]["timekeeper"]["id"] == "PK"
    print("11 API: timekeepers, token-owner default, explicit timekeeper, email scope limited to own mailbox ✓")

    # 12. audit attributes actions to people
    acts = db.query("SELECT actor, action FROM audit_log")
    assert ("user:bob@smithlaw.com", "time_entry.created") in {(a["actor"], a["action"]) for a in acts}
    assert ("user:jane@smithlaw.com", "user.created") in {(a["actor"], a["action"]) for a in acts}
    assert any(a["action"] == "access.denied" and a["actor"] == "user:pat@smithlaw.com" for a in acts)
    assert audit.verify()["ok"]
    print("12 audit trail names the person behind every action ✓")

# 13. upgrade from the 0.1.0 release (single password, no encryption, one mailbox) keeps data and login
old = tempfile.mkdtemp()
subprocess.run(f"git -C {ROOT} archive v0.1.0 | tar -x -C {old}", shell=True, check=True)
odb = tempfile.mktemp(suffix=".db")
script = f"""
import sys, os
sys.path.insert(0, {old!r})
os.environ.update(DB_PATH={odb!r}, APP_PASSWORD="old single passphrase", IMAP_HOST="imap.example.com", IMAP_USER="solo@firm.com",
                  IMAP_PASSWORD="app-pass", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1", DISABLE_WEBHOOK_WORKER="1", COOKIE_SECURE="0")
from fastapi.testclient import TestClient
from app.main import app
from app import imap_sync, db
with TestClient(app) as c:
    raw = b"From: a@client.com\\nTo: solo@firm.com\\nSubject: Old mail\\nDate: Tue, 15 Dec 2026 10:00:00 -0500\\nMessage-ID: <old1@c>\\n\\nold body\\n"
    imap_sync.store(imap_sync.parse_message(raw, "INBOX", 1, "solo@firm.com"))
    c.post("/api/login", json={{"password": "old single passphrase"}})
    cid = c.post("/api/clients", json={{"name": "OldCo"}}).json()["id"]
    eid = db.query("SELECT id FROM emails", one=True)["id"]
    c.post("/api/entries", json={{"client_id": cid, "tenths": 2, "narrative": "Old work.", "email_id": eid}})
    db.execute("INSERT INTO imap_state(folder,uidvalidity,last_uid) VALUES('INBOX',7,1)")
print("old ok")
"""
r = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True)
assert "old ok" in r.stdout, r.stderr[-1500:]
env = {**os.environ, "DB_PATH": odb, "APP_PASSWORD": "old single passphrase", "IMAP_HOST": "imap.example.com",
       "IMAP_USER": "solo@firm.com", "IMAP_PASSWORD": "app-pass"}
env.pop("ADMIN_EMAIL"); env.pop("ADMIN_NAME")
up = f"""
import sys, os
sys.path.insert(0, {ROOT!r})
from fastapi.testclient import TestClient
from app.main import app
from app import db, crypto
with TestClient(app, base_url="http://briefhour.test") as c:
    r = c.post("/api/login", json={{"password": "old single passphrase"}})   # email optional for the single migrated user
    assert r.status_code == 200, r.text
    me = c.get("/api/me").json(); assert me["email"] == "solo@firm.com" and me["role"] == "admin", me
    em = c.get("/api/emails?status=all").json(); assert [e["subject"] for e in em] == ["Old mail"], em
    ent = c.get("/api/entries").json(); assert ent[0]["user_name"] and ent[0]["narrative"] == "Old work.", ent
    mb = db.query("SELECT * FROM mailboxes", one=True)
    assert mb["username"] == "solo@firm.com" and crypto.dec(mb["password_enc"]) == "app-pass"
    assert db.query("SELECT mailbox_id FROM imap_state", one=True)["mailbox_id"] == mb["id"]
    fk = db.connect().execute("PRAGMA foreign_key_check").fetchall(); assert not fk, fk
print("upgrade ok")
"""
r = subprocess.run([sys.executable, "-I", "-c", up], capture_output=True, text=True, env=env)
assert "upgrade ok" in r.stdout, (r.stdout[-500:], r.stderr[-2500:])
print("13 upgrade from 0.1.0 keeps mail, time, mailbox settings and the old password ✓")
print("ALL OK")
