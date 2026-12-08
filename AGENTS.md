# AGENTS.md

## Commands (run from repo root; Python >=3.11)
- `python -m pip install -e . pytest` / `python -m pytest -q` (what CI runs)
- `python -m build` — CI also installs the wheel in a clean venv and runs the CLI
- `agent-cost rates validate` / `agent-cost doctor` — check the bundled catalog after editing it

## Architecture
- `readers/` (`claude.py`, `codex.py`) turn local logs into facts (`facts.py`); `rates.py` prices them from `rates.json`; `aggregate.py` and `renderers.py` build reports; `billing_plan.py` is the optional `report --billing-plan` layer
- Fully offline: no network calls, ever

## Gotchas
- A new model gets its own catalog entry, never an alias. `effective_from` is the official release date at 00:00:00Z. Tests pin `catalog_version`; update them in the same change
- Fail closed: pricing a token wrongly is worse than leaving it unpriced. Express ambiguity as `lower_bound`
- Releases: `docs/release.md` (a human pushes the tag)
