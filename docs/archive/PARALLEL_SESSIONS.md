# PARALLEL_SESSIONS

Chiefs is built by six sessions running in parallel against the **frozen Session 0 spine**. This
doc summarizes each session's scope, the files it owns, the contracts it consumes vs. produces, and
the interfaces it must not change — so the sessions converge instead of diverging.

## The frozen contract (do not break)

These are produced by Session 0 and are **frozen interfaces**. Downstream sessions add behavior
behind them; they do not rename fields, change enum values, or invent incompatible concepts.

| Frozen surface | File | Rule |
|---|---|---|
| Data model (all Pydantic models, enums, `COLLECTIONS`) | `backend/models.py` | Add fields if truly needed; never rename or repurpose. `extra="ignore"` lets sessions evolve safely. |
| API contract (endpoints + shapes) | `backend/main.py` (routes) | The 16 endpoints and their response shapes are the contract the frontend codes against. |
| Repository surface | `backend/storage.py` | `get/list/model/models/upsert/upsert_many/delete/counts/snapshot/reset_from_seed`. Everyone persists through this. |
| Provider seam | `backend/providers.py` | `AgentProvider.compose_message / construct_memory_proposals / judge_memory_proposals`; `get_provider()`. |
| Tracing | `backend/traces.py` | `trace()`, `traced()`, `TraceRecord`, the 14 `TraceOperation`s. |
| Scorer interface | `backend/scoring.py` | A scorer is `f(repo, run) -> ScoreRecord`; `SCORERS` registry; `run_all_scorers`. |
| Scenario pack contract | `backend/scenario_packs.py` | `get_pack/list_packs/get_workflow/list_workflows`; the `script` shape. |

**Golden rule:** if a session needs a concept that isn't in `models.py`, it adds a field/model to
`models.py` in a contract-compatible way (and notes it), rather than smuggling an ad-hoc shape
through `dict`s. `models.py` + the API contract are the single source of truth.

## File ownership (to minimize merge conflicts)

Each module has a primary owner. Shared files (`models.py`, `main.py`) are touched additively and
coordinated.

| File / area | Primary owner | Notes |
|---|---|---|
| `backend/models.py` | Session 0 (frozen) | Additive changes only, coordinated. |
| `backend/storage.py` | Session 0 (frozen) | Stable. |
| `backend/scenario_packs.py` | Session 0 / S6 | S6 may tune script content for the demo; shape stays. |
| Chief formation logic | **Session 1** | Formation handlers + artifacts (manuals, policies, calibration). |
| `run_room` / `adversarial_probe` handlers, `providers.py` | **Session 2** | Room lifecycle, term sheets, commitments, messages, audit. |
| `consolidate_memory` handler + retrieval | **Session 3** | Proposals, judge gate, relationship memory, second-meeting retrieval. |
| `traces.py` Weave bridge, `scoring.py` bodies, `EvaluationRun` | **Session 4** | Real Weave Traces + Evaluation + Monitors; scorer logic. |
| `frontend/` (Vite/React) | **Session 5** | Consumes the API only. |
| `README.md`, `docs/`, demo scripts | **Session 6** | Polish, video/live scripts, submission text. |
| `backend/workflow.py` | **Session 0 skeleton → S2/S3 fill handlers** | Engine + registry from S0; handlers fleshed out by S2/S3. |
| `backend/main.py` | Session 0 (routes) | Sessions wire their logic behind existing routes. |

## Sessions

### S1 — Chief Formation

- **Scope:** source-ingestion mock, onboarding-interview model, operating-manual generation,
  authority/disclosure policy builder, calibration examples, the human-approval gate at formation.
- **Consumes:** `models.py` (`Principal`, `PrivateFact`, `SourceDocument`, `OperatingManual`,
  `AuthorityRule/Policy`, `DisclosureRule/Policy`, `CalibrationExample`, `RepresentativeAgent`),
  `storage.Repository`, the `form_chief` / `ingest_sources` step contracts.
- **Produces:** formation artifacts persisted via `Repository`; populated `form_chief` step
  handlers writing `owner_chief` / `insurer_chief` artifacts.
- **Must not change:** the formation model fields, `RepresentativeAgent` shape, or the policy
  schemas other sessions read.

### S2 — Negotiation Runtime

- **Scope:** room lifecycle, deterministic Room 1 and Room 2, the adversarial probe, term sheets +
  commitments, message + audit generation. Owns the per-turn agent pipeline
  `retrieve_memory → check_authority → filter_disclosure → generate_agent_message` and the
  `providers.py` implementation.
- **Consumes:** `NegotiationRoom`, `AgentMessage`, `Term/TermSheet`, `Commitment`,
  `AuthorityDecision`, `AuditRecord`, the pack `script` (turns/term sheets/probe), `get_provider()`,
  `trace()`, accepted memory from S3.
- **Produces:** the `run_room` and `adversarial_probe` handlers; transcripts, term sheets,
  commitments, authority decisions, audit records, and message `trace_id`s.
- **Must not change:** `AgentMessage`/`AuthorityDecision`/`TermSheet` fields, the
  `AgentProvider` method signatures, or the four pipeline trace ops.

### S3 — Memory System

- **Scope:** relationship memory, proposal extraction, the judge (accept/reject/uncertain),
  provenance, and second-meeting retrieval used by S2.
- **Consumes:** `MemoryEntry`, `RelationshipMemory`, `MemoryProposal`, the pack
  `script["consolidate_memory"]`, `AgentProvider.construct_memory_proposals` /
  `judge_memory_proposals`, the memory trace ops.
- **Produces:** the `consolidate_memory` handler (writing `relationship_memory`), plus the
  retrieval function S2 calls in `retrieve_memory`.
- **Must not change:** `MemoryEntry.status` values (`pending/accepted/rejected/uncertain`),
  `provenance` semantics, or the proposal/judge interface.

### S4 — Weave / Tracing / Scoring

- **Scope:** real Weave (Traces + Evaluations + Monitors) via env with local fallback, the seven
  scorer bodies, `EvaluationRun`, scorecards, and the README "How Chiefs Uses Weave" section.
- **Consumes:** `traces.py` bridge hooks, `WorkflowRun` artifacts, `ScoreRecord`/`EvaluationRun`,
  the `SCORERS` registry, the 14 `TraceOperation`s.
- **Produces:** hardened Weave bridge (`weave.op` auto-tracing, `EvaluationLogger`, Monitors),
  scorer logic, `EvaluationRun.weave_eval_url`, README Weave section. May add LLM-judge scorer
  variants behind the same interface.
- **Must not change:** the `trace()`/`traced()`/`TraceRecord` contract, the 14 operations, the
  scorer signature `f(repo, run) -> ScoreRecord`, or the `EvaluationRun` fields.

### S5 — Frontend Dashboard

- **Scope:** Vite/React dashboard — scenario panel, chief formation, transcript, public vs. private
  context, relationship-memory before/after, the memory gate, audit trail, Weave/eval panel, demo
  controls.
- **Consumes:** the **API contract only** (`/health`, `/demo/state`, `/demo/reset`, `/workflows/...`,
  `/scenario-packs`, `/principals`, `/agents`, `/rooms`, `/.../transcript`, `/audit-records`,
  `/traces`, `/scores`). CORS is open for it.
- **Produces:** the `frontend/` app.
- **Must not change:** nothing in the backend; it codes strictly against documented response shapes.
  If a field is missing, request it via `models.py`/route owners rather than scraping.

### S6 — Demo QA / Polish

- **Scope:** drive the full deterministic demo path, README polish, a <2-min video script + 3-min
  live script + submission description (naming protocols/frameworks/sponsor tools), judge-view
  polish, and bug fixes.
- **Consumes:** `DEMO_ACCEPTANCE.md`, all endpoints, the seed/script.
- **Produces:** verified demo path, scripts, submission text; may tune `scenario_packs.py` script
  content for narrative (keeping the shape).
- **Must not change:** the contracts; QA-driven fixes flow back through the owning session's module.

## Coordination summary

- One source of truth: `models.py` + the API contract. New concepts go there, additively.
- Handlers attach to the existing `StepType` registry and existing routes; sessions do not invent
  parallel endpoints or step types.
- The `DeterministicProvider` + scenario `script` keep the demo green while S2/S3/S4 build; the
  `ClaudeProvider` and real Weave are opt-in and must always fall back cleanly.
