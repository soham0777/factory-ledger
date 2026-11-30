"""The Section 5 scenario again, this time through the web screens, plus role checks."""
import re

import pytest

from factory_ledger import create_app, ledger, services as S
from factory_ledger.db import connect


@pytest.fixture()
def app(tmp_path):
    return create_app(str(tmp_path / "t.db"))


def login(app, username):
    c = app.test_client()
    r = c.post("/login", data={"username": username, "password": "demo123"})
    assert r.status_code == 302, username
    return c


def db_of(app):
    return connect(app.config["DB_PATH"])


def ids(app):
    db = db_of(app)
    get = lambda sql, *a: db.execute(sql, a).fetchone()[0]
    return {
        "flour": get("SELECT id FROM items WHERE code='RM-FLOUR'"),
        "oil": get("SELECT id FROM items WHERE code='RM-OIL'"),
        "spice": get("SELECT id FROM items WHERE code='RM-SPICE'"),
        "pouch": get("SELECT id FROM items WHERE code='PK-POUCH200'"),
        "carton": get("SELECT id FROM items WHERE code='PK-CARTON20'"),
        "mur": get("SELECT id FROM items WHERE code='FG-MUR200'"),
        "ret_a": get("SELECT id FROM parties WHERE name='Retailer A'"),
        "dist_b": get("SELECT id FROM parties WHERE name='Distributor B'"),
        "supplier": get("SELECT id FROM parties WHERE name='Annapoorna Flour Mills'"),
    }


def test_wrong_password_and_roles(app):
    c = app.test_client()
    assert c.post("/login", data={"username": "admin", "password": "x"}).status_code == 200
    s = login(app, "salesman_a")
    assert s.get("/orders").status_code == 403
    assert s.get("/reports").status_code == 403
    assert s.get("/m").status_code == 200
    a = login(app, "auditor")
    assert a.get("/reports?key=gst").status_code == 200
    assert a.post("/payments", data={"customer_id": 1, "amount": "1"}).status_code == 403
    assert a.get("/m").status_code == 403
    p = login(app, "production")
    assert p.get("/invoices").status_code == 403
    assert app.test_client().get("/dashboard").status_code == 302


def test_benchmark_through_the_screens(app):
    i = ids(app)
    day = "2026-12-01"
    prod = login(app, "production")
    # 1 purchase
    r = prod.post("/purchases", data={"supplier_id": i["supplier"], "date": day, "bill_no": "AFM-1",
                                      "item_id": [i["flour"]], "qty": ["60"], "unit": ["kg"], "rate": ["45"]})
    assert r.status_code == 302
    # 2-3 run form shows the plan, then post actuals (in display units)
    page = prod.get(f"/production/new?product_id={i['mur']}&batches=1").get_data(as_text=True)
    assert "expected output <b>200</b>" in page
    r = prod.post("/production/new", data={
        "product_id": i["mur"], "batches": "1", "date": day, "actual_output": "188",
        f"used_{i['flour']}": "40", f"used_{i['oil']}": "10.5", f"used_{i['spice']}": "1.2",
        f"used_{i['pouch']}": "194", f"used_{i['carton']}": "9", "note": "6 pouches damaged"})
    assert r.status_code == 302 and "/production/" in r.headers["Location"]
    run_page = prod.get(r.headers["Location"]).get_data(as_text=True)
    assert "-6.00%" in run_page and "+5.00%" in run_page
    # 4 salesman A on the phone
    sa = login(app, "salesman_a")
    r = sa.post("/api/orders", json={"customer_id": i["ret_a"], "lines": [{"item_id": i["mur"], "qty": 150}],
                                     "client_uuid": "phone-1"})
    assert r.get_json()["ok"]
    oid = r.get_json()["order_id"]
    # 5 admin approves + invoices + dispatches
    admin = login(app, "admin")
    r = admin.post(f"/orders/{oid}/invoice", data={"date": day})
    iid = int(re.search(r"/invoices/(\d+)", r.headers["Location"]).group(1))
    inv_page = admin.get(f"/invoices/{iid}").get_data(as_text=True)
    assert "7,875.00" in inv_page and "187.50" in inv_page and "wa.me" in inv_page
    assert admin.get(f"/invoices/{iid}.pdf").data[:4] == b"%PDF"
    admin.post(f"/invoices/{iid}/dispatch", data={"date": day})
    db = db_of(app)
    assert ledger.balance(db, i["mur"])[0] == 88
    # 6 salesman B, Karnataka, 120 -> blocked
    sb = login(app, "salesman_b")
    oid_b = sb.post("/api/orders", json={"customer_id": i["dist_b"], "lines": [{"item_id": i["mur"], "qty": 120}]}).get_json()["order_id"]
    page = admin.get(f"/orders/{oid_b}").get_data(as_text=True)
    assert "short 32" in page and "IGST (inter-state)" in page and "1 batch" in page
    r = admin.post(f"/orders/{oid_b}/approve", follow_redirects=True)
    assert "Insufficient finished-goods stock" in r.get_data(as_text=True)
    # 7 payment
    admin.post("/payments", data={"customer_id": i["ret_a"], "invoice_id": iid, "amount": "4000", "mode": "UPI",
                                  "date": day})
    assert S.customer_outstanding(db_of(app), i["ret_a"]) == 387500
    # 8 run costs
    run_id = db_of(app).execute("SELECT id FROM runs").fetchone()[0]
    prod.post(f"/production/{run_id}/costs", data={"labour": "1200", "overhead": "600"})
    assert "31.14" in prod.get(f"/production/{run_id}").get_data(as_text=True)
    # 9 every report renders and exports
    aud = login(app, "auditor")
    for key in ["sales", "sales-customer", "sales-product", "gst", "hsn", "purchases", "stock", "production",
                      "cost", "collections", "outstanding", "audit"]:
        q = f"key={key}&from=2026-12-01&to=2026-12-31"
        assert aud.get(f"/reports?{q}").status_code == 200, key
        assert aud.get(f"/reports/export.csv?{q}").status_code == 200, key
        assert aud.get(f"/reports/export.pdf?{q}").data[:4] == b"%PDF", key
    csv = aud.get("/reports/export.csv?key=stock&from=2026-12-01&to=2026-12-31").get_data(as_text=True)
    assert "RM-FLOUR,Flour,Raw,kg,100,60,40,120" in csv
    for path in ("/dashboard", "/orders", "/invoices", "/payments", "/production", "/purchases", "/stock", "/masters",
                 f"/stock/{i['flour']}"):
        assert login(app, "owner").get(path).status_code == 200, path


def test_offline_retry_is_idempotent(app):
    i = ids(app)
    sa = login(app, "salesman_a")
    body = {"customer_id": i["ret_a"], "lines": [{"item_id": i["mur"], "qty": 5}], "client_uuid": "same",
            "captured_at": "2026-12-01T10:00:00Z"}
    a = sa.post("/api/orders", json=body).get_json()
    b = sa.post("/api/orders", json=body).get_json()
    assert a["order_id"] == b["order_id"]
    assert "taken offline" in sa.get("/m/orders").get_data(as_text=True)
