"""Money is stored as integer paisa. Decimal is used only at the edges
(parsing user input, multiply-then-divide) and every result is rounded
half-up back to whole paisa, so totals never drift through floats."""
from decimal import Decimal, ROUND_HALF_UP, ROUND_FLOOR, ROUND_CEILING, InvalidOperation

ONE = Decimal(1)


def dec(value) -> Decimal:
    try:
        return Decimal(str(value).strip().replace(",", ""))
    except (InvalidOperation, AttributeError):
        raise ValueError(f"not a number: {value!r}")


def to_paisa(rupees) -> int:
    """'45' -> 4500, '187.5' -> 18750"""
    return int((dec(rupees) * 100).quantize(ONE, ROUND_HALF_UP))


def mul_div(a, b, c, rounding=ROUND_HALF_UP) -> int:
    """round(a * b / c) using exact decimal arithmetic."""
    if c == 0:
        raise ZeroDivisionError("mul_div by zero")
    return int((Decimal(a) * Decimal(b) / Decimal(c)).quantize(ONE, rounding))


def mul_div_floor(a, b, c) -> int:
    return mul_div(a, b, c, ROUND_FLOOR)


def mul_div_ceil(a, b, c) -> int:
    return mul_div(a, b, c, ROUND_CEILING)


def rs(paisa, symbol: bool = False) -> str:
    """Format paisa as rupees with Indian digit grouping: 123456789 -> 12,34,567.89"""
    if paisa is None:
        return ""
    neg = paisa < 0
    p = abs(int(paisa))
    whole, frac = divmod(p, 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    out = f"{s}.{frac:02d}"
    if symbol:
        out = "Rs. " + out
    return "-" + out if neg else out


def pct_bp(part, whole) -> int:
    """Percentage in basis points (1% = 100), rounded half-up. 6/100 -> 600."""
    if whole == 0:
        return 0
    return mul_div(part, 10000, whole)


def fmt_bp(bp: int) -> str:
    sign = "+" if bp > 0 else ""
    return f"{sign}{Decimal(bp) / 100:.2f}%"
