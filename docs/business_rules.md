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
| `lanes.csv` | `lane_id` | Site-to-site lane: transit hours, cost per input unit moved, cost per finished unit shipped |

All times are UTC.

## Impact rules

- **R1 Window.** An order is in scope when `as_of < due_at <= as_of + horizon_hours`.
- **R2 Need-by.** Inputs must be on site by `need_by = due_at - production_lead_hours`. Production happens on the calendar date of `need_by`.
- **R3 Material allocation.** For each site and part, in-scope orders are processed in the order (priority, due_at, order_id). Supply lots are on-hand stock (available at `as_of`) and inbound shipments, using `revised_eta` when present, otherwise `original_eta`; cancelled shipments are ignored. Each order takes stock from lots that arrive by its `need_by`, **latest-arriving lot first** (so early stock stays free for tighter deadlines). Unmet quantity is the order's **shortage**.
- **R4 Capacity.** For each site and production date, orders in the same sequence consume that date's capacity. Unmet finished units are a **capacity shortfall**.
- **R5 At risk.** An order is at risk if it has a shortage or a capacity shortfall in any part.
- **R6 Delay.** A short order is completed from lots arriving after its `need_by`, earliest first. `projected_ready = latest arrival used + production_lead_hours`; `delay_hours = projected_ready - due_at`. If no lot in the data can cover it, the delay is reported as unknown, never estimated.
- **R6b Capacity delay.** Capacity-short units roll to the next date at the same site with spare capacity, competing with that date's orders in the same sequence. Each day rolled adds 24 hours. An order's delay is the larger of its material delay and its capacity delay.
- **R7 Finished units short** = shortage units / BOM quantity per unit.
- Safety stock does not block a site's own orders. It only limits transfers out (R8).
- **R7b Bad data.** A required source that is missing or unavailable stops the calculations that need it, and the error is reported. Two records with the same key and different values are a conflict: the record is set aside, the calculation is run once for each conflicting value, and orders whose result differs are reported as **unresolved**, neither at risk nor safe. Nothing is guessed.

## Option rules

- **R8 Transferable stock** at a source site = `on_hand - in-window requirements at that site - safety_stock` (floored at 0). Inbound shipments to the source are not counted, since they could slip too.
- **R9 Actions.**
  - `TRANSFER`: input stock over a lane, qty = min(total shortage at the target, transferable); arrives at `as_of + transit_hours`; cost = qty x `cost_per_unit`. Source on-hand drops by qty.
  - `SHIFT`: move whole at-risk orders to the other site ("rescheduling work"). Orders are taken in priority sequence; an order moves only if the other site's transferable stock covers every input it needs and that site has spare capacity on its production date. At the new site `need_by = due_at - transit_hours - production_lead_hours`. Cost = finished units x `fg_cost_per_unit`.
  - `ALT_SUPPLIER`: qty = max(on-time shortage left after the plan's other action, MOQ); arrives at `as_of + lead_time_hours`; cost = qty x `unit_cost`.
  - `WAIT`: no action; orders are completed from the delayed shipment.
- **R10 Plans** are WAIT, TRANSFER, SHIFT, each alternate supplier alone, and TRANSFER or SHIFT combined with each alternate supplier. A plan is evaluated by applying its actions to a copy of the data and re-running the full impact calculation (R3 to R6b), so options and impact always use the same engine.
- **R11 Hard constraints.** A plan is feasible only if all of these hold:
  - HC1: a transfer never takes the source below its in-window requirements plus safety stock.
  - HC2: alternate supplier orders meet the MOQ.
  - HC3: every in-window priority-1 order is on time.
  - HC4: total plan cost is within `expedite_budget`.
  - HC5: orders moved by a SHIFT fit the receiving site's capacity.
  - HC6: the plan puts no order at risk that waiting would not (do no harm).
- **R12a Material balance** (reported per plan, not used for ranking). For the focus site and part: `shortage_to_cover` is the at-risk shortage (after a SHIFT, the shortage left once the moved orders' need is gone); `units_added` is the plan's TRANSFER plus ALT_SUPPLIER quantity; `surplus_units = max(0, units_added - shortage_to_cover)` and `uncovered_units = max(0, shortage_to_cover - units_added)`. Baseline TRANSFER+ALT_SUP-ALT1: 700 added for 370, so 330 surplus. The agent quotes these instead of computing them.
- **R12 Recommendation.** Among feasible plans: fewest late orders, then fewest total late hours, then lowest cost. The runner-up is the next plan in that ranking. If no plan is feasible, the system says so and shows the least-bad plans; it does not relax a hard constraint on its own.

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

**NORTH transferable RES-200:** 900 - (300 for NO-2001 + 200 for NO-2002) - 200 safety stock = **200**. Transferable ADD-7 = 500 - 200 - 50 = 250.

**SHIFT selection:** SO-1003 needs 240 RES-200, more than 200, so it is skipped. SO-1002 (150 FG-B: 150 RES-200, 150 ADD-7) fits; its NORTH need-by is 01-05 00:00, and NORTH load that day becomes 200 + 150 = 350 out of 400. That leaves 50 RES-200, too little for SO-1004 (80). Cost = 150 x 3.00 = 450.

**Plans** (lot T = transfer 200 arriving 01-04 20:00; A1 = SUP-ALT1 arriving 01-05 14:00; A2 = SUP-ALT2 arriving 01-06 20:00):

| Plan | Cost | Late orders (hours) | Feasible |
|---|---|---|---|
| WAIT | 0 | SO-1003 72, SO-1002 80, SO-1004 62 | No (HC3) |
| TRANSFER 200 | 300 | SO-1002 80, SO-1004 62 | Yes |
| SUP-ALT1 500 (MOQ) | 3400 | SO-1002 2 | Yes |
| SUP-ALT2 370 | 2183 | SO-1003 24, SO-1002 32, SO-1004 14 | No (HC3) |
| TRANSFER 200 + SUP-ALT1 500 | 3700 | none | Yes, **recommended** |
| TRANSFER 200 + SUP-ALT2 300 | 2070 | SO-1002 32, SO-1004 14 | Yes |
| SHIFT SO-1002 | 450 | SO-1003 72, SO-1004 62 | No (HC3) |
| SHIFT SO-1002 + SUP-ALT1 500 | 3850 | none | Yes, runner-up |
| SHIFT SO-1002 + SUP-ALT2 300 | 2220 | SO-1003 24, SO-1004 14 | No (HC3) |

In the recommended plan (re-running R3 with all lots), SO-1001 takes 200 on-hand, SO-1003 takes 240 from A1 (the latest lot by its need-by), SO-1002 takes 150 from T, and SO-1004 takes 80 from A1. Every order is on time.

## Compound derivation

As baseline, but SOUTH capacity on 01-05 is 180 (CAP-S-0105). That day SO-1003 (P1, 120) is served first, leaving 60 for SO-1002 (150): **90 units short**, rolled to 01-06 (300 - 80 for SO-1004 = 220 spare), so a 24 h capacity delay. The at-risk set is unchanged (SO-1002's 80 h material delay is larger), but every material-only plan now leaves SO-1002 at least 24 h late:

| Plan | Cost | Late orders (hours) | Feasible |
|---|---|---|---|
| WAIT | 0 | SO-1003 72, SO-1002 80, SO-1004 62 | No (HC3) |
| TRANSFER | 300 | SO-1002 80, SO-1004 62 | Yes |
| SUP-ALT1 | 3400 | SO-1002 24 | Yes, runner-up |
| SUP-ALT2 | 2183 | SO-1003 24, SO-1002 32, SO-1004 14 | No (HC3) |
| TRANSFER + SUP-ALT1 | 3700 | SO-1002 24 | Yes |
| TRANSFER + SUP-ALT2 | 2070 | SO-1002 32, SO-1004 14 | Yes |
| SHIFT SO-1002 | 450 | SO-1003 72, SO-1004 62 | No (HC3) |
| SHIFT SO-1002 + SUP-ALT1 | 3850 | none | Yes, **recommended** |
| SHIFT SO-1002 + SUP-ALT2 | 2220 | SO-1003 24, SO-1004 14 | No (HC3) |

Shifting SO-1002 off SOUTH's reduced line is what removes the capacity delay, so the recommendation changes from TRANSFER + SUP-ALT1 to SHIFT + SUP-ALT1.

## Changed-input derivation

Edits to data only: SO-1004 priority 3 to 1, SO-1002 qty 150 to 180, SUP-ALT2 lead time 60 h to 34 h (arrives 01-05 18:00). The sequence becomes SO-1001, SO-1003, SO-1004 (all P1), then SO-1002. Shortages: SO-1003 140, SO-1004 80, SO-1002 180, total **400**; 2 P1 orders at risk. SOUTH 01-05 load is exactly 300, so there is no capacity shortfall. SHIFT now moves SO-1004 (80 RES-200; SO-1003 still needs too much), cost 240.

| Plan | Cost | Late orders (hours) | Feasible |
|---|---|---|---|
| WAIT | 0 | SO-1003 72, SO-1004 62, SO-1002 80 | No (HC3) |
| TRANSFER | 300 | SO-1004 62, SO-1002 80 | No (HC3: SO-1004 is now P1) |
| SUP-ALT1 500 | 3400 | SO-1002 2 | Yes |
| SUP-ALT2 400 | 2360 | SO-1002 6 | Yes |
| TRANSFER + SUP-ALT1 500 | 3700 | none | Yes, runner-up |
| TRANSFER + SUP-ALT2 300 | 2070 | none | Yes, **recommended** |
| SHIFT SO-1004 | 240 | SO-1003 72, SO-1002 80 | No (HC3) |
| SHIFT SO-1004 + SUP-ALT1 500 | 3640 | SO-1002 2 | Yes |
| SHIFT SO-1004 + SUP-ALT2 320 | 2128 | SO-1002 6 | Yes |

## Failure derivations

- **failure:** `shipments.csv` holds two SH-101 records with revised ETAs 01-08 20:00 and 01-05 06:00. Under the first, SO-1002, SO-1003 and SO-1004 are at risk (as baseline); under the second, none are (all need-bys are after 01-05 06:00). So those three are **unresolved**, SO-1001 is safe either way, and no option is recommended until the ETA is confirmed. The supplier source is also unavailable, so no alternate-supplier plan may be proposed.
- **failure_missing:** `inventory.csv` is absent. Impact cannot be computed; the system reports `MISSING_SOURCE` and recommends nothing.
- **Approval (both):** calling `execute_action` with no token, or with a token issued for a different action, is blocked.
