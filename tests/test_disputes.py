"""Bills clients reject or reduce, and the partner reports."""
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


def bills(c, cid, mid=None, start="2026-01-01", end="2027-12-31"):
    r = c.post("/api/invoices", json={"client_id": cid, "matter_id": mid, "start": start, "end": end}); assert r.status_code == 200, r.text
    return r.json()


def issue(c, iid, **k):
    r = c.post(f"/api/invoices/{iid}/issue", json=k); assert r.status_code == 200, r.text
    return r.json()


from app import audit, disputes as DP, receivables as RC, reports as RP
today = dt.date.today()
ago = lambda n: (today - dt.timedelta(days=n)).isoformat()

with client() as jane:
    login(jane, "jane@smithlaw.com", "first admin passphrase")
    pat = add_user(jane, "pat@smithlaw.com", "Pat Kim", "paralegal", "meadow copper lantern 3")
    bill = add_user(jane, "bill@smithlaw.com", "Billie Ray", "billing", "granite willow comet 9")
    pid = db.query("SELECT id FROM users WHERE email='pat@smithlaw.com'", one=True)["id"]
    mk = lambda **k: jane.post("/api/clients", json=k).json()["id"]
    matter = lambda cid, name, num=None: jane.post("/api/matters", json={"client_id": cid, "name": name, "number": num}).json()["id"]
    acme, zed, ins = mk(name="Acme", billing_email="ap@acme.com"), mk(name="Zed"), mk(name="Insurer")
    lease, joint, will = matter(acme, "Lease", "L-1"), matter(acme, "Joint", "J-1"), matter(zed, "Will", "W-1")

    def entry(c, tenths, cid=acme, mid=None, narrative="Review lease.", day="2026-12-01"):
        r = c.post("/api/entries", json={"client_id": cid, "matter_id": mid, "tenths": tenths, "narrative": narrative, "work_date": day}); assert r.status_code == 200, r.text
        return r.json()["id"]
    row = lambda i: next(x for x in jane.get("/api/invoices").json() if x["id"] == i)
    D = lambda c=jane, **k: c.post("/api/disputes", json=k)
    act = lambda did, what, body=None, **p: jane.post(f"/api/disputes/{did}/{what}", json=body or {}, params=p)

    # ---- 1 recording a cut
    e1, e2 = entry(jane, 10, mid=lease), entry(pat, 5, mid=lease, narrative="Attention to file.")
    x1 = jane.post("/api/expenses", json={"client_id": acme, "matter_id": lease, "expense_date": "2026-12-02", "code": "E101", "description": "Copies", "quantity": 100, "unit": 0.2}).json()["id"]
    iid = issue(jane, bills(jane, acme)["id"])["id"]; html = jane.get(f"/invoices/{iid}.html").text      # 300 + 150 + 20
    lines = jane.get(f"/api/disputes/lines?invoice_id={iid}").json(); assert [(l["line_type"], l["max_cents"]) for l in lines] == [("fee", 30000), ("fee", 15000), ("expense", 2000)]
    F = lambda i, a, r="vague", **k: {"line_type": "fee", "line_id": i, "amount": a, "reason": r, **k}
    for bad in (dict(items=[]), dict(items=[F(e1, 300.01)]), dict(items=[F(e1, 0)]), dict(items=[F(e1, -5)]), dict(items=[F(9999, 5)]), dict(items=[F(e1, 5), F(e1, 6)]), dict(items=[F(e1, 5, "nope")]),
                dict(items=[F(e1, 5)], notice_date=(today + dt.timedelta(days=9)).isoformat()), dict(items=[F(e1, 5)], respond_by=ago(3)), dict(items=[F(e1, 5)], notice_date="soon"), dict(kind="lost", items=[F(e1, 5)]),
                dict(items=[{"line_type": "invoice", "amount": 470.01}])):
        assert D(invoice_id=iid, **bad).status_code == 400, bad
    assert D(pat, invoice_id=iid, items=[F(e1, 5)]).status_code == 403 and pat.get("/api/disputes").status_code == 403
    assert D(invoice_id=9999, items=[F(e1, 5)]).status_code == 404
    db.execute("UPDATE invoices SET issued_date=?, due_date=? WHERE id=?", (ago(60), ago(30), iid))
    r = D(bill, invoice_id=iid, notice_date=ago(1), respond_by=(today + dt.timedelta(days=7)).isoformat(), reference="LT-88",
          items=[F(e1, 100, "rate"), F(e2, 150), {"line_type": "expense", "line_id": x1, "reason": "not_allowed"}]); assert r.status_code == 200, r.text
    d = r.json(); assert d["cut_cents"] == 27000 and d["days_to_respond"] == 7 and row(iid)["disputed_cents"] == 27000 and row(iid)["balance_cents"] == 47000
    assert D(invoice_id=iid, items=[F(e1, 5)]).status_code == 409, "one open dispute at a time"
    assert jane.get(f"/invoices/{iid}.html").text == html, "the issued bill never changes"
    print("1 cuts recorded by line with reasons; never more than was billed; billing roles only ✓")

    # ---- 2 disputed money isn't chased, and isn't taken as paid
    rem = jane.get(f"/api/receivables/{acme}/reminder").json(); assert "$200.00" in rem["body"] and "470" not in rem["body"]
    a = jane.get("/api/receivables").json()["clients"][0]; assert a["to_chase_cents"] == 20000 and a["disputed_cents"] == 27000 and a["overdue_cents"] == 47000
    assert "$270.00 under review" in jane.get(f"/invoices/statement/{acme}").text
    pay = lambda i, **k: jane.post("/api/payments", json={"invoice_ids": [i], **k})
    assert pay(iid).status_code == 409 and pay(iid, amount=200.01).status_code == 409 and pay(iid, amount=200).status_code == 200
    assert jane.get(f"/api/receivables/{acme}/reminder").status_code == 400
    print("2 reminders leave out disputed amounts; a payment can't silently settle them ✓")

    # ---- 3 appeal and settle
    it = {x["line_id"]: x for x in d["items"] if x["line_type"] == "fee"}; did = d["id"]
    L = jane.get(f"/api/disputes/{did}/letter").json(); assert L["unanswered"] == 3 and "LT-88" in L["body"] and "$270.00" in L["body"] and L["to"] == "ap@acme.com"
    assert jane.patch(f"/api/disputes/{did}", json={"items": [{"id": it[e1]["id"], "response": "Rate agreed in 2025."}]}).json()["respond_by"], "the deadline is kept"
    assert "Rate agreed in 2025." in jane.get(f"/api/disputes/{did}/letter").json()["body"] and jane.patch(f"/api/disputes/{did}", json={"items": [{"id": 999, "response": "x"}]}).status_code == 400
    assert act(did, "appealed").json()["status"] == "appealed"
    assert act(did, "settle", {"recovered": [{"id": it[e1]["id"], "amount": 100.01}]}).status_code == 400 and act(did, "settle", {"recovered": [{"id": 999, "amount": 1}]}).status_code == 400
    assert act(did, "resubmitted").status_code == 409 and act(did, "rebill").status_code == 409, "those are for rejected bills"
    s = act(did, "settle", {"recovered": [{"id": it[e1]["id"], "amount": 60}]}).json(); assert "outcome" in s, s; assert (s["outcome"], s["recovered_cents"], s["written_off_cents"]) == ("settled", 6000, 21000)
    assert row(iid)["balance_cents"] == 6000 and row(iid)["disputed_cents"] == 0 and act(did, "settle").status_code == 409
    w = [p for p in jane.get(f"/api/payments?invoice_id={iid}").json() if p["kind"] == "writeoff"]; assert len(w) == 1 and w[0]["amount_cents"] == 21000 and "Rate too high" in w[0]["note"] and w[0]["dispute_id"] == did
    assert jane.delete(f"/api/payments/{w[0]['id']}?reason=mistake").status_code == 200 and row(iid)["disputed_cents"] == 27000, "undoing the write-off reopens the dispute"
    assert act(did, "settle", {"recovered": [{"id": it[e1]["id"], "amount": 60}]}).status_code == 200 and pay(iid, amount=60).status_code == 200 and row(iid)["payment_status"] == "paid"
    assert D(invoice_id=iid, items=[F(e1, 5)]).status_code == 409, "nothing left to dispute"
    print("3 appeal wording, part recovered, rest written off; reversing the write-off reopens it ✓")

    # ---- 4 reports tie out
    w = jane.get("/api/reports?start=2026-01-01&end=2027-12-31&by=person").json()["work"]; P = {r["name"]: r for r in w["rows"]}
    assert (P["Jane Smith"]["billed_cents"], P["Jane Smith"]["client_cut_cents"], P["Jane Smith"]["collected_cents"]) == (30000, 4000, 26000), P["Jane Smith"]
    assert (P["Pat Kim"]["billed_cents"], P["Pat Kim"]["client_cut_cents"], P["Pat Kim"]["collected_cents"]) == (15000, 15000, 0), P["Pat Kim"]
    # a messy bill: write-down, no charge, discount, part payment, flat fee and an unbilled entry
    a1, a2, a3 = entry(jane, 20, zed), entry(jane, 10, zed), entry(pat, 10, zed)
    dr = bills(jane, zed)["id"]; jane.patch(f"/api/invoices/{dr}", json={"lines": [{"id": a1, "billed_hours": 1.5}, {"id": a2, "no_charge": True}], "discount": 75})   # 450 + 0 + 300 - 75
    zi = issue(jane, dr)["id"]; assert row(zi)["total_cents"] == 67500 and pay(zi, amount=337.5).status_code == 200
    jane.put(f"/api/matters/{will}/billing", json={"flat_fee": True}); entry(jane, 40, zed, will); jane.post("/api/fees", json={"matter_id": will, "description": "Will", "amount": 1000, "fee_date": "2026-12-01"}); entry(pat, 3, zed)
    for by in ("person", "client", "matter"):
        w = jane.get(f"/api/reports?start=2026-01-01&end=2027-12-31&by={by}").json()["work"]; t = w["total"]
        for c in RP._COLS: assert abs(sum(r[c] for r in w["rows"]) - t[c]) <= len(w["rows"]), (by, c)
        assert t["billed_at_rate_cents"] == t["written_down_cents"] + t["billed_cents"] and t["worked_cents"] == t["billed_at_rate_cents"] + t["unbilled_cents"], t
    Z = next(r for r in RP.work("2026-01-01", "2027-12-31", "client")["rows"] if r["name"] == "Zed")
    assert (Z["worked_cents"], Z["unbilled_cents"], Z["billed_cents"], Z["written_down_cents"], Z["collected_cents"], Z["flat_tenths"]) == (129000, 9000, 67500, 52500, 33750, 40), Z
    assert Z["billed_percent"] == 56.2 and Z["collected_percent"] == 50.0
    p = jane.get("/api/reports").json(); 
    assert p["period"]["totals"]["collected_cents"] == 26000 + 33750 and p["period"]["totals"]["written_off_cents"] == 21000
    ff = p["flat_fees"][0]; assert (ff["fee_cents"], ff["tenths"], ff["effective_rate_cents"], ff["difference_cents"]) == (100000, 40, 25000, -20000)
    c = {r["reason"]: r for r in p["cuts"]["reasons"]}; assert (c["rate"]["cut_cents"], c["rate"]["recovered_cents"], c["rate"]["written_off_cents"]) == (10000, 6000, 4000) and c["vague"]["written_off_cents"] == 15000
    assert pat.get("/api/reports").status_code == 403 and pat.get("/api/reports.csv").status_code == 403 and bill.get("/api/reports").status_code == 200
    for q in ("by=salary", "start=2026-05-01&end=2026-01-01", "start=x"): assert jane.get("/api/reports?" + q).status_code == 400, q
    rows = list(csv.DictReader(io.StringIO(jane.get("/api/reports.csv?by=matter&start=2026-01-01&end=2027-12-31").text.lstrip("\ufeff")))); assert rows[-1]["matter"] == "Total" and any(r["client"] == "Zed" for r in rows)
    m = RP.period("2025-11-15", "2026-02-03")["months"]; assert [x["month"] for x in m] == ["2025-11", "2025-12", "2026-01", "2026-02"]
    print("4 reports: write-downs, discounts, cuts and part payments tie out by person, client and matter; flat-fee hourly value ✓")

    # ---- 5 rejected: resubmit, or fix and rebill
    r5 = D(invoice_id=zi, kind="rejected", reason="format"); assert r5.status_code == 409, "part paid"
    n1 = entry(jane, 12, acme, lease, narrative="Draft lease."); dr = bills(jane, acme)["id"]
    jane.patch(f"/api/invoices/{dr}", json={"lines": [{"id": n1, "billed_hours": 1.0, "narrative": "Draft lease amendment."}], "discount": 10, "discount_note": "Courtesy"})
    ri = issue(jane, dr)["id"]; q = D(invoice_id=ri, kind="rejected", reason="missing_code").json(); assert q["cut_cents"] == 29000 and row(ri)["disputed_cents"] == 29000 and pay(ri, amount=1).status_code == 409
    assert act(q["id"], "settle").status_code == 409
    new_due = (today + dt.timedelta(days=30)).isoformat()
    assert act(q["id"], "resubmitted", due_date=new_due).json()["outcome"] == "resubmitted" and row(ri)["due_date"] == new_due and row(ri)["disputed_cents"] == 0
    q = D(invoice_id=ri, kind="rejected", reason="missing_code").json(); rb = act(q["id"], "rebill").json()
    g = jane.get(f"/api/invoices/{rb['draft_id']}").json(); assert g["status"] == "draft" and g["total_cents"] == 29000 and g["lines"][0]["narrative"] == "Draft lease amendment." and g["lines"][0]["worked_tenths"] == 12
    assert row(ri)["status"] == "void" and act(q["id"], "rebill").status_code == 409 and DP.get(q["id"])["outcome"] == "rebilled"
    ni = issue(jane, rb["draft_id"]); assert f"<td>Replaces</td><td>{row(ri)['number']}" in jane.get(f"/invoices/{ni['id']}.html").text and ni["number"] != row(ri)["number"]
    print("5 rejected bills: resubmitted as is with a new due date, or voided and rebilled with edits kept ✓")

    # ---- 6 split bills
    jane.put(f"/api/matters/{joint}/billing", json={"split": [{"client_id": acme, "percent": 60}, {"client_id": ins, "percent": 40}]})
    j1, j2 = entry(jane, 10, acme, joint), entry(pat, 10, acme, joint); outs = issue(jane, bills(jane, acme, joint)["id"])["issued"]     # 600: 360 + 240
    I = next(o for o in outs if o["client_name"] == "Insurer")["id"]; A = next(o for o in outs if o["client_name"] == "Acme")["id"]
    assert D(invoice_id=I, items=[F(j1, 120.01)]).status_code == 400, "only this payer's share can be cut"
    q = D(invoice_id=I, items=[F(j1, 120, "staffing")]).json(); assert row(A)["disputed_cents"] == 0
    act(q["id"], "settle"); assert pay(I).status_code == 200 and pay(A).status_code == 200
    w = RP.work("2026-01-01", "2027-12-31", "matter"); J = next(r for r in w["rows"] if r["name"] == "Joint"); assert (J["billed_cents"], J["client_cut_cents"], J["collected_cents"]) == (60000, 12000, 48000), J
    k1 = entry(jane, 10, acme, joint); outs = issue(jane, bills(jane, acme, joint)["id"])["issued"]; I = next(o for o in outs if o["client_name"] == "Insurer")["id"]
    q = D(invoice_id=I, kind="rejected", reason="format").json(); rb = act(q["id"], "rebill").json(); assert rb["voided"] == 2
    outs2 = issue(jane, rb["draft_id"])["issued"]; assert len(outs2) == 2
    for o in outs2:
        old = next(x for x in outs if x["client_name"] == o["client_name"]); assert f"<td>Replaces</td><td>{old['number']}" in jane.get(f"/invoices/{o['id']}.html").text
    print("6 split bills: each payer disputes only their share; rebilling redoes the whole set ✓")

    # ---- 7 withdraw, void, API, export, retention
    q = D(invoice_id=outs2[0]["id"], items=[{"line_type": "invoice", "amount": 10, "reason": "other"}]).json(); assert act(q["id"], "withdraw").status_code == 200
    assert q["id"] not in [x["id"] for x in jane.get("/api/disputes").json()["disputes"]] and row(outs2[0]["id"])["disputed_cents"] == 0
    q = D(invoice_id=outs2[0]["id"], items=[{"line_type": "invoice", "amount": 10, "reason": "other"}]).json()
    assert jane.delete(f"/api/invoices/{outs2[0]['id']}?reason=x").status_code == 200 and DP.get(q["id"])["outcome"] == "voided"
    tok = {"Authorization": "Bearer " + jane.post("/api/tokens", json={"name": "t", "scopes": ["read", "write"]}).json()["token"]}
    z = {"invoice_id": zi, "items": [{"line_type": "fee", "line_id": a3, "amount_cents": 5000, "reason": "excessive"}]}; k = {**tok, "Idempotency-Key": "d1"}
    r1, r2 = jane.post("/api/v1/disputes", json=z, headers=k), jane.post("/api/v1/disputes", json=z, headers=k); assert r1.status_code == 201 and r1.json()["id"] == r2.json()["id"], r1.text
    ch = jane.get("/api/v1/changes", headers=tok).json(); assert ch["disputes"] and jane.get(f"/api/v1/invoices/{zi}", headers=tok).json()["disputed"] == "50.00"
    assert jane.get("/api/v1/disputes?status=open", headers=tok).status_code == 200 and jane.get("/api/v1/reports/work?by=client", headers=tok).json()["rows"]
    assert jane.get("/api/export?format=csv&entity=disputes").text.count("\n") > 3
    for f in ("json", "xlsx", "zip"): assert jane.get(f"/api/export?format={f}").status_code == 200, f
    db.execute("UPDATE time_entries SET work_date='2015-01-01' WHERE invoice_id=?", (zi,)); db.execute("UPDATE invoices SET issued_date='2015-02-01' WHERE id=?", (zi,))
    el = retention.billing_eligible(); retention.destroy_expired_billing(el["cutoff"]); assert not db.query("SELECT 1 FROM disputes WHERE invoice_id=?", (zi,)) and not db.query("SELECT 1 FROM dispute_items WHERE dispute_id=?", (r1.json()["id"],))
    acts = {a["action"] for a in db.query("SELECT action FROM audit_log")}; assert {"dispute.opened", "dispute.appealed", "dispute.closed", "report.exported"} <= acts and audit.verify()["ok"]
    print("7 withdrawn and voided disputes; API, changes feed, exports, retention and audit trail ✓")
print("ALL OK")
