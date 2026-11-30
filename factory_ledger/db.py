"""SQLite connection and schema.

Design rule: stock is never stored as a number someone can overwrite.
Every balance is SUM(stock_moves), and stock_moves is append-only
(triggers below block UPDATE and DELETE).
"""
import sqlite3

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('salesman','admin','production','auditor','owner')),
    pw_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- Raw materials, packaging and finished goods share one item master.
-- Quantities are integers in the base unit: g, ml or pc (packets are pc).
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('RAW','PACK','FG')),
    base_unit TEXT NOT NULL CHECK (base_unit IN ('g','ml','pc')),
    display_unit TEXT NOT NULL,
    hsn TEXT,
    gst_bp INTEGER NOT NULL DEFAULT 0,          -- 500 = 5%
    sale_paisa INTEGER,                         -- FG selling price per packet, before tax
    carton_size INTEGER,                        -- FG packets per carton
    reorder_level INTEGER NOT NULL DEFAULT 0,   -- in base units
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS parties (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('RETAILER','DISTRIBUTOR','SUPPLIER')),
    name TEXT NOT NULL,
    gstin TEXT,
    state_code TEXT NOT NULL,
    state TEXT NOT NULL,
    phone TEXT,
    email TEXT,
    salesman_id INTEGER REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS boms (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES items(id),
    batch_output INTEGER NOT NULL CHECK (batch_output > 0),   -- packets expected per batch
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

-- basis BATCH : planned = qty_per_batch x batches        (flour, oil, spice)
-- basis OUTPUT: planned = qty_per_batch x good output / batch_output
--               (pouches, cartons: you only need packaging for packets you made)
CREATE TABLE IF NOT EXISTS bom_lines (
    id INTEGER PRIMARY KEY,
    bom_id INTEGER NOT NULL REFERENCES boms(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty_per_batch INTEGER NOT NULL CHECK (qty_per_batch > 0),
    basis TEXT NOT NULL CHECK (basis IN ('BATCH','OUTPUT')),
    rounding TEXT NOT NULL DEFAULT 'NONE' CHECK (rounding IN ('NONE','FLOOR','CEIL'))
);

-- The stock ledger. qty and value are signed (+ in, - out).
CREATE TABLE IF NOT EXISTS stock_moves (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty INTEGER NOT NULL,
    value_paisa INTEGER NOT NULL,
    doc_type TEXT NOT NULL CHECK (doc_type IN
        ('OPENING','PURCHASE','RUN_ISSUE','RUN_OUTPUT','RUN_COST','DISPATCH','RETURN','ADJUST')),
    doc_id INTEGER NOT NULL,
    doc_ref TEXT NOT NULL,
    note TEXT,
    user_id INTEGER REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS ix_moves_item ON stock_moves(item_id, ts);

CREATE TRIGGER IF NOT EXISTS moves_no_update BEFORE UPDATE ON stock_moves
BEGIN SELECT RAISE(ABORT, 'stock ledger is append-only'); END;
CREATE TRIGGER IF NOT EXISTS moves_no_delete BEFORE DELETE ON stock_moves
BEGIN SELECT RAISE(ABORT, 'stock ledger is append-only'); END;

CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    date TEXT NOT NULL,
    supplier_id INTEGER NOT NULL REFERENCES parties(id),
    bill_no TEXT,
    total_paisa INTEGER NOT NULL,
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS purchase_lines (
    id INTEGER PRIMARY KEY,
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty INTEGER NOT NULL CHECK (qty > 0),      -- base units
    unit TEXT NOT NULL,                        -- unit the rate is quoted in (kg, l, pc)
    unit_qty TEXT NOT NULL,                    -- quantity in that unit, as entered
    rate_paisa INTEGER NOT NULL,               -- per quoted unit
    amount_paisa INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS adjustments (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    date TEXT NOT NULL,
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty INTEGER NOT NULL,
    reason TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    date TEXT NOT NULL,
    product_id INTEGER NOT NULL REFERENCES items(id),
    bom_id INTEGER NOT NULL REFERENCES boms(id),
    batches TEXT NOT NULL,                     -- decimal string, e.g. '1' or '1.5'
    expected_output INTEGER NOT NULL,
    actual_output INTEGER NOT NULL CHECK (actual_output >= 0),
    material_paisa INTEGER NOT NULL,
    labour_paisa INTEGER NOT NULL DEFAULT 0,
    overhead_paisa INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_lines (
    id INTEGER PRIMARY KEY,
    run_id INTEGER NOT NULL REFERENCES runs(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    planned INTEGER NOT NULL,
    actual INTEGER NOT NULL,
    value_paisa INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    client_uuid TEXT UNIQUE,                   -- lets an offline phone resend safely
    salesman_id INTEGER NOT NULL REFERENCES users(id),
    customer_id INTEGER NOT NULL REFERENCES parties(id),
    status TEXT NOT NULL CHECK (status IN
        ('SUBMITTED','APPROVED','REJECTED','INVOICED','DISPATCHED','CANCELLED')),
    created_at TEXT NOT NULL,
    captured_at TEXT,                          -- when the salesman pressed submit (may be offline)
    note TEXT
);

CREATE TABLE IF NOT EXISTS order_lines (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    qty INTEGER NOT NULL CHECK (qty > 0),      -- packets
    rate_paisa INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    fy TEXT NOT NULL,
    seq INTEGER NOT NULL,
    date TEXT NOT NULL,
    order_id INTEGER UNIQUE NOT NULL REFERENCES orders(id),
    customer_id INTEGER NOT NULL REFERENCES parties(id),
    place_of_supply TEXT NOT NULL,
    intra INTEGER NOT NULL,
    taxable_paisa INTEGER NOT NULL,
    cgst_paisa INTEGER NOT NULL,
    sgst_paisa INTEGER NOT NULL,
    igst_paisa INTEGER NOT NULL,
    total_paisa INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('POSTED','CANCELLED')),
    dispatched_at TEXT,
    cogs_paisa INTEGER,
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL,
    UNIQUE (fy, seq)
);

CREATE TRIGGER IF NOT EXISTS invoices_no_delete BEFORE DELETE ON invoices
BEGIN SELECT RAISE(ABORT, 'posted invoices are cancelled with a credit note, never deleted'); END;

CREATE TABLE IF NOT EXISTS invoice_lines (
    id INTEGER PRIMARY KEY,
    invoice_id INTEGER NOT NULL REFERENCES invoices(id),
    item_id INTEGER NOT NULL REFERENCES items(id),
    hsn TEXT,
    qty INTEGER NOT NULL,
    rate_paisa INTEGER NOT NULL,
    taxable_paisa INTEGER NOT NULL,
    gst_bp INTEGER NOT NULL,
    cgst_paisa INTEGER NOT NULL,
    sgst_paisa INTEGER NOT NULL,
    igst_paisa INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS credit_notes (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    date TEXT NOT NULL,
    invoice_id INTEGER UNIQUE NOT NULL REFERENCES invoices(id),
    amount_paisa INTEGER NOT NULL,
    reason TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY,
    number TEXT UNIQUE NOT NULL,
    date TEXT NOT NULL,
    customer_id INTEGER NOT NULL REFERENCES parties(id),
    invoice_id INTEGER REFERENCES invoices(id),
    amount_paisa INTEGER NOT NULL CHECK (amount_paisa > 0),
    mode TEXT NOT NULL,
    ref TEXT,
    user_id INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    user_id INTEGER REFERENCES users(id),
    action TEXT NOT NULL,
    entity TEXT NOT NULL,
    entity_id INTEGER,
    detail TEXT
);
"""


def connect(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    return con


def init_schema(con: sqlite3.Connection) -> None:
    con.executescript(SCHEMA)
    con.commit()
