# Design note

## 1. Data model

```mermaid
erDiagram
    ITEMS ||--o{ STOCK_MOVES : "every movement"
    ITEMS ||--o{ BOMS : "finished good has"
    BOMS ||--|{ BOM_LINES : "recipe"
    BOM_LINES }o--|| ITEMS : "raw / packaging"
    PARTIES ||--o{ PURCHASES : supplier
    PURCHASES ||--|{ PURCHASE_LINES : ""
    RUNS }o--|| BOMS : "made with version"
    RUNS ||--|{ RUN_LINES : "planned vs actual"
    PARTIES ||--o{ ORDERS : customer
    USERS ||--o{ ORDERS : salesman
    ORDERS ||--|{ ORDER_LINES : ""
    ORDERS ||--o| INVOICES : "becomes"
    INVOICES ||--|{ INVOICE_LINES : "HSN, CGST/SGST/IGST"
    INVOICES ||--o| CREDIT_NOTES : "cancelled by"
    INVOICES ||--o{ PAYMENTS : "paid by"
    USERS ||--o{ AUDIT_LOG : "who did what"
```

There is one item master for raw materials (`RAW`), packaging (`PACK`) and finished goods (`FG`), so all three share one ledger and one set of reports.

**`stock_moves` is the only place stock lives.** Each row is `(ts, item, ±qty, ±value_paisa, doc_type, doc_id, doc_ref, user)`. A balance is `SUM(qty), SUM(value)` for an item up to a date. Nothing stores a balance that someone could overwrite. Database triggers reject `UPDATE` and `DELETE` on the table, and reject `DELETE` on invoices. Every row points at its source document: an opening balance, a purchase, a run issue or run output, a run cost, a dispatch, a return or an adjustment. The stock ledger report is therefore just this table filtered by item.

Units: quantities are integers in a base unit per item, grams (`g`), millilitres (`ml`) or pieces (`pc`, which also covers packets). `units.to_base("10.5", "L", oil)` gives `10500`. A carton converts through the item's `carton_size`. A conversion that would leave a fraction of a base unit is refused, and so is a wrong dimension (litres of flour).

Money: integer paisa everywhere. `mul_div(a, b, c)` works out `a × b / c` in `Decimal` and rounds half-up once, so a 2.5% CGST on Rs 7,500 is exactly 18750 paisa.

## 2. How stock and BOM consumption are computed

**Sales loop.** Order (`SUBMITTED`) → admin check → `APPROVED` → invoice (`INVOICED`) → dispatch (`DISPATCHED`, FG out). The stock check before approval uses *free* stock:

    free = on hand − Σ packets on APPROVED/INVOICED orders not yet dispatched

If an order needs more than the free stock, approval raises an error naming the shortage. The order page then suggests `ceil(shortage / batch_output)` batches and checks that the raw materials for them are in stock. For Distributor B: free 88, ordered 120, so the shortage is 32 and 1 batch is suggested.

**Production loop.** A BOM version has `batch_output` (200 packets) and lines. Each line has a `qty_per_batch` (in base units), a `basis` and a `rounding` rule:

| basis | planned quantity | used for |
|---|---|---|
| `BATCH` | qty_per_batch × batches | flour 40 kg, oil 10 L, spice 1.2 kg |
| `OUTPUT` | qty_per_batch × good packets / batch_output, then rounded | pouches 1 per packet; cartons 10 per 200, rounded down to full cartons |

Raw materials are an *input* decision (you put 40 kg in the kettle), so they are planned per batch. Packaging is only needed for what came out, so it is planned against the good output. That is why 188 good packets plan 188 pouches and 9 cartons.

Posting a run is one transaction:
1. for each BOM line, take the actual quantity out of stock at weighted-average cost (`RUN_ISSUE`). If any line is short, the whole run is rolled back;
2. put the good packets into finished goods, valued at the sum of those costs (`RUN_OUTPUT`);
3. save `run_lines(planned, actual, value)`.

Variance is `(actual − planned) / planned`, shown in basis points and flagged when its absolute value is above `variance_tolerance_bp` (300 = 3%). Yield variance is `(good − expected) / expected`. Labour and gas/power can be entered later. The difference goes to the FG ledger as a value-only move (`RUN_COST`, qty 0) and is written to the audit log with the old and new values.

## 3. Costing and valuation

**Moving weighted average.** For an issue of `q` from a pool holding `Q` units worth `V` paisa:

    value_out = round(V × q / Q)        and when q = Q, value_out = V exactly

Because the value taken out is subtracted from the same pool, rounding never builds up: the ledger's value column always adds up to the paisa (there is a test for this). Flour: (100 kg × 42 + 60 kg × 45) = Rs 6,900 for 160 kg, so 40 kg costs Rs 1,725 and the 120 kg left is worth Rs 5,175.

**Cost per packet** = (materials at weighted average + labour + gas/power for the run) / good packets:

    (1,725 + 1,470 + 240 + 485 + 135 + 1,200 + 600) / 188 = 5,855 / 188 = Rs 31.14

Wastage is carried by the good packets. The variance lines show where it came from (+0.5 L oil, 6 pouches, 12 packets short of yield). Margin = selling price − cost per packet = Rs 18.86 (37.7%).

**Dispatch** takes finished goods out at their weighted-average cost (cost of goods sold), using the same formula. **Cancelling an invoice** raises a credit note for the full value, and if the goods had left, posts a `RETURN` that reverses each dispatch movement at exactly the value it went out at.

**Reports** read only documents and the ledger, filtered by date: sales register, customer- and product-wise sales, a GST summary laid out for GSTR-1 tables 4A, 7, 9B and 12 and GSTR-3B 3.1(a), the purchase register, stock summary and ledger, production planned vs actual, cost per packet, collections, and outstanding with ageing. Payments are matched first to the invoice they name, then to the oldest open invoice. Each report is one row structure that is rendered to HTML, CSV or PDF, so the three outputs cannot disagree.
