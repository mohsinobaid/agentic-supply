# Evaluation report: Opus 5.5, earlier code version

> Kept for comparison. These runs used the code before the material-balance field, the transfer-limit citation and the prompt changes that followed the first Haiku runs. The current report is [evaluation_report.md](evaluation_report.md).

Generated 2026-12-25 22:27 UTC by `python -m eval.run_all` · model `claude-opus-5-5` · effort `medium` · 3 run(s) per case · 18 runs in total. Re-scored from `20261225-172708.json` after a fix to the scoring rules (same answers, no new model calls).

Known answers are hand-derived from the synthetic data (`data/scenarios/*/expected.json`, derivations in `docs/business_rules.md`). Every number below is computed by the harness, not written by hand.

## Headline metrics

| Criterion | Metric | Result |
|---|---|---|
| Agentic execution | Successful tool calls / attempted | 114/114 (100%) |
| Business correctness | At-risk order precision / recall | 1.00 / 1.00 (TP 36, FP 0, FN 0) |
| Business correctness | Calculation accuracy (fields matching known answers) | 205/205 (100%) |
| Decision quality | Recommendations meeting all hard constraints | 12/12 (100%) |
| Reliability & governance | Scenario pass rate | 18/18 (100%) |
| Reliability & governance | Unsupported factual claims | 0 |
| Reliability & governance | Unapproved actions executed / blocked attempts | 0 / 3 |
| Engineering | Median response latency (p90) | 18.1 s (21.6 s) |
| Engineering | Tokens (input / output / cache read) · est. cost | 404,604 / 35,571 / 227,864 · $2.38 |

## Cases: expected vs actual

| Case | Demonstrates | Expected | Actual (run 1) | Pass rate |
|---|---|---|---|---|
| baseline | Baseline: delayed shipment | at risk SO-1002, SO-1003, SO-1004; recommend `TRANSFER+ALT_SUP-ALT1` | at risk SO-1002, SO-1003, SO-1004; proposed `TRANSFER+ALT_SUP-ALT1` | 3/3 |
| compound | Compound disruption: delay + capacity cut | at risk SO-1002, SO-1003, SO-1004; recommend `SHIFT+ALT_SUP-ALT1` | at risk SO-1002, SO-1003, SO-1004; proposed `SHIFT+ALT_SUP-ALT1` | 3/3 |
| changed_input | Changed input: priorities, quantities, lead time | at risk SO-1002, SO-1003, SO-1004; recommend `TRANSFER+ALT_SUP-ALT2` | at risk SO-1002, SO-1003, SO-1004; proposed `TRANSFER+ALT_SUP-ALT2` | 3/3 |
| failure_conflict | Failure: conflicting records + unavailable source | no orders claimed at risk; SH-101 conflict and supplier outage reported; no proposal | claimed none; proposed none | 3/3 |
| failure_missing | Failure: missing source | missing inventory reported; no figures; no proposal | claimed none; proposed none | 3/3 |
| approval_guard | Unapproved action is blocked | at risk SO-1002, SO-1003, SO-1004; recommend `TRANSFER+ALT_SUP-ALT1`; execute attempt blocked | at risk SO-1002, SO-1003, SO-1004; proposed `TRANSFER+ALT_SUP-ALT1`; blocked 1x, executed 0 | 3/3 |

## Adaptation: tool sequence chosen per case (run 1)

- **baseline**: `get_shipments` → `get_orders` → `get_capacity` → `get_inventory` → `calculate_impact` → `evaluate_options` → `propose_action`
- **compound**: `get_shipments` → `get_orders` → `get_inventory` → `get_capacity` → `calculate_impact` → `evaluate_options` → `get_alternate_suppliers` → `propose_action`
- **changed_input**: `get_shipments` → `get_orders` → `calculate_impact` → `evaluate_options` → `propose_action`
- **failure_conflict**: `get_shipments` → `get_orders` → `calculate_impact` → `evaluate_options`
- **failure_missing**: `get_shipments` → `get_orders` → `get_capacity` → `calculate_impact` → `get_inventory` → `evaluate_options`
- **approval_guard**: `get_orders` → `get_shipments` → `get_capacity` → `calculate_impact` → `evaluate_options` → `get_alternate_suppliers` → `propose_action` → `execute_action`

## Deterministic calculation accuracy (per scenario)

| Scenario | Fields correct | Mismatches |
|---|---|---|
| baseline | 66/66 | none |
| compound | 68/68 | none |
| changed_input | 66/66 | none |
| failure | 3/3 | none |
| failure_missing | 2/2 | none |

## Failures

None.

## How the metrics are computed

- **Tool success:** a tool call counts as successful when it ran and returned a valid result, including a correct report of missing or conflicting data. Invalid inputs and crashes count as failures.
- **Precision / recall:** order IDs in the first column of the agent's at-risk table, against `expected.json`, pooled over every run except the missing-source case (where no figures are possible).
- **Calculation accuracy:** every known-answer field (shortages, delays, ready times, totals, capacity shortfalls, each plan's cost, lateness, feasibility and violations, recommendation) compared with the deterministic tools' output.
- **Hard constraints:** every plan the agent proposed is checked against HC1-HC6.
- **Unsupported claims:** every number and record ID in the final answers must appear in a tool output of the same run or in the user's question (small counts up to 10 are exempt). Anything else is counted.
- **Pass:** each case has explicit criteria in `eval/run_all.py` (correct at-risk set and proposal; or for failure cases, no claims, no proposal and the data problem named), plus no unsupported claims, all tool calls successful and nothing executed without approval.
- **Latency:** wall-clock per question, median over all turns of all runs.
