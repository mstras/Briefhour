"""A forged Host header must never get past sign-in (CVE-2026-48710), and one time entry can't land on two invoices."""
import asyncio, os, sys, tempfile
os.environ.update(DB_PATH=tempfile.mktemp(suffix=".db"), APP_PASSWORD="first admin passphrase", ADMIN_EMAIL="jane@smithlaw.com",
                  SECRET_KEY="k" * 64, COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1", DISABLE_WEBHOOK_WORKER="1")
for k in ("ALLOW_NO_PASSWORD", "IMAP_HOST", "IMAP_USER"):
    os.environ.pop(k, None)
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from fastapi.testclient import TestClient
from app.main import app
from app import billing, db


def raw(path, host):
    out = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(m):
        out.append(m)
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
             "raw_path": path.encode(), "query_string": b"", "root_path": "", "headers": [(b"host", host.encode())],
             "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8000), "state": {}}
    asyncio.run(app(scope, receive, send))
    return out[0]["status"]


with TestClient(app):
    for host in ("localhost", "x/api/health?", "x/api/branding?", "x/api/login?", "x/static/a?", "x/?", "x#"):
        for path in ("/api/clients", "/api/users", "/api/audit", "/api/entries", "/api/settings", "/invoices/1.html"):
            assert raw(path, host) == 401, (host, path)
    print("1 forged Host headers never bypass sign-in ✓")
    c = db.execute("INSERT INTO clients(name) VALUES('A')")
    db.execute("INSERT INTO time_entries(client_id,work_date,tenths,rate_cents,narrative) VALUES(?,?,?,?,?)", (c, "2026-12-10", 5, 30000, "x"))
    import threading
    won, barrier = [], threading.Barrier(8)

    def go():
        barrier.wait()
        try:
            won.append(billing.create_draft(c, None, "2026-12-01", "2026-12-31"))
        except ValueError:
            pass
    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert len(won) == 1, won
    assert db.query("SELECT COUNT(*) n FROM invoices", one=True)["n"] == 1
    print("2 the same time can't be billed on two invoices ✓")
print("ALL OK")
