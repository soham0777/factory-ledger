"""Monthly reports for the accountant and auditor.

Each report returns {"title", "columns": [(label, kind)], "rows", "totals", "note"}.
Cell kinds: text, int, money (paisa), qty (Decimal in display unit), pct (basis points).
The same structure renders to HTML, CSV and PDF, so the three never disagree.
"""
from collections import defaultdict
from datetime import date as Date
from decimal import Decimal

from . import ledger, services as S
from .money import pct_bp
from .units import from_base, unit_label

RANGE = "substr({col},1,10) BETWEEN ? AND ?"


def _r(title, columns, rows, totals=None, note=None):
    return {"title": title, "columns": columns, "rows": rows, "totals": totals, "note": note}


def _sum(rows, idx):
    return sum(r[idx] or 0 for r in rows)


# ---------------------------------------------------------------- sales

def sales_register(db, f, t):
    rows = []
    for i in db.execute(
            "SELECT i.*, p.name customer, p.gstin FROM invoices i JOIN parties p ON p.id=i.customer_id"
            f" WHERE {RANGE.format(col='i.date')} ORDER BY i.fy, i.seq", (f, t)):
        rows.append([i["number"], i["date"], i["customer"], i["gstin"] or "Unregistered", i["place_of_supply"],
                     i["taxable_paisa"], i["cgst_paisa"], i["sgst_paisa"], i["igst_paisa"], i["total_paisa"],
                     i["status"] + (" (dispatched)" if i["dispatched_at"] else "")])
    cols = [("Invoice", "text"), ("Date", "text"), ("Customer", "text"), ("GSTIN", "text"),
            ("Place of supply", "text"), ("Taxable", "money"), ("CGST", "money"), ("SGST", "money"),
            ("IGST", "money"), ("Invoice value", "money"), ("Status", "text")]
    totals = ["Total", "", "", "", ""] + [_sum(rows, k) for k in range(5, 10)] + [""]
    cn = db.execute(f"SELECT COALESCE(SUM(amount_paisa),0) FROM credit_notes WHERE {RANGE.format(col='date')}",
                    (f, t)).fetchone()[0]
    note = f"Credit notes in this period reduce sales by {cn / 100:.2f}." if cn else None
    return _r("Sales register", cols, rows, totals, note)


def sales_by_customer(db, f, t):
    rows = [[r["name"], r["kind"].title(), r["state"], r["n"], r["qty"], r["taxable"], r["tax"], r["total"]]
            for r in db.execute(
                "SELECT p.name, p.kind, p.state, COUNT(DISTINCT i.id) n, SUM(il.qty) qty,"
                " SUM(il.taxable_paisa) taxable, SUM(il.cgst_paisa+il.sgst_paisa+il.igst_paisa) tax,"
                " SUM(il.taxable_paisa+il.cgst_paisa+il.sgst_paisa+il.igst_paisa) total"
                " FROM invoices i JOIN invoice_lines il ON il.invoice_id=i.id JOIN parties p ON p.id=i.customer_id"
                f" WHERE i.status='POSTED' AND {RANGE.format(col='i.date')} GROUP BY p.id ORDER BY total DESC", (f, t))]
    cols = [("Customer", "text"), ("Type", "text"), ("State", "text"), ("Invoices", "int"), ("Packets", "int"),
            ("Taxable", "money"), ("GST", "money"), ("Total", "money")]
    return _r("Customer-wise sales", cols, rows, ["Total", "", "", _sum(rows, 3), _sum(rows, 4),
                                                   _sum(rows, 5), _sum(rows, 6), _sum(rows, 7)],
              "Excludes cancelled invoices.")


def sales_by_product(db, f, t):
    rows = [[r["code"], r["name"], r["hsn"], r["qty"], r["taxable"], r["tax"], r["total"]]
            for r in db.execute(
                "SELECT it.code, it.name, it.hsn, SUM(il.qty) qty, SUM(il.taxable_paisa) taxable,"
                " SUM(il.cgst_paisa+il.sgst_paisa+il.igst_paisa) tax,"
                " SUM(il.taxable_paisa+il.cgst_paisa+il.sgst_paisa+il.igst_paisa) total"
                " FROM invoices i JOIN invoice_lines il ON il.invoice_id=i.id JOIN items it ON it.id=il.item_id"
                f" WHERE i.status='POSTED' AND {RANGE.format(col='i.date')} GROUP BY it.id ORDER BY total DESC", (f, t))]
    cols = [("Code", "text"), ("Product", "text"), ("HSN", "text"), ("Packets", "int"),
            ("Taxable", "money"), ("GST", "money"), ("Total", "money")]
    return _r("Product-wise sales", cols, rows, ["Total", "", "", _sum(rows, 3), _sum(rows, 4),
                                                  _sum(rows, 5), _sum(rows, 6)], "Excludes cancelled invoices.")


def gst_summary(db, f, t):
    """Outward supplies grouped the way GSTR-1 and GSTR-3B ask for them."""
    groups = defaultdict(lambda: [0, 0, 0, 0, 0])
    for r in db.execute(
            "SELECT i.id, i.intra, p.gstin, il.gst_bp, il.taxable_paisa, il.cgst_paisa, il.sgst_paisa, il.igst_paisa"
            " FROM invoices i JOIN invoice_lines il ON il.invoice_id=i.id JOIN parties p ON p.id=i.customer_id"
            f" WHERE {RANGE.format(col='i.date')}", (f, t)):
        b2b = bool(r["gstin"])
        if b2b:
            section = "B2B (GSTR-1 table 4A)"
        else:
            section = "B2C small (GSTR-1 table 7)"
        supply = "Intra-state" if r["intra"] else "Inter-state"
        g = groups[(section, supply, r["gst_bp"])]
        g[0] += r["taxable_paisa"]; g[1] += r["cgst_paisa"]; g[2] += r["sgst_paisa"]; g[3] += r["igst_paisa"]
    rows = [[sec, sup, Decimal(bp) / 100, *v[:4], sum(v[:4])] for (sec, sup, bp), v in sorted(groups.items())]
    for cn in db.execute(
            "SELECT cn.number, cn.amount_paisa, i.taxable_paisa, i.cgst_paisa, i.sgst_paisa, i.igst_paisa, i.intra"
            " FROM credit_notes cn JOIN invoices i ON i.id=cn.invoice_id"
            f" WHERE {RANGE.format(col='cn.date')}", (f, t)):
        rows.append([f"Credit note {cn['number']} (GSTR-1 table 9B)", "Intra-state" if cn["intra"] else "Inter-state",
                     "", -cn["taxable_paisa"], -cn["cgst_paisa"], -cn["sgst_paisa"], -cn["igst_paisa"],
                     -cn["amount_paisa"]])
    cols = [("Section", "text"), ("Supply", "text"), ("GST rate %", "qty"), ("Taxable", "money"),
            ("CGST", "money"), ("SGST", "money"), ("IGST", "money"), ("Total", "money")]
    totals = ["Net outward supplies (GSTR-3B 3.1(a))", "", ""] + [_sum(rows, k) for k in range(3, 8)]
    return _r("GST summary of outward supplies", cols, rows, totals,
              "Finished goods at 5%, HSN 21069099. Inter-state = place of supply outside Tamil Nadu (33).")


def hsn_summary(db, f, t):
    rows = [[r["hsn"], r["name"], "NOS", r["qty"], r["taxable"], r["igst"], r["cgst"], r["sgst"],
             r["taxable"] + r["igst"] + r["cgst"] + r["sgst"]]
            for r in db.execute(
                "SELECT il.hsn, it.name, SUM(il.qty) qty, SUM(il.taxable_paisa) taxable, SUM(il.igst_paisa) igst,"
                " SUM(il.cgst_paisa) cgst, SUM(il.sgst_paisa) sgst FROM invoices i"
                " JOIN invoice_lines il ON il.invoice_id=i.id JOIN items it ON it.id=il.item_id"
                f" WHERE i.status='POSTED' AND {RANGE.format(col='i.date')} GROUP BY il.hsn, it.id", (f, t))]
    cols = [("HSN", "text"), ("Description", "text"), ("UQC", "text"), ("Qty", "int"), ("Taxable", "money"),
            ("IGST", "money"), ("CGST", "money"), ("SGST", "money"), ("Total", "money")]
    return _r("HSN-wise summary (GSTR-1 table 12)", cols, rows,
              ["Total", "", "", _sum(rows, 3)] + [_sum(rows, k) for k in range(4, 9)])


# ---------------------------------------------------------------- purchases

def purchase_register(db, f, t):
    rows = [[r["number"], r["date"], r["supplier"], r["gstin"] or "", r["bill_no"] or "", r["item"],
             Decimal(r["unit_qty"]), r["unit"], r["rate_paisa"], r["amount_paisa"]]
            for r in db.execute(
                "SELECT pu.number, pu.date, pu.bill_no, p.name supplier, p.gstin, i.name item, pl.unit_qty, pl.unit,"
                " pl.rate_paisa, pl.amount_paisa FROM purchases pu JOIN purchase_lines pl ON pl.purchase_id=pu.id"
                " JOIN parties p ON p.id=pu.supplier_id JOIN items i ON i.id=pl.item_id"
                f" WHERE {RANGE.format(col='pu.date')} ORDER BY pu.number, pl.id", (f, t))]
    cols = [("Purchase", "text"), ("Date", "text"), ("Supplier", "text"), ("GSTIN", "text"), ("Bill no", "text"),
            ("Item", "text"), ("Qty", "qty"), ("Unit", "text"), ("Rate", "money"), ("Amount", "money")]
    return _r("Purchase register", cols, rows, ["Total"] + [""] * 8 + [_sum(rows, 9)],
              "Amounts before input GST (input tax credit is out of scope for this prototype).")


# ---------------------------------------------------------------- stock

def _movement(db, item_id, f, t):
    q0 = db.execute("SELECT COALESCE(SUM(qty),0), COALESCE(SUM(value_paisa),0) FROM stock_moves"
                    " WHERE item_id=? AND substr(ts,1,10) < ?", (item_id, f)).fetchone()
    rin = db.execute("SELECT COALESCE(SUM(qty),0) FROM stock_moves WHERE item_id=? AND qty>0 AND "
                     + RANGE.format(col="ts"), (item_id, f, t)).fetchone()[0]
    rout = db.execute("SELECT COALESCE(SUM(-qty),0) FROM stock_moves WHERE item_id=? AND qty<0 AND "
                      + RANGE.format(col="ts"), (item_id, f, t)).fetchone()[0]
    q1 = db.execute("SELECT COALESCE(SUM(qty),0), COALESCE(SUM(value_paisa),0) FROM stock_moves"
                    " WHERE item_id=? AND substr(ts,1,10) <= ?", (item_id, t)).fetchone()
    return q0[0], rin, rout, q1[0], q1[1]


def stock_summary(db, f, t, kind=None):
    rows = []
    sql = "SELECT * FROM items WHERE active=1" + (" AND kind=?" if kind else "") + \
          " ORDER BY CASE kind WHEN 'RAW' THEN 0 WHEN 'PACK' THEN 1 ELSE 2 END, code"
    for it in db.execute(sql, (kind,) if kind else ()):
        op, rin, rout, cl, val = _movement(db, it["id"], f, t)
        assert op + rin - rout == cl, f"ledger does not reconcile for {it['code']}"
        bu = it["base_unit"]
        low = "LOW" if cl < it["reorder_level"] else ""
        rows.append([it["code"], it["name"], {"RAW": "Raw", "PACK": "Packaging", "FG": "Finished"}[it["kind"]],
                     it["display_unit"], from_base(op, bu), from_base(rin, bu), from_base(rout, bu), from_base(cl, bu),
                     val, low])
    cols = [("Code", "text"), ("Item", "text"), ("Type", "text"), ("Unit", "text"), ("Opening", "qty"),
            ("Receipts", "qty"), ("Issues / sales", "qty"), ("Closing", "qty"), ("Closing value", "money"),
            ("Reorder", "text")]
    return _r("Stock summary", cols, rows, ["Total"] + [""] * 7 + [_sum(rows, 8), ""],
              "Opening + receipts - issues = closing, computed from the stock ledger. "
              "Valuation: moving weighted average.")


DOC_LABEL = {"OPENING": "Opening", "PURCHASE": "Purchase", "RUN_ISSUE": "Issue to production",
             "RUN_OUTPUT": "Production output", "RUN_COST": "Run cost (labour/overhead)",
             "DISPATCH": "Dispatch", "RETURN": "Return (credit note)", "ADJUST": "Adjustment"}


def stock_ledger(db, item_id, f, t):
    it = S.get_item(db, item_id)
    bu = it["base_unit"]
    q, v = db.execute("SELECT COALESCE(SUM(qty),0), COALESCE(SUM(value_paisa),0) FROM stock_moves"
                      " WHERE item_id=? AND substr(ts,1,10) < ?", (item_id, f)).fetchone()
    rows = [["", "Opening balance", "", "", None, None, from_base(q, bu), None, v]]
    for m in db.execute("SELECT m.*, u.username FROM stock_moves m LEFT JOIN users u ON u.id=m.user_id"
                        f" WHERE m.item_id=? AND {RANGE.format(col='m.ts')} ORDER BY m.ts, m.id", (item_id, f, t)):
        q += m["qty"]
        v += m["value_paisa"]
        rows.append([m["ts"].replace("T", " "), DOC_LABEL[m["doc_type"]], m["doc_ref"],
                     (m["note"] or "") + (f" [{m['username']}]" if m["username"] else ""),
                     from_base(m["qty"], bu) if m["qty"] > 0 else None,
                     from_base(-m["qty"], bu) if m["qty"] < 0 else None,
                     from_base(q, bu), m["value_paisa"], v])
    cols = [("When", "text"), ("Movement", "text"), ("Source document", "text"), ("Note / user", "text"),
            (f"In ({it['display_unit']})", "qty"), (f"Out ({it['display_unit']})", "qty"), ("Balance", "qty"),
            ("Value change", "money"), ("Balance value", "money")]
    return _r(f"Stock ledger - {it['name']}", cols, rows, None,
              "Every row links to the document that caused it. The ledger is append-only.")


# ---------------------------------------------------------------- production

def production_report(db, f, t):
    rows = []
    for r in db.execute(f"SELECT id FROM runs WHERE {RANGE.format(col='date')} ORDER BY number", (f, t)):
        rv = S.run_view(db, r["id"])
        run = rv["run"]
        rows.append([run["number"], run["date"], run["product"], "Output (packets)", "packets",
                     Decimal(run["expected_output"]), Decimal(run["actual_output"]),
                     Decimal(rv["yield_variance"]), rv["yield_bp"], "FLAG" if rv["yield_flag"] else "", None])
        for ln in rv["lines"]:
            bu = ln["base_unit"]
            rows.append([run["number"], run["date"], run["product"], ln["name"], unit_label(bu),
                         from_base(ln["planned"], bu), from_base(ln["actual"], bu), from_base(ln["variance"], bu),
                         ln["variance_bp"], "FLAG" if ln["flag"] else "", ln["value_paisa"]])
    cols = [("Run", "text"), ("Date", "text"), ("Product", "text"), ("Line", "text"), ("Unit", "text"),
            ("Planned", "qty"), ("Actual", "qty"), ("Variance", "qty"), ("Variance %", "pct"), ("Alert", "text"),
            ("Cost", "money")]
    tol = S.tolerance_bp(db)
    return _r("Production report - planned vs actual", cols, rows, None,
              f"Alert when |variance| > {tol / 100:.2f}%. Raw materials are planned per batch; "
              "pouches and cartons are planned per good packet made (cartons: full cartons only). "
              "Actual above planned = extra use or wastage.")


def cost_per_packet(db, f, t):
    rows = []
    for r in db.execute(f"SELECT id FROM runs WHERE {RANGE.format(col='date')} ORDER BY number", (f, t)):
        rv = S.run_view(db, r["id"])
        run = rv["run"]
        rows.append([run["number"], run["date"], run["product"], run["actual_output"], run["material_paisa"],
                     run["labour_paisa"], run["overhead_paisa"], rv["total_paisa"], rv["cost_per_packet"],
                     run["sale_paisa"], rv["margin_per_packet"], rv["margin_bp"]])
    cols = [("Run", "text"), ("Date", "text"), ("Product", "text"), ("Good packets", "int"),
            ("Materials", "money"), ("Labour", "money"), ("Gas / power", "money"), ("Total cost", "money"),
            ("Cost / packet", "money"), ("Selling price", "money"), ("Margin / packet", "money"), ("Margin %", "pct")]
    return _r("Cost per packet", cols, rows, None,
              "Materials at moving weighted-average cost. Labour and gas/power are entered per run and charged "
              "to that run's product. Cost is spread over good packets only, so wastage raises the cost per packet.")


# ---------------------------------------------------------------- money in

def collections(db, f, t):
    rows = [[r["number"], r["date"], r["customer"], r["invoice"] or "On account", r["mode"], r["ref"] or "",
             r["amount_paisa"]]
            for r in db.execute(
                "SELECT pm.*, p.name customer, i.number invoice FROM payments pm JOIN parties p ON p.id=pm.customer_id"
                f" LEFT JOIN invoices i ON i.id=pm.invoice_id WHERE {RANGE.format(col='pm.date')} ORDER BY pm.number",
                (f, t))]
    cols = [("Receipt", "text"), ("Date", "text"), ("Customer", "text"), ("Against", "text"), ("Mode", "text"),
            ("Reference", "text"), ("Amount", "money")]
    return _r("Payments and collections", cols, rows, ["Total"] + [""] * 5 + [_sum(rows, 6)])


def outstanding(db, as_of):
    """Receivables by customer with ageing. Payments are matched to the invoice they name
    first, then to the oldest open invoices (FIFO)."""
    asof = Date.fromisoformat(as_of)
    rows = []
    for c in db.execute("SELECT * FROM parties WHERE kind<>'SUPPLIER' ORDER BY name"):
        invs = db.execute(
            "SELECT i.id, i.date, i.total_paisa - COALESCE(cn.amount_paisa,0) due FROM invoices i"
            " LEFT JOIN credit_notes cn ON cn.invoice_id=i.id AND cn.date<=?"
            " WHERE i.customer_id=? AND i.date<=? ORDER BY i.date, i.id", (as_of, c["id"], as_of)).fetchall()
        open_ = {r["id"]: [r["date"], r["due"]] for r in invs}
        pays = db.execute("SELECT invoice_id, amount_paisa FROM payments WHERE customer_id=? AND date<=?"
                          " ORDER BY invoice_id IS NULL, date, id", (c["id"], as_of)).fetchall()
        advance = 0
        for p in pays:
            amt = p["amount_paisa"]
            if p["invoice_id"] in open_:
                take = min(amt, max(0, open_[p["invoice_id"]][1]))
                open_[p["invoice_id"]][1] -= take
                amt -= take
            for k in open_:
                if amt <= 0:
                    break
                take = min(amt, max(0, open_[k][1]))
                open_[k][1] -= take
                amt -= take
            advance += amt
        buckets = [0, 0, 0, 0]
        for d, due in open_.values():
            if due <= 0:
                continue
            age = (asof - Date.fromisoformat(d)).days
            buckets[0 if age <= 30 else 1 if age <= 60 else 2 if age <= 90 else 3] += due
        total = sum(buckets) - advance
        if any(buckets) or advance:
            rows.append([c["name"], c["state"], *buckets, -advance if advance else 0, total])
    cols = [("Customer", "text"), ("State", "text"), ("0-30 days", "money"), ("31-60 days", "money"),
            ("61-90 days", "money"), ("Over 90 days", "money"), ("Advance / credit", "money"),
            ("Outstanding", "money")]
    return _r(f"Outstanding receivables as on {as_of}", cols, rows,
              ["Total", ""] + [_sum(rows, k) for k in range(2, 8)])


def audit_trail(db, f, t):
    rows = [[r["ts"].replace("T", " "), r["username"] or "system", r["action"], r["entity"], r["entity_id"] or "",
             (r["detail"] or "")[:300]]
            for r in db.execute("SELECT a.*, u.username FROM audit_log a LEFT JOIN users u ON u.id=a.user_id"
                                f" WHERE {RANGE.format(col='a.ts')} ORDER BY a.id DESC", (f, t))]
    cols = [("When", "text"), ("User", "text"), ("Action", "text"), ("Entity", "text"), ("Id", "text"),
            ("Detail", "text")]
    return _r("Audit trail", cols, rows)


REPORTS = {
    "sales": ("Sales register", sales_register),
    "sales-customer": ("Customer-wise sales", sales_by_customer),
    "sales-product": ("Product-wise sales", sales_by_product),
    "gst": ("GST summary (GSTR-1 / 3B)", gst_summary),
    "hsn": ("HSN summary (GSTR-1 table 12)", hsn_summary),
    "purchases": ("Purchase register", purchase_register),
    "stock": ("Stock summary", stock_summary),
    "production": ("Production: planned vs actual", production_report),
    "cost": ("Cost per packet", cost_per_packet),
    "collections": ("Payments and collections", collections),
    "outstanding": ("Outstanding with ageing", None),
    "audit": ("Audit trail", audit_trail),
}


def build(db, key, f, t, item_id=None):
    if key == "outstanding":
        return outstanding(db, t)
    if key == "ledger":
        return stock_ledger(db, item_id, f, t)
    return REPORTS[key][1](db, f, t)
