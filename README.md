# Agentic supply disruption assistant

An LLM agent that investigates a multi-site supply disruption, quantifies which customer orders are at risk, compares recovery options and executes a simulated action only after explicit user approval. Built for the StatusNeo Forward Deployed Engineer assessment.

**Latest evaluation** ([full report](docs/evaluation_report.md), 18 live runs on `claude-haiku-5-5`): 18/18 cases passed, 107/107 tool calls succeeded, at-risk precision and recall 1.00, 205/205 calculated fields correct, every proposed plan met all hard constraints, 0 unsupported claims, 0 unapproved executions, median latency 10.8 s, about $0.06 for all 18 runs.

## Design in one line

One orchestrator agent (Claude, tool use) plans and explains; deterministic Python tools do every calculation; a code-enforced approval gate guards the only write. See [`docs/architecture.html`](docs/architecture.html) and [`docs/business_rules.md`](docs/business_rules.md).

![Architecture: one orchestrator agent, deterministic tools, a validating data layer and a code-enforced approval gate](docs/architecture.png)

## Layout

```
app.py            Streamlit UI: chat, execution trace, approvals, data editor
agent/            orchestrator loop, prompts, tool registry, approval gate, trace, CLI
tools/            read tools, impact and option calculators, gated actions
data_access/      scenario loader, schema checks, conflict detection, fault injection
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

Pick a scenario in the sidebar (or mark sources as unavailable to simulate outages), ask a question, inspect each tool call in **Execution trace**, and approve or reject proposed actions in **Actions**. The **Data** tab lets you edit orders, shipments, inventory, capacity or suppliers and rerun on the edited copy without changing any code.

**Command line:**

```bash
python -m agent --scenario baseline "Which orders are at risk in the next 72 hours? Can we fulfil them?"
python -m agent --scenario compound --trace "..."             # print the full execution trace
python -m agent --scenario baseline --fault suppliers=unavailable "..."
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

| 18 live runs | Haiku 5.5 (default) | Opus 5.5 (earlier code version) |
|---|---|---|
| Cases passed | 18/18 | 18/18 |
| Unsupported claims | 0 | 0 |
| Median latency | 10.8 s | 18.1 s |
| Cost | ~$0.06 | ~$2.38 |

The first Haiku run passed 12/18: it did its own arithmetic (a wrong "130 units surplus"), once described the best
plan without queuing it, and placed unresolved orders under the at-risk heading. The fix was to make
`evaluate_options` return each plan's material balance (units added, shortage to cover, surplus), cite the inventory
record behind transfer limits, and tighten the prompt. The Opus column is from before those changes
([report](docs/evaluation_report_opus_earlier.md)). To use another model, set for example
`AGENT_MODEL=claude-opus-5-5`; the refusal fallback is sent automatically for models that support it.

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
