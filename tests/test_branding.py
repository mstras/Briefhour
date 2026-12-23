"""Firm branding: name, accent color, logo and invoice details, set by administrators in the app."""
import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import json, os, struct, sys, tempfile, zlib

DB = tempfile.mktemp(suffix=".db")
os.environ.update(DB_PATH=DB, APP_PASSWORD="first admin passphrase", ADMIN_EMAIL="jane@smithlaw.com", ADMIN_NAME="Jane Smith",
                  SECRET_KEY="k" * 64, COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1",
                  DISABLE_WEBHOOK_WORKER="1", FIRM_DOMAINS="smithlaw.com", FIRM_PHONE="(212) 555-0100")
for k in ("IMAP_HOST", "IMAP_USER", "ALLOW_NO_PASSWORD", "FIRM_NAME", "BRAND_COLOR", "FIRM_ADDRESS", "FIRM_EMAIL",
          "PAYMENT_TERMS", "LAW_FIRM_ID"):
    os.environ.pop(k, None)
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient
from app.main import app
from app import billing, config, db


def _bill(c, body):
    """Draft, then issue, as the invoice screen does."""
    r = c.post("/api/invoices", json=body)
    if r.status_code == 200:
        assert c.post(f"/api/invoices/{r.json()['id']}/issue", json={}).status_code == 200
    return r



def png(w=4, h=2):
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)
    raw = b"".join(b"\x00" + b"\x1f\x4e\x79\xff" * w for _ in range(h))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def client():
    return TestClient(app, base_url="http://briefhour.test")


def login(c, email, pw):
    r = c.post("/api/login", json={"email": email, "password": pw}); assert r.status_code == 200, r.text


def up(c, data, name="logo.png", ctype="image/png"):
    return c.post("/api/admin/branding/logo", files={"logo": (name, data, ctype)})


anon = client(); anon.__enter__()   # runs app startup (creates the database)
b = anon.get("/api/branding"); assert b.status_code == 200
assert b.json() == {"name": None, "color": None, "logo": None, "product": "Briefhour"}
assert anon.get("/api/admin/branding").status_code == 401
print("1 sign-in page can read branding without signing in; nothing set yet → Briefhour ✓")

with client() as jane:
    login(jane, "jane@smithlaw.com", "first admin passphrase")
    r = jane.post("/api/users", json={"email": "bob@smithlaw.com", "name": "Bob Lee", "role": "attorney"}).json()
    with client() as bob:
        login(bob, "bob@smithlaw.com", r["temporary_password"])
        bob.post("/api/me/password", json={"current": r["temporary_password"], "new": "harbor violet anchor 7"})
        assert bob.get("/api/admin/branding").status_code == 403
        assert bob.put("/api/admin/branding", json={"values": {"FIRM_NAME": "Evil LLP"}}).status_code == 403
        assert up(bob, png()).status_code == 403
    print("2 only administrators can change branding ✓")

    # 3. name, color, invoice details
    d = jane.get("/api/admin/branding").json()
    f = {x["key"]: x for x in d["fields"]}
    assert f["FIRM_PHONE"]["source"] == "environment" and f["FIRM_NAME"]["value"] == "Law Office"
    for bad in [{"BRAND_COLOR": "#ffff00"}, {"BRAND_COLOR": "blue"}, {"FIRM_NAME": "x" * 81}, {"FIRM_EMAIL": "billing"},
                {"FIRM_NAME": "Smith\x00Law"}, {"MS_CLIENT_ID": "1b2c3d4e-0000-1111-2222-333344445555"}]:
        assert jane.put("/api/admin/branding", json={"values": bad}).status_code == 400, bad
    r = jane.put("/api/admin/branding", json={"values": {
        "FIRM_NAME": "Smith & Partners LLP", "BRAND_COLOR": "#1F4E79", "FIRM_ADDRESS": "100 Main Street\r\nSuite 400\nNew York, NY",
        "FIRM_EMAIL": "billing@smithlaw.com", "PAYMENT_TERMS": "Net 30", "LAW_FIRM_ID": "12-3456789"}})
    assert r.status_code == 200, r.text
    assert sorted(r.json()["changed"]) == sorted(["FIRM_NAME", "BRAND_COLOR", "FIRM_ADDRESS", "FIRM_EMAIL", "PAYMENT_TERMS", "LAW_FIRM_ID"])
    assert config.get("BRAND_COLOR") == "#1f4e79" and config.get("FIRM_ADDRESS") == "100 Main Street\nSuite 400\nNew York, NY"
    assert anon.get("/api/branding").json() == {"name": "Smith & Partners LLP", "color": "#1f4e79", "logo": None, "product": "Briefhour"}
    assert jane.put("/api/admin/branding", json={"values": {"BRAND_COLOR": "#333"}}).json()["changed"] == ["BRAND_COLOR"]
    assert config.get("BRAND_COLOR") == "#333333"
    jane.put("/api/admin/branding", json={"values": {"BRAND_COLOR": "#1f4e79"}})
    print("3 firm name, accent color and invoice details validated and saved; too-light colors refused ✓")

    # 4. logo checks
    assert up(jane, b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "logo.svg", "image/svg+xml").status_code == 400
    assert up(jane, b"<html>not an image</html>", "logo.png", "image/png").status_code == 400
    assert up(jane, b"", "logo.png").status_code == 400
    assert up(jane, b"\x89PNG\r\n\x1a\n" + b"0" * (512 * 1024)).status_code == 400
    r = up(jane, png(), "Firm Logo.PNG", "application/octet-stream"); assert r.status_code == 200, r.text
    logo_url = r.json()["logo"]; assert logo_url.startswith("/api/branding/logo?v=")
    g = anon.get(logo_url)
    assert g.status_code == 200 and g.content == png() and g.headers["content-type"] == "image/png"
    assert g.headers.get("x-content-type-options") == "nosniff"
    assert anon.get("/api/branding").json()["logo"] == logo_url
    r2 = up(jane, png(8, 2)); assert r2.json()["logo"] != logo_url, "new logo gets a new URL so browsers don't show the old one"
    print("4 logo: PNG/JPEG/WebP only by content (SVG, fakes, empty and >512 KB refused), served publicly with nosniff ✓")

    # 5. invoices use it; issued invoices keep what they were issued with
    cid = db.execute("INSERT INTO clients(name) VALUES('Acme Logistics')")
    db.execute("INSERT INTO time_entries(user_id,client_id,work_date,tenths,rate_cents,narrative) VALUES(1,?,?,?,?,?)",
               (cid, "2026-12-10", 3, 45000, "Review lease."))
    iid = _bill(jane, {"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    html = jane.get(f"/invoices/{iid}.html").text
    assert "Smith &amp; Partners LLP" in html and 'src="data:image/png;base64,' in html and "Suite 400" in html
    assert "Net 30" in html and "billing@smithlaw.com" in html and "(212) 555-0100" in html
    assert "12-3456789" in billing.stored_ledes(iid)
    jane.put("/api/admin/branding", json={"values": {"FIRM_NAME": "Renamed LLP"}})
    jane.delete("/api/admin/branding/logo")
    again = jane.get(f"/invoices/{iid}.html").text
    assert "Smith &amp; Partners LLP" in again and "Renamed LLP" not in again and "data:image/png" in again
    print("5 invoices print the firm's logo, name and details; already-issued invoices are unchanged by later edits ✓")

    # 6. remove logo, clear name → fall back
    assert anon.get(logo_url).status_code == 404 and anon.get("/api/branding").json()["logo"] is None
    jane.put("/api/admin/branding", json={"values": {"FIRM_NAME": "", "BRAND_COLOR": ""}})
    assert anon.get("/api/branding").json()["name"] is None and anon.get("/api/branding").json()["color"] is None
    os.environ["FIRM_NAME"] = "Env Firm LLP"
    assert anon.get("/api/branding").json()["name"] == "Env Firm LLP"
    os.environ.pop("FIRM_NAME")
    print("6 removing the logo or clearing a field falls back to .env, then to Briefhour ✓")

    # 7. audit
    acts = [r["action"] for r in db.query("SELECT action FROM audit_log WHERE action LIKE 'settings.branding%'")]
    assert {"settings.branding_changed", "settings.branding_logo_changed", "settings.branding_logo_removed"} <= set(acts)
    assert "Smith & Partners" not in json.dumps(db.query("SELECT detail FROM audit_log WHERE action LIKE 'settings.branding%'"))
    print("7 branding changes are audited (by setting name) ✓")

print("ALL OK")
