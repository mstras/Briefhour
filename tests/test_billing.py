"""Draft bills and write-downs, expenses, client billing rules, timers, missed time, and data from before the rename."""
import csv, io, json, os, sys, tempfile, datetime as dt
DB = tempfile.mktemp(suffix=".db")
os.environ.update(DB_PATH=DB, APP_PASSWORD="first admin passphrase", ADMIN_EMAIL="jane@smithlaw.com", ADMIN_NAME="Jane Smith",
                  SECRET_KEY="k" * 64, COOKIE_SECURE="0", DISABLE_POLLER="1", DISABLE_RETENTION_JOB="1", DISABLE_WEBHOOK_WORKER="1",
                  FIRM_DOMAINS="smithlaw.com", DEFAULT_RATE="300")
for k in ("ALLOW_NO_PASSWORD", "IMAP_HOST", "IMAP_USER", "OWN_ADDRESSES"):
    os.environ.pop(k, None)
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from fastapi.testclient import TestClient
from app.main import app
from app import bill_rules as BR, billing, crypto, db, export, imap_sync, retention, services, worklog


def client():
    return TestClient(app, base_url="http://briefhour.test")


def login(c, email, pw):
    assert c.post("/api/login", json={"email": email, "password": pw}).status_code == 200


def add_user(admin, email, name, role, pw):
    r = admin.post("/api/users", json={"email": email, "name": name, "role": role}).json()
    c = client(); login(c, email, r["temporary_password"])
    assert c.post("/api/me/password", json={"current": r["temporary_password"], "new": pw}).status_code == 200
    return c


def ledes(text):
    rows = [r.rstrip("[]").split("|") for r in text.strip().split("\r\n")[1:]]
    return [dict(zip(rows[0], r)) for r in rows[1:]]


with client() as jane:
    login(jane, "jane@smithlaw.com", "first admin passphrase")
    pat = add_user(jane, "pat@smithlaw.com", "Pat Kim", "paralegal", "meadow copper lantern 3")
    bill = add_user(jane, "bill@smithlaw.com", "Billie Ray", "billing", "granite willow comet 9")
    acme = jane.post("/api/clients", json={"name": "Acme", "code": "ACME"}).json()["id"]
    other = jane.post("/api/clients", json={"name": "Other Co"}).json()["id"]
    lease = jane.post("/api/matters", json={"client_id": acme, "name": "Lease", "number": "L-1"}).json()["id"]

    def entry(c, tenths, narrative="Review lease.", cid=acme, day="2026-12-10", **k):
        r = c.post("/api/entries", json={"client_id": cid, "tenths": tenths, "narrative": narrative, "work_date": day, **k})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    # ---- 1. expenses
    X = {"client_id": acme, "matter_id": lease, "expense_date": "2026-12-11", "code": "E112", "description": "Filing fee", "quantity": 1, "unit": 402.0}
    xid = jane.post("/api/expenses", json=X).json()["id"]
    miles = pat.post("/api/expenses", json={**X, "code": "e109", "description": "Mileage to court", "quantity": 41.5, "unit": 0.7}).json()["id"]
    assert services.get_expense(miles)["amount"] == "29.05"
    for bad in ({"code": "E999"}, {"unit": 0}, {"unit": -5}, {"quantity": 0}, {"description": " "}, {"matter_id": 999}, {"client_id": 999}):
        assert jane.post("/api/expenses", json={**X, **bad}).status_code == 400, bad
    assert [x["id"] for x in pat.get("/api/expenses").json()["expenses"]] == [miles], "staff see only their own"
    assert pat.put(f"/api/expenses/{xid}", json=X).status_code == 403 and pat.delete(f"/api/expenses/{xid}").status_code == 403
    print("1 expenses: UTBMS codes, quantity × unit, validated; staff see and change only their own ✓")

    # ---- 2. draft
    a, b, c3 = entry(jane, 10, "Draft reply brief."), entry(jane, 5, "Attention to file."), entry(pat, 8, "Prepare exhibits.")
    iid = jane.post("/api/invoices", json={"client_id": acme, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    d = jane.get(f"/api/invoices/{iid}").json()
    assert d["status"] == "draft" and len(d["lines"]) == 3 and len(d["expenses"]) == 2
    assert d["total_cents"] == 23 * 3000 + 40200 + 2905, d["total_cents"]
    assert jane.post("/api/invoices", json={"client_id": acme, "start": "2026-12-01", "end": "2026-12-31"}).status_code == 400, "already claimed"
    assert "draft" in jane.put(f"/api/entries/{a}", json={"client_id": acme, "tenths": 1, "narrative": "x"}).json()["detail"]
    assert jane.delete(f"/api/expenses/{xid}").status_code == 409
    assert "DRAFT" in jane.get(f"/invoices/{iid}.html").text and jane.get(f"/invoices/{iid}.ledes").status_code == 404
    assert pat.get(f"/api/invoices/{iid}").status_code == 403
    P = lambda **k: jane.patch(f"/api/invoices/{iid}", json=k)
    d = P(lines=[{"id": a, "billed_hours": 0.7, "narrative": "Draft reply brief on lease default."}, {"id": b, "no_charge": True}]).json()
    assert d["total_cents"] == (7 + 8) * 3000 + 43105
    ln = {x["id"]: x for x in d["lines"]}
    assert (ln[a]["hours"], ln[a]["worked_tenths"], ln[a]["amount"]) == ("0.7", 10, "210.00") and ln[b]["no_charge"] and ln[b]["amount"] == "0.00"
    assert P(lines=[{"id": a, "billed_hours": 1.1}]).status_code == 400, "can't bill more than was worked"
    assert P(lines=[{"id": a, "billed_hours": 0}]).status_code == 400 and P(lines=[{"id": 9999, "no_charge": True}]).status_code == 400
    assert P(discount=99999).status_code == 400 and P(discount=-1).status_code == 400
    assert jane.get(f"/api/invoices/{iid}").json()["total_cents"] == d["total_cents"], "refused edits change nothing"
    assert P(discount=50, discount_note="Holiday courtesy").json()["total_cents"] == d["total_cents"] - 5000
    row = db.query("SELECT tenths, narrative FROM time_entries WHERE id=?", (a,), one=True)
    assert row == {"tenths": 10, "narrative": "Draft reply brief."}, "what was worked is never rewritten"
    print("2 drafts claim time and expenses; write-downs, no-charge and discount recalculated; recorded time untouched ✓")

    # ---- 3. drafts invisible to other systems
    tok = jane.post("/api/tokens", json={"name": "t", "scopes": ["read", "write"]}).json()["token"]
    H = {"Authorization": f"Bearer {tok}"}; V = lambda p: jane.get("/api/v1" + p, headers=H)
    assert V("/invoices").json()["data"] == [] and V(f"/invoices/{iid}").status_code == 404 and V(f"/invoices/{iid}/html").status_code == 404
    ch = V("/changes").json(); assert ch["invoices"] == [] and len(ch["expenses"]) == 2 and not ch["time_entries"][0]["billed"]
    assert len(V("/time-entries?billed=false").json()["data"]) == 3 and V("/time-entries?billed=true").json()["data"] == []
    assert export.dataset("invoices", {}) == [] and len(export.dataset("time_entries", {"billed": "unbilled"})) == 3
    print("3 drafts never appear as invoices in the API, change feed or exports ✓")

    # ---- 4. issue
    r = jane.post(f"/api/invoices/{iid}/issue", json={}).json(); year = dt.date.today().year
    assert r["number"] == f"{year}-0001"
    assert jane.post(f"/api/invoices/{iid}/issue", json={}).status_code == 409 and P(discount=0).status_code == 409
    inv = V(f"/invoices/{iid}").json(); total = (15 * 3000 + 43105 - 5000)
    assert inv["total_cents"] == total and inv["total_hours"] == "1.5" and len(inv["expenses"]) == 2
    L = ledes(jane.get(f"/invoices/{iid}.ledes").text)
    assert [x["EXP/FEE/INV_ADJ_TYPE"] for x in L] == ["F", "F", "F", "E", "E", "IF"], L
    for x in L:
        assert len(x) == 24
        assert abs(float(x["LINE_ITEM_NUMBER_OF_UNITS"]) * float(x["LINE_ITEM_UNIT_COST"]) + float(x["LINE_ITEM_ADJUSTMENT_AMOUNT"]) - float(x["LINE_ITEM_TOTAL"])) < .006, x
    assert round(sum(float(x["LINE_ITEM_TOTAL"]) for x in L) * 100) == total == round(float(L[0]["INVOICE_TOTAL"]) * 100)
    assert L[3]["LINE_ITEM_EXPENSE_CODE"] == "E112"
    h = jane.get(f"/invoices/{iid}.html").text
    assert "DRAFT" not in h and "No charge" in h and "Holiday courtesy" in h and "Filing fee" in h and "Attention to file" in h
    assert "1.0" not in h.split("Draft reply brief on lease default.")[1][:80], "the client sees billed time, not worked time"
    rows = list(csv.DictReader(io.StringIO(export.preset_csv("accounting")[0].lstrip("\ufeff"))))
    assert len(rows) == 6 and round(sum(float(x["Amount"]) for x in rows) * 100) == total, rows
    export.to_xlsx(); export.to_zip()
    print("4 issued bill: number, printed bill, LEDES (F/E/IF lines) and accounting export all add up to the same total ✓")

    # ---- 5. void and discard give everything back
    jane.delete(f"/api/invoices/{iid}?reason=test")
    assert db.query("SELECT COUNT(*) n FROM time_entries WHERE invoice_id IS NULL AND billed_tenths IS NULL AND billed_narrative IS NULL", one=True)["n"] == 3
    assert db.query("SELECT COUNT(*) n FROM expenses WHERE invoice_id IS NULL", one=True)["n"] == 2
    assert V(f"/invoices/{iid}").json()["total_cents"] == total and len(V(f"/invoices/{iid}").json()["lines"]) == 3, "void bill still shows what was sent"
    i2 = jane.post("/api/invoices", json={"client_id": acme, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    jane.patch(f"/api/invoices/{i2}", json={"remove_entries": [b], "remove_expenses": [miles]})
    assert len(jane.get(f"/api/invoices/{i2}").json()["lines"]) == 2
    assert jane.delete(f"/api/invoices/{i2}").status_code == 200 and not db.query("SELECT 1 FROM invoices WHERE id=?", (i2,))
    r = jane.post("/api/v1/invoices", headers=H, json={"client_id": acme, "start": "2026-12-01", "end": "2026-12-31"})
    assert r.status_code == 201 and r.json()["number"] == f"{year}-0002" and r.json()["status"] == "issued", "discarded drafts use no number"
    print("5 voiding or discarding returns time and expenses unchanged; numbers have no gaps; API still bills in one step ✓")

    # ---- 6. rules
    T = BR.tasks_in
    assert T("Review and revise motion to dismiss.") == 1 and T("Draft motion; call with client re: strategy.") == 2
    assert T("Review lease, draft comments and email B. Chen.") == 3 and T("Telephone conference with B. Chen and A. Diaz.") == 1
    rules = {"mode": "block", "max_tenths_entry": 40, "max_tenths_day": 60, "max_rate_cents": 25000, "require_task_code": True, "min_words": 3,
             "no_block_billing": True, "no_vague": True, "banned": ["training"], "excluded_expenses": ["E101"]}
    assert bill.put(f"/api/clients/{other}/billing-rules", json=rules).status_code == 200
    assert pat.put(f"/api/clients/{other}/billing-rules", json=rules).status_code == 403
    for bad in ({"mode": "nope"}, {"max_tenths_entry": 0}, {"min_words": "x"}, {"what": 1}, {"banned": ["x" * 100]}):
        assert jane.put(f"/api/clients/{other}/billing-rules", json=bad).status_code == 400, bad
    codes = lambda r: {i["code"] for i in r["issues"]}
    r = jane.post("/api/entries", json={"client_id": other, "tenths": 45, "narrative": "Draft motion; call with client re: training.", "work_date": "2026-12-10"}).json()
    assert codes(r) == {"entry_limit", "rate_cap", "task_code", "block_billing", "banned"}, r
    assert codes(jane.post("/api/entries/check", json={"client_id": other, "tenths": 20, "narrative": "Attention to file", "work_date": "2026-12-10"}).json()) \
        == {"day_limit", "rate_cap", "task_code", "vague"}
    assert jane.post("/api/entries/check", json={"client_id": acme, "tenths": 20, "narrative": "Attention to file"}).json() == {"issues": []}
    i3 = jane.post("/api/invoices", json={"client_id": other, "start": "2026-12-01", "end": "2026-12-31"}).json()["id"]
    e = jane.post(f"/api/invoices/{i3}/issue", json={}); assert e.status_code == 409 and "billing rules" in e.json()["detail"]
    assert jane.get(f"/api/invoices/{i3}").json()["status"] == "draft"
    assert jane.post(f"/api/invoices/{i3}/issue", json={"override": "Client approved by phone"}).status_code == 200
    assert "Client approved by phone" in json.dumps(db.query("SELECT detail FROM audit_log WHERE action='invoice.created'"))
    entry(jane, 45, cid=other, day="2026-12-12")
    n = db.query("SELECT COUNT(*) n FROM invoices", one=True)["n"]
    assert jane.post("/api/v1/invoices", headers=H, json={"client_id": other, "start": "2026-12-01", "end": "2026-12-31"}).status_code == 409
    assert db.query("SELECT COUNT(*) n FROM invoices", one=True)["n"] == n, "a refused API bill leaves no draft behind"
    print("6 client rules: shown on save and while typing, block issuing until fixed or overridden with an audited reason ✓")

    # ---- 7. timers
    now = [1_800_000_000]; worklog._now = lambda: now[0]
    t1 = jane.post("/api/timers", json={"client_id": acme, "note": "Call"}).json(); now[0] += 500
    t2 = jane.post("/api/timers", json={}).json(); now[0] += 100
    L = {t["id"]: t for t in jane.get("/api/timers").json()}
    assert not L[t1["id"]]["running"] and L[t1["id"]]["seconds"] == 500 and L[t1["id"]]["tenths"] == 2 and L[t2["id"]]["running"]
    jane.post(f"/api/timers/{t1['id']}/start"); now[0] += 300
    assert jane.post(f"/api/timers/{t1['id']}/pause").json()["seconds"] == 800
    assert pat.post(f"/api/timers/{t1['id']}/pause").status_code == 404 and pat.get("/api/timers").json() == []
    assert jane.post(f"/api/timers/{t1['id']}/save", json={"client_id": 999, "narrative": "x"}).status_code == 400
    assert {t["id"]: t["seconds"] for t in jane.get("/api/timers").json()}[t1["id"]] == 800, "a failed save keeps the timer"
    r = jane.post(f"/api/timers/{t1['id']}/save", json={"client_id": acme, "narrative": "Telephone conference with client."}); assert r.status_code == 200
    assert db.query("SELECT tenths FROM time_entries WHERE id=?", (r.json()["id"],), one=True)["tenths"] == 3
    assert jane.post(f"/api/timers/{t1['id']}/save", json={"client_id": acme, "narrative": "x"}).status_code == 404, "can't be saved twice"
    assert jane.delete(f"/api/timers/{t2['id']}").status_code == 200 and jane.get("/api/timers").json() == []
    assert bill.get("/api/timers").status_code == 403
    print("7 timers: one runs at a time, rounded up to the next tenth, private, survive a failed save, save only once ✓")

    # ---- 8. missed time
    today = dt.datetime.now(dt.timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0) - dt.timedelta(days=1)

    def mail(mid, to, subj, body="Thanks. " * 60, out=True, when=today, uid=1, refs=""):
        me = "jane@smithlaw.com" if uid == 1 else "pat@smithlaw.com"
        f, t = (me, to) if out else (to, me)
        raw = (f"From: {f}\nTo: {t}\nSubject: {subj}\nDate: {when.strftime('%a, %d %b %Y %H:%M:%S +0000')}\nMessage-ID: <{mid}>\n{refs}"
               f"Content-Type: text/plain\n\n{body}\n").encode()
        imap_sync.store(imap_sync.parse_message(raw, "Sent" if out else "INBOX", None, me, "sent" if out else "inbox"), uid)
    jane.post("/api/rules", json={"pattern": "acme.com", "client_id": acme})
    mail("s1@x", "Bob Chen <bob.chen@acme.com>", "Lease terms"); mail("s2@x", "bob.chen@acme.com", "Re: Lease terms", refs="In-Reply-To: <s1@x>\nReferences: <s1@x>\n")
    mail("s3@x", "pat@smithlaw.com", "Lunch?"); mail("s4@x", "ann@else.org", "Question"); mail("s5@x", "ann@else.org", "Old", when=today - dt.timedelta(days=40))
    mail("r1@x", "bob.chen@acme.com", "Inbound", out=False); mail("p1@x", "bob.chen@acme.com", "Pat's own", uid=db.query("SELECT id FROM users WHERE name='Pat Kim'", one=True)["id"])
    m = jane.get("/api/missed?days=7&tz=America/New_York").json()["items"]
    assert sorted(len(g["email_ids"]) for g in m) == [1, 2], m
    g = next(g for g in m if g["count"] == 2)
    assert g["client_id"] == acme and "Bob Chen" in g["narrative"] and g["narrative"].endswith("re: Lease terms.") and g["tenths"] == 1, g
    assert len(jane.get("/api/missed?days=60").json()["items"]) == 3 and jane.get("/api/missed?tz=Nope/Zone").status_code == 200
    assert bill.get("/api/missed").status_code == 403
    body = {"email_ids": g["email_ids"], "client_id": acme, "work_date": g["date"], "tenths": g["tenths"], "narrative": g["narrative"]}
    assert pat.post("/api/missed/log", json=body).status_code == 409, "not someone else's mail"
    assert jane.post("/api/missed/log", json={**body, "client_id": 999}).status_code == 400
    assert len(jane.get("/api/missed").json()["items"]) == 2, "a refused log leaves the email in the list"
    e = jane.post("/api/missed/log", json=body).json()["id"]
    assert jane.post("/api/missed/log", json=body).status_code == 409 and len(jane.get("/api/missed").json()["items"]) == 1
    jane.delete(f"/api/entries/{e}"); assert len(jane.get("/api/missed").json()["items"]) == 2, "deleting the entry brings all its emails back"
    q = next(g for g in jane.get("/api/missed").json()["items"] if g["count"] == 1)
    assert jane.post("/api/missed/dismiss", json={"email_ids": q["email_ids"]}).status_code == 200 and len(jane.get("/api/missed").json()["items"]) == 1
    print("8 missed time: own unlogged sent mail to outsiders, grouped by conversation and day, logged once, reversible ✓")

    # ---- 9. retention and erasure know about expenses
    db.execute("INSERT INTO clients(id,name) VALUES(500,'Past')")
    db.execute("INSERT INTO expenses(client_id,expense_date,code,description,unit_cents,amount_cents) VALUES(500,'2010-01-05','E112','Old fee',100,100)")
    p = retention.erase_client(500, dry_run=True); assert p["kept_expenses"] == 1
    retention.erase_client(500, dry_run=False); assert db.query("SELECT 1 FROM clients WHERE id=500")
    el = retention.billing_eligible(); assert el["expenses"] == 1
    retention.destroy_expired_billing(el["cutoff"]); assert not db.query("SELECT 1 FROM expenses WHERE client_id=500")
    print("9 expenses follow the billing retention schedule and client erasure ✓")

# ---- 10. data written when the app was called PointOne
import base64
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
n = os.urandom(12)
old = crypto.PREFIX + base64.b64encode(n + AESGCM(crypto.key_bytes()).encrypt(n, b"privileged", b"pointone")).decode()
assert crypto.dec(old) == "privileged"
from app import security
assert security.MAGIC == b"P1BK1" and security.make_backup("a long backup passphrase").startswith(b"P1BK1")
print("10 values encrypted and backups made under the old name still open ✓")
print("ALL OK")
