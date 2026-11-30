"""Runs the Section 5 benchmark end to end through the same service layer the
web app uses, then prints every check from the brief.

    python -m factory_ledger.benchmark                 # throwaway in-memory DB
    python -m factory_ledger.benchmark instance/factory.db   # leave the data in place for the UI
"""
import sys

from . import ledger, services as S
from .money import rs, fmt_bp, to_paisa
from .seed import fresh_db
from .units import fmt_qty

DAY = "2026-12-01"


def uid(db, username):
    return db.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()[0]


def party(db, name):
    return db.execute("SELECT id FROM parties WHERE name=?", (name,)).fetchone()[0]


def run_scenario(db, day=DAY):
    item = lambda code: S.item_by_code(db, code)
    flour, oil, spice = item("RM-FLOUR"), item("RM-OIL"), item("RM-SPICE")
    pouch, carton, mur = item("PK-POUCH200"), item("PK-CARTON20"), item("FG-MUR200")
    admin, prod = uid(db, "admin"), uid(db, "production")
    ctx = {}

    # 1. purchase 60 kg flour at Rs 45/kg
    S.record_purchase(db, prod, party(db, "Annapoorna Flour Mills"), day,
                      [{"item_id": flour["id"], "qty": "60", "unit": "kg", "rate": "45"}], bill_no="AFM-1182")

    # 2-3. one batch; 40 kg flour, 10.5 L oil, 1.2 kg spice; 188 good packets,
    #      6 pouches damaged (194 pouches used), 9 cartons used
    run_id = S.create_run(db, prod, mur["id"], "1", 188, {
        flour["id"]: 40000, oil["id"]: 10500, spice["id"]: 1200,
        pouch["id"]: 188 + 6, carton["id"]: 9,
    }, day, note="6 pouches damaged at sealing")
    ctx["fg_after_run"] = ledger.balance(db, mur["id"])[0]

    # 4. Salesman A, Retailer A, 150 packets
    o1 = S.place_order(db, uid(db, "salesman_a"), party(db, "Retailer A"), [(mur["id"], 150)],
                       client_uuid="bench-order-a", day=day)
    # 5. approve, invoice (CGST+SGST), dispatch
    S.approve_order(db, admin, o1)
    inv_a = S.raise_invoice(db, admin, o1, day)
    S.dispatch(db, admin, inv_a, day)
    ctx["fg_after_dispatch"] = ledger.balance(db, mur["id"])[0]

    # 6. Salesman B, Distributor B (Karnataka), 120 packets -> not enough stock
    o2 = S.place_order(db, uid(db, "salesman_b"), party(db, "Distributor B"), [(mur["id"], 120)],
                       client_uuid="bench-order-b", day=day)
    try:
        S.approve_order(db, admin, o2)
        ctx["order_b_blocked"] = None
    except S.BusinessError as e:
        ctx["order_b_blocked"] = str(e)
    ctx["order_b_check"] = S.order_check(db, o2)
    ctx["order_b_igst_preview"] = S.gst_split(120 * mur["sale_paisa"], mur["gst_bp"], intra=False)

    # 7. Rs 4,000 from Retailer A
    S.record_payment(db, admin, party(db, "Retailer A"), to_paisa("4000"), day, "UPI", "UPI-REF-0001", inv_a)

    # 8. labour Rs 1,200 and gas/power Rs 600 for the run
    S.set_run_costs(db, prod, run_id, to_paisa("1200"), to_paisa("600"))

    ctx.update(run_id=run_id, invoice_a=inv_a, order_b=o2)
    return ctx


def results(db, ctx):
    item = lambda code: S.item_by_code(db, code)
    bal = lambda code: ledger.balance(db, item(code)["id"])[0]
    inv = db.execute("SELECT * FROM invoices WHERE id=?", (ctx["invoice_a"],)).fetchone()
    rv = S.run_view(db, ctx["run_id"])
    oil_line = next(l for l in rv["lines"] if l["code"] == "RM-OIL")
    chk = ctx["order_b_check"]
    cgst, sgst, igst = ctx["order_b_igst_preview"]
    out = [
        ("Flour closing balance", "120 kg", fmt_qty(bal("RM-FLOUR"), "g")),
        ("Oil closing balance", "19.5 L", fmt_qty(bal("RM-OIL"), "ml")),
        ("Pouches closing balance", "306", str(bal("PK-POUCH200"))),
        ("Finished goods after run", "238 packets", f"{ctx['fg_after_run']} packets"),
        ("Finished goods after Retailer A dispatch", "88 packets", f"{ctx['fg_after_dispatch']} packets"),
        ("Yield variance", "188 vs 200, -6%, flagged",
         f"{rv['run']['actual_output']} vs {rv['run']['expected_output']}, {fmt_bp(rv['yield_bp'])}, "
         f"{'flagged' if rv['yield_flag'] else 'not flagged'}"),
        ("Oil consumption variance", "+5%, flagged",
         f"{fmt_bp(oil_line['variance_bp'])}, {'flagged' if oil_line['flag'] else 'not flagged'}"),
        ("Retailer A invoice", "7,500 + 187.50 + 187.50 = 7,875",
         f"{rs(inv['taxable_paisa'])} + {rs(inv['cgst_paisa'])} + {rs(inv['sgst_paisa'])} = {rs(inv['total_paisa'])}"),
        ("Retailer A outstanding", "3,875", rs(S.customer_outstanding(db, inv["customer_id"]))),
        ("Distributor B order", "shortage 32 flagged; IGST if invoiced",
         f"shortage {chk['shortage']} {'flagged (approval blocked)' if ctx['order_b_blocked'] else 'NOT blocked'}; "
         f"IGST {rs(igst)} (CGST {rs(cgst)}, SGST {rs(sgst)})"),
        ("Cost per packet", "own figure",
         f"Rs {rs(rv['cost_per_packet'])} (weighted average; run labour+gas charged to the run) "
         f"-> margin Rs {rs(rv['margin_per_packet'])} ({fmt_bp(rv['margin_bp'])}) on Rs 50"),
    ]
    return out, rv


def main(argv):
    path = argv[1] if len(argv) > 1 else ":memory:"
    db = fresh_db(path)
    ctx = run_scenario(db)
    rows, rv = results(db, ctx)
    w = max(len(r[0]) for r in rows)
    print("Section 5 benchmark\n")
    for check, expected, actual in rows:
        print(f"{check:<{w}}  expected: {expected}\n{'':<{w}}  actual:   {actual}\n")
    print("Run lines (planned vs actual):")
    for l in rv["lines"]:
        print(f"  {l['name']:<28} planned {fmt_qty(l['planned'], l['base_unit']):>10}  actual "
              f"{fmt_qty(l['actual'], l['base_unit']):>10}  {fmt_bp(l['variance_bp']):>8}"
              f"{'  FLAG' if l['flag'] else ''}  cost Rs {rs(l['value_paisa'])}")
    r = rv["run"]
    print(f"  material Rs {rs(r['material_paisa'])} + labour Rs {rs(r['labour_paisa'])} + gas/power "
          f"Rs {rs(r['overhead_paisa'])} = Rs {rs(rv['total_paisa'])} / {r['actual_output']} packets")
    if path != ":memory:":
        print(f"\nData left in {path} - log in and open Reports to see the month.")


if __name__ == "__main__":
    main(sys.argv)
