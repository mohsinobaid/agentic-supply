# Agentic supply disruption assistant

An LLM agent that investigates a multi-site supply disruption, quantifies which customer orders are at risk, compares recovery options and executes a simulated action only after explicit user approval. Built for the StatusNeo Forward Deployed Engineer assessment.

**Status:** work in progress. Done: scenario datasets with hand-derived expected answers, validating data loader, five read tools, and the deterministic `calculate_impact` and `evaluate_options` tools, all matching every known answer (100 tests). Agent loop (Claude Opus 5.5, manual tool loop with trace) and the approval gate are built and tested with a scripted model. Next: UI and eval harness.

## Design in one line

One orchestrator agent (Claude, tool use) plans and explains; deterministic Python tools do every calculation; a code-enforced approval gate guards the only write. See [`docs/architecture.html`](docs/architecture.html) and [`docs/business_rules.md`](docs/business_rules.md).

## Layout

```
agent/            orchestrator loop and prompts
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

```bash
python -m agent --scenario baseline "Which orders are at risk in the next 72 hours? Can we fulfil them?"
python -m agent --scenario compound --trace "..."             # print the full execution trace
python -m agent --scenario baseline --fault suppliers=unavailable "..."
```

Any proposed action is shown after the answer and needs a typed `y` to run. Approval happens in that prompt, never inside the agent.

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
