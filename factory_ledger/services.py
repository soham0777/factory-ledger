"""Business operations. Each public function is one transaction:
it either posts everything (documents, stock moves, audit entry) or nothing.

The web layer and the benchmark script both call these functions, so the
numbers in the demo and the numbers in the tests come from the same code.
"""
import json
import math
from decimal import Decimal, ROUND_HALF_UP

from . import ledger
from .ledger import InsufficientStock, now, today
from .money import dec, mul_div, pct_bp, to_paisa
from .units import to_base


class BusinessError(Exception):
    pass


# ---------------------------------------------------------------- helpers


def ts_for(day: str | None) -> str:
    """Ledger timestamp for a business date: that date + the current clock time."""
    t = now()
    return f"{day}T{t[11:]}" if day else t


def setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def tolerance_bp(db) -> int:
    return int(setting(db, "variance_tolerance_bp", "300"))


def audit(db, user_id, action, entity, entity_id=None, **detail):
    db.execute(
        "INSERT INTO audit_log(ts,user_id,action,entity,entity_id,detail) VALUES(?,?,?,?,?,?)",
        (now(), user_id, action, entity, entity_id, json.dumps(detail, default=str) if detail else None),
    )


def fy_of(day: str) -> str:
    """Indian financial year, April to March: 2026-12-01 -> '2026-27'."""
    y, m = int(day[:4]), int(day[5:7])
    start = y if m >= 4 else y - 1
    return f"{start}-{str(start + 1)[2:]}"


def next_number(db, table: str, prefix: str, day: str) -> str:
    fy = fy_of(day)
    like = f"{prefix}/{fy}/%"
    row = db.execute(f"SELECT number FROM {table} WHERE number LIKE ? ORDER BY number DESC LIMIT 1",
                     (like,)).fetchone()
    seq = int(row[0].rsplit("/", 1)[1]) + 1 if row else 1
    return f"{prefix}/{fy}/{seq:04d}"


def get_item(db, item_id):
    row = db.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise BusinessError(f"item {item_id} not found")
    return row


def item_by_code(db, code):
    row = db.execute("SELECT * FROM items WHERE code=?", (code,)).fetchone()
    if not row:
        raise BusinessError(f"item {code} not found")
    return row


def get_party(db, party_id):
    row = db.execute("SELECT * FROM parties WHERE id=?", (party_id,)).fetchone()
    if not row:
        raise BusinessError(f"party {party_id} not found")
    return row


def active_bom(db, product_id):
    bom = db.execute("SELECT * FROM boms WHERE product_id=? AND active=1 ORDER BY id DESC LIMIT 1",
                     (product_id,)).fetchone()
    if not bom:
        raise BusinessError("this product has no active BOM")
    lines = db.execute(
        "SELECT bl.*, i.name, i.code, i.kind, i.base_unit FROM bom_lines bl JOIN items i ON i.id=bl.item_id"
        " WHERE bl.bom_id=? ORDER BY bl.id", (bom["id"],)).fetchall()
    return bom, lines


# ---------------------------------------------------------------- masters

def create_item(db, user_id, code, name, kind, base_unit, display_unit, hsn=None, gst_bp=0,
                sale_paisa=None, carton_size=None, reorder_level=0):
    with db:
        cur = db.execute(
            "INSERT INTO items(code,name,kind,base_unit,display_unit,hsn,gst_bp,sale_paisa,carton_size,reorder_level)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (code, name, kind, base_unit, display_unit, hsn, gst_bp, sale_paisa, carton_size, reorder_level))
        audit(db, user_id, "create", "item", cur.lastrowid, code=code, name=name)
        return cur.lastrowid


def update_item(db, user_id, item_id, **fields):
    allowed = {"name", "hsn", "gst_bp", "sale_paisa", "carton_size", "reorder_level", "active"}
    fields = {k: v for k, v in fields.items() if k in allowed}
    old = dict(get_item(db, item_id))
    with db:
        for k, v in fields.items():
            db.execute(f"UPDATE items SET {k}=? WHERE id=?", (v, item_id))
        audit(db, user_id, "update", "item", item_id,
              old={k: old[k] for k in fields}, new=fields)


def create_party(db, user_id, kind, name, state_code, state, gstin=None, phone=None, email=None,
                 salesman_id=None):
    with db:
        cur = db.execute(
            "INSERT INTO parties(kind,name,gstin,state_code,state,phone,email,salesman_id) VALUES(?,?,?,?,?,?,?,?)",
            (kind, name, gstin or None, state_code, state, phone, email, salesman_id))
        audit(db, user_id, "create", "party", cur.lastrowid, kind=kind, name=name)
        return cur.lastrowid


def set_bom(db, user_id, product_id, batch_output, lines):
    """Replace a product's BOM with a new version. Old versions stay, so past runs
    still point at the recipe they were made with.
    lines: [(item_id, qty_per_batch_base, basis, rounding)]"""
    if batch_output <= 0 or not lines:
        raise BusinessError("a BOM needs a positive batch output and at least one line")
    with db:
        db.execute("UPDATE boms SET active=0 WHERE product_id=?", (product_id,))
        cur = db.execute("INSERT INTO boms(product_id,batch_output,active,created_at) VALUES(?,?,1,?)",
                         (product_id, batch_output, now()))
        bom_id = cur.lastrowid
        for item_id, qty, basis, rounding in lines:
            db.execute("INSERT INTO bom_lines(bom_id,item_id,qty_per_batch,basis,rounding) VALUES(?,?,?,?,?)",
                       (bom_id, item_id, qty, basis, rounding))
        audit(db, user_id, "set_bom", "item", product_id, bom_id=bom_id, batch_output=batch_output,
              lines=[list(l) for l in lines])
        return bom_id


def post_opening(db, user_id, item_id, qty, value_paisa, as_of: str):
    """Opening balance, dated the second before the period starts."""
    item = get_item(db, item_id)
    with db:
        ledger.receive(db, item, qty, value_paisa, "OPENING", 0, "Opening balance", user_id,
                       ts=f"{as_of}T23:59:59")
        audit(db, user_id, "opening", "item", item_id, qty=qty, value_paisa=value_paisa)


# ---------------------------------------------------------------- purchases

def record_purchase(db, user_id, supplier_id, day, lines, bill_no=None):
    """lines: [{'item_id', 'qty', 'unit', 'rate'}] - qty and rate (Rs per unit) as typed."""
    supplier = get_party(db, supplier_id)
    if supplier["kind"] != "SUPPLIER":
        raise BusinessError("purchases must be from a supplier")
    if not lines:
        raise BusinessError("a purchase needs at least one line")
    with db:
        number = next_number(db, "purchases", "PUR", day)
        cur = db.execute("INSERT INTO purchases(number,date,supplier_id,bill_no,total_paisa,user_id,created_at)"
                         " VALUES(?,?,?,?,0,?,?)", (number, day, supplier_id, bill_no, user_id, now()))
        pid = cur.lastrowid
        total = 0
        for ln in lines:
            item = get_item(db, ln["item_id"])
            if item["kind"] == "FG":
                raise BusinessError("finished goods come from production, not purchases")
            base = to_base(ln["qty"], ln["unit"], item)
            if base <= 0:
                raise BusinessError("quantity must be positive")
            amount = to_paisa(dec(ln["qty"]) * dec(ln["rate"]))
            db.execute("INSERT INTO purchase_lines(purchase_id,item_id,qty,unit,unit_qty,rate_paisa,amount_paisa)"
                       " VALUES(?,?,?,?,?,?,?)",
                       (pid, item["id"], base, ln["unit"], str(ln["qty"]), to_paisa(ln["rate"]), amount))
            ledger.receive(db, item, base, amount, "PURCHASE", pid, number, user_id, ts=ts_for(day))
            total += amount
        db.execute("UPDATE purchases SET total_paisa=? WHERE id=?", (total, pid))
        audit(db, user_id, "post", "purchase", pid, number=number, total_paisa=total)
        return pid


# ---------------------------------------------------------------- production

def _round(value: Decimal, mode: str) -> int:
    if mode == "FLOOR":
        return math.floor(value)
    if mode == "CEIL":
        return math.ceil(value)
    return int(value.quantize(Decimal(1), ROUND_HALF_UP))


def plan_run(db, product_id, batches, actual_output=None):
    """Planned consumption for a run. Packaging lines (basis OUTPUT) are planned
    against the good packets actually made, because you only pack what you made."""
    bom, lines = active_bom(db, product_id)
    b = dec(batches)
    if b <= 0:
        raise BusinessError("batches must be positive")
    expected = _round(bom["batch_output"] * b, "NONE")
    out = expected if actual_output is None else actual_output
    plan = []
    for ln in lines:
        if ln["basis"] == "BATCH":
            planned = _round(ln["qty_per_batch"] * b, ln["rounding"])
        else:
            planned = _round(Decimal(ln["qty_per_batch"]) * out / bom["batch_output"], ln["rounding"])
        plan.append({"line": ln, "item_id": ln["item_id"], "planned": planned})
    return bom, expected, plan


def create_run(db, user_id, product_id, batches, actual_output, actuals, day, note=None):
    """Post a production run.
    actuals: {item_id: actual qty in base units}; a missing line means 'used as planned'.
    Raw and packaging stock go down, finished goods go up, all in one transaction."""
    product = get_item(db, product_id)
    if product["kind"] != "FG":
        raise BusinessError("only finished goods are produced")
    if actual_output < 0:
        raise BusinessError("actual output cannot be negative")
    bom, expected, plan = plan_run(db, product_id, batches, actual_output)
    with db:
        number = next_number(db, "runs", "RUN", day)
        cur = db.execute(
            "INSERT INTO runs(number,date,product_id,bom_id,batches,expected_output,actual_output,material_paisa,"
            "note,user_id,created_at) VALUES(?,?,?,?,?,?,?,0,?,?,?)",
            (number, day, product_id, bom["id"], str(batches), expected, actual_output, note, user_id, now()))
        run_id = cur.lastrowid
        ts = ts_for(day)
        material = 0
        for p in plan:
            item = get_item(db, p["item_id"])
            actual = int(actuals.get(p["item_id"], p["planned"]))
            if actual < 0:
                raise BusinessError(f"{item['name']}: actual cannot be negative")
            value = ledger.issue(db, item, actual, "RUN_ISSUE", run_id, number, user_id,
                                 note=f"for {product['name']}", ts=ts) if actual else 0
            db.execute("INSERT INTO run_lines(run_id,item_id,planned,actual,value_paisa) VALUES(?,?,?,?,?)",
                       (run_id, item["id"], p["planned"], actual, value))
            material += value
        if actual_output:
            ledger.receive(db, product, actual_output, material, "RUN_OUTPUT", run_id, number, user_id, ts=ts)
        db.execute("UPDATE runs SET material_paisa=? WHERE id=?", (material, run_id))
        audit(db, user_id, "post", "run", run_id, number=number, batches=str(batches),
              expected=expected, actual_output=actual_output, actuals=actuals, material_paisa=material)
        return run_id


def set_run_costs(db, user_id, run_id, labour_paisa, overhead_paisa):
    """Add or correct labour and gas/power for a run. The difference is posted to the
    finished-goods ledger as a value-only move (qty 0), so stock value and cost per
    packet stay in step. Every change is in the audit log with old and new values."""
    run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
    if not run:
        raise BusinessError("run not found")
    if labour_paisa < 0 or overhead_paisa < 0:
        raise BusinessError("costs cannot be negative")
    delta = (labour_paisa + overhead_paisa) - (run["labour_paisa"] + run["overhead_paisa"])
    with db:
        if delta and run["actual_output"] and ledger.balance(db, run["product_id"])[0] <= 0:
            raise BusinessError("Add run costs before dispatch")
        db.execute("UPDATE runs SET labour_paisa=?, overhead_paisa=? WHERE id=?",
                   (labour_paisa, overhead_paisa, run_id))
        if delta and run["actual_output"]:
            ledger.post(db, run["product_id"], 0, delta, "RUN_COST", run_id, run["number"], user_id,
                        note="labour/overhead added to run cost")
        audit(db, user_id, "set_costs", "run", run_id,
              old={"labour": run["labour_paisa"], "overhead": run["overhead_paisa"]},
              new={"labour": labour_paisa, "overhead": overhead_paisa})


def run_view(db, run_id):
    run = db.execute("SELECT r.*, i.name product, i.sale_paisa, i.base_unit FROM runs r"
                     " JOIN items i ON i.id=r.product_id WHERE r.id=?", (run_id,)).fetchone()
    if not run:
        raise BusinessError("run not found")
    tol = tolerance_bp(db)
    lines = []
    for ln in db.execute("SELECT rl.*, i.name, i.code, i.kind, i.base_unit FROM run_lines rl"
                         " JOIN items i ON i.id=rl.item_id WHERE rl.run_id=? ORDER BY rl.id", (run_id,)):
        var = ln["actual"] - ln["planned"]
        bp = pct_bp(var, ln["planned"]) if ln["planned"] else (10000 if var else 0)
        lines.append({**dict(ln), "variance": var, "variance_bp": bp, "flag": abs(bp) > tol})
    yv = run["actual_output"] - run["expected_output"]
    ybp = pct_bp(yv, run["expected_output"])
    total = run["material_paisa"] + run["labour_paisa"] + run["overhead_paisa"]
    cpp = mul_div(total, 1, run["actual_output"]) if run["actual_output"] else None
    return {
        "run": dict(run), "lines": lines, "tolerance_bp": tol,
        "yield_variance": yv, "yield_bp": ybp, "yield_flag": abs(ybp) > tol,
        "total_paisa": total, "cost_per_packet": cpp,
        "margin_per_packet": (run["sale_paisa"] - cpp) if cpp is not None and run["sale_paisa"] else None,
        "margin_bp": pct_bp(run["sale_paisa"] - cpp, run["sale_paisa"]) if cpp is not None and run["sale_paisa"] else None,
        "flags": [l["name"] for l in lines if l["flag"]] + (["Yield"] if abs(ybp) > tol else []),
    }


def adjust_stock(db, user_id, item_id, qty, reason, day):
    """Stock count correction (+/-). A minus goes out at average cost, a plus comes in
    at the current average cost. Needs a reason; it lands in the ledger and audit log."""
    if not reason or not reason.strip():
        raise BusinessError("an adjustment needs a reason")
    if qty == 0:
        raise BusinessError("adjustment quantity cannot be zero")
    item = get_item(db, item_id)
    with db:
        number = next_number(db, "adjustments", "ADJ", day)
        cur = db.execute("INSERT INTO adjustments(number,date,item_id,qty,reason,user_id,created_at)"
                         " VALUES(?,?,?,?,?,?,?)", (number, day, item_id, qty, reason, user_id, now()))
        adj_id = cur.lastrowid
        if qty < 0:
            ledger.issue(db, item, -qty, "ADJUST", adj_id, number, user_id, note=reason, ts=ts_for(day))
        else:
            value = mul_div(ledger.avg_cost(db, item_id), qty, 1000)
            ledger.receive(db, item, qty, value, "ADJUST", adj_id, number, user_id, note=reason, ts=ts_for(day))
        audit(db, user_id, "post", "adjustment", adj_id, number=number, item=item["code"], qty=qty, reason=reason)
        return adj_id


# ---------------------------------------------------------------- sales

def place_order(db, user_id, customer_id, lines, client_uuid=None, captured_at=None, note=None, day=None):
    """lines: [(item_id, qty_packets)]. Price comes from the price list.
    Sending the same client_uuid twice returns the first order (safe offline retry)."""
    if client_uuid:
        row = db.execute("SELECT id FROM orders WHERE client_uuid=?", (client_uuid,)).fetchone()
        if row:
            return row[0]
    customer = get_party(db, customer_id)
    if customer["kind"] == "SUPPLIER":
        raise BusinessError("orders are for retailers and distributors")
    lines = [(i, int(q)) for i, q in lines if int(q) > 0]
    if not lines:
        raise BusinessError("add at least one product")
    day = day or today()
    with db:
        number = next_number(db, "orders", "ORD", day)
        cur = db.execute("INSERT INTO orders(number,client_uuid,salesman_id,customer_id,status,created_at,captured_at,note)"
                         " VALUES(?,?,?,?, 'SUBMITTED',?,?,?)",
                         (number, client_uuid, user_id, customer_id, ts_for(day), captured_at, note))
        oid = cur.lastrowid
        for item_id, qty in lines:
            item = get_item(db, item_id)
            if item["kind"] != "FG" or not item["sale_paisa"]:
                raise BusinessError(f"{item['name']} is not for sale")
            db.execute("INSERT INTO order_lines(order_id,item_id,qty,rate_paisa) VALUES(?,?,?,?)",
                       (oid, item_id, qty, item["sale_paisa"]))
        audit(db, user_id, "submit", "order", oid, number=number, customer=customer["name"], lines=lines,
              offline=bool(captured_at))
        return oid


def committed_qty(db, item_id, exclude_order=None) -> int:
    """Packets promised to approved/invoiced orders that have not left the factory yet."""
    row = db.execute(
        "SELECT COALESCE(SUM(ol.qty),0) FROM order_lines ol JOIN orders o ON o.id=ol.order_id"
        " WHERE ol.item_id=? AND o.status IN ('APPROVED','INVOICED') AND o.id<>?",
        (item_id, exclude_order or 0)).fetchone()
    return int(row[0])


def order_check(db, order_id):
    """Can finished-goods stock cover this order? Also suggests how many batches to make."""
    lines = []
    for ln in db.execute("SELECT ol.*, i.name, i.code, i.base_unit FROM order_lines ol JOIN items i"
                         " ON i.id=ol.item_id WHERE ol.order_id=? ORDER BY ol.id", (order_id,)):
        on_hand, _ = ledger.balance(db, ln["item_id"])
        committed = committed_qty(db, ln["item_id"], order_id)
        free = on_hand - committed
        shortage = max(0, ln["qty"] - free)
        suggestion = None
        if shortage:
            try:
                bom, _ = active_bom(db, ln["item_id"])
                suggestion = math.ceil(shortage / bom["batch_output"])
            except BusinessError:
                pass
        lines.append({**dict(ln), "on_hand": on_hand, "committed": committed, "free": free,
                      "shortage": shortage, "batches_needed": suggestion})
    return {"lines": lines, "ok": all(l["shortage"] == 0 for l in lines),
            "shortage": sum(l["shortage"] for l in lines)}


def _order(db, order_id):
    o = db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not o:
        raise BusinessError("order not found")
    return o


def edit_order_line(db, user_id, line_id, qty=None, rate_paisa=None):
    ln = db.execute("SELECT * FROM order_lines WHERE id=?", (line_id,)).fetchone()
    if not ln:
        raise BusinessError("order line not found")
    if _order(db, ln["order_id"])["status"] != "SUBMITTED":
        raise BusinessError("only submitted orders can be edited")
    new_qty = ln["qty"] if qty is None else int(qty)
    new_rate = ln["rate_paisa"] if rate_paisa is None else int(rate_paisa)
    if new_qty <= 0 or new_rate <= 0:
        raise BusinessError("quantity and price must be positive")
    with db:
        db.execute("UPDATE order_lines SET qty=?, rate_paisa=? WHERE id=?", (new_qty, new_rate, line_id))
        audit(db, user_id, "edit_line", "order", ln["order_id"], line=line_id,
              old={"qty": ln["qty"], "rate": ln["rate_paisa"]}, new={"qty": new_qty, "rate": new_rate})


def approve_order(db, user_id, order_id):
    o = _order(db, order_id)
    if o["status"] != "SUBMITTED":
        raise BusinessError(f"order is {o['status'].lower()}, not awaiting approval")
    chk = order_check(db, order_id)
    if not chk["ok"]:
        parts = [f"{l['name']}: short by {l['shortage']} (free stock {l['free']})" for l in chk["lines"] if l["shortage"]]
        raise BusinessError("Insufficient finished-goods stock. " + "; ".join(parts))
    with db:
        db.execute("UPDATE orders SET status='APPROVED' WHERE id=?", (order_id,))
        audit(db, user_id, "approve", "order", order_id, number=o["number"])


def reject_order(db, user_id, order_id, reason):
    o = _order(db, order_id)
    if o["status"] != "SUBMITTED":
        raise BusinessError("only submitted orders can be rejected")
    with db:
        db.execute("UPDATE orders SET status='REJECTED', note=? WHERE id=?", (reason, order_id))
        audit(db, user_id, "reject", "order", order_id, number=o["number"], reason=reason)


def gst_split(taxable_paisa: int, gst_bp: int, intra: bool):
    """CGST+SGST (half each) inside the state, IGST across states."""
    if intra:
        half = mul_div(taxable_paisa, gst_bp, 20000)
        return half, half, 0
    return 0, 0, mul_div(taxable_paisa, gst_bp, 10000)


def raise_invoice(db, user_id, order_id, day=None):
    o = _order(db, order_id)
    if o["status"] != "APPROVED":
        raise BusinessError("approve the order before invoicing")
    customer = get_party(db, o["customer_id"])
    home = setting(db, "company_state_code", "33")
    intra = customer["state_code"] == home
    day = day or today()
    fy = fy_of(day)
    with db:
        seq = db.execute("SELECT COALESCE(MAX(seq),0)+1 FROM invoices WHERE fy=?", (fy,)).fetchone()[0]
        number = f"INV/{fy}/{seq:04d}"
        cur = db.execute(
            "INSERT INTO invoices(number,fy,seq,date,order_id,customer_id,place_of_supply,intra,taxable_paisa,"
            "cgst_paisa,sgst_paisa,igst_paisa,total_paisa,status,user_id,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,0,0,0,0,0,'POSTED',?,?)",
            (number, fy, seq, day, order_id, customer["id"], f"{customer['state_code']}-{customer['state']}",
             int(intra), user_id, now()))
        inv_id = cur.lastrowid
        tot = [0, 0, 0, 0]
        for ln in db.execute("SELECT ol.*, i.hsn, i.gst_bp FROM order_lines ol JOIN items i ON i.id=ol.item_id"
                             " WHERE ol.order_id=?", (order_id,)).fetchall():
            taxable = ln["qty"] * ln["rate_paisa"]
            c, s, ig = gst_split(taxable, ln["gst_bp"], intra)
            db.execute("INSERT INTO invoice_lines(invoice_id,item_id,hsn,qty,rate_paisa,taxable_paisa,gst_bp,"
                       "cgst_paisa,sgst_paisa,igst_paisa) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (inv_id, ln["item_id"], ln["hsn"], ln["qty"], ln["rate_paisa"], taxable, ln["gst_bp"], c, s, ig))
            for k, v in enumerate((taxable, c, s, ig)):
                tot[k] += v
        db.execute("UPDATE invoices SET taxable_paisa=?, cgst_paisa=?, sgst_paisa=?, igst_paisa=?, total_paisa=?"
                   " WHERE id=?", (*tot, sum(tot), inv_id))
        db.execute("UPDATE orders SET status='INVOICED' WHERE id=?", (order_id,))
        audit(db, user_id, "post", "invoice", inv_id, number=number, order=o["number"], total_paisa=sum(tot))
        return inv_id


def dispatch(db, user_id, invoice_id, day=None):
    inv = db.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not inv:
        raise BusinessError("invoice not found")
    if inv["status"] != "POSTED":
        raise BusinessError("invoice is cancelled")
    if inv["dispatched_at"]:
        raise BusinessError("already dispatched")
    with db:
        claimed = db.execute(
            "UPDATE invoices SET dispatched_at='PENDING' WHERE id=? AND status='POSTED' AND dispatched_at IS NULL",
            (invoice_id,),
        )
        if claimed.rowcount == 0:
            raise BusinessError("already dispatched")
        ts = ts_for(day or today())
        cogs = 0
        for ln in db.execute("SELECT * FROM invoice_lines WHERE invoice_id=?", (invoice_id,)).fetchall():
            item = get_item(db, ln["item_id"])
            cogs += ledger.issue(db, item, ln["qty"], "DISPATCH", invoice_id, inv["number"], user_id, ts=ts)
        db.execute("UPDATE invoices SET dispatched_at=?, cogs_paisa=? WHERE id=?", (ts, cogs, invoice_id))
        db.execute("UPDATE orders SET status='DISPATCHED' WHERE id=?", (inv["order_id"],))
        audit(db, user_id, "dispatch", "invoice", invoice_id, number=inv["number"], cogs_paisa=cogs)


def cancel_invoice(db, user_id, invoice_id, reason, day=None):
    """Posted invoices are never deleted. Cancelling raises a credit note for the full
    value and, if the goods had left, brings them back at the cost they went out at."""
    inv = db.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not inv or inv["status"] != "POSTED":
        raise BusinessError("only a posted invoice can be cancelled")
    if not reason or not reason.strip():
        raise BusinessError("give a reason for the credit note")
    day = day or today()
    with db:
        number = next_number(db, "credit_notes", "CN", day)
        cur = db.execute("INSERT INTO credit_notes(number,date,invoice_id,amount_paisa,reason,user_id,created_at)"
                         " VALUES(?,?,?,?,?,?,?)", (number, day, invoice_id, inv["total_paisa"], reason, user_id, now()))
        for mv in db.execute("SELECT * FROM stock_moves WHERE doc_type='DISPATCH' AND doc_id=?", (invoice_id,)).fetchall():
            ledger.post(db, mv["item_id"], -mv["qty"], -mv["value_paisa"], "RETURN", cur.lastrowid, number, user_id,
                        note=f"return against {inv['number']}", ts=ts_for(day))
        db.execute("UPDATE invoices SET status='CANCELLED' WHERE id=?", (invoice_id,))
        db.execute("UPDATE orders SET status='CANCELLED' WHERE id=?", (inv["order_id"],))
        audit(db, user_id, "cancel", "invoice", invoice_id, number=inv["number"], credit_note=number, reason=reason)
        return cur.lastrowid


def record_payment(db, user_id, customer_id, amount_paisa, day, mode, ref=None, invoice_id=None):
    if amount_paisa <= 0:
        raise BusinessError("payment must be positive")
    get_party(db, customer_id)
    if invoice_id:
        inv = db.execute("SELECT customer_id FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        if not inv or inv["customer_id"] != customer_id:
            raise BusinessError("that invoice is not this customer's")
    with db:
        number = next_number(db, "payments", "RCPT", day)
        cur = db.execute("INSERT INTO payments(number,date,customer_id,invoice_id,amount_paisa,mode,ref,user_id,created_at)"
                         " VALUES(?,?,?,?,?,?,?,?,?)",
                         (number, day, customer_id, invoice_id, amount_paisa, mode, ref, user_id, now()))
        audit(db, user_id, "post", "payment", cur.lastrowid, number=number, amount_paisa=amount_paisa)
        return cur.lastrowid


def customer_outstanding(db, customer_id) -> int:
    billed = db.execute("SELECT COALESCE(SUM(total_paisa),0) FROM invoices WHERE customer_id=?", (customer_id,)).fetchone()[0]
    credited = db.execute("SELECT COALESCE(SUM(cn.amount_paisa),0) FROM credit_notes cn JOIN invoices i ON i.id=cn.invoice_id"
                          " WHERE i.customer_id=?", (customer_id,)).fetchone()[0]
    paid = db.execute("SELECT COALESCE(SUM(amount_paisa),0) FROM payments WHERE customer_id=?", (customer_id,)).fetchone()[0]
    return billed - credited - paid
