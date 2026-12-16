# factory-ledger

Order-to-audit prototype for a small packaged-snack factory: a salesman's order on a phone becomes a GST invoice and a dispatch, a recipe-based production run moves raw materials into finished goods, and both feed the monthly reports for the auditor. Every transaction is entered once and lands in one append-only stock ledger.

Built by **Soham Kadu** for the CDI (NIT Tiruchirappalli) Winter 2026 software developer internship task.

## Run it

Needs Python 3.10+.

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip install -r requirements.txt
.venv/bin/python run.py                          # http://127.0.0.1:8000, seeds Section 5 master data on first start
```

| Command | What it does |
|---|---|
| `python run.py` | start the app (creates and seeds `instance/factory.db` if missing) |
| `python run.py --reset` | wipe and reload the Section 5 master data and opening stock |
| `python run.py --benchmark` | wipe, reload and play the whole Section 5 scenario, then start, so every report has data |
| `python -m factory_ledger.benchmark` | run the scenario on a throwaway database and print every check from the brief |
| `python -m pytest` | test suite (`pip install -r requirements-dev.txt` first): stock, GST/IGST, cancellations, security, web flow and role checks |
| `docker compose up` | same app under gunicorn on port 8000, database kept in a volume |

### Test logins (password `demo123` for all)

| Username | Role | Lands on |
|---|---|---|
| `salesman_a`, `salesman_b` | Salesman (phone) | New order |
| `admin` | Factory admin | Dashboard, orders, invoices, payments |
| `production` | Production supervisor | Production runs, purchases, stock |
| `auditor` | Accountant / auditor, read-only | Reports |
| `owner` | Owner, read-only | Dashboard |

## Stack and why

Python + Flask + SQLite, server-rendered HTML, a little vanilla JavaScript for the phone screen, `fpdf2` for PDFs. A factory with 5 to 15 salesmen fits on one small server, and one SQLite file is easy to back up and to hand to an auditor. Server-rendered pages load fast on a weak mobile network and need no build step, and keeping the business rules in one plain Python module (`services.py`) means the tests, the benchmark script and the web screens all run the same code.

## Section 5 benchmark: results

`python -m factory_ledger.benchmark` prints this. `tests/test_benchmark.py` asserts it, and `tests/test_web.py` repeats it through the screens.

| Check | Expected | This system |
|---|---|---|
| Flour closing balance | 120 kg | **120 kg** |
| Oil closing balance | 19.5 L | **19.5 L** |
| Pouches closing balance | 306 | **306** |
| Finished goods after run | 238 packets | **238** |
| Finished goods after Retailer A dispatch | 88 packets | **88** |
| Yield variance | 188 vs 200, −6%, flagged | **−6.00%, flagged** |
| Oil consumption variance | +5%, flagged | **+5.00%, flagged** |
| Retailer A invoice | 7,500 + 187.50 + 187.50 = 7,875 | **INV/2026-27/0001: 7,500.00 + 187.50 CGST + 187.50 SGST = 7,875.00** |
| Retailer A outstanding | 3,875 | **3,875.00** |
| Distributor B order | shortage of 32 flagged; IGST if invoiced | **short by 32, approval blocked, "make 1 batch" suggested; IGST would be 300.00** |
| Cost per packet | your figure | **Rs 31.14**, margin Rs 18.86 (37.7%) on Rs 50 |

### How the cost per packet is worked out

Moving weighted average for materials, labour and gas/power charged to the run that used them, spread over good packets only.

| Line | Working | Rs |
|---|---|---|
| Flour 40 kg | pool after purchase: 100 kg × 42 + 60 kg × 45 = 6,900 for 160 kg → 43.125/kg | 1,725.00 |
| Oil 10.5 L | × 140 | 1,470.00 |
| Spice mix 1.2 kg | × 200 | 240.00 |
| Pouches 194 | 188 used + 6 damaged, × 2.50 | 485.00 |
| Cartons 9 | × 15 | 135.00 |
| **Materials** | | **4,055.00** |
| Labour + gas/power | 1,200 + 600 | 1,800.00 |
| **Run cost** | | **5,855.00** |
| **Per good packet** | 5,855 / 188 | **31.14** |

I chose weighted average because flour is one physical pile: the new 45-rupee flour is tipped onto the old 42-rupee flour, so FIFO layers would be bookkeeping fiction, and "last price" would overstate this run by 75 rupees. Wastage is not costed separately: the 12 missing packets and 6 damaged pouches simply raise the cost of the 188 good ones, which is what the owner pays.

### Where my numbers need a word of explanation

- **Pouch variance is flagged too (+3.19%).** Packaging is planned against good packets made (188 pouches for 188 packets), so the 6 damaged pouches show as +6 over plan, which is above the 3% tolerance. The brief's table does not list this check, but I think a supervisor wants to see it. The closing balance of 306 matches.
- **Cartons are planned as 9, not 10.** 188 packets fill 9 full cartons of 20 and leave 8 loose packets. The BOM line is set to "full cartons only", so 9 used is 0% variance.
- **Opening finished goods are valued at an assumed Rs 30/packet.** The brief gives the opening quantity (50) but not its cost. This affects stock value and the cost of goods dispatched (Rs 3,501.05 for Retailer A's 150 packets), not the cost per packet of the run.
- **Labour and gas are added after the dispatch** (step 8 comes after step 5). The 1,800 rupees is posted to the finished-goods ledger as a value-only movement, so it sits in the 88 packets still in stock (closing FG value Rs 3,853.95) rather than going back into the cost of the 150 already sold. Re-costing past dispatches is a known gap.

## What is built, against the tiers in Section 6

**Must have: all done**
- Login with five roles (salesman, admin, production, auditor, owner); every route is checked on the server
- Masters for products, raw and packaging items, customers, suppliers and a versioned BOM (old runs keep their recipe)
- Mobile order entry (two taps per product, carton-sized +/− buttons) and admin approval with a stock check
- GST tax invoice PDF: GSTIN, HSN, taxable value, CGST+SGST or IGST by place of supply, numbering per financial year (`INV/2026-27/0001`)
- A production run that takes raw materials and packaging out and puts finished goods in, all in one transaction
- Planned vs actual consumption and yield, with a variance % on every line
- Stock summary (opening + receipts − issues = closing) and a stock ledger in which every row names its source document
- Sales register and stock report as CSV (Excel) and PDF

**Should have: all done**
- Purchases and supplier records
- Payments against invoices or on account; outstanding by customer with 0-30 / 31-60 / 61-90 / 90+ day ageing
- Cost per packet with labour and overheads, and margin against selling price
- GST summary arranged for GSTR-1 (B2B 4A, B2C 7, credit notes 9B, HSN table 12) and GSTR-3B 3.1(a)
- Variance alerts beyond a tolerance (3%, stored in `settings`)
- Owner dashboard: today's orders, pending approvals, stock with low-stock flags, variance alerts, cost per packet, dues

**Stretch goals done**
- Offline order capture with sync: the phone keeps unsent orders in local storage and a service worker caches the order screen; each order carries a `client_uuid`, so a resend can never create a duplicate
- Reorder levels and low-stock alerts
- Production planning from a short order: "short by 32, make 1 batch", with a check that raw materials for that batch are in stock
- WhatsApp and email share links for the invoice

**Also:** posted invoices cannot be deleted (a database trigger blocks it). Cancelling raises a credit note and returns dispatched stock at the cost it left at. The stock ledger is append-only (triggers block UPDATE and DELETE). Edits to order lines, item prices and run costs are written to the audit trail with user, time, old and new values. Stock counts are corrected with a reasoned adjustment document.

## Assumptions

- Factory in Tamil Nadu (state code 33). Customers in state 33 get CGST + SGST; customers elsewhere get IGST.
- GST 5% on Murukku, HSN 21069099. GST is worked out per line and rounded half-up to the paisa.
- Money is held as integer paisa and quantities as integer grams, millilitres or pieces. Decimal is used only to parse input and to multiply then divide, so nothing drifts through floats.
- "Free stock" for an order = on hand − packets promised to approved or invoiced orders that have not been dispatched. Approval is blocked if it is not enough. No partial dispatch.
- A production run is posted once. Labour and overheads can be added or corrected later (logged). Material quantities are corrected with a stock adjustment, not by editing the run.
- Purchases are recorded before input GST. Input tax credit is out of scope.
- All GSTINs, names and phone numbers are made up.

## Known gaps

- No batch numbers or expiry dates yet (the ledger has room for a batch column).
- No partial dispatch or sales returns other than full cancellation by credit note.
- Overheads are per run. Monthly overhead allocation across products is not built.
- No Tally export, e-invoice or e-way bill.
- Passwords are hashed (werkzeug scrypt), but there is no password reset or user-management screen. Users come from the seed.
- SQLite with one writer suits a single factory, not many sites.

## Layout

```
factory_ledger/
  db.py         schema, append-only triggers
  money.py      paisa maths, Indian number format
  units.py      kg/g/L/ml/pcs/cartons to integer base units
  ledger.py     stock moves, balances, weighted-average issue
  services.py   every business operation, one transaction each
  reports.py    the Section 4.6 reports as plain row data
  export.py     CSV, report PDF, GST invoice PDF
  web.py        Flask routes and role checks
  seed.py       Section 5 master data and test logins
  benchmark.py  the Section 5 scenario, end to end
tests/          pytest
DESIGN.md       data model, stock and BOM logic, costing
```

Built with the help of an AI coding assistant (Claude). I reviewed the code and can explain and change any part of it.
