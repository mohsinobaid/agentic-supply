# Business rules

These rules define the "known answers". The deterministic tools implement exactly these rules, and every scenario's `expected.json` is derived from them by hand. The LLM never does any of this arithmetic.

## Data model

| File | Key | Meaning |
|---|---|---|
| `scenario.json` | `scenario_id` | `as_of` time and policy parameters (horizon, production lead time, expedite budget) |
| `orders.csv` | `order_id` | Customer order: site, product, qty (finished units), priority (1 = highest), `due_at` |
| `bom.csv` | `product`+`part` | Input units consumed per finished unit |
| `inventory.csv` | `record_id` | On-hand stock and safety stock per site and part |
| `shipments.csv` | `shipment_id` | Inbound supply: original ETA, revised ETA (blank = on time), status |
| `capacity.csv` | `record_id` | Finished units a site can produce on a calendar date (UTC) |
| `suppliers.csv` | `supplier_id` | Unit cost, lead time and minimum order quantity (MOQ) per part |
| `lanes.csv` | `lane_id` | Site-to-site transfer: transit hours and cost per unit |

All times are UTC.

## Impact rules

- **R1 Window.** An order is in scope when `as_of < due_at <= as_of + horizon_hours`.
- **R2 Need-by.** Inputs must be on site by `need_by = due_at - production_lead_hours`. Production happens on the calendar date of `need_by`.
- **R3 Material allocation.** For each site and part, in-scope orders are processed in the order (priority, due_at, order_id). Supply lots are on-hand stock (available at `as_of`) and inbound shipments, using `revised_eta` when present, otherwise `original_eta`; cancelled shipments are ignored. Each order takes stock from lots that arrive by its `need_by`, **latest-arriving lot first** (so early stock stays free for tighter deadlines). Unmet quantity is the order's **shortage**.
- **R4 Capacity.** For each site and production date, orders in the same sequence consume that date's capacity. Unmet finished units are a **capacity shortfall**.
- **R5 At risk.** An order is at risk if it has a shortage or a capacity shortfall in any part.
- **R6 Delay.** A short order is completed from lots arriving after its `need_by`, earliest first. `projected_ready = latest arrival used + production_lead_hours`; `delay_hours = projected_ready - due_at`. If no lot in the data can cover it, the delay is reported as unknown, never estimated.
- **R7 Finished units short** = shortage units / BOM quantity per unit.
- Safety stock does not block a site's own orders. It only limits transfers out (R8).

## Option rules

- **R8 Transferable stock** at a source site = `on_hand - in-window requirements at that site - safety_stock` (floored at 0). Inbound shipments to the source are not counted, since they could slip too.
- **R9 Actions.**
  - `TRANSFER`: up to the transferable qty over a lane; arrives at `as_of + transit_hours`; cost = qty x lane `cost_per_unit`.
  - `ALT_SUPPLIER`: qty = max(shortage still uncovered, MOQ); arrives at `as_of + lead_time_hours`; cost = qty x `unit_cost`.
  - `WAIT`: no action; orders are completed from the delayed shipment.
- **R10 Plans** are WAIT, each single action, and TRANSFER + each alternate supplier. Each plan re-runs the R3 and R6 allocation for the short orders, with the plan's new lots added to the delayed shipments.
- **R11 Hard constraints.** A plan is feasible only if all of these hold:
  - HC1: a transfer never takes the source below its in-window requirements plus safety stock.
  - HC2: alternate supplier orders meet the MOQ.
  - HC3: every in-window priority-1 order is on time.
  - HC4: total plan cost is within `expedite_budget`.
  - HC5: production at each site and date stays within capacity.
- **R12 Recommendation.** Among feasible plans: fewest late orders, then fewest total late hours, then lowest cost.

## Baseline derivation (checks `data/scenarios/baseline/expected.json`)

`as_of` = 2027-01-04 08:00, so the window ends at 2027-01-07 08:00. SO-1005 and NO-2003 fall outside it.

**SOUTH, RES-200.** Lots: INV-S-RES 300 now; SH-101 800 at 01-08 20:00 (delayed from 01-04 20:00).

| Order | P | Need | Need-by | On-time stock | Short | Ready | Delay |
|---|---|---|---|---|---|---|---|
| SO-1001 | 1 | 100 x 2 = 200 | 01-04 16:00 | 200 from INV-S-RES | 0 | | |
| SO-1003 | 1 | 120 x 2 = 240 | 01-05 20:00 | 100 from INV-S-RES | 140 (70 FG) | 01-09 20:00 | 72 h |
| SO-1002 | 2 | 150 x 1 = 150 | 01-05 12:00 | 0 | 150 | 01-09 20:00 | 80 h |
| SO-1004 | 3 | 80 x 1 = 80 | 01-06 06:00 | 0 | 80 | 01-09 20:00 | 62 h |

Total shortage is 370 RES-200 units. With the original ETA, SH-101 would arrive before every need-by except SO-1001's, which on-hand stock covers, so there would be no shortage: the delay is the root cause. ADD-7 and PKG-10 have no shortage. Capacity load peaks at 270 out of 300 at SOUTH on 01-05, so there is no shortfall.

**NORTH transferable RES-200:** 900 - (300 for NO-2001 + 200 for NO-2002) - 200 safety stock = **200**.

**Plans** (lot T = transfer 200 arriving 01-04 20:00; A1 = SUP-ALT1 arriving 01-05 14:00; A2 = SUP-ALT2 arriving 01-06 20:00):

| Plan | Cost | Late orders (hours) | Feasible |
|---|---|---|---|
| WAIT | 0 | SO-1003 72, SO-1002 80, SO-1004 62 | No (HC3) |
| TRANSFER 200 | 300 | SO-1002 80, SO-1004 62 | Yes |
| SUP-ALT1 500 (MOQ) | 3400 | SO-1002 2 | Yes |
| SUP-ALT2 370 | 2183 | SO-1003 24, SO-1002 32, SO-1004 14 | No (HC3) |
| TRANSFER 200 + SUP-ALT1 500 | 3700 | none | Yes, **recommended** |
| TRANSFER 200 + SUP-ALT2 300 | 2070 | SO-1002 32, SO-1004 14 | Yes |

In the recommended plan, SO-1003 takes 140 from A1 (the latest lot by its need-by), SO-1002 takes 150 from T, and SO-1004 takes 80 from A1. Every order is on time.
