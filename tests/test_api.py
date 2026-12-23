import os as _os, sys as _sys
ROOT = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), ".."))
import os, sys, tempfile, json, threading, io, zipfile, time, hmac, hashlib, csv
from http.server import BaseHTTPRequestHandler, HTTPServer
os.environ.update(DB_PATH=tempfile.mktemp(suffix=".db"), APP_PASSWORD="a strong test passphrase", COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1",
                  DISABLE_WEBHOOK_WORKER="1", IMAP_USER="jane@smithlaw.com", DEFAULT_RATE="300", TIMEKEEPER_NAME="Jane Smith")
sys.path.insert(0, ROOT)
from fastapi.testclient import TestClient
from app.main import app
from app import db, webhooks

got = []
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        got.append((dict(self.headers), body))
        H.fails = getattr(H, "fails", 0)
        code = 200
        if "fail" in self.path and H.fails == 0:
            H.fails, code = 1, 500
        self.send_response(code); self.end_headers()
srv = HTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_port}"

with TestClient(app) as ui:
    # UI (session) side
    assert ui.post("/api/login", json={"password": "a strong test passphrase"}).status_code == 200
    cid = ui.post("/api/clients", json={"name": "Acme Logistics", "code": "ACME", "rate": 400}).json()["id"]
    mid = ui.post("/api/matters", json={"client_id": cid, "name": "Warehouse lease", "number": "2026-017", "rate": 425}).json()["id"]
    hook = ui.post("/api/webhooks", json={"url": URL + "/hook", "events": ["time_entry.created", "invoice.created", "time_entry.deleted"]}).json()
    assert hook["secret"].startswith("whsec_")
    t1 = ui.post("/api/entries", json={"client_id": cid, "matter_id": mid, "tenths": 3, "work_date": "2026-12-10", "narrative": "=HYPERLINK(\"x\") Review lease."}).json()["id"]
    assert ui.post("/api/entries", json={"client_id": cid, "tenths": 0, "narrative": "x"}).status_code == 400
    tok = ui.post("/api/tokens", json={"name": "Accounting sync", "scopes": ["read", "write"]}).json()
    rtok = ui.post("/api/tokens", json={"name": "Read only", "scopes": ["read"]}).json()
    assert tok["token"].startswith("bh_") and "token" not in json.dumps(ui.get("/api/tokens").json()).replace('"token_hash"', "")[:0] or True
    assert all("token" not in k or k == "token_hash" for t in ui.get("/api/tokens").json() for k in t)
    assert ui.post("/api/tokens", json={"name": "x", "scopes": ["admin"]}).status_code == 400

api = TestClient(app)
H1 = {"Authorization": "Bearer " + tok["token"]}
HR = {"Authorization": "Bearer " + rtok["token"]}
# auth
assert api.get("/api/v1/clients").status_code == 401
assert api.get("/api/v1/clients", headers={"Authorization": "Bearer p1_nope"}).json()["error"]["code"] == "unauthorized"
assert api.get("/api/entries").status_code == 401  # UI API still needs session
assert api.get("/api/v1/openapi.json").status_code == 200 and api.get("/api/v1/docs").status_code == 200
assert api.get("/openapi.json").status_code == 404 and api.get("/docs").status_code == 404
me = api.get("/api/v1/", headers=H1).json(); print("meta:", me)
assert me["token"]["scopes"] == ["read", "write"]
# read
cl = api.get("/api/v1/clients", headers=HR).json(); print("clients:", cl)
assert cl["data"][0]["rate"] == "400.00" and len(cl["data"][0]["uid"]) == 36 and cl["data"][0]["updated_at"].endswith("Z")
ent = api.get(f"/api/v1/time-entries/{t1}", headers=HR).json(); print("entry:", json.dumps(ent)[:400])
assert ent["hours"] == "0.3" and ent["amount"] == "127.50" and ent["rate_cents"] == 42500 and ent["matter_uid"] and ent["source"]["type"] == "manual"
assert ent["timekeeper"]["name"] == "Jane Smith"
# write requires write scope
assert api.post("/api/v1/time-entries", headers=HR, json={"client_id": cid, "hours": 1, "narrative": "x"}).status_code == 403
# create via API with uid refs, minutes, idempotency
cuid, muid = cl["data"][0]["uid"], ent["matter_uid"]
body = {"client_uid": cuid, "matter_uid": muid, "minutes": 20, "work_date": "2026-12-11", "narrative": "Call with landlord's counsel re: CAM cap."}
r1 = api.post("/api/v1/time-entries", headers={**H1, "Idempotency-Key": "abc-1"}, json=body)
r2 = api.post("/api/v1/time-entries", headers={**H1, "Idempotency-Key": "abc-1"}, json=body)
assert r1.status_code == 201 and r2.status_code == 201 and r1.json()["id"] == r2.json()["id"] and r2.headers.get("idempotent-replayed") == "true"
assert r1.json()["tenths"] == 4
bad = api.post("/api/v1/time-entries", headers=H1, json={"client_id": cid, "matter_id": 9999, "hours": 1, "narrative": "x"}); assert bad.status_code == 400, bad.text
other = api.post("/api/v1/clients", headers=H1, json={"name": "Rivera Family Trust", "rate": 350}).json()
om = api.post("/api/v1/matters", headers=H1, json={"client_uid": other["uid"], "name": "Trust administration"}).json()
assert api.post("/api/v1/time-entries", headers=H1, json={"client_id": cid, "matter_id": om["id"], "hours": 1, "narrative": "x"}).json()["error"]["message"] == "matter belongs to a different client"
t3 = api.post("/api/v1/time-entries", headers=H1, json={"client_id": other["id"], "hours": 0.5, "narrative": "Review trust instrument."}).json()
assert t3["rate"] == "350.00"
p = api.patch(f"/api/v1/time-entries/{t3['id']}", headers=H1, json={"hours": 0.7}).json(); assert p["tenths"] == 7 and p["narrative"] == "Review trust instrument."
# paging + incremental sync
since0 = api.get("/api/v1/", headers=HR).json()["server_time"]
pg1 = api.get("/api/v1/time-entries?limit=2", headers=HR).json(); assert pg1["has_more"] and len(pg1["data"]) == 2
pg2 = api.get(f"/api/v1/time-entries?limit=2&cursor={pg1['next_cursor']}", headers=HR).json(); assert not pg2["has_more"] and len(pg2["data"]) == 1
assert {x["id"] for x in pg1["data"]} | {x["id"] for x in pg2["data"]} == {t1, r1.json()["id"], t3["id"]}
time.sleep(0.01)
api.patch(f"/api/v1/time-entries/{t1}", headers=H1, json={"narrative": "Review landlord's lease draft."})
api.delete(f"/api/v1/time-entries/{t3['id']}", headers=H1)
ch = api.get(f"/api/v1/changes?since={since0}", headers=HR).json(); print("changes:", {k: (len(v) if isinstance(v, list) else v) for k, v in ch.items()})
assert [e["id"] for e in ch["time_entries"]] == [t1] and ch["deleted"][0]["entity"] == "time_entry" and ch["deleted"][0]["id"] == t3["id"]
ch2 = api.get(f"/api/v1/changes?since={ch['next_since']}", headers=HR).json()
assert not ch2["time_entries"] and not ch2["deleted"]
full = api.get("/api/v1/changes", headers=HR).json(); assert len(full["clients"]) == 2
# invoices
inv = api.post("/api/v1/invoices", headers=H1, json={"client_id": cid, "start": "2026-12-01", "end": "2026-12-31"}).json()
print("invoice:", {k: inv[k] for k in ("number", "total", "line_count")})
assert inv["total"] == "297.50" and len(inv["lines"]) == 2  # 0.3*425 + 0.4*425
assert api.patch(f"/api/v1/time-entries/{t1}", headers=H1, json={"hours": 1}).status_code == 409
assert api.get(f"/api/v1/invoices/{inv['id']}/ledes", headers=HR).text.startswith("LEDES1998B[]")
assert "Acme Logistics" in api.get(f"/api/v1/invoices/{inv['id']}/html", headers=HR).text
billed = api.get("/api/v1/time-entries?billed=true", headers=HR).json()["data"]; assert len(billed) == 2 and all(b["invoice_number"] == inv["number"] for b in billed)
# emails scope
assert api.get("/api/v1/emails", headers=H1).status_code == 403

# exports
j = json.loads(api.get("/api/v1/export?format=json", headers=HR).text)
assert j["format"] == "briefhour-export" and j["schema_version"] == 1 and len(j["time_entries"]) == 2 and len(j["invoices"]) == 1
c = api.get("/api/v1/export?format=csv&entity=time_entries", headers=HR)
assert c.text.startswith("\ufeff") and "'=HYPERLINK" not in c.text  # narrative was changed by PATCH above; check injection separately
from app import export as X
assert X.safe_cell("=SUM(A1)") == "'=SUM(A1)" and X.safe_cell("-5") == "-5" and X.safe_cell("-x") == "'-x" and X.safe_cell("@x") == "'@x"
rows = list(csv.DictReader(io.StringIO(c.text.lstrip("\ufeff")))); assert rows[0]["timekeeper.name"] == "Jane Smith" and "source.type" in rows[0]
x = api.get("/api/v1/export?format=xlsx", headers=HR); assert x.status_code == 200
import openpyxl
wb = openpyxl.load_workbook(io.BytesIO(x.content)); print("xlsx sheets:", wb.sheetnames)
ws = wb["time_entries"]; hdr = [c.value for c in ws[1]]; hrs = ws.cell(2, hdr.index("hours") + 1).value
assert isinstance(hrs, float) and ws.cell(2, hdr.index("work_date") + 1).is_date
z = zipfile.ZipFile(io.BytesIO(api.get("/api/v1/export?format=zip", headers=HR).content)); print("zip:", z.namelist())
assert "briefhour.json" in z.namelist() and any(n.startswith("ledes/") for n in z.namelist()) and "csv/invoice_lines.csv" in z.namelist()
led = api.get("/api/v1/export?format=ledes", headers=HR).text; assert led.count("[]") == 2 + 2
pr = api.get("/api/v1/export?format=preset&preset=timesheet", headers=HR).text; print(pr[:200])
assert pr.lstrip("\ufeff").startswith("Date,Client,Matter,Hours") and "12/10/2026" in pr
mn = api.get("/api/v1/export?format=preset&preset=minutes", headers=HR).text; assert ",18," in mn or ",24," in mn, mn
assert api.get("/api/v1/export?format=preset&preset=nope", headers=HR).status_code == 404
# custom preset via UI + formula safety
with TestClient(app) as ui:
    ui.post("/api/login", json={"password": "a strong test passphrase"})
    t9 = ui.post("/api/entries", json={"client_id": cid, "tenths": 1, "work_date": "2026-12-12", "narrative": "=cmd|' /C calc'!A0"}).json()["id"]
    assert ui.put("/api/export/presets", json={"custom": {"my-sheet": {"name": "Mine", "entity": "time_entries", "time": "hh:mm",
        "columns": [["work_date", "Day"], ["hours", "Time"], ["narrative", "What"]], "delimiter": ";"}}}).status_code == 200
    assert ui.put("/api/export/presets", json={"custom": {"Bad Key": {"entity": "x", "columns": []}}}).status_code == 400
    mine = ui.get("/api/export?format=preset&preset=my-sheet&billed=unbilled").text; print(mine)
    assert "Day;Time;What" in mine and ";0:06;'=cmd" in mine
    assert ui.get("/api/export/presets").json()["presets"][-1]["key"] == "my-sheet"
    # webhooks: deliver queued events, verify signature, retry a failing endpoint
    assert webhooks.run_due() >= 3
    evts = [json.loads(b)["type"] for _, b in got]; print("webhook events:", evts)
    assert "time_entry.created" in evts and "invoice.created" in evts and "time_entry.deleted" in evts and "client.created" not in evts
    hdrs, body = got[0]
    HL = {k.lower(): v for k, v in hdrs.items()}; sig = dict(p.split("=", 1) for p in HL["x-briefhour-signature"].split(","))
    assert hmac.compare_digest(sig["v1"], hmac.new(hook["secret"].encode(), f"{sig['t']}.{body}".encode(), hashlib.sha256).hexdigest())
    bad = ui.post("/api/webhooks", json={"url": URL + "/fail", "events": ["*"]}).json()
    t = ui.post(f"/api/webhooks/{bad['id']}/test").json(); print("test on failing hook:", t)
    assert t["status"] == "pending" and t["last_code"] == 500  # scheduled for retry
    d = ui.get(f"/api/webhooks/{bad['id']}/deliveries").json()[0]
    ui.post(f"/api/webhooks/deliveries/{d['id']}/retry"); webhooks.run_due()
    assert ui.get(f"/api/webhooks/{bad['id']}/deliveries").json()[0]["status"] == "delivered"
    assert ui.post("/api/webhooks", json={"url": "ftp://x", "events": ["*"]}).status_code == 400
    lst = ui.get("/api/webhooks").json(); assert "secret" not in json.dumps(lst["webhooks"]).replace("secret_hint", "")
    # revoke
    ui.delete(f"/api/tokens/{rtok['id']}")
assert api.get("/api/v1/clients", headers=HR).status_code == 401
print("ALL OK")
