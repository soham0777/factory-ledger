"""Unit conversion. Every quantity is stored as an integer in the item's
base unit (g, ml or pc). 10.5 L -> 10500 ml, 1.2 kg -> 1200 g.
'carton' is item-specific: it converts through the item's carton_size."""
from decimal import Decimal

from .money import dec

# unit -> (base unit, factor)
UNITS = {
    "kg": ("g", 1000), "g": ("g", 1),
    "l": ("ml", 1000), "litre": ("ml", 1000), "ltr": ("ml", 1000), "ml": ("ml", 1),
    "pc": ("pc", 1), "pcs": ("pc", 1), "piece": ("pc", 1),
    "packet": ("pc", 1), "pkt": ("pc", 1),
}

DISPLAY = {"g": ("kg", 1000), "ml": ("L", 1000), "pc": ("pcs", 1)}


class UnitError(ValueError):
    pass


def to_base(qty, unit: str, item) -> int:
    """Convert a user quantity to integer base units of `item`."""
    unit = unit.strip().lower()
    q = dec(qty)
    if unit in ("carton", "cartons", "ctn"):
        size = item["carton_size"]
        if not size:
            raise UnitError(f"{item['name']} has no carton size")
        base, factor = "pc", size
    else:
        if unit not in UNITS:
            raise UnitError(f"unknown unit {unit!r}")
        base, factor = UNITS[unit]
    if base != item["base_unit"]:
        raise UnitError(f"cannot measure {item['name']} ({item['base_unit']}) in {unit}")
    value = q * factor
    if value != value.to_integral_value():
        raise UnitError(f"{qty} {unit} is finer than 1 {base}")
    return int(value)


def from_base(qty: int, base_unit: str) -> Decimal:
    unit, factor = DISPLAY[base_unit]
    return Decimal(qty) / factor


def fmt_qty(qty: int, base_unit: str, with_unit: bool = True) -> str:
    unit, factor = DISPLAY[base_unit]
    v = Decimal(qty) / factor
    s = f"{v.normalize():f}" if factor > 1 else str(qty)
    return f"{s} {unit}" if with_unit else s


def unit_label(base_unit: str) -> str:
    return DISPLAY[base_unit][0]
