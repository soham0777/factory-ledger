"""Loads the Section 5 master data, opening stock and one test login per role.

    python -m factory_ledger.seed            # (re)creates instance/factory.db
"""
import os
import sys

from werkzeug.security import generate_password_hash

from . import services as S
from .db import connect, init_schema
from .money import to_paisa

DEMO_PASSWORD = "demo123"
OPENING_AS_OF = "2026-11-30"   # balances as at close of 30 Nov; the demo month is December 2026

USERS = [
    ("admin", "Factory Admin", "admin"),
    ("salesman_a", "Salesman A", "salesman"),
    ("salesman_b", "Salesman B", "salesman"),
    ("production", "Production Supervisor", "production"),
    ("auditor", "External Auditor", "auditor"),
    ("owner", "Owner", "owner"),
]

SETTINGS = {
    "company_name": "Sri Lakshmi Snacks (demo)",
    "company_address": "Plot 12, SIDCO Industrial Estate, Madurai, Tamil Nadu 625008",
    "company_gstin": "33AAAAA0000A1Z5",
    "company_state_code": "33",
    "company_state": "Tamil Nadu",
    "variance_tolerance_bp": "300",
}

# code, name, kind, base unit, display unit, hsn, gst bp, sale Rs, carton size, reorder (base units)
ITEMS = [
    ("RM-FLOUR", "Flour", "RAW", "g", "kg", None, 0, None, None, 50000),
    ("RM-OIL", "Cooking oil", "RAW", "ml", "L", None, 0, None, None, 15000),
    ("RM-SPICE", "Salt and spice mix", "RAW", "g", "kg", None, 0, None, None, 2000),
    ("PK-POUCH200", "200 g pouch", "PACK", "pc", "pcs", None, 0, None, None, 300),
    ("PK-CARTON20", "Carton (holds 20 packets)", "PACK", "pc", "pcs", None, 0, None, None, 20),
    ("FG-MUR200", "Murukku 200 g", "FG", "pc", "packets", "21069099", 500, "50", 20, 100),
]

# item code, qty (base units), rate per display unit (Rs), display factor
OPENING = [
    ("RM-FLOUR", 100000, "42", 1000),
    ("RM-OIL", 30000, "140", 1000),
    ("RM-SPICE", 5000, "200", 1000),
    ("PK-POUCH200", 500, "2.50", 1),
    ("PK-CARTON20", 30, "15", 1),
    # Not given in the brief: opening finished goods are valued at an assumed Rs 30/packet.
    ("FG-MUR200", 50, "30", 1),
]

# BOM for Murukku 200 g, one batch = 200 packets
BOM = [
    ("RM-FLOUR", 40000, "BATCH", "NONE"),
    ("RM-OIL", 10000, "BATCH", "NONE"),
    ("RM-SPICE", 1200, "BATCH", "NONE"),
    ("PK-POUCH200", 200, "OUTPUT", "NONE"),    # one pouch per good packet
    ("PK-CARTON20", 10, "OUTPUT", "FLOOR"),    # full cartons only: 188 packets -> 9 cartons
]


def seed(db):
    init_schema(db)
    with db:
        for k, v in SETTINGS.items():
            db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (k, v))
        for username, name, role in USERS:
            db.execute("INSERT INTO users(username,name,role,pw_hash) VALUES(?,?,?,?)",
                       (username, name, role, generate_password_hash(DEMO_PASSWORD)))
    admin = db.execute("SELECT id FROM users WHERE username='admin'").fetchone()[0]
    sa = db.execute("SELECT id FROM users WHERE username='salesman_a'").fetchone()[0]
    sb = db.execute("SELECT id FROM users WHERE username='salesman_b'").fetchone()[0]

    ids = {}
    for code, name, kind, bu, du, hsn, gst, sale, carton, reorder in ITEMS:
        ids[code] = S.create_item(db, admin, code, name, kind, bu, du, hsn, gst,
                                  to_paisa(sale) if sale else None, carton, reorder)

    S.create_party(db, admin, "RETAILER", "Retailer A", "33", "Tamil Nadu", "33BBBBB1111B1Z1",
                   phone="+919800000001", salesman_id=sa)
    S.create_party(db, admin, "DISTRIBUTOR", "Distributor B", "29", "Karnataka", "29CCCCC2222C1Z2",
                   phone="+919800000002", salesman_id=sb)
    S.create_party(db, admin, "RETAILER", "Kumar Stores (unregistered)", "33", "Tamil Nadu", None,
                   phone="+919800000003", salesman_id=sa)
    S.create_party(db, admin, "SUPPLIER", "Annapoorna Flour Mills", "33", "Tamil Nadu", "33DDDDD3333D1Z3")
    S.create_party(db, admin, "SUPPLIER", "Madurai Packaging Co.", "33", "Tamil Nadu", "33EEEEE4444E1Z4")

    S.set_bom(db, admin, ids["FG-MUR200"], 200, [(ids[c], q, b, r) for c, q, b, r in BOM])

    for code, qty, rate, factor in OPENING:
        value = to_paisa(rate) * qty // factor
        S.post_opening(db, admin, ids[code], qty, value, OPENING_AS_OF)
    return ids


def fresh_db(path):
    if path != ":memory:" and os.path.exists(path):
        os.remove(path)
    db = connect(path)
    seed(db)
    return db


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else os.path.join("instance", "factory.db")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    fresh_db(path)
    print(f"Seeded {path}. Logins: {', '.join(u for u, _, _ in USERS)} / password {DEMO_PASSWORD}")
