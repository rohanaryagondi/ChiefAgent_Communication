# Chiefs documentation

Start here. This index points you to the right document by what you're trying to do.

## Understand the system
- **[../README.md](../README.md)** — what Chiefs is, the governance pipeline, the two run modes, the
  feature set, and the project layout. Read this first.
- **[ARCHITECTURE.md](ARCHITECTURE.md)** — the system in depth: the traced governance pipeline, the
  module map, the single-process vs two-node modes, and the physical privacy boundary.

## Run and develop it
- **[DEVELOPMENT.md](DEVELOPMENT.md)** — prerequisites, setup, running (single process and two-node
  A2A), seeding, the test suite, the project layout, and how to extend it (add a scenario pack, a
  scorer, or an LLM provider).
- **[CONFIGURATION.md](CONFIGURATION.md)** — every environment variable, its default, and what it
  controls; plus common configurations (offline, real LLM, real Weave, two-laptop A2A).

## The contracts (reference)
- **[DATA_MODEL.md](DATA_MODEL.md)** — every Pydantic model and enum, and the collection registry.
- **[API_CONTRACT.md](API_CONTRACT.md)** — every HTTP endpoint, grouped by area, with request and
  response shapes and status codes.
- **[WORKFLOW_SPEC.md](WORKFLOW_SPEC.md)** — the workflow engine, the step handlers, and the
  governance pipeline functions.
- **[SCENARIO_PACK_SPEC.md](SCENARIO_PACK_SPEC.md)** — the scenario-pack contract, the two shipped
  packs, and how to author a new domain.
- **[SCORING_SPEC.md](SCORING_SPEC.md)** — the seven scorers, how live vs. workflow runs are scored,
  and the evaluation run.
- **[TRACE_AND_WEAVE_SPEC.md](TRACE_AND_WEAVE_SPEC.md)** — the trace tree and the W&B Weave bridge.

## The interactive subsystems
- **[A2A_PROTOCOL.md](A2A_PROTOCOL.md)** — the two-node agent-to-agent protocol, node isolation, and
  the both-ready handshake.
- **[CALIBRATION_AND_LIVE_CHAT.md](CALIBRATION_AND_LIVE_CHAT.md)** — the calibration loop and the
  live paced negotiation with the private earpiece.
- **[FRONTEND.md](FRONTEND.md)** — the Social Brain web UI: the four tabs, the components, the
  polling model, and the design tokens.

## History
- **[archive/](archive/)** — the original build-process artifacts (session prompts, the parallel-build
  contract, the first acceptance walkthrough). Kept for provenance; not maintained.

## Conventions worth knowing up front
- **Governance is rule-based and lives in `workflow.py`.** `check_authority` and `filter_disclosure`
  decide what may be committed or disclosed. Never move these decisions into a provider/model.
- **The privacy invariant.** A provider's prompt is built from public/safe context only — it never
  receives a `PrivateFact` value. See `providers.py` and TRACE_AND_WEAVE_SPEC / SCORING_SPEC.
- **Everything is data behind one interface.** All state flows through `storage.Repository`; the
  whole store is human-readable JSON and inspectable via the API.
- **IDs are human-readable** (`agent_dave_chief`, `room_1`); runtime objects use `gen_id(prefix)`.
- **Each node owns only its principal's data.** A counterpart's secrets never touch your store.
