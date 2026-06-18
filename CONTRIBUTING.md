# Contributing to Chiefs

Thanks for working on Chiefs. This guide covers the conventions and invariants that keep the system
coherent. For setup, running, and extension recipes, see [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

## Ground rules (the invariants)

These are the design commitments that make Chiefs what it is. Do not break them without a
deliberate, documented decision.

1. **Governance is rule-based and lives in the harness.** `check_authority` and `filter_disclosure`
   in `backend/workflow.py` decide what a Chief may commit to or disclose. These decisions are
   deterministic and must never be delegated to a language model or a provider.
2. **The privacy invariant.** A provider builds its prompt from public/safe context only — public
   profile, operating manual, accepted calibration examples, the counterpart's message, and the
   *governance outcomes* the harness already computed. It must never read or receive a `PrivateFact`
   value. A model cannot leak a secret it was never given.
3. **Each node owns only its principal's data.** When a Chief runs as a node (`node.py`), its store
   holds only its own principal, agent, policies, and documents. A counterpart's secrets never touch
   that store. `seed.py` enforces this scrubbing; keep it intact.
4. **All state flows through `storage.Repository`.** No module reads or writes the JSON store
   directly. The whole store stays human-readable and inspectable via the API.
5. **The data model is a contract.** Add fields; do not silently rename or repurpose them. Many
   modules and the frontend depend on `models.py` field names and enum values.

## Conventions

- **IDs** are human-readable for seeded entities (`agent_dave_chief`, `om_dave`, `room_1`) and
  `gen_id(prefix)` for runtime objects (`msg_3f9a1c`). Keep the seeded id conventions in
  `chief_builder.py` and the packs stable.
- **Domain content lives only in `scenario_packs.py`.** The engine has no domain logic. If you find
  yourself special-casing "insurance" or "vendor" in `workflow.py`/`scoring.py`, move it to a pack.
- **Tracing is free — use it.** Wrap a meaningful operation in `with trace(TraceOperation.x, ...)`
  and set inputs/outputs. Add a new value to the `TraceOperation` enum if needed.
- **Degrade gracefully.** Weave, the LLM providers, and the network are all optional. Any failure
  must fall back to the deterministic, offline path; the core must never hard-depend on them.
- **Python:** 3.11+, Pydantic v2, standard library where reasonable. **Frontend:** plain
  React + Babel-standalone via CDN, no build step — keep it that way unless you add a build
  pipeline deliberately.

## Before you commit

Run the checks in [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md). At minimum:

```bash
cd backend
.venv/bin/python -m py_compile *.py                      # everything compiles
.venv/bin/python seed.py                                 # seed rebuilds
.venv/bin/python test_formation.py                       # formation pipeline
.venv/bin/python _earpiece_selftest.py                   # earpiece + privacy
# deterministic regression: the insurance workflow scores 7/7
.venv/bin/python -c "import storage, workflow as wf; r=storage.get_repo(); r.reset_from_seed(); \
run=wf.run_workflow(r, 'wf_insurance_default'); s=[x['passed'] for x in r.list('scores', target_id=run.id)]; \
print('scorers passed:', sum(s), '/', len(s))"
```

If you changed an endpoint, model, env var, scorer, pack, or the UI, update the matching doc under
`docs/` in the same change. Documentation drift is the failure mode this project most wants to avoid.

## Secrets

Never commit `.env`, real API keys, or per-node `state.json` stores — `.gitignore` already excludes
them. `data/seed.json` and `data/synthetic_principals/` are intentionally committed (they contain no
real secrets). Scenario content uses anonymized, synthetic personas.
