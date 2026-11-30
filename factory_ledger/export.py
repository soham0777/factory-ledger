"""Render a report to CSV or PDF, and draw the GST tax invoice PDF."""
import csv
import io
from decimal import Decimal

from fpdf import FPDF

from .money import rs, fmt_bp
from .units import fmt_qty


def cell_text(value, kind, for_csv=False):
    if value is None or value == "":
        return ""
    if kind == "money":
        return f"{Decimal(value) / 100:.2f}" if for_csv else rs(value)
    if kind == "pct":
        return f"{Decimal(value) / 100:.2f}" if for_csv else fmt_bp(value)
    if isinstance(value, Decimal):
        return f"{value.normalize():f}"
    return str(value)


def to_csv(report) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in report["columns"]])
    kinds = [c[1] for c in report["columns"]]
    for row in report["rows"]:
        w.writerow([cell_text(v, k, True) for v, k in zip(row, kinds)])
    if report["totals"]:
        w.writerow([cell_text(v, k, True) for v, k in zip(report["totals"], kinds)])
    return ("﻿" + buf.getvalue()).encode("utf-8")   # BOM so Excel opens it as UTF-8


def _ascii(s: str) -> str:
    return str(s).replace("–", "-").replace("—", "-").replace("₹", "Rs.").encode("latin-1", "replace").decode("latin-1")


class _PDF(FPDF):
    def __init__(self, title, company, orientation="L"):
        super().__init__(orientation=orientation, unit="mm", format="A4")
        self.title_text, self.company = title, company
        self.set_auto_page_break(True, 12)
        self.set_margins(10, 10, 10)

    def header(self):
        self.set_font("Helvetica", "B", 12)
        self.cell(0, 6, _ascii(self.company), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 10)
        self.cell(0, 5, _ascii(self.title_text), new_x="LMARGIN", new_y="NEXT")
        self.ln(2)

    def footer(self):
        self.set_y(-10)
        self.set_font("Helvetica", "I", 7)
        self.cell(0, 5, f"Page {self.page_no()}", align="R")


def to_pdf(report, company, period) -> bytes:
    pdf = _PDF(f"{report['title']}  |  {period}", company)
    pdf.add_page()
    cols = report["columns"]
    width = pdf.w - 20
    weights = [2.2 if k == "text" else 1.3 for _, k in cols]
    ws = [width * x / sum(weights) for x in weights]
    pdf.set_font("Helvetica", "B", 7)
    pdf.set_fill_color(230, 236, 240)
    for (label, _), w in zip(cols, ws):
        pdf.cell(w, 6, _ascii(label), border=1, fill=True)
    pdf.ln()
    pdf.set_font("Helvetica", "", 7)

    def line(vals, bold=False):
        pdf.set_font("Helvetica", "B" if bold else "", 7)
        for v, (_, k), w in zip(vals, cols, ws):
            txt = _ascii(cell_text(v, k))
            while pdf.get_string_width(txt) > w - 1 and len(txt) > 3:
                txt = txt[:-2]
            pdf.cell(w, 5, txt, border=1, align="L" if k == "text" else "R")
        pdf.ln()

    for row in report["rows"]:
        line(row)
    if report["totals"]:
        line(report["totals"], bold=True)
    if report.get("note"):
        pdf.ln(2)
        pdf.set_font("Helvetica", "I", 7)
        pdf.multi_cell(0, 4, _ascii(report["note"]))
    return bytes(pdf.output())


def invoice_pdf(inv, lines, customer, company) -> bytes:
    """GST tax invoice: GSTIN, HSN, taxable value, CGST/SGST or IGST, FY numbering."""
    pdf = _PDF("TAX INVOICE", company["name"], orientation="P")
    pdf.add_page()
    pdf.set_font("Helvetica", "", 9)
    pdf.multi_cell(0, 4.5, _ascii(f"{company['address']}\nGSTIN: {company['gstin']}   State: {company['state']} "
                                  f"({company['state_code']})"))
    pdf.ln(2)
    pdf.set_font("Helvetica", "B", 9)
    pdf.cell(95, 5, _ascii(f"Invoice no: {inv['number']}"))
    pdf.cell(0, 5, _ascii(f"Date: {inv['date']}"), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.cell(95, 5, _ascii(f"Bill to: {customer['name']}"))
    pdf.cell(0, 5, _ascii(f"Place of supply: {inv['place_of_supply']}"), new_x="LMARGIN", new_y="NEXT")
    pdf.cell(95, 5, _ascii(f"GSTIN: {customer['gstin'] or 'Unregistered'}"))
    pdf.cell(0, 5, "Reverse charge: No", new_x="LMARGIN", new_y="NEXT")
    if inv["status"] == "CANCELLED":
        pdf.set_text_color(200, 0, 0)
        pdf.cell(0, 6, "CANCELLED - see credit note", new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(0, 0, 0)
    pdf.ln(3)

    intra = bool(inv["intra"])
    head = ["#", "Description", "HSN", "Qty", "Rate", "Taxable"] + (["CGST", "SGST"] if intra else ["IGST"]) + ["Total"]
    ws = [8, 52, 20, 14, 18, 24] + ([18, 18] if intra else [36]) + [18]
    pdf.set_font("Helvetica", "B", 8)
    pdf.set_fill_color(230, 236, 240)
    for h, w in zip(head, ws):
        pdf.cell(w, 6, h, border=1, fill=True, align="C")
    pdf.ln()
    pdf.set_font("Helvetica", "", 8)
    for n, ln in enumerate(lines, 1):
        rate = f"{ln['gst_bp'] / 200:g}%" if intra else f"{ln['gst_bp'] / 100:g}%"
        tax = [f"{rs(ln['cgst_paisa'])} @{rate}", f"{rs(ln['sgst_paisa'])} @{rate}"] if intra \
            else [f"{rs(ln['igst_paisa'])} @{rate}"]
        total = ln["taxable_paisa"] + ln["cgst_paisa"] + ln["sgst_paisa"] + ln["igst_paisa"]
        vals = [str(n), _ascii(ln["name"]), ln["hsn"] or "", str(ln["qty"]), rs(ln["rate_paisa"]),
                rs(ln["taxable_paisa"])] + tax + [rs(total)]
        for v, w, a in zip(vals, ws, "CLCRRR" + ("RR" if intra else "R") + "R"):
            pdf.cell(w, 6, v, border=1, align=a)
        pdf.ln()
    pdf.ln(2)
    summary = [("Taxable value", inv["taxable_paisa"])]
    summary += [("CGST", inv["cgst_paisa"]), ("SGST", inv["sgst_paisa"])] if intra else [("IGST", inv["igst_paisa"])]
    summary += [("Invoice total", inv["total_paisa"])]
    for k, v in summary:
        pdf.set_font("Helvetica", "B" if k == "Invoice total" else "", 9)
        pdf.cell(150, 6, k, align="R")
        pdf.cell(40, 6, "Rs. " + rs(v), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)
    pdf.set_font("Helvetica", "I", 8)
    pdf.multi_cell(0, 4, "Computer-generated invoice from the factory-ledger prototype. "
                         "Demo data only; GSTINs are dummy values.")
    return bytes(pdf.output())
