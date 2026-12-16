"""Stock ledger engine.

Balance of an item = SUM(qty), SUM(value_paisa) over its moves.
Valuation is moving weighted average: an issue takes value
    value_out = round(pool_value * qty_out / pool_qty)
and when an issue empties the pool it takes the whole remaining value,
so the money in the ledger always reconciles to the paisa.
"""
from datetime import datetime, timedelta, timezone

from .money import mul_div

IST = timezone(timedelta(hours=5, minutes=30))


class InsufficientStock(Exception):
    def __init__(self, item, needed, available):
        self.item, self.needed, self.available = item, needed, available
        super().__init__(f"{item['name']}: need {needed}, have {available}")


def now() -> str:
    """Current wall-clock time in IST as naive ISO string (consistent with ledger timestamps)."""
    return datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds")


def today() -> str:
    """Current calendar date in IST (YYYY-MM-DD)."""
    return datetime.now(IST).date().isoformat()


def balance(db, item_id, upto: str | None = None) -> tuple[int, int]:
    sql = "SELECT COALESCE(SUM(qty),0), COALESCE(SUM(value_paisa),0) FROM stock_moves WHERE item_id=?"
    args = [item_id]
    if upto:
        sql += " AND ts <= ?"
        args.append(upto)
    q, v = db.execute(sql, args).fetchone()
    return int(q), int(v)


def post(db, item_id, qty, value, doc_type, doc_id, doc_ref, user_id=None, note=None, ts=None):
    db.execute(
        "INSERT INTO stock_moves(ts,item_id,qty,value_paisa,doc_type,doc_id,doc_ref,note,user_id)"
        " VALUES(?,?,?,?,?,?,?,?,?)",
        (ts or now(), item_id, qty, value, doc_type, doc_id, doc_ref, note, user_id),
    )


def issue_value(db, item_id, qty) -> int:
    q, v = balance(db, item_id)
    if q <= 0:
        return 0
    if qty >= q:
        return v
    return mul_div(v, qty, q)


def issue(db, item, qty, doc_type, doc_id, doc_ref, user_id=None, note=None, ts=None) -> int:
    """Take qty out at weighted-average cost. Refuses to go negative."""
    available, _ = balance(db, item["id"])
    if qty > available:
        raise InsufficientStock(item, qty, available)
    value = issue_value(db, item["id"], qty)
    post(db, item["id"], -qty, -value, doc_type, doc_id, doc_ref, user_id, note, ts)
    return value


def receive(db, item, qty, value, doc_type, doc_id, doc_ref, user_id=None, note=None, ts=None):
    post(db, item["id"], qty, value, doc_type, doc_id, doc_ref, user_id, note, ts)


def avg_cost(db, item_id) -> int:
    """Weighted-average cost per base unit, in paisa x 1000 (to keep precision for g/ml)."""
    q, v = balance(db, item_id)
    return mul_div(v, 1000, q) if q else 0
