"""Section 5 of the brief, as assertions. Same service calls as the web app."""
import pytest

from factory_ledger import ledger, services as S
from factory_ledger.benchmark import run_scenario, party, uid
from factory_ledger.money import to_paisa
from factory_ledger.seed import fresh_db


@pytest.fixture()
def db():
    return fresh_db(":memory:")


@pytest.fixture()
def done(db):
    return db, run_scenario(db)


def bal(db, code):
    return ledger.balance(db, S.item_by_code(db, code)["id"])


def test_raw_material_closing_balances(done):
    db, _ = done
    assert bal(db, "RM-FLOUR")[0] == 120000      # 100 + 60 - 40 kg, in g
    assert bal(db, "RM-OIL")[0] == 19500         # 30 - 10.5 L, in ml
    assert bal(db, "RM-SPICE")[0] == 3800
    assert bal(db, "PK-POUCH200")[0] == 306      # 500 - 188 used - 6 damaged
    assert bal(db, "PK-CARTON20")[0] == 21


def test_finished_goods_after_run_and_dispatch(done):
    db, ctx = done
    assert ctx["fg_after_run"] == 238
    assert ctx["fg_after_dispatch"] == 88
    assert bal(db, "FG-MUR200")[0] == 88


def test_variances_flagged(done):
    db, ctx = done
    rv = S.run_view(db, ctx["run_id"])
    assert rv["run"]["expected_output"] == 200 and rv["run"]["actual_output"] == 188
    assert rv["yield_bp"] == -600 and rv["yield_flag"]
    lines = {l["code"]: l for l in rv["lines"]}
    assert lines["RM-OIL"]["variance_bp"] == 500 and lines["RM-OIL"]["flag"]
    assert lines["RM-FLOUR"]["variance_bp"] == 0 and not lines["RM-FLOUR"]["flag"]
    assert lines["PK-CARTON20"]["planned"] == 9   # full cartons for 188 packets


def test_retailer_a_invoice_and_outstanding(done):
    db, ctx = done
    inv = db.execute("SELECT * FROM invoices WHERE id=?", (ctx["invoice_a"],)).fetchone()
    assert inv["number"] == "INV/2026-27/0001"
    assert (inv["taxable_paisa"], inv["cgst_paisa"], inv["sgst_paisa"], inv["igst_paisa"], inv["total_paisa"]) \
        == (750000, 18750, 18750, 0, 787500)
    assert S.customer_outstanding(db, inv["customer_id"]) == 387500


def test_distributor_b_shortage_blocks_approval(done):
    db, ctx = done
    assert ctx["order_b_blocked"] and "short by 32" in ctx["order_b_blocked"]
    assert ctx["order_b_check"]["shortage"] == 32
    assert ctx["order_b_check"]["lines"][0]["batches_needed"] == 1
    assert ctx["order_b_igst_preview"] == (0, 0, 30000)      # 5% IGST on Rs 6,000
    status = db.execute("SELECT status FROM orders WHERE id=?", (ctx["order_b"],)).fetchone()[0]
    assert status == "SUBMITTED"


def test_cost_per_packet_weighted_average(done):
    db, ctx = done
    rv = S.run_view(db, ctx["run_id"])
    lines = {l["code"]: l["value_paisa"] for l in rv["lines"]}
    # flour pool: 100 kg @ 42 + 60 kg @ 45 = Rs 6,900 for 160 kg -> 40 kg = Rs 1,725
    assert lines["RM-FLOUR"] == 172500
    assert rv["run"]["material_paisa"] == 405500
    assert rv["total_paisa"] == 585500
    assert rv["cost_per_packet"] == 3114        # Rs 5,855 / 188


def test_ledger_reconciles_value_to_the_paisa(done):
    db, _ = done
    for code in ("RM-FLOUR", "RM-OIL", "PK-POUCH200", "FG-MUR200"):
        item = S.item_by_code(db, code)
        q, v = ledger.balance(db, item["id"])
        rows = db.execute("SELECT qty, value_paisa FROM stock_moves WHERE item_id=?", (item["id"],)).fetchall()
        assert q == sum(r[0] for r in rows) and v == sum(r[1] for r in rows)
    # flour left: 120 kg worth 6,900 - 1,725
    assert bal(db, "RM-FLOUR")[1] == 517500


def test_stock_ledger_is_append_only(done):
    db, _ = done
    with pytest.raises(Exception, match="append-only"):
        db.execute("UPDATE stock_moves SET qty=0")
    with pytest.raises(Exception, match="append-only"):
        db.execute("DELETE FROM stock_moves")


def test_invoice_cancel_uses_credit_note_and_returns_stock(done):
    db, ctx = done
    with pytest.raises(Exception, match="credit note"):
        db.execute("DELETE FROM invoices")
    S.cancel_invoice(db, uid(db, "admin"), ctx["invoice_a"], "customer returned goods", "2026-12-02")
    assert bal(db, "FG-MUR200")[0] == 238
    cn = db.execute("SELECT * FROM credit_notes").fetchone()
    assert cn["number"] == "CN/2026-27/0001" and cn["amount_paisa"] == 787500
    # Rs 4,000 was paid against a cancelled invoice -> customer is in credit
    assert S.customer_outstanding(db, party(db, "Retailer A")) == -400000


def test_cannot_issue_more_than_stock(db):
    mur = S.item_by_code(db, "FG-MUR200")
    flour = S.item_by_code(db, "RM-FLOUR")
    with pytest.raises(ledger.InsufficientStock):
        S.create_run(db, uid(db, "production"), mur["id"], "3", 600, {}, "2026-12-01")  # needs 120 kg flour
    assert bal(db, "RM-FLOUR")[0] == 100000          # nothing half-posted
    assert db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_offline_resend_does_not_duplicate(db):
    mur = S.item_by_code(db, "FG-MUR200")
    a = S.place_order(db, uid(db, "salesman_a"), party(db, "Retailer A"), [(mur["id"], 10)], client_uuid="x-1")
    b = S.place_order(db, uid(db, "salesman_a"), party(db, "Retailer A"), [(mur["id"], 10)], client_uuid="x-1")
    assert a == b
    assert db.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == 1


def test_committed_stock_is_reserved(db):
    mur = S.item_by_code(db, "FG-MUR200")
    admin = uid(db, "admin")
    o1 = S.place_order(db, uid(db, "salesman_a"), party(db, "Retailer A"), [(mur["id"], 40)])
    S.approve_order(db, admin, o1)                        # 40 of the 50 opening packets promised
    o2 = S.place_order(db, uid(db, "salesman_b"), party(db, "Distributor B"), [(mur["id"], 20)])
    assert S.order_check(db, o2)["shortage"] == 10


def test_audit_log_records_cost_edit(done):
    db, ctx = done
    S.set_run_costs(db, uid(db, "production"), ctx["run_id"], to_paisa("1300"), to_paisa("600"))
    row = db.execute("SELECT * FROM audit_log WHERE action='set_costs' ORDER BY id DESC LIMIT 1").fetchone()
    assert '"labour": 120000' in row["detail"] and '"labour": 130000' in row["detail"]
    assert S.run_view(db, ctx["run_id"])["total_paisa"] == 595500
