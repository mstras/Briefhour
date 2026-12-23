"""Mail setup in the app: firm-wide Microsoft / Google sign-in and mail rules, admin only, validated,
secrets encrypted and never returned, app values over .env over defaults, folder pattern re-applied at once."""
import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import json, os, sys, tempfile

DB = tempfile.mktemp(suffix=".db")
os.environ.update(DB_PATH=DB, APP_PASSWORD="first admin passphrase", ADMIN_EMAIL="jane@smithlaw.com", ADMIN_NAME="Jane Smith",
                  SECRET_KEY="k" * 64, COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1",
                  DISABLE_WEBHOOK_WORKER="1", FIRM_DOMAINS="smithlaw.com", GOOGLE_CLIENT_SECRET="env-secret")
for k in ("IMAP_HOST", "IMAP_USER", "ALLOW_NO_PASSWORD", "MS_CLIENT_ID", "MS_TENANT", "GOOGLE_CLIENT_ID",
          "GOOGLE_CLIENT_SECRET_FILE", "PUBLIC_URL", "FOLDER_PATTERN", "FOLDER_AUTO_CREATE", "IMAP_POLL_SECONDS", "OWN_ADDRESSES"):
    os.environ.pop(k, None)
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient
from app.main import app
from app import config, crypto, db, folders, google_oauth, imap_sync, matching, ms_oauth

MS_ID = "1b2c3d4e-0000-1111-2222-333344445555"
G_ID = "1234-abc.apps.googleusercontent.com"


def client():
    return TestClient(app, base_url="http://briefhour.test")


def login(c, email, pw):
    r = c.post("/api/login", json={"email": email, "password": pw}); assert r.status_code == 200, r.text


def field(d, key):
    return next(f for f in d["fields"] if f["key"] == key)


def put(c, values=None, clear=None):
    return c.put("/api/admin/mail-setup", json={"values": values or {}, "clear": clear or []})


with client() as jane:
    login(jane, "jane@smithlaw.com", "first admin passphrase")

    # 1. admin only
    r = jane.post("/api/users", json={"email": "bob@smithlaw.com", "name": "Bob Lee", "role": "attorney"}).json()
    with client() as bob:
        login(bob, "bob@smithlaw.com", r["temporary_password"])
        bob.post("/api/me/password", json={"current": r["temporary_password"], "new": "harbor violet anchor 7"})
        assert bob.get("/api/admin/mail-setup").status_code == 403
        assert bob.put("/api/admin/mail-setup", json={"values": {"MS_CLIENT_ID": MS_ID}}).status_code == 403
    print("1 only administrators can see or change mail setup ✓")

    # 2. where values come from
    d = jane.get("/api/admin/mail-setup").json()
    assert field(d, "FIRM_DOMAINS") | {} and field(d, "FIRM_DOMAINS")["source"] == "environment" and field(d, "FIRM_DOMAINS")["value"] == "smithlaw.com"
    assert field(d, "MS_TENANT")["source"] == "default" and field(d, "MS_TENANT")["value"] == "organizations"
    assert field(d, "GOOGLE_CLIENT_SECRET")["source"] == "environment" and field(d, "GOOGLE_CLIENT_SECRET")["value"] is None
    assert "env-secret" not in json.dumps(d)
    assert not ms_oauth.status(None)["client_id_set"] and not google_oauth.configured()
    print("2 each setting shows whether it comes from the app, .env or the default; secrets never shown ✓")

    # 3. validation: all or nothing
    for bad in [{"MS_CLIENT_ID": "not-a-guid"}, {"MS_TENANT": "has spaces"}, {"GOOGLE_CLIENT_ID": "123"},
                {"PUBLIC_URL": "https://billing.smithlaw.com/app"}, {"PUBLIC_URL": "ftp://x.com"}, {"FIRM_DOMAINS": "smithlaw"},
                {"OWN_ADDRESSES": "info-at-smithlaw.com"}, {"FOLDER_PATTERN": "Clients/{matter}"}, {"IMAP_POLL_SECONDS": "5"},
                {"GOOGLE_CLIENT_SECRET": "has a space"}, {"NOT_A_SETTING": "x"}]:
        assert put(jane, bad).status_code == 400, bad
    r = put(jane, {"MS_CLIENT_ID": MS_ID, "MS_TENANT": "nope nope"}); assert r.status_code == 400
    assert config.source("MS_CLIENT_ID") == "default", "nothing saved when any value is invalid"
    print("3 invalid values are refused with a reason, and nothing is saved if any value is invalid ✓")

    # 4. Microsoft
    r = put(jane, {"MS_CLIENT_ID": MS_ID.upper(), "MS_TENANT": "smithlaw.com"}).json()
    assert r["changed"] == ["MS_CLIENT_ID", "MS_TENANT"] and config.get("MS_CLIENT_ID") == MS_ID
    assert ms_oauth.status(None)["client_id_set"] and ms_oauth._tenant() == "smithlaw.com"
    assert put(jane, {"MS_CLIENT_ID": MS_ID}).json()["changed"] == []
    print("4 Microsoft sign-in is set up from the app and used immediately ✓")

    # 5. Google: secret encrypted, never returned, blank keeps it, remove falls back to .env
    r = put(jane, {"GOOGLE_CLIENT_ID": G_ID, "GOOGLE_CLIENT_SECRET": "GOCSPX-app-secret", "PUBLIC_URL": "HTTPS://Billing.SmithLaw.com/"})
    assert r.status_code == 200, r.text
    raw = db.get_setting("cfg.GOOGLE_CLIENT_SECRET")
    assert raw and "GOCSPX" not in raw and google_oauth.client_secret() == "GOCSPX-app-secret"
    d = r.json(); assert "GOCSPX" not in json.dumps(d) and field(d, "GOOGLE_CLIENT_SECRET")["source"] == "app"
    assert config.get("PUBLIC_URL") == "https://billing.smithlaw.com"
    assert d["google_redirect_uri"] == "https://billing.smithlaw.com/api/oauth/google/callback" and d["google_redirect_fixed"]
    assert google_oauth.configured()
    assert put(jane, {"GOOGLE_CLIENT_SECRET": ""}).json()["changed"] == [] and google_oauth.client_secret() == "GOCSPX-app-secret"
    assert put(jane, clear=["GOOGLE_CLIENT_SECRET"]).json()["changed"] == ["GOOGLE_CLIENT_SECRET"]
    assert google_oauth.client_secret() == "env-secret" and config.source("GOOGLE_CLIENT_SECRET") == "environment"
    put(jane, {"GOOGLE_CLIENT_SECRET": "GOCSPX-app-secret"})
    jane.put("/api/me/mailbox", json={"auth": "xoauth2_google", "host": "", "port": 993, "username": "jane@smithlaw.com",
                                      "folders_mode": "auto", "since_days": 14, "active": True})
    url = jane.post("/api/oauth/google/start").json()["url"]
    assert G_ID in url and "billing.smithlaw.com%2Fapi%2Foauth%2Fgoogle%2Fcallback" in url
    print("5 Google client set in the app: secret encrypted and never returned, used by Sign in with Google ✓")

    # 6. app overrides .env; clearing falls back
    assert put(jane, {"FIRM_DOMAINS": "SmithLaw.com; smith-law.co.uk"}).status_code == 200
    assert matching._firm_domains() == {"smithlaw.com", "smith-law.co.uk"}
    put(jane, {"FIRM_DOMAINS": ""})
    assert matching._firm_domains() == {"smithlaw.com"} and config.source("FIRM_DOMAINS") == "environment"
    put(jane, {"OWN_ADDRESSES": "info@smithlaw.com, jane.smith@gmail.com"})
    assert {"info@smithlaw.com", "jane.smith@gmail.com"} <= matching._own_addresses()
    print("6 values saved in the app override .env; clearing one falls back to .env ✓")

    # 7. poll interval applies without restart
    put(jane, {"IMAP_POLL_SECONDS": "600"}); assert imap_sync.interval() == 600
    put(jane, {"IMAP_POLL_SECONDS": ""}); assert imap_sync.interval() == 120
    print("7 check-for-mail interval changes without a restart ✓")

    # 8. folder pattern re-applied to known folders and unbilled email at once
    raw = (b"From: Bob Chen <bob.chen@acmelogistics.com>\nTo: jane@smithlaw.com\nSubject: Lease\n"
           b"Date: Tue, 15 Dec 2026 09:00:00 -0500\nMessage-ID: <m1@acme>\nContent-Type: text/plain\n\nHello\n")
    for path in ("Matters/Acme Logistics", "Clients/Riverside Trust", "Personal"):
        db.execute("INSERT INTO folders(user_id,raw_name,path,delimiter,flags,special,selectable) VALUES(1,?,?,?,?,?,1)",
                   (path, path, "/", "", "other"))
    imap_sync.store(imap_sync.parse_message(raw, "Matters/Acme Logistics", None, "jane@smithlaw.com", "other"), 1)
    db.execute("UPDATE folders SET client_id=NULL, matter_id=NULL, map_source=NULL")
    db.execute("UPDATE emails SET client_id=NULL, matter_id=NULL")
    db.execute("UPDATE folders SET map_source='manual' WHERE path='Personal'")
    r = put(jane, {"FOLDER_PATTERN": "Matters/{client}; Clients/{client}/{matter}"}).json()
    assert r["remapped"]["folders"] == 2 and r["remapped"]["emails"] == 1, r["remapped"]
    acme = db.query("SELECT id FROM clients WHERE name='Acme Logistics'", one=True)
    assert acme and db.query("SELECT client_id FROM emails WHERE message_id='<m1@acme>'", one=True)["client_id"] == acme["id"]
    assert db.query("SELECT map_source FROM folders WHERE path='Personal'", one=True)["map_source"] == "manual"
    assert jane.get("/api/settings").json()["folders"]["pattern"] == "Matters/{client}; Clients/{client}/{matter}"
    print("8 a new folder pattern re-maps known folders and re-tags unbilled email at once; manual mappings kept ✓")

    # 9. turning off auto-create stops new clients from folder names
    put(jane, {"FOLDER_AUTO_CREATE": "0"})
    db.execute("INSERT INTO folders(user_id,raw_name,path,delimiter,flags,special,selectable) VALUES(1,'Matters/Newco','Matters/Newco','/','','other',1)")
    folders.remap_stored()
    assert not db.query("SELECT 1 FROM clients WHERE name='Newco'", one=True)
    print("9 with auto-create off, folder names only match existing clients ✓")

    # 10. audited by name, never by value
    rows = db.query("SELECT * FROM audit_log WHERE action='settings.mail_setup_changed'")
    assert rows and "MS_CLIENT_ID" in json.dumps(rows)
    assert "GOCSPX" not in json.dumps(db.query("SELECT * FROM audit_log")) and MS_ID not in json.dumps(rows)
    print("10 every change is in the audit trail by setting name, never value ✓")

    # 11. turning Google or Microsoft sign-in off
    from app import ms_oauth as MS
    jane.put("/api/me/mailbox", json={"auth": "xoauth2_google", "host": "", "port": 993, "username": "jane@smithlaw.com",
                                      "folders_mode": "auto", "since_days": 14, "active": True})
    db.execute("UPDATE mailboxes SET google_refresh_token=? WHERE user_id=1", (crypto.enc("RT-keep"),))
    d = jane.get("/api/admin/mail-setup").json()
    assert field(d, "GOOGLE_SIGNIN_ENABLED")["value"] == "1" and d["using"]["xoauth2_google"] == 1
    r = put(jane, {"GOOGLE_SIGNIN_ENABLED": "off"}).json(); assert r["changed"] == ["GOOGLE_SIGNIN_ENABLED"]
    m = jane.get("/api/me/mailbox").json()
    assert m["google"]["allowed"] is False and m["microsoft"]["allowed"] is True
    assert "turned off by your administrator" in m["status"]["paused_reason"]
    r = jane.post("/api/oauth/google/start"); assert r.status_code == 400 and "turned off" in r.json()["detail"]
    assert all(mb["user_id"] != 1 for mb in imap_sync.mailboxes()), "paused mailbox is not polled"
    try:
        imap_sync.connect(db.query("SELECT * FROM mailboxes WHERE user_id=1", one=True)); raise AssertionError
    except RuntimeError as ex:
        assert "Google / Gmail sign-in has been turned off" in str(ex)
    with client() as bob:
        login(bob, "bob@smithlaw.com", "harbor violet anchor 7")
        r = bob.put("/api/me/mailbox", json={"auth": "xoauth2_google", "host": "", "port": 993, "username": "bob@smithlaw.com",
                                            "folders_mode": "auto", "since_days": 14, "active": True})
        assert r.status_code == 400 and "turned off" in r.json()["detail"]
        assert bob.put("/api/me/mailbox", json={"auth": "xoauth2_ms", "host": "", "port": 993, "username": "bob@smithlaw.com",
                                               "folders_mode": "auto", "since_days": 14, "active": True}).status_code == 200
    assert crypto.dec(db.query("SELECT google_refresh_token t FROM mailboxes WHERE user_id=1", one=True)["t"]) == "RT-keep"
    put(jane, {"GOOGLE_SIGNIN_ENABLED": "1"})
    assert jane.get("/api/me/mailbox").json()["status"]["paused_reason"] is None
    assert any(mb["user_id"] == 1 for mb in imap_sync.mailboxes())
    put(jane, {"MS_SIGNIN_ENABLED": "0"})
    assert not MS.status(None)["allowed"] and all(mb["user_id"] != 2 for mb in imap_sync.mailboxes())
    try:
        MS.start(db.query("SELECT * FROM mailboxes WHERE user_id=2", one=True)); raise AssertionError
    except RuntimeError as ex:
        assert "turned off" in str(ex)
    assert jane.get("/api/me/mailbox").json()["microsoft"]["allowed"] is False
    assert "MS_SIGNIN_ENABLED" in json.dumps(db.query("SELECT * FROM audit_log WHERE action='settings.mail_setup_changed'"))
    print("11 a turned-off sign-in can't be chosen or started; its mailboxes pause with a reason and resume when it's back on ✓")

print("ALL OK")
