import pytest

from factory_ledger.money import to_paisa, mul_div, rs, pct_bp, fmt_bp
from factory_ledger.units import to_base, fmt_qty, UnitError

FLOUR = {"name": "Flour", "base_unit": "g", "carton_size": None}
OIL = {"name": "Oil", "base_unit": "ml", "carton_size": None}
MURUKKU = {"name": "Murukku 200 g", "base_unit": "pc", "carton_size": 20}


def test_to_paisa_is_exact():
    assert to_paisa("45") == 4500
    assert to_paisa("187.50") == 18750
    assert to_paisa("2.5") == 250
    assert to_paisa("0.005") == 1  # half-up


def test_mul_div_rounds_half_up_without_floats():
    assert mul_div(690000, 40000, 160000) == 172500   # 40 kg of a 160 kg / Rs 6,900 pool
    assert mul_div(750000, 250, 10000) == 18750       # 2.5% CGST on Rs 7,500
    assert mul_div(1, 1, 2) == 1


def test_indian_grouping():
    assert rs(787500) == "7,875.00"
    assert rs(1234567890) == "1,23,45,678.90"
    assert rs(-38750) == "-387.50"


def test_percent_in_basis_points():
    assert pct_bp(-12, 200) == -600
    assert pct_bp(500, 10000) == 500
    assert fmt_bp(-600) == "-6.00%"


def test_units_convert_to_integer_base():
    assert to_base("40", "kg", FLOUR) == 40000
    assert to_base("1.2", "kg", FLOUR) == 1200
    assert to_base("10.5", "L", OIL) == 10500
    assert to_base("9", "carton", MURUKKU) == 180
    assert to_base("150", "packet", MURUKKU) == 150


def test_units_reject_wrong_dimension_and_fractions():
    with pytest.raises(UnitError):
        to_base("1", "kg", OIL)
    with pytest.raises(UnitError):
        to_base("0.5", "pc", MURUKKU)
    with pytest.raises(UnitError):
        to_base("1", "carton", FLOUR)


def test_display():
    assert fmt_qty(120000, "g") == "120 kg"
    assert fmt_qty(19500, "ml") == "19.5 L"
    assert fmt_qty(306, "pc") == "306 pcs"
