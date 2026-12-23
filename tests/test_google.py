"""Google / Gmail sign-in: the redirect flow, PKCE, user binding, scope and address checks, token storage,
IMAP XOAUTH2, refresh, revocation. Google's servers are faked; nothing leaves the machine."""
import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import base64, hashlib, json, os, sys, tempfile, time, urllib.parse

DB = tempfile.mktemp(suffix=".db")
os.environ.update(DB_PATH=DB, APP_PASSWORD="first admin passphrase", ADMIN_EMAIL="jane@smithlaw.com", ADMIN_NAME="Jane Smith",
                  SECRET_KEY="k" * 64, COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1",
                  DISABLE_WEBHOOK_WORKER="1", FIRM_DOMAINS="smithlaw.com")
for k in ("IMAP_HOST", "IMAP_USER", "ALLOW_NO_PASSWORD", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
          "GOOGLE_CLIENT_SECRET_FILE", "PUBLIC_URL"):
    os.environ.pop(k, None)
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient
from app.main import app
from app import db, google_oauth as G, imap_sync, crypto

CID = "1234-abc.apps.googleusercontent.com"
calls = []          # every request Briefhour makes to "Google"
script = {}         # what the fake token endpoint answers next


def b64(d: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()


def id_token(email, verified=True, aud=CID, iss="https://accounts.google.com"):
    return f"{b64({'alg': 'RS256'})}.{b64({'aud': aud, 'iss': iss, 'email': email, 'email_verified': verified})}.sig"


def fake_post(url, data):
    calls.append((url, dict(data)))
    if url == G.REVOKE_URL:
        return {}
    if data["grant_type"] == "authorization_code":
        return script.pop("code", {"error": "invalid_grant"})
    if data["grant_type"] == "refresh_token":
        return script.pop("refresh", {"access_token": "AT-refreshed", "expires_in": 3599, "scope": G.SCOPE})
    return {"error": "unsupported"}


G._post = fake_post


def client():
    return TestClient(app, base_url="http://briefhour.test")


def login(c, email, pw):
    r = c.post("/api/login", json={"email": email, "password": pw}); assert r.status_code == 200, r.text


def start(c):
    r = c.post("/api/oauth/google/start"); assert r.status_code == 200, r.text
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(r.json()["url"]).query))
    return q


def back(c, **q):
    r = c.get("/api/oauth/google/callback?" + urllib.parse.urlencode(q), follow_redirects=False)
    assert r.status_code == 303, (r.status_code, r.text)
    loc = r.headers["location"]
    return dict(urllib.parse.parse_qsl(urllib.parse.urlparse(loc).query))


def good_tokens(email="jane@smithlaw.com", scope=G.SCOPE, refresh="RT-secret-1"):
    t = {"access_token": "AT-1", "expires_in": 3599, "scope": scope, "id_token": id_token(email), "token_type": "Bearer"}
    if refresh:
        t["refresh_token"] = refresh
    return t


def mailbox(uid=1):
    return db.query("SELECT * FROM mailboxes WHERE user_id=?", (uid,), one=True)


GMAIL = {"auth": "xoauth2_google", "host": "", "port": 993, "username": "jane@smithlaw.com",
         "folders_mode": "auto", "since_days": 14, "active": True}

with client() as jane:
    login(jane, "jane@smithlaw.com", "first admin passphrase")

    # 1. not configured
    assert jane.put("/api/me/mailbox", json=GMAIL).status_code == 200
    mb = mailbox()
    assert mb["host"] == "imap.gmail.com" and mb["auth"] == "xoauth2_google"
    g = jane.get("/api/me/mailbox").json()["google"]
    assert g["configured"] is False and g["connected"] is False and g["redirect_uri"].endswith("/api/oauth/google/callback")
    r = jane.post("/api/oauth/google/start"); assert r.status_code == 400 and "Mail setup" in r.json()["detail"]
    print("1 Gmail mailbox defaults to imap.gmail.com; sign-in refuses until the firm configures a Google client ✓")

    # 2. the Google URL: PKCE, offline access, mail scope, login hint, redirect from PUBLIC_URL
    os.environ.update(GOOGLE_CLIENT_ID=CID, GOOGLE_CLIENT_SECRET="shh-secret", PUBLIC_URL="https://billing.smithlaw.com/")
    q = start(jane)
    assert q["client_id"] == CID and q["response_type"] == "code" and q["access_type"] == "offline" and q["prompt"] == "consent"
    assert q["redirect_uri"] == "https://billing.smithlaw.com/api/oauth/google/callback"
    assert set(q["scope"].split()) == {"openid", "email", "https://mail.google.com/"}
    assert q["code_challenge_method"] == "S256" and len(q["state"]) >= 40 and q["login_hint"] == "jane@smithlaw.com"
    assert "shh-secret" not in json.dumps(q)
    print("2 sign-in URL uses PKCE (S256), offline access, the Gmail scope, a login hint and PUBLIC_URL; no secret in it ✓")

    # 3. only the same signed-in user can finish it
    anon = client()
    out = back(anon, state=q["state"], code="c1")
    assert "Sign in to Briefhour" in out["google_error"]
    with client() as bob:
        r = jane.post("/api/users", json={"email": "bob@smithlaw.com", "name": "Bob Lee", "role": "attorney"}).json()
        login(bob, "bob@smithlaw.com", r["temporary_password"])
        bob.post("/api/me/password", json={"current": r["temporary_password"], "new": "harbor violet anchor 7"})
        script["code"] = good_tokens()
        out = back(bob, state=q["state"], code="c1")
        assert "different Briefhour user" in out["google_error"], out
        assert not any(u == G.TOKEN_URL for u, _ in calls), "no token exchange for the wrong user"
        assert mailbox()["google_refresh_token"] is None
        # billing has no mailbox permission at all
        r = jane.post("/api/users", json={"email": "bill@smithlaw.com", "name": "Billie", "role": "billing"}).json()
    with client() as bill:
        login(bill, "bill@smithlaw.com", r["temporary_password"])
        bill.post("/api/me/password", json={"current": r["temporary_password"], "new": "granite willow comet 9"})
        assert bill.post("/api/oauth/google/start").status_code == 403
    script.clear()
    print("3 callback refused when signed out, for another Briefhour user (state is burned), and for roles without a mailbox ✓")

    # 4. cancel, expired, replayed, unknown state
    q = start(jane)
    out = back(jane, error="access_denied", state=q["state"]); assert out["google_error"] == "Google sign-in was cancelled."
    out = back(jane, state="forged-state", code="c"); assert "expired or was already used" in out["google_error"]
    q = start(jane); G._flows[q["state"]]["exp"] = time.time() - 1
    out = back(jane, state=q["state"], code="c"); assert "expired" in out["google_error"]
    print("4 cancelled, forged and expired sign-ins are refused with a readable message ✓")

    # 5. mail permission unticked on Google's consent screen → refused and revoked
    calls.clear(); q = start(jane)
    script["code"] = good_tokens(scope="openid email")
    out = back(jane, state=q["state"], code="c2")
    assert "didn't include mail access" in out["google_error"]
    assert (G.REVOKE_URL, {"token": "RT-secret-1"}) in calls and mailbox()["google_refresh_token"] is None
    exch = next(d for u, d in calls if u == G.TOKEN_URL)
    flow_ok = exch["client_secret"] == "shh-secret" and exch["redirect_uri"] == q["redirect_uri"] and exch["code"] == "c2"
    assert flow_ok and base64.urlsafe_b64encode(hashlib.sha256(exch["code_verifier"].encode()).digest()).rstrip(b"=").decode() == q["code_challenge"]
    print("5 token exchange sends the PKCE verifier and secret; a grant without Gmail access is revoked and refused ✓")

    # 6. wrong Google account → refused and revoked; bad token audience refused
    calls.clear(); q = start(jane)
    script["code"] = good_tokens(email="jane.personal@gmail.com")
    out = back(jane, state=q["state"], code="c3")
    assert "jane.personal@gmail.com" in out["google_error"] and "jane@smithlaw.com" in out["google_error"]
    assert any(u == G.REVOKE_URL for u, _ in calls) and mailbox()["google_refresh_token"] is None
    q = start(jane); t = good_tokens(); t["id_token"] = id_token("jane@smithlaw.com", aud="someone-else"); script["code"] = t
    assert "not issued for this app" in back(jane, state=q["state"], code="c4")["google_error"]
    q = start(jane); t = good_tokens(); t["id_token"] = id_token("jane@smithlaw.com", verified=False); script["code"] = t
    assert "didn't confirm" in back(jane, state=q["state"], code="c5")["google_error"]
    print("6 a different Google account, a token for another app, or an unverified address is refused ✓")

    # 7. success
    calls.clear(); q = start(jane); script["code"] = good_tokens()
    out = back(jane, state=q["state"], code="c6"); assert out == {"google": "connected"}, out
    raw = mailbox()["google_refresh_token"]
    assert raw and "RT-secret-1" not in raw and crypto.dec(raw) == "RT-secret-1"
    m = jane.get("/api/me/mailbox").json(); assert m["google"]["connected"] is True and m["auth"] == "xoauth2_google"
    assert jane.get("/api/settings").json()["mail"]["auth"] == "Google / Gmail (OAuth2)"
    assert "google" in json.dumps(jane.get("/api/settings").json())
    ev = [r["action"] for r in db.query("SELECT action FROM audit_log WHERE action LIKE 'mailbox.google%'")]
    assert "mailbox.google_connected" in ev and "mailbox.google_signin_failed" in ev
    assert "RT-secret-1" not in json.dumps(db.query("SELECT * FROM audit_log"))
    print("7 successful sign-in stores the refresh token encrypted, shows connected, and is audited without secrets ✓")

    # 8. IMAP sign-in uses XOAUTH2; the access token refreshes with the client secret
    seen = {}

    class FakeIMAP:
        def __init__(self, host, port, timeout=None):
            seen["host"] = (host, port)
        def authenticate(self, mech, cb):
            seen["auth"] = (mech, cb(b""))
        def login(self, *a):
            raise AssertionError("password login must not be used")

    real = imap_sync.imaplib.IMAP4_SSL
    imap_sync.imaplib.IMAP4_SSL = FakeIMAP
    try:
        imap_sync.connect(mailbox())
        assert seen["host"] == ("imap.gmail.com", 993)
        assert seen["auth"] == ("XOAUTH2", b"user=jane@smithlaw.com\x01auth=Bearer AT-1\x01\x01")
        G._tokens.clear(); calls.clear()
        imap_sync.connect(mailbox())
        assert seen["auth"][1] == b"user=jane@smithlaw.com\x01auth=Bearer AT-refreshed\x01\x01"
        ref = next(d for u, d in calls if u == G.TOKEN_URL)
        assert ref == {"grant_type": "refresh_token", "client_id": CID, "client_secret": "shh-secret", "refresh_token": "RT-secret-1"}
        G._tokens.clear(); script["refresh"] = {"error": "invalid_grant"}
        try:
            imap_sync.connect(mailbox()); raise AssertionError("should fail")
        except RuntimeError as e:
            assert "Sign in with Google again" in str(e)
    finally:
        imap_sync.imaplib.IMAP4_SSL = real
    print("8 IMAP signs in with XOAUTH2, refreshes with the client secret, and explains a revoked sign-in ✓")

    # 9. secret from a file (Docker secret)
    p = tempfile.mktemp(); open(p, "w").write("from-file-secret\n")
    os.environ.pop("GOOGLE_CLIENT_SECRET"); os.environ["GOOGLE_CLIENT_SECRET_FILE"] = p
    assert G.client_secret() == "from-file-secret" and G.configured()
    os.environ.pop("GOOGLE_CLIENT_SECRET_FILE"); os.environ["GOOGLE_CLIENT_SECRET"] = "shh-secret"
    print("9 GOOGLE_CLIENT_SECRET_FILE works for Docker secrets ✓")

    # 10. changing the address (or leaving Google) drops and revokes the old sign-in
    calls.clear()
    assert jane.put("/api/me/mailbox", json=GMAIL).status_code == 200      # same address: kept
    assert mailbox()["google_refresh_token"] and not calls
    assert jane.put("/api/me/mailbox", json={**GMAIL, "username": "jane2@smithlaw.com"}).status_code == 200
    assert mailbox()["google_refresh_token"] is None and (G.REVOKE_URL, {"token": "RT-secret-1"}) in calls
    print("10 changing the mailbox address revokes and removes the old Google sign-in ✓")

    # 11. disconnect revokes at Google
    jane.put("/api/me/mailbox", json=GMAIL)
    q = start(jane); script["code"] = good_tokens(refresh="RT-secret-2"); assert back(jane, state=q["state"], code="c7") == {"google": "connected"}
    calls.clear()
    assert jane.post("/api/oauth/google/disconnect").status_code == 200
    assert mailbox()["google_refresh_token"] is None and calls == [(G.REVOKE_URL, {"token": "RT-secret-2"})]
    print("11 disconnect removes the token and revokes Briefhour's access at Google ✓")

    # 12. a Google sign-in is never offered to the wrong method; Microsoft and password still work
    assert jane.put("/api/me/mailbox", json={**GMAIL, "auth": "xoauth2_ms", "host": ""}).status_code == 200
    assert mailbox()["host"] == "outlook.office365.com"
    assert jane.post("/api/oauth/google/start").status_code == 400
    assert jane.put("/api/me/mailbox", json={**GMAIL, "auth": "carrier-pigeon"}).status_code == 400
    print("12 Google sign-in only starts for a Google mailbox; other methods unaffected ✓")

print("ALL OK")
