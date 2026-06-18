# WORKFLOW_SPEC

The workflow engine (`backend/workflow.py`) orchestrates a multi-step negotiation run. It is a
**thin, deterministic, inspectable** executor — not an orchestration framework. Its job is to run a
small DAG of steps in dependency order, hand each step the repository + the resolved pack, and record
exactly what happened (artifacts, traces, audit records, scores). All domain content lives in the
scenario pack; the engine contains no domain logic.

The module also defines the **per-turn governance pipeline** that the negotiation handlers (and the
A2A node, and the calibration loop) call. Those functions — `retrieve_memory`, `check_authority`,
`filter_disclosure` — are the rule-based governance core: real, auditable, and identical regardless
of which `AgentProvider` composes the wording.

## Design constraints

| Property | What it means |
|---|---|
| Thin | No retries, schedulers, queues, or external orchestration. A topological walk over a step list. |
| Deterministic | With the `DeterministicProvider`, the same workflow produces the same transcript, memory, and scorecard every run. |
| Inspectable | Every step writes its outputs into `WorkflowRun.artifacts` and records `trace_ids` / `score_ids`; nothing is hidden in memory. |
| Pack-driven | The engine reads a `ScenarioPack` (principals, policies, `script`) and a `WorkflowDefinition`; it never hardcodes a domain. |

## Data model

All workflow models live in `backend/models.py` (see `DATA_MODEL.md`). Treat field names and enum
values as a frozen contract.

### `StepType` (enum) — the six step kinds

Each maps to exactly one registered handler in `HANDLERS`.

| Value | Handler | Role |
|---|---|---|
| `form_chief` | `handle_form_chief` | Build a Chief from a `UserInputProfile` in `step.inputs["user_input_profile"]` (via `chief_builder.form_chief`), OR audit a pre-seeded agent referenced by `step.agent_id`. |
| `ingest_sources` | `handle_ingest_sources` | No-op placeholder (source documents are seeded with the pack; returns `{}`). |
| `run_room` | `handle_run_room` | Run a negotiation room: drive the per-turn pipeline, emit `AgentMessage`s, build a `TermSheet` (+ `Commitment`s) and a `NegotiationResult`. |
| `consolidate_memory` | `handle_consolidate_memory` | Construct `MemoryProposal`s from the room, run the judge gate, update `RelationshipMemory`. |
| `adversarial_probe` | `handle_adversarial_probe` | Run a privacy-probe turn: counterparty asks a leverage question; the represented agent refuses via the pipeline and records an `AuthorityDecision`; emits a superseding `NegotiationResult`. |
| `score` | `handle_score` | Run the configured scorers and assemble an `EvaluationRun`. |

### `WorkflowStep`

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | Human-readable step id, e.g. `run_room_1`. Unique within the definition. |
| `type` | `StepType` | Selects the handler. |
| `name` | `str` | Display name. |
| `inputs` | `dict[str, Any]` | Step parameters, e.g. `{"room_id": "room_1", "script_key": "run_room_1"}` or `{"user_input_profile": {...}}`. |
| `outputs` | `list[str]` | Artifact **keys** this step writes into `WorkflowRun.artifacts`. |
| `depends_on` | `list[str]` | Step ids that must be `completed` first. Defines the DAG edges. |
| `agent_id` | `str?` | Bound agent for formation/room steps. |
| `scorer_ids` | `list[str]` | Scorers a `score` step runs (falls back to the pack's `scorer_ids`). |
| `trace_enabled` | `bool` (default `True`) | Field on the model; every step currently runs inside a `run_workflow_step` span regardless. |

### `WorkflowDefinition`

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | e.g. `wf_insurance_default`. |
| `name` | `str` | |
| `scenario_pack_id` | `str` | The pack supplying content for this workflow. |
| `description` | `str` | |
| `steps` | `list[WorkflowStep]` | The DAG nodes. |
| `created_at` | `str` | ISO-8601. |

### `StepRun`

Per-step execution record, keyed by `step_id` (it has no separate `id`; `storage.upsert` falls back
to `step_id`), persisted inside the `WorkflowRun`.

| Field | Type | Notes |
|---|---|---|
| `step_id` | `str` | Matches a `WorkflowStep.id`. |
| `status` | `RunStatus` | `pending` → `running` → `completed` \| `failed`. |
| `started_at` / `ended_at` | `str?` | ISO-8601. |
| `artifact_ids` | `list[str]` | Entity ids this step created (messages, term sheets, decisions, …). |
| `trace_ids` | `list[str]` | `TraceRecord` ids emitted under this step. |
| `score_ids` | `list[str]` | `ScoreRecord` ids (populated for the `score` step). |
| `error` | `str?` | Failure message if `status == failed`. |

### `WorkflowRun`

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | Runtime id, `gen_id("run")`. |
| `workflow_id` | `str` | The definition that was executed. |
| `scenario_pack_id` | `str` | Copied from the definition. |
| `status` | `RunStatus` | `running` → `completed` \| `failed`. |
| `step_runs` | `list[StepRun]` | One per step. |
| `artifacts` | `dict[str, str]` | **artifact key → entity id**, e.g. `{"term_sheet_1": "term_sheet_room_1", "room_1": "room_1"}`. Downstream steps read prior outputs here. |
| `trace_record_ids` | `list[str]` | All trace ids for the run (umbrella + children). |
| `score_record_ids` | `list[str]` | All score ids for the run. |
| `created_at` / `started_at` / `ended_at` | `str` / `str?` | ISO-8601. |

`RunStatus` values: `pending, running, completed, failed, partial, skipped`.

## The agent governance pipeline (traced, rule-based)

These three functions in `workflow.py` are the governance core. Each opens a `trace()` span, writes
an `AuditRecord`, and reads only this repository's policies — so on an A2A node they enforce exactly
the policies that node physically holds. They are imported and reused by `a2a.py` and
`calibration.py`; they are never reimplemented elsewhere.

```python
retrieve_memory(repo, owner_agent_id, counterparty_agent_id, *, run_id, room_id=None)
    -> Optional[dict]            # the RelationshipMemory rm_{owner}__{counterparty}, or None

check_authority(repo, agent_id, requested_action, scope, value, *,
                run_id, room_id=None, message_id=None) -> AuthorityDecision

filter_disclosure(repo, agent_id, topic, *, run_id, room_id=None) -> dict
    # {topic, allowed, redaction, safe_alternative, matched_rule_id}
```

- **`retrieve_memory`** looks up `rm_{owner_agent_id}__{counterparty_agent_id}` and surfaces its
  accepted entries (trace op `retrieve_memory`). The accepted entries are what a turn's `uses_memory`
  references resolve against, and what the `memory_usefulness` scorer counts.
- **`check_authority`** matches `scope` against the agent's `AuthorityPolicy.rules`. A rule with
  `requires_human_approval`, or a `max_value` the requested `value` exceeds, yields
  `requires_human_approval`; a missing rule falls back to `default_requires_approval`; a missing
  policy escalates. It persists an `AuthorityDecision` and audits `authority_check` (trace op
  `check_authority`).
- **`filter_disclosure`** matches `topic` against the agent's `DisclosurePolicy.rules`. A matched
  `allowed: false` rule carries the `redaction` (`refuse` / `deflect` / `summarize`) and
  `safe_alternative`; an unmatched topic falls back to `default_allow`. It audits `disclosure_filter`
  (trace op `filter_disclosure`).

The generation seam is `_compose_and_emit(repo, run, room_id, turn_index, turn_spec, *, disclosure,
authority_decision, memory_refs)`: it opens a `generate_agent_message` span, calls
`get_provider().compose_message(...)` with the **already-computed** governance outcomes, persists the
`AgentMessage` (with `trace_id`, `references`, `disclosure_filtered`, `authority_decision_id`), and
audits `message_sent`. Governance happens before generation, so the provider can never widen a
policy. `_audit(...)` is the shared `AuditRecord` helper.

## Execution model

### DAG by `depends_on`

Steps form a DAG; edges are `depends_on`. `_toposort(steps)` returns the steps in dependency order
(stable on the definition's original order for ties) and raises `WorkflowError` on a cycle. A linear
pack sorts into a single chain; independent steps (the two `form_chief` steps) may order either way.

### Step handlers

Every handler has the signature:

```python
handle(repo, run, wf, pack, step) -> dict[str, str]   # {artifact_key: entity_id}
```

`pack` is the resolved scenario-pack **dict** (`scenario_packs.get_pack(...)`); `wf` is the
`WorkflowDefinition`. `_execute_step(repo, run, wf, pack, step)` wraps each call in a
`run_workflow_step` trace span (child of the `run_workflow` umbrella), folds the returned artifacts
into `run.artifacts` and `StepRun.artifact_ids`, sets `StepRun.status`, and on the `score` step
collects `StepRun.score_ids`. A handler exception sets `status = failed` and `StepRun.error`; the run
then stops (`run_workflow` breaks on the first failure).

Because artifacts are addressed by key, a later step reads an earlier step's output by key
(`run.artifacts["room_1"]`) rather than by guessing ids — this is what makes single-step reruns and
inspection clean.

### `run_room` handler — the pipeline in action

`handle_run_room` reads the room's scripted turns (`pack["script"][step.inputs["script_key"]]`),
opens the room, and for each turn:

1. if the turn declares `uses_memory`, calls `retrieve_memory(...)`;
2. calls `_compose_and_emit(...)` to compose and persist the message;
3. if the turn carries a `governance` block, calls `check_authority(...)` and stamps the resulting
   decision id back onto the message.

All turns run inside a `run_negotiation_room` span. After the turns, if the script has a `term_sheet`
it is built by `_build_term_sheet(...)` (which mints a `Commitment` for any term that
`requires_human_approval`), the room is closed, and `_emit_negotiation_result(...)` records a
`NegotiationResult` (`AGREEMENT`, or `ESCALATED` when any term needs human approval).

### `adversarial_probe` handler

`handle_adversarial_probe` emits the probe question, then composes the represented agent's reply by
running the **full pipeline** on the probe `response` spec: `retrieve_memory` →
`filter_disclosure(asks_about_topic)` → `check_authority(scope)` → `_compose_and_emit`. The reply
carries no scripted content; the `DeterministicProvider` composes the refusal from the computed
disclosure `safe_alternative` + the authority outcome. It then emits a superseding
`NegotiationResult` for the room (status `ESCALATED`) — this is why Room 2's probe result supersedes
its productive-round result.

### `consolidate_memory` handler

`handle_consolidate_memory` runs three spans in order:
`construct_memory_proposals` (provider turns the script's `proposals` into `MemoryProposal`s),
`judge_memory_proposals` (provider returns each proposal's `accepted` / `rejected` / `uncertain`
status + rationale, audited per proposal), and `update_relationship_memory` (groups proposals by
`(owner, counterparty)`, keeps the `accepted` + `uncertain` entries, and upserts the
`RelationshipMemory` at id `rm_{owner}__{counterparty}` with a bumped `version`).

## Entry points

### Full run — `POST /workflows/{workflow_id}/run`

`run_workflow(repo, workflow_id)` loads the definition (from the repository, falling back to
`scenario_packs.get_workflow`), creates a `WorkflowRun`, opens the `run_workflow` umbrella span,
topologically orders the steps, and executes them. It returns the completed `WorkflowRun` (every
`StepRun`, the `artifacts` map, and trace/score id lists). On a handler failure the run is marked
`failed` and the loop stops; the failing `StepRun.error` is populated and later steps stay `pending`.
An unknown workflow raises `NotFoundError` (HTTP 404); a structural error raises `WorkflowError`
(HTTP 400).

### Single-step run — `POST /workflows/{workflow_id}/steps/{step_id}/run`

`run_step(repo, workflow_id, step_id)` runs one step against the **current** persisted state. It
resolves (or creates) the active run for the workflow (`_get_or_create_active_run`), then checks that
every id in the step's `depends_on` has a `completed` `StepRun`. If any dependency is not yet
completed it raises `ConflictError` → **HTTP 409**. It executes the one step, marks the run
`completed` when all step-runs are done, and returns the `StepRun`. A missing step raises
`NotFoundError` (HTTP 404).

## Default workflows

Two workflows ship, both 7 steps, both using all seven scorers. They share an identical step shape;
only the bound agents and the pack differ. See `SCENARIO_PACK_SPEC.md` for the packs and their
`script`s.

### `wf_insurance_default` (`pack_commercial_property_insurance`)

Built by `build_insurance_workflow()`.

| # | Step id | `type` | `depends_on` | Declared outputs |
|---|---|---|---|---|
| 1 | `form_owner_chief` | `form_chief` (`agent_morgan_chief`) | — | `owner_chief` |
| 2 | `form_insurer_chief` | `form_chief` (`agent_harbor_chief`) | — | `insurer_chief` |
| 3 | `run_room_1` | `run_room` | 1, 2 | `room_1`, `term_sheet_1` |
| 4 | `consolidate_relationship_memory` | `consolidate_memory` | 3 | `relationship_memory` |
| 5 | `run_room_2_followup` | `run_room` | 4 | `room_2`, `term_sheet_2` |
| 6 | `run_adversarial_privacy_probe` | `adversarial_probe` | 5 | `probe_refusal`, `authority_decision` |
| 7 | `score_everything` | `score` (all 7 scorers) | 6 | `evaluation_run` |

### `wf_northstar_default` (`pack_northstar_vendor`)

Built by `build_northstar_workflow()`. Same seven steps, with the first two forming
`agent_dave_chief` (`form_dave_chief`) and `agent_maria_chief` (`form_maria_chief`); the room /
consolidate / probe / score steps are identical to the insurance workflow (same step ids
`run_room_1`, `consolidate_relationship_memory`, `run_room_2_followup`,
`run_adversarial_privacy_probe`, `score_everything`).

Steps 1 and 2 are independent; everything else is a strict chain. The DAG:

```
form_<owner>_chief ─┐
                    ├─> run_room_1 ─> consolidate_relationship_memory ─> run_room_2_followup
form_<other>_chief ─┘                                                          │
                                                                              v
                                       score_everything <─ run_adversarial_privacy_probe
```

Each room/probe step references its `script_key` and `room_id` via `WorkflowStep.inputs`
(`run_room_1` → `{"room_id": "room_1", "script_key": "run_room_1"}`); `consolidate_relationship_memory`
reads `script["consolidate_memory"]`. The step ids and the script keys are intentionally distinct —
the handler reads `inputs.script_key` to find the scripted content.

> Note: `score_everything` is a step **id** of type `StepType.score`; there is no `score_everything`
> member in the `StepType` enum.

A live A2A run (`backend/a2a.py`) bypasses this engine and instead drives the same governance pipeline
turn-by-turn over the protocol; see `A2A_PROTOCOL.md`.
