"""HTTP layer. Thin on purpose: parse the form, call a service, show the result.
Every role sees only its own screens; the `roles` decorator enforces it on the server."""
import functools
import json
import urllib.parse
from datetime import datetime, timedelta

from flask import (Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, session,
                   url_for, current_app)
from werkzeug.security import check_password_hash

from . import get_db, ledger, reports as R, services as S
from .export import invoice_pdf, to_csv, to_pdf
from .ledger import InsufficientStock, IST, today
from .money import rs, to_paisa
from .units import UnitError, to_base, fmt_qty

bp = Blueprint("web", __name__)

HOME = {"salesman": "web.m_order", "admin": "web.dashboard", "owner": "web.dashboard",
        "production": "web.runs", "auditor": "web.reports"}

NAV = [  # (endpoint, label, roles)
    ("web.dashboard", "Dashboard", {"admin", "owner"}),
    ("web.m_order", "New order", {"salesman"}),
    ("web.m_orders", "My orders", {"salesman"}),
    ("web.orders", "Orders", {"admin", "owner"}),
    ("web.invoices", "Invoices", {"admin", "owner", "auditor"}),
    ("web.payments", "Payments", {"admin", "owner", "auditor"}),
    ("web.runs", "Production", {"production", "admin", "owner", "auditor"}),
    ("web.purchases", "Purchases", {"production", "admin", "owner", "auditor"}),
    ("web.stock", "Stock", {"production", "admin", "owner", "auditor"}),
    ("web.masters", "Masters", {"admin", "production", "owner", "auditor"}),
    ("web.reports", "Reports", {"admin", "owner", "auditor"}),
]


def user():
    if "uid" not in session:
        return None
    return get_db().execute("SELECT id, username, name, role FROM users WHERE id=?", (session["uid"],)).fetchone()


def roles(*allowed):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            u = user()
            if not u:
                return redirect(url_for("web.login", next=request.path))
            if u["role"] not in allowed:
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


@bp.app_context_processor
def inject():
    u = user()
    return {"me": u, "nav": [(e, l) for e, l, r in NAV if u and u["role"] in r],
            "company": S.setting(get_db(), "company_name", "")}


def fail(err):
    flash(str(err), "error")


def _safe_next(target: str | None, fallback: str) -> str:
    """Allow only local relative paths, rejecting protocol-relative redirects."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return fallback


def month_range():
    start = datetime.now(IST).date().replace(day=1)
    nxt = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start.isoformat(), (nxt - timedelta(days=1)).isoformat()


# ---------------------------------------------------------------- auth

@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        row = get_db().execute("SELECT * FROM users WHERE username=?",
                               (request.form.get("username", "").strip(),)).fetchone()
        if row and check_password_hash(row["pw_hash"], request.form.get("password", "")):
            session.clear()
            session["uid"] = row["id"]
            session.permanent = True
            return redirect(_safe_next(request.args.get("next"), url_for(HOME[row["role"]])))
        flash("Wrong username or password", "error")
    return render_template("login.html")


@bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("web.login"))


@bp.route("/")
def home():
    u = user()
    return redirect(url_for(HOME[u["role"]]) if u else url_for("web.login"))


@bp.route("/sw.js")
def service_worker():
    return current_app.send_static_file("sw.js"), 200, {"Content-Type": "application/javascript",
                                                         "Service-Worker-Allowed": "/"}


# ---------------------------------------------------------------- owner / admin dashboard

@bp.route("/dashboard")
@roles("admin", "owner")
def dashboard():
    db = get_db()
    t = today()
    f, _ = month_range()
    todays = db.execute(
        "SELECT COUNT(*), COALESCE(SUM(ol.qty*ol.rate_paisa),0) FROM orders o JOIN order_lines ol ON ol.order_id=o.id"
        " WHERE substr(o.created_at,1,10)=?", (t,)).fetchone()
    pending = db.execute("SELECT COUNT(*) FROM orders WHERE status='SUBMITTED'").fetchone()[0]
    to_dispatch = db.execute("SELECT COUNT(*) FROM invoices WHERE status='POSTED' AND dispatched_at IS NULL").fetchone()[0]
    stock = []
    for it in db.execute("SELECT * FROM items WHERE active=1 ORDER BY kind DESC, code"):
        q, v = ledger.balance(db, it["id"])
        stock.append({"item": it, "qty": q, "value": v, "low": q < it["reorder_level"]})
    runs = [S.run_view(db, r[0]) for r in db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 5")]
    out = R.outstanding(db, t)
    collected = db.execute("SELECT COALESCE(SUM(amount_paisa),0) FROM payments WHERE date BETWEEN ? AND ?",
                           (f, t)).fetchone()[0]
    sales = db.execute("SELECT COALESCE(SUM(taxable_paisa),0) FROM invoices WHERE status='POSTED' AND date BETWEEN ? AND ?",
                       (f, t)).fetchone()[0]
    return render_template("dashboard.html", todays=todays, pending=pending, to_dispatch=to_dispatch,
                           stock=stock, runs=runs, outstanding=out, collected=collected, sales=sales)


# ---------------------------------------------------------------- salesman (mobile)

def _sales_items(db):
    return db.execute("SELECT id, code, name, sale_paisa, carton_size FROM items"
                      " WHERE kind='FG' AND active=1 AND sale_paisa IS NOT NULL ORDER BY name").fetchall()


@bp.route("/m")
@roles("salesman")
def m_order():
    db = get_db()
    me = user()
    customers = db.execute("SELECT id, name, kind, state FROM parties WHERE kind<>'SUPPLIER'"
                           " ORDER BY (salesman_id IS ?) DESC, name", (me["id"],)).fetchall()
    mine = {r[0] for r in db.execute("SELECT id FROM parties WHERE salesman_id=?", (me["id"],))}
    return render_template("m_order.html", customers=customers, mine=mine, items=_sales_items(db))


@bp.route("/api/orders", methods=["POST"])
@roles("salesman")
def api_order():
    data = request.get_json(silent=True) or {}
    db = get_db()
    try:
        lines = [(int(l["item_id"]), int(l["qty"])) for l in data.get("lines", [])]
        oid = S.place_order(db, user()["id"], int(data["customer_id"]), lines,
                            client_uuid=data.get("client_uuid"), captured_at=data.get("captured_at"))
    except (S.BusinessError, KeyError, ValueError, TypeError) as e:
        return jsonify(ok=False, error=str(e)), 400
    num = db.execute("SELECT number FROM orders WHERE id=?", (oid,)).fetchone()[0]
    return jsonify(ok=True, order_id=oid, number=num)


@bp.route("/m/orders")
@roles("salesman")
def m_orders():
    db = get_db()
    me = user()
    orders = db.execute(
        "SELECT o.*, p.name customer, SUM(ol.qty) qty, SUM(ol.qty*ol.rate_paisa) value FROM orders o"
        " JOIN parties p ON p.id=o.customer_id JOIN order_lines ol ON ol.order_id=o.id"
        " WHERE o.salesman_id=? GROUP BY o.id ORDER BY o.id DESC LIMIT 50", (me["id"],)).fetchall()
    by_customer = db.execute(
        "SELECT p.name, COUNT(DISTINCT o.id) n, SUM(ol.qty) qty, SUM(ol.qty*ol.rate_paisa) value FROM orders o"
        " JOIN parties p ON p.id=o.customer_id JOIN order_lines ol ON ol.order_id=o.id"
        " WHERE o.salesman_id=? AND o.status IN ('INVOICED','DISPATCHED') GROUP BY p.id ORDER BY value DESC",
        (me["id"],)).fetchall()
    return render_template("m_orders.html", orders=orders, by_customer=by_customer)


# ---------------------------------------------------------------- orders (admin)

@bp.route("/orders")
@roles("admin", "owner")
def orders():
    status = request.args.get("status", "")
    sql = ("SELECT o.*, p.name customer, p.state, u.name salesman, SUM(ol.qty) qty, SUM(ol.qty*ol.rate_paisa) value"
           " FROM orders o JOIN parties p ON p.id=o.customer_id JOIN users u ON u.id=o.salesman_id"
           " JOIN order_lines ol ON ol.order_id=o.id")
    args = []
    if status:
        sql += " WHERE o.status=?"
        args.append(status)
    rows = get_db().execute(sql + " GROUP BY o.id ORDER BY o.id DESC LIMIT 200", args).fetchall()
    return render_template("orders.html", orders=rows, status=status)


@bp.route("/orders/<int:oid>")
@roles("admin", "owner")
def order(oid):
    db = get_db()
    o = db.execute("SELECT o.*, p.name customer, p.state, p.state_code, p.gstin, u.name salesman FROM orders o"
                   " JOIN parties p ON p.id=o.customer_id JOIN users u ON u.id=o.salesman_id WHERE o.id=?",
                   (oid,)).fetchone()
    if not o:
        abort(404)
    chk = S.order_check(db, oid)
    plans = []
    for ln in chk["lines"]:
        if ln["batches_needed"]:
            bom, expected, plan = S.plan_run(db, ln["item_id"], ln["batches_needed"])
            mats = []
            for p in plan:
                have = ledger.balance(db, p["item_id"])[0]
                mats.append({"name": p["line"]["name"], "need": p["planned"], "have": have,
                             "unit": p["line"]["base_unit"], "ok": have >= p["planned"]})
            plans.append({"product": ln["name"], "batches": ln["batches_needed"], "output": expected, "mats": mats})
    home = S.setting(db, "company_state_code", "33")
    inv = db.execute("SELECT * FROM invoices WHERE order_id=?", (oid,)).fetchone()
    return render_template("order.html", o=o, chk=chk, plans=plans, intra=o["state_code"] == home, inv=inv)


@bp.route("/orders/<int:oid>/line/<int:lid>", methods=["POST"])
@roles("admin")
def order_line(oid, lid):
    try:
        S.edit_order_line(get_db(), user()["id"], lid, int(request.form["qty"]), to_paisa(request.form["rate"]))
        flash("Line updated (logged in the audit trail)", "ok")
    except (S.BusinessError, ValueError) as e:
        fail(e)
    return redirect(url_for("web.order", oid=oid))


@bp.route("/orders/<int:oid>/<action>", methods=["POST"])
@roles("admin")
def order_action(oid, action):
    db, uid = get_db(), user()["id"]
    try:
        if action == "approve":
            S.approve_order(db, uid, oid)
            flash("Order approved", "ok")
        elif action == "invoice":
            if db.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()[0] == "SUBMITTED":
                S.approve_order(db, uid, oid)
            inv = S.raise_invoice(db, uid, oid, request.form.get("date") or today())
            flash("GST invoice raised", "ok")
            return redirect(url_for("web.invoice", iid=inv))
        elif action == "reject":
            S.reject_order(db, uid, oid, request.form.get("reason") or "rejected")
            flash("Order rejected", "ok")
        else:
            abort(404)
    except S.BusinessError as e:
        fail(e)
    return redirect(url_for("web.order", oid=oid))


# ---------------------------------------------------------------- invoices, dispatch, payments

@bp.route("/invoices")
@roles("admin", "owner", "auditor")
def invoices():
    rows = get_db().execute("SELECT i.*, p.name customer FROM invoices i JOIN parties p ON p.id=i.customer_id"
                            " ORDER BY i.fy DESC, i.seq DESC LIMIT 200").fetchall()
    return render_template("invoices.html", invoices=rows)


def _invoice(db, iid):
    inv = db.execute("SELECT * FROM invoices WHERE id=?", (iid,)).fetchone()
    if not inv:
        abort(404)
    lines = db.execute("SELECT il.*, i.name FROM invoice_lines il JOIN items i ON i.id=il.item_id"
                       " WHERE il.invoice_id=? ORDER BY il.id", (iid,)).fetchall()
    return inv, lines, S.get_party(db, inv["customer_id"])


def _company(db):
    return {k: S.setting(db, f"company_{k}", "") for k in ("name", "address", "gstin", "state", "state_code")}


@bp.route("/invoices/<int:iid>")
@roles("admin", "owner", "auditor")
def invoice(iid):
    db = get_db()
    inv, lines, cust = _invoice(db, iid)
    pays = db.execute("SELECT * FROM payments WHERE invoice_id=? ORDER BY id", (iid,)).fetchall()
    cn = db.execute("SELECT * FROM credit_notes WHERE invoice_id=?", (iid,)).fetchone()
    text = (f"{_company(db)['name']}: Tax invoice {inv['number']} dated {inv['date']} for Rs {rs(inv['total_paisa'])}. "
            "Please see attached invoice PDF.")
    phone = (cust["phone"] or "").replace("+", "").replace(" ", "")
    share = {"whatsapp": f"https://wa.me/{phone}?text={urllib.parse.quote(text)}",
             "email": f"mailto:{cust['email'] or ''}?subject={urllib.parse.quote('Invoice ' + inv['number'])}"
                      f"&body={urllib.parse.quote(text)}"}
    return render_template("invoice.html", inv=inv, lines=lines, cust=cust, pays=pays, cn=cn, share=share,
                           outstanding=S.customer_outstanding(db, cust["id"]))


@bp.route("/invoices/<int:iid>.pdf")
@roles("admin", "owner", "auditor")
def invoice_pdf_view(iid):
    db = get_db()
    inv, lines, cust = _invoice(db, iid)
    pdf = invoice_pdf(inv, lines, cust, _company(db))
    name = inv["number"].replace("/", "-") + ".pdf"
    return Response(pdf, mimetype="application/pdf", headers={"Content-Disposition": f'inline; filename="{name}"'})


@bp.route("/invoices/<int:iid>/dispatch", methods=["POST"])
@roles("admin")
def invoice_dispatch(iid):
    try:
        S.dispatch(get_db(), user()["id"], iid, request.form.get("date") or today())
        flash("Dispatched - finished-goods stock reduced", "ok")
    except (S.BusinessError, InsufficientStock) as e:
        fail(e)
    return redirect(url_for("web.invoice", iid=iid))


@bp.route("/invoices/<int:iid>/cancel", methods=["POST"])
@roles("admin")
def invoice_cancel(iid):
    try:
        S.cancel_invoice(get_db(), user()["id"], iid, request.form.get("reason", ""), request.form.get("date") or today())
        flash("Invoice cancelled with a credit note", "ok")
    except S.BusinessError as e:
        fail(e)
    return redirect(url_for("web.invoice", iid=iid))


@bp.route("/payments", methods=["GET", "POST"])
@roles("admin", "owner", "auditor")
def payments():
    db = get_db()
    if request.method == "POST":
        if user()["role"] != "admin":
            abort(403)
        try:
            inv = request.form.get("invoice_id") or None
            S.record_payment(db, user()["id"], int(request.form["customer_id"]), to_paisa(request.form["amount"]),
                             request.form.get("date") or today(), request.form.get("mode", "Cash"),
                             request.form.get("ref"), int(inv) if inv else None)
            flash("Payment recorded", "ok")
        except (S.BusinessError, ValueError, KeyError) as e:
            fail(e)
        return redirect(_safe_next(request.form.get("back"), url_for("web.payments")))
    customers = db.execute("SELECT * FROM parties WHERE kind<>'SUPPLIER' ORDER BY name").fetchall()
    open_inv = db.execute("SELECT i.id, i.number, i.total_paisa, p.name FROM invoices i JOIN parties p"
                          " ON p.id=i.customer_id WHERE i.status='POSTED' ORDER BY i.id DESC").fetchall()
    rows = db.execute("SELECT pm.*, p.name customer, i.number invoice FROM payments pm JOIN parties p"
                      " ON p.id=pm.customer_id LEFT JOIN invoices i ON i.id=pm.invoice_id ORDER BY pm.id DESC LIMIT 100").fetchall()
    return render_template("payments.html", customers=customers, open_inv=open_inv, rows=rows,
                           outstanding=R.outstanding(db, today()), today=today())


# ---------------------------------------------------------------- purchases

@bp.route("/purchases", methods=["GET", "POST"])
@roles("production", "admin", "owner", "auditor")
def purchases():
    db = get_db()
    if request.method == "POST":
        if user()["role"] not in ("production", "admin"):
            abort(403)
        try:
            lines = []
            for item_id, qty, unit, rate in zip(request.form.getlist("item_id"), request.form.getlist("qty"),
                                                request.form.getlist("unit"), request.form.getlist("rate")):
                if item_id and qty.strip():
                    lines.append({"item_id": int(item_id), "qty": qty, "unit": unit, "rate": rate})
            S.record_purchase(db, user()["id"], int(request.form["supplier_id"]), request.form.get("date") or today(),
                              lines, request.form.get("bill_no"))
            flash("Purchase posted - raw-material stock increased", "ok")
        except (S.BusinessError, UnitError, ValueError, KeyError) as e:
            fail(e)
        return redirect(url_for("web.purchases"))
    suppliers = db.execute("SELECT * FROM parties WHERE kind='SUPPLIER' ORDER BY name").fetchall()
    items = db.execute("SELECT * FROM items WHERE kind<>'FG' AND active=1 ORDER BY kind, name").fetchall()
    rows = db.execute("SELECT pu.*, p.name supplier FROM purchases pu JOIN parties p ON p.id=pu.supplier_id"
                      " ORDER BY pu.id DESC LIMIT 100").fetchall()
    return render_template("purchases.html", suppliers=suppliers, items=items, rows=rows, today=today())


# ---------------------------------------------------------------- production

@bp.route("/production")
@roles("production", "admin", "owner", "auditor")
def runs():
    db = get_db()
    rows = [S.run_view(db, r[0]) for r in db.execute("SELECT id FROM runs ORDER BY id DESC LIMIT 100")]
    products = db.execute("SELECT * FROM items WHERE kind='FG' AND active=1 ORDER BY name").fetchall()
    return render_template("runs.html", runs=rows, products=products)


@bp.route("/production/new", methods=["GET", "POST"])
@roles("production")
def run_new():
    db = get_db()
    product_id = int(request.values.get("product_id") or 0)
    batches = request.values.get("batches") or "1"
    if request.method == "POST":
        try:
            actuals = {}
            for key, val in request.form.items():
                if key.startswith("used_") and val.strip():
                    item = S.get_item(db, int(key[5:]))
                    actuals[item["id"]] = to_base(val, item["display_unit"], item)
            rid = S.create_run(db, user()["id"], product_id, batches, int(request.form["actual_output"]), actuals,
                               request.form.get("date") or today(), request.form.get("note"))
            flash("Run posted: raw and packaging stock reduced, finished goods increased", "ok")
            return redirect(url_for("web.run", rid=rid))
        except (S.BusinessError, InsufficientStock, UnitError, ValueError, KeyError) as e:
            fail(e)
    if not product_id:
        return redirect(url_for("web.runs"))
    try:
        bom, expected, plan = S.plan_run(db, product_id, batches)
    except S.BusinessError as e:
        fail(e)
        return redirect(url_for("web.runs"))
    for p in plan:
        p["have"] = ledger.balance(db, p["item_id"])[0]
        p["item"] = S.get_item(db, p["item_id"])
    return render_template("run_new.html", product=S.get_item(db, product_id), batches=batches,
                           expected=expected, plan=plan, bom=bom, today=today())


@bp.route("/production/<int:rid>")
@roles("production", "admin", "owner", "auditor")
def run(rid):
    try:
        rv = S.run_view(get_db(), rid)
    except S.BusinessError:
        abort(404)
    return render_template("run.html", rv=rv)


@bp.route("/production/<int:rid>/costs", methods=["POST"])
@roles("production", "admin")
def run_costs(rid):
    try:
        S.set_run_costs(get_db(), user()["id"], rid, to_paisa(request.form.get("labour") or 0),
                        to_paisa(request.form.get("overhead") or 0))
        flash("Run costs saved (logged in the audit trail)", "ok")
    except (S.BusinessError, ValueError) as e:
        fail(e)
    return redirect(url_for("web.run", rid=rid))


# ---------------------------------------------------------------- stock

@bp.route("/stock")
@roles("production", "admin", "owner", "auditor")
def stock():
    f, t = request.args.get("from") or month_range()[0], request.args.get("to") or today()
    db = get_db()
    report = R.stock_summary(db, f, t)
    items = db.execute("SELECT * FROM items WHERE active=1 ORDER BY kind, code").fetchall()
    return render_template("stock.html", report=report, items=items, f=f, t=t, today=today())


@bp.route("/stock/<int:item_id>")
@roles("production", "admin", "owner", "auditor")
def stock_ledger(item_id):
    f, t = request.args.get("from") or "2000-01-01", request.args.get("to") or today()
    report = R.stock_ledger(get_db(), item_id, f, t)
    return render_template("report.html", report=report, key="ledger", f=f, t=t, item_id=item_id)


@bp.route("/stock/adjust", methods=["POST"])
@roles("production", "admin")
def stock_adjust():
    db = get_db()
    try:
        item = S.get_item(db, int(request.form["item_id"]))
        qty = to_base(request.form["qty"], item["display_unit"], item)
        S.adjust_stock(db, user()["id"], item["id"], qty, request.form.get("reason", ""), request.form.get("date") or today())
        flash("Adjustment posted to the stock ledger", "ok")
    except (S.BusinessError, InsufficientStock, UnitError, ValueError, KeyError) as e:
        fail(e)
    return redirect(url_for("web.stock"))


# ---------------------------------------------------------------- masters

@bp.route("/masters")
@roles("admin", "production", "owner", "auditor")
def masters():
    db = get_db()
    items = db.execute("SELECT * FROM items ORDER BY kind, code").fetchall()
    parties = db.execute("SELECT p.*, u.name salesman FROM parties p LEFT JOIN users u ON u.id=p.salesman_id"
                         " ORDER BY p.kind, p.name").fetchall()
    boms = []
    for it in items:
        if it["kind"] == "FG":
            try:
                bom, lines = S.active_bom(db, it["id"])
                boms.append({"product": it, "bom": bom, "lines": lines})
            except S.BusinessError:
                boms.append({"product": it, "bom": None, "lines": []})
    salesmen = db.execute("SELECT id, name FROM users WHERE role='salesman'").fetchall()
    return render_template("masters.html", items=items, parties=parties, boms=boms, salesmen=salesmen,
                           can_edit=user()["role"] in ("admin", "production"))


@bp.route("/masters/item", methods=["POST"])
@roles("admin", "production")
def master_item():
    f = request.form
    try:
        kind = f["kind"]
        unit = {"kg": "g", "L": "ml", "pcs": "pc", "packets": "pc"}[f["display_unit"]]
        S.create_item(get_db(), user()["id"], f["code"].strip().upper(), f["name"].strip(), kind, unit,
                      f["display_unit"], f.get("hsn") or None, int(float(f.get("gst") or 0) * 100),
                      to_paisa(f["sale"]) if f.get("sale") else None,
                      int(f["carton_size"]) if f.get("carton_size") else None,
                      to_base(f.get("reorder") or "0", f["display_unit"], {"name": f["name"], "base_unit": unit,
                                                                           "carton_size": None}))
        flash("Item added", "ok")
    except Exception as e:  # noqa: BLE001 - show any validation problem to the user
        fail(e)
    return redirect(url_for("web.masters"))


@bp.route("/masters/item/<int:item_id>", methods=["POST"])
@roles("admin")
def master_item_edit(item_id):
    f = request.form
    try:
        fields = {"name": f["name"].strip()}
        if f.get("sale"):
            fields["sale_paisa"] = to_paisa(f["sale"])
        if f.get("gst"):
            fields["gst_bp"] = int(float(f["gst"]) * 100)
        S.update_item(get_db(), user()["id"], item_id, **fields)
        flash("Item updated (logged)", "ok")
    except Exception as e:  # noqa: BLE001
        fail(e)
    return redirect(url_for("web.masters"))


@bp.route("/masters/party", methods=["POST"])
@roles("admin")
def master_party():
    f = request.form
    try:
        S.create_party(get_db(), user()["id"], f["kind"], f["name"].strip(), f["state_code"].strip(), f["state"].strip(),
                       f.get("gstin", "").strip().upper() or None, f.get("phone"), f.get("email"),
                       int(f["salesman_id"]) if f.get("salesman_id") else None)
        flash("Party added", "ok")
    except Exception as e:  # noqa: BLE001
        fail(e)
    return redirect(url_for("web.masters"))


@bp.route("/masters/bom/<int:product_id>", methods=["POST"])
@roles("admin", "production")
def master_bom(product_id):
    db = get_db()
    f = request.form
    try:
        lines = []
        for item_id, qty, basis, rounding in zip(f.getlist("item_id"), f.getlist("qty"), f.getlist("basis"),
                                                 f.getlist("rounding")):
            if item_id and qty.strip():
                item = S.get_item(db, int(item_id))
                lines.append((item["id"], to_base(qty, item["display_unit"], item), basis, rounding))
        S.set_bom(db, user()["id"], product_id, int(f["batch_output"]), lines)
        flash("New BOM version saved; past runs keep their old recipe", "ok")
    except Exception as e:  # noqa: BLE001
        fail(e)
    return redirect(url_for("web.masters"))


# ---------------------------------------------------------------- reports

@bp.route("/reports")
@roles("admin", "owner", "auditor")
def reports():
    key = request.args.get("key")
    f0, t0 = month_range()
    f, t = request.args.get("from") or f0, request.args.get("to") or t0
    if not key:
        return render_template("reports.html", reports=R.REPORTS, f=f, t=t)
    if key not in R.REPORTS:
        abort(404)
    return render_template("report.html", report=R.build(get_db(), key, f, t), key=key, f=f, t=t, item_id=None)


@bp.route("/reports/export.<fmt>")
@roles("admin", "owner", "auditor", "production")
def report_export(fmt):
    key = request.args.get("key")
    f, t = request.args.get("from"), request.args.get("to")
    item_id = request.args.get("item_id", type=int)
    if key not in R.REPORTS and key != "ledger":
        abort(404)
    if key != "ledger" and user()["role"] == "production" and key not in ("stock", "production", "purchases"):
        abort(403)
    db = get_db()
    report = R.build(db, key, f, t, item_id)
    base = f"{key}_{f}_{t}"
    if fmt == "csv":
        return Response(to_csv(report), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{base}.csv"'})
    if fmt == "pdf":
        return Response(to_pdf(report, S.setting(db, "company_name", ""), f"{f} to {t}"), mimetype="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{base}.pdf"'})
    abort(404)
