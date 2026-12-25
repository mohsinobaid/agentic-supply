# Agentic supply disruption assistant

An LLM agent that investigates a multi-site supply disruption, quantifies which customer orders are at risk, compares recovery options and executes a simulated action only after explicit user approval. Built for the StatusNeo Forward Deployed Engineer assessment.

**Status:** work in progress. Scaffolding and the baseline dataset are done; the tools, agent, UI and eval harness are next.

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
cp .env.example .env    # then set ANTHROPIC_API_KEY
pytest
```

## Scenarios

| Scenario | What changes | Status |
|---|---|---|
| `baseline` | Resin shipment SH-101 to SOUTH delayed 96 h | Data and expected answers done |
| `compound` | Delay plus a capacity cut or demand change | To do |
| `changed_input` | Edited quantities, priorities or lead times | To do |
| `failure` | Missing or conflicting source, plus an unapproved action | To do |

## AI assistance disclosure

This project was built with AI-assisted coding (Claude Code). All design decisions, data and expected answers were reviewed by the author.
