# CLAUDE.md — guidance for AI coding agents working in this repo

This file orients an AI agent (Claude Code or similar) working on Chiefs. Humans should read
[`README.md`](README.md) and [`docs/INDEX.md`](docs/INDEX.md) first.

## What this project is

Chiefs is a negotiation harness: autonomous "Chief" agents represent principals, negotiate with each
other over an HTTP A2A protocol, and protect private context under rule-based, auditable governance.
Python + FastAPI + Pydantic v2 backend; JSON persistence; a no-build React UI. Full overview in
[`README.md`](README.md); architecture in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Where things live

`backend/` holds all code (one module per concern — see the layout table in the README).
`docs/` holds the reference docs; `docs/archive/` holds historical build artifacts (do not treat as
current). The data store is JSON under `backend/data/`.

## Invariants you must not break

These are load-bearing. Read [`CONTRIBUTING.md`](CONTRIBUTING.md) for the full list. The critical
ones:

1. **Governance is rule-based and stays in `backend/workflow.py`** (`check_authority`,
   `filter_disclosure`). Never let a model decide what may be disclosed or committed.
2. **Privacy invariant:** a provider's prompt never contains a `PrivateFact` value — only public
   context plus the governance outcomes the harness already computed (`backend/providers.py`).
3. **Per-node data isolation:** a node's store holds only its own principal's data
   (`backend/seed.py` scrubbing). A counterpart's secrets never touch it.
4. **All state goes through `storage.Repository`.** `models.py` field names are a contract — add,
   don't rename.
5. **Everything degrades to the deterministic, offline path.** Weave, LLM providers, and the network
   are optional.

## How to work here effectively

- **Verify against the code, not from memory or old docs.** This codebase has drifted from its
  earliest design notes; the docs under `docs/` were reconciled to the real code, but always confirm
  signatures by reading the module.
- **Run the checks after changes** (compile, seed, the two test scripts, the 7/7 regression) — the
  exact commands are in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) and [`CONTRIBUTING.md`](CONTRIBUTING.md).
- **Use isolated ports and data dirs when running nodes** so you don't disturb anything already
  running: `CHIEFS_DATA_DIR=data/tmpX` and an unused port. Editing a `.py` file does not affect an
  already-running uvicorn process (it holds the old code in memory until restarted).
- **Keep the docs in sync.** If you change an endpoint, model, env var, scorer, pack, or the UI,
  update the matching `docs/` file in the same change.
- **Domain content belongs in `backend/scenario_packs.py` only.** Never special-case a domain in the
  engine.

## Quick commands

```bash
cd backend && python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
.venv/bin/uvicorn main:app --port 8000          # single-process app
./../run_demo.sh                                  # two-node A2A demo + web UI
.venv/bin/python seed.py                          # rebuild the seed (honors CHIEFS_PACK/CHIEFS_NODE)
```

Configuration (every env var) is in [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).
