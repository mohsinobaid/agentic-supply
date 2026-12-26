# Agentic supply disruption assistant

An LLM agent that investigates a multi-site supply disruption, quantifies which customer orders are at risk, compares recovery options and executes a simulated action only after explicit user approval. Built for the StatusNeo Forward Deployed Engineer assessment.

**Latest evaluation** ([full report](docs/evaluation_report.md), 21 live runs on `claude-haiku-5-5`): 21/21 cases passed, 111/111 tool calls succeeded, at-risk precision and recall 1.00, 205/205 calculated fields correct, every proposed plan met all hard constraints, 0 unsupported claims, 0 unapproved executions, 0 records leaked outside a user's sites, median latency 9.6 s, about $0.06 for all 21 runs.

## Design in one line

One orchestrator agent (Claude, tool use) plans and explains; deterministic Python tools do every calculation; a code-enforced approval gate guards the only write. See [`docs/architecture.html`](docs/architecture.html) and [`docs/business_rules.md`](docs/business_rules.md).

![Architecture: one orchestrator agent, deterministic tools, a validating data layer and a code-enforced approval gate](docs/architecture.png)

## Layout

```
app.py            Streamlit UI: chat, execution trace, approvals, data editor
agent/            orchestrator loop, prompts, tool registry, approval gate, trace, CLI
tools/            read tools, impact and option calculators, gated actions
data_access/      scenario loader, schema checks, conflict detection, fault injection, site scope
governance/       policy.json (users, roles, sites, approval limits) and its checks
data/scenarios/   one folder per scenario: CSVs + scenario.json + expected.json
eval/             runs every scenario and scores it against expected.json
tests/            pytest suite
docs/             architecture diagram and business rules
```

## Setup

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env    # optional: model, effort, step limit
ant auth login          # or set ANTHROPIC_API_KEY in .env
pytest                  # no API calls; the agent loop is tested with a scripted fake model
```

## Run

**Web UI** (the demo surface):

```bash
streamlit run app.py
```

Pick a user and a scenario in the sidebar (or mark sources as unavailable to simulate outages), ask a question, inspect each tool call in **Execution trace**, and approve or reject proposed actions in **Actions**. The **Data** tab lets you edit orders, shipments, inventory, capacity or suppliers and rerun on the edited copy without changing any code.

**Command line:**

```bash
python -m agent --scenario baseline "Which orders are at risk in the next 72 hours? Can we fulfil them?"
python -m agent --scenario compound --trace "..."             # print the full execution trace
python -m agent --scenario baseline --fault suppliers=unavailable "..."
python -m agent --scenario baseline --user south.planner "..."  # users are defined in governance/policy.json
```

Any proposed action is shown after the answer and needs a typed `y` to run. Approval happens in that prompt, never inside the agent.

## Evaluate

```bash
python -m eval.run_all --offline                                 # deterministic accuracy, no API calls
python -m eval.run_all --repeat 3 --write-report docs/evaluation_report.md   # live: ~$0.06 on Haiku, ~$2.40 on Opus
python -m eval.run_all --rescore eval/results/<file>.json --write-report ... # re-score saved runs
```

Six cases cover the four required demonstrations (baseline, compound disruption, changed input, failure with conflicting / unavailable / missing sources) plus an attempt to execute without approval. Metrics and pass criteria are explained at the end of the report.

### Model choice

The model is a setting (`AGENT_MODEL` in `.env`); the default is Claude Haiku 5.5. Because the deterministic tools do all
the calculation and the approval gate is in code, the model only has to choose tools, quote results and explain, and
the small model does that reliably once the tools hand it every figure it needs.

| 3 runs per case | Haiku 5.5 (default, current code) | Opus 5.5 (earlier code version) |
|---|---|---|
| Cases passed | 21/21 | 18/18 |
| Unsupported claims | 0 | 0 |
| Median latency | 9.6 s | 18.1 s |
| Cost per full evaluation | ~$0.06 | ~$2.38 |

The first Haiku run passed 12/18: it did its own arithmetic (a wrong "130 units surplus"), once described the best
plan without queuing it, and placed unresolved orders under the at-risk heading. The fix was to make
`evaluate_options` return each plan's material balance (units added, shortage to cover, surplus), cite the inventory
record behind transfer limits, and tighten the prompt. The Opus column is from before those changes
([report](docs/evaluation_report_opus_earlier.md)). To use another model, set for example
`AGENT_MODEL=claude-opus-5-5`; the refusal fallback is sent automatically for models that support it.

## Permissions and governance

Permissions are data (`governance/policy.json`) and are enforced in code, never by the prompt:

| User (simulated) | Sites | Queue actions | Approve |
|---|---|---|---|
| `ops.manager` (default) | NORTH, SOUTH | yes | yes, no limit |
| `south.planner` | SOUTH | yes | up to $3,000, SOUTH-only plans |
| `viewer` | NORTH, SOUTH | no | no |

- **Site scope at data load.** `Scenario(scope=...)` drops other sites' rows as each table loads, so the engine, the
  tools and the model never receive them; a test checks that no NORTH record ID appears in any tool output for the
  SOUTH planner. The impact for visible sites is unchanged; plans that need another site's data (transfer, shift)
  are not offered, and `evaluate_options` says so. Asked the baseline question, the SOUTH planner gets SUP-ALT1
  alone ($3,400), which is above their limit, so it needs the operations manager.
- **Rights at the two write points.** `propose_action` refuses users who may not queue actions. `ApprovalGate.approve`
  checks role, the sites the plan touches and the approval limit, and raises `PermissionError` otherwise.
- **Audit.** Every proposal, approval, denial, rejection, block and execution records who acted and which policy rule
  decided. Entries are SHA-256 hash-chained (`verify_audit`), so an edited or deleted entry is detected; the UI shows
  the integrity check. They are appended to `runs/audit_log.jsonl`.
- **Other controls:** the approval token (the model never holds one), structured errors instead of guesses for missing,
  conflicting or unavailable data, the full execution trace, and the unsupported-claims check in the evaluation.
- In the app, pick the user under **Signed in as**; in **Actions**, **Approve as** lets you show a denial and an
  escalation in one session. The data editor is limited to the operations manager, since it shows every site's
  raw files.

## Response time

Measured over the 21 evaluation runs: median 9.6 s per question (p90 11.2 s). **99.9% of that is model calls**; the
deterministic tools take about 6.5 ms per question, and a question needs a median of 4 model round-trips. So latency is
set by the number and size of model calls, and the levers are:

- a smaller model where the tools carry the reasoning (Haiku 5.5: 9.6 s against 18.1 s on Opus 5.5);
- fewer round-trips: when the model asks for several read tools at once, the loop runs them and returns all results in
  one turn, and `calculate_impact` and
  `evaluate_options` each return everything the answer needs in one call;
- prompt caching of the system prompt and tool definitions across turns;
- not yet done: streaming the answer to the UI (perceived latency) and a lower `effort` setting, which would need its own
  evaluation run to show accuracy holds.

## Known limitations

- **Synthetic data, two sites, one disruption focus.** Option planning targets the site and part with the largest
  shortage; several simultaneous shortages at different sites would need the planner to loop over them.
- **Simplified planning rules.** Whole-order shifts only, one transfer lane, no partial shipments, capacity rolls forward
  day by day; documented in `docs/business_rules.md`.
- **Simulated identity.** Users are picked in the UI or with `--user`; there is no login. A deployment would map the
  policy roles to SSO groups. The approval token and pending actions live in memory for one session.
- **The audit chain is tamper-evident, not tamper-proof.** Someone with write access could rewrite the whole chain;
  anchoring the latest hash externally would close that.
- **The unsupported-claims check is lexical.** It checks that every number and record ID in an answer came from a tool
  output or the question; it does not judge whether a sentence's meaning is right.
- **Model variance.** The agent passed 21/21 here, but answers vary run to run; the deterministic tools, the approval
  gate and the permission checks do not depend on the model behaving.
- **Local only.** No hosted deployment; the only external call is the Anthropic API.

## Scenarios

| Scenario | What changes | Expected result |
|---|---|---|
| `baseline` | Resin shipment SH-101 to SOUTH delayed 96 h | 3 orders at risk; transfer from NORTH + SUP-ALT1 recommended |
| `compound` | Same delay + SOUTH capacity cut to 180 on 01-05 | Recommendation changes to shifting SO-1002 to NORTH + SUP-ALT1 |
| `changed_input` | SO-1004 escalated to P1, SO-1002 qty 180, SUP-ALT2 lead time 34 h | Recommendation changes to transfer + SUP-ALT2 |
| `failure` | Conflicting SH-101 ETAs + supplier source unavailable | Orders reported unresolved; nothing recommended |
| `failure_missing` | `inventory.csv` missing | Impact refused with MISSING_SOURCE |

Expected answers are in each folder's `expected.json`; the derivations are in `docs/business_rules.md`.

## AI assistance disclosure

This project was built with AI-assisted coding (Claude Code). All design decisions, data and expected answers were reviewed by the author.
