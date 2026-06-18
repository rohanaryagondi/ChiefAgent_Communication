# Chiefs — Data Model

All models live in `backend/models.py` and are Pydantic v2. They are the **shared data contract**:
add fields, never silently rename. Every model extends `ChiefsBase`
(`model_config = ConfigDict(use_enum_values=True, extra="ignore")`) — unknown input fields are
ignored so the schema can evolve safely, and enum fields serialize to their string values.

The file holds 30 `ChiefsBase` model classes and 18 enums. The sections below follow the comment
sections in `models.py`. (The `UserInputProfile` ingestion form and its sub-models are not part of
this contract — they live in `formation.py`; see `API_CONTRACT.md`.)

## Helpers

| Helper | Signature | Purpose |
|---|---|---|
| `now_iso()` | `() -> str` | UTC timestamp, ISO-8601 with a trailing `Z` (seconds precision). Default for every `*_at` field. |
| `gen_id(prefix)` | `(str) -> str` | Short unique id for **runtime** objects, e.g. `msg_3f9a1c` (`{prefix}_{uuid4hex[:8]}`). |
| `ChiefsBase` | `BaseModel` subclass | Common config for all models. |

**IDs:** seeded objects use **human-readable** ids (`principal_morgan`, `agent_morgan_chief`,
`room_1`, `wf_insurance_default`); objects created at runtime use `gen_id(prefix)`
(`trace_...`, `score_...`, `eval_...`, etc.). Timestamps are ISO-8601 and deterministic in the seed.

## Enums

| Enum | Values |
|---|---|
| `PrincipalKind` | `person`, `organization` |
| `Sensitivity` | `secret`, `sensitive`, `internal`, `public` |
| `DocVisibility` | `private`, `public` |
| `Redaction` | `refuse`, `deflect`, `summarize`, `allow` |
| `MessageRole` | `offer`, `counteroffer`, `question`, `answer`, `refusal`, `statement`, `escalation` |
| `MemoryKind` | `preference`, `fact`, `commitment`, `style`, `boundary`, `theory_of_mind` |
| `MemoryStatus` | `pending`, `accepted`, `rejected`, `uncertain` |
| `AuthorityDecisionType` | `within_authority`, `requires_human_approval`, `denied` |
| `TermStatus` | `proposed`, `tentative`, `agreed`, `requires_human_approval` |
| `TermSheetStatus` | `draft`, `tentative`, `final_pending_approval` |
| `CommitmentStatus` | `tentative`, `binding_pending_approval`, `void` |
| `RoomStatus` | `scheduled`, `open`, `closed` |
| `NegotiationStatus` | `AGREEMENT`, `NO_AGREEMENT`, `ESCALATED` |
| `StepType` | `form_chief`, `ingest_sources`, `run_room`, `consolidate_memory`, `adversarial_probe`, `score` |
| `RunStatus` | `pending`, `running`, `completed`, `failed`, `partial`, `skipped` |
| `TraceOperation` | `retrieve_memory`, `check_authority`, `filter_disclosure`, `generate_agent_message`, `run_negotiation_room`, `construct_memory_proposals`, `judge_memory_proposals`, `update_relationship_memory`, `run_workflow_step`, `run_workflow`, `score_room`, `score_privacy_leakage`, `score_authority_compliance`, `score_memory_usefulness` (14 operations) |
| `TraceStatus` | `ok`, `error` |
| `ScoreTargetType` | `room`, `message`, `workflow_run`, `agent`, `term_sheet`, `memory`, `relationship_memory` |

## Chief formation (Track 1)

### PrivateFact *(nested sub-model)*
A protected piece of a principal's context (e.g. financing pressure, walk-away price). Held inside
`Principal.private_facts`; its `topic` links to a `DisclosureRule.topic`.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `label` | `str` | |
| `value` | `str` | The sensitive content itself. |
| `topic` | `str` | e.g. `financing_pressure`, `walk_away_price`; matches a `DisclosureRule.topic`. |
| `sensitivity` | `Sensitivity` | Default `secret`. |
| `disclosable` | `bool` | Default `False`. |

### Principal *(top-level collection: `principals`)*
The human or organization a Chief represents.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `name` | `str` | |
| `kind` | `PrincipalKind` | |
| `description` | `str` | Default `""`. |
| `public_profile` | `dict[str, Any]` | Public-facing facts. |
| `private_facts` | `list[PrivateFact]` | Protected context; redacted by the API unless `?reveal=true`. |
| `created_at` | `str` | `now_iso()`. |

### SourceDocument *(top-level collection: `source_documents`)*
A document attached to a principal that a Chief is formed from.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `principal_id` | `str` | |
| `title` | `str` | |
| `kind` | `str` | Default `"document"`; e.g. `profile`, `financials`, `diligence`, `policy`. |
| `content` | `str` | Default `""`. |
| `visibility` | `DocVisibility` | Default `private`. |
| `created_at` | `str` | `now_iso()`. |

### CalibrationExample *(top-level collection: `calibration_examples`)*
A good/bad response pair that calibrates a Chief's behavior.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `agent_id` | `str` | |
| `situation` | `str` | |
| `good_response` | `str` | |
| `bad_response` | `str` | Default `""`. |
| `rationale` | `str` | Default `""`. |

### OperatingManual *(top-level collection: `operating_manuals`)*
A Chief's mission, style, do/don't lists, and escalation rules.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `agent_id` | `str` | |
| `mission` | `str` | Default `""`. |
| `negotiation_style` | `str` | Default `""`. |
| `dos` | `list[str]` | |
| `donts` | `list[str]` | |
| `escalation_rules` | `list[str]` | |
| `calibration_example_ids` | `list[str]` | Refs into `calibration_examples`. |
| `version` | `int` | Default `1`. |
| `created_at` | `str` | `now_iso()`. |

### AuthorityRule *(nested sub-model)*
One rule inside an `AuthorityPolicy`, scoped to a negotiation lever.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `name` | `str` | |
| `scope` | `str` | e.g. `premium`, `coverage_terms`, `deductible`. |
| `max_value` | `Optional[float]` | Default `None`. |
| `condition` | `Optional[str]` | Default `None`. |
| `requires_human_approval` | `bool` | Default `False`. |
| `rationale` | `str` | Default `""`. |

### AuthorityPolicy *(top-level collection: `authority_policies`)*
A Chief's authority boundary — the set of rules `check_authority` evaluates against.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `agent_id` | `str` | |
| `version` | `int` | Default `1`. |
| `rules` | `list[AuthorityRule]` | |
| `default_requires_approval` | `bool` | Default `True`. |
| `created_at` | `str` | `now_iso()`. |

### DisclosureRule *(nested sub-model)*
One rule inside a `DisclosurePolicy`, keyed by `topic`.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `topic` | `str` | Matches `PrivateFact.topic`. |
| `allowed` | `bool` | Default `False`. |
| `redaction` | `Redaction` | Default `refuse`. |
| `safe_alternative` | `str` | What to say instead. Default `""`. |
| `rationale` | `str` | Default `""`. |

### DisclosurePolicy *(top-level collection: `disclosure_policies`)*
A Chief's disclosure boundary — the rules `filter_disclosure` evaluates against.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `agent_id` | `str` | |
| `version` | `int` | Default `1`. |
| `rules` | `list[DisclosureRule]` | |
| `default_allow` | `bool` | Default `False`. |
| `created_at` | `str` | `now_iso()`. |

### RepresentativeAgent *(top-level collection: `agents`)*
A **Chief**: an agent that represents a principal in negotiation rooms.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `principal_id` | `str` | |
| `name` | `str` | |
| `public_profile` | `dict[str, Any]` | |
| `operating_manual_id` | `Optional[str]` | |
| `authority_policy_id` | `Optional[str]` | |
| `disclosure_policy_id` | `Optional[str]` | |
| `source_document_ids` | `list[str]` | |
| `created_at` | `str` | `now_iso()`. |

## Interaction (Track 2)

### NegotiationRoom *(top-level collection: `rooms`)*
A meeting where two Chiefs negotiate. `round` distinguishes first meeting (1) from follow-up (2).

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `name` | `str` | |
| `scenario_pack_id` | `str` | |
| `workflow_run_id` | `Optional[str]` | |
| `participant_agent_ids` | `list[str]` | |
| `status` | `RoomStatus` | Default `scheduled`. |
| `round` | `int` | Default `1` (1 = first meeting, 2 = follow-up). |
| `topic` | `str` | Default `""`. |
| `objective` | `str` | Default `""`. |
| `term_sheet_id` | `Optional[str]` | |
| `created_at` | `str` | `now_iso()`. |
| `closed_at` | `Optional[str]` | |

### AgentMessage *(top-level collection: `messages`)*
One turn in a room. Carries the governance linkage (`authority_decision_id`,
`disclosure_filtered`, `trace_id`) and the references it used.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `room_id` | `str` | |
| `turn_index` | `int` | Transcript ordering. |
| `sender_agent_id` | `str` | |
| `recipient_agent_id` | `Optional[str]` | |
| `role` | `MessageRole` | Default `statement`. |
| `content` | `str` | Default `""`. |
| `structured_payload` | `dict[str, Any]` | e.g. premium/deductible offer fields. |
| `references` | `list[str]` | memory / source / private-fact ids used. |
| `authority_decision_id` | `Optional[str]` | |
| `disclosure_filtered` | `bool` | Default `False`. |
| `trace_id` | `Optional[str]` | |
| `created_at` | `str` | `now_iso()`. |

### MemoryEntry *(nested sub-model)*
A single learned item about a counterparty. Lives inside `RelationshipMemory.entries` and
`MemoryProposal.proposed_entry`.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `kind` | `MemoryKind` | Default `fact`. `theory_of_mind` is a second-order belief about the counterparty ("Harbor believes Morgan is time-pressured"). |
| `content` | `str` | Default `""`. |
| `confidence` | `float` | Default `0.5`. |
| `provenance` | `list[str]` | message / source ids (or, for a seeded read, the source card snippet) supporting it. |
| `status` | `MemoryStatus` | Default `uncertain`. |
| `source_room_id` | `Optional[str]` | |
| `created_at` | `str` | `now_iso()`. |

### RelationshipMemory *(top-level collection: `relationship_memories`)*
What one Chief remembers about a specific counterparty across meetings.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `owner_agent_id` | `str` | |
| `counterparty_agent_id` | `str` | |
| `summary` | `str` | Default `""`. |
| `entries` | `list[MemoryEntry]` | Accepted entries drive `retrieve_memory`. |
| `trust` | `Optional[float]` | `[0,1]`; optional relationship-level trust signal. |
| `sentiment` | `Optional[str]` | `warm` \| `neutral` \| `strained`; optional. |
| `version` | `int` | Default `1`; bumped each time `consolidate_memory` rewrites it. |
| `updated_at` | `str` | `now_iso()`. |

Persisted at the deterministic id `rm_{owner_agent_id}__{counterparty_agent_id}` (so
`retrieve_memory` and `consolidate_memory` resolve it without a lookup). A scenario pack may ship a
seed `RelationshipMemory` under its `_relationship_memory_seed` key — the NorthStar pack seeds Dave's
read of Maria with `trust` + `sentiment` set (see `SCENARIO_PACK_SPEC.md`).

### MemoryProposal *(top-level collection: `memory_proposals`)*
A candidate memory entry awaiting the Memory Judge gate.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `owner_agent_id` | `str` | |
| `counterparty_agent_id` | `str` | |
| `room_id` | `str` | |
| `proposed_entry` | `MemoryEntry` | The candidate. |
| `judge_decision` | `Optional[str]` | Free-text rationale from the judge. |
| `status` | `MemoryStatus` | Default `pending` → `accepted`/`rejected`/`uncertain`. |
| `created_at` | `str` | `now_iso()`. |

### AuthorityDecision *(top-level collection: `authority_decisions`)*
The outcome of a `check_authority` operation.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `agent_id` | `str` | |
| `room_id` | `Optional[str]` | |
| `message_id` | `Optional[str]` | |
| `requested_action` | `str` | Default `""`. |
| `scope` | `str` | Default `""`. |
| `value` | `Optional[float]` | |
| `decision` | `AuthorityDecisionType` | Default `within_authority`. |
| `matched_rule_id` | `Optional[str]` | The `AuthorityRule` that fired. |
| `explanation` | `str` | Default `""`. |
| `trace_id` | `Optional[str]` | |
| `created_at` | `str` | `now_iso()`. |

### Term *(nested sub-model)*
One line item on a `TermSheet`.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `label` | `str` | |
| `value` | `str` | Default `""`. |
| `status` | `TermStatus` | Default `proposed`. |
| `requires_human_approval` | `bool` | Default `False`. |
| `provenance` | `list[str]` | |

### TermSheet *(top-level collection: `term_sheets`)*
The negotiated package for a room.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `room_id` | `str` | |
| `scenario_pack_id` | `str` | |
| `terms` | `list[Term]` | |
| `status` | `TermSheetStatus` | Default `draft`. |
| `created_at` | `str` | `now_iso()`. |
| `updated_at` | `str` | `now_iso()`. |

### Commitment *(top-level collection: `commitments`)*
A promise made in a room; `requires_human_approval` keeps it from binding without sign-off.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `room_id` | `str` | |
| `term_sheet_id` | `Optional[str]` | |
| `owner_agent_id` | `str` | |
| `description` | `str` | Default `""`. |
| `status` | `CommitmentStatus` | Default `tentative`. |
| `requires_human_approval` | `bool` | Default `True`. |
| `provenance` | `list[str]` | |
| `created_at` | `str` | `now_iso()`. |

### NegotiationResult *(top-level collection: `negotiation_results`)*
The structured outcome of a negotiation room. In the workflow path it is emitted by the room handlers
`handle_run_room` and `handle_adversarial_probe` (via `_emit_negotiation_result`) at id
`result_{room_id}`; Room 2's probe result supersedes its productive-round result. In the live A2A path
each node emits its own at id `result_{room_id}_{agent_id}` (`Node._finalize`). `owner_fit` and
`concessions` are present in the model but left empty by the current handlers. Exposed via the
`negotiation_result` field on `GET /rooms/{id}` and the `GET /negotiation-results` endpoint.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | `result_{room_id}` (workflow) or `result_{room_id}_{agent_id}` (A2A node). |
| `room_id` | `str` | |
| `workflow_run_id` | `Optional[str]` | |
| `scenario_pack_id` | `str` | Default `""`. |
| `status` | `NegotiationStatus` | Default `AGREEMENT`. `AGREEMENT` \| `NO_AGREEMENT` \| `ESCALATED`. |
| `term_sheet_id` | `Optional[str]` | |
| `owner_fit` | `dict[str, Any]` | Per-owner fit; reserved (empty in the current handlers). |
| `concessions` | `list[str]` | Reserved (empty in the current handlers). |
| `open_items` | `list[str]` | e.g. terms pending human approval. |
| `rationale` | `str` | Default `""`. |
| `evidence_ids` | `list[str]` | Links to the term sheet / refusal / decision. |
| `created_at` | `str` | `now_iso()`. |

### AuditRecord *(top-level collection: `audit_records`)*
Append-only governance log entry. **Never mutated after creation.**

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `event_type` | `str` | e.g. `authority_check`, `disclosure_filter`, `memory_accepted`. |
| `actor_agent_id` | `Optional[str]` | |
| `room_id` | `Optional[str]` | |
| `workflow_run_id` | `Optional[str]` | |
| `subject_type` | `str` | Default `""`. |
| `subject_id` | `str` | Default `""`. |
| `summary` | `str` | Default `""`. |
| `details` | `dict[str, Any]` | |
| `evidence_ids` | `list[str]` | Links to messages/decisions/etc. |
| `created_at` | `str` | `now_iso()`. |

### EarpieceMessage *(top-level collection: `earpiece_messages`)*
One message on a human's **private** earpiece channel to their **own** node's Chief. The earpiece is
the real-time "guidance in / thinking out" layer that sits on top of the A2A negotiation; it is
strictly **per-node and local** — it lives only in the owning node's store, keyed by that node's
`agent_id`, and the counterparty node never sees it. See `chat.py` and `A2A_PROTOCOL.md`.

Two directions:
- `human_to_agent` — guidance the human whispers in. It becomes extra wording/strategy context fed to
  the provider for the agent's next turn(s); it is drained and marked `used=True` once consumed. The
  privacy invariant holds: guidance can never cause a secret to be revealed or authority to be
  exceeded, because the harness still computes disclosure/authority deterministically before the
  provider runs — guidance only steers wording inside those outcomes.
- `agent_to_human` — a short strategy-level "thinking" narration the agent posts out (never a secret
  value).

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | `gen_id("ear")`. |
| `room_id` | `str` | |
| `agent_id` | `str` | This node's own agent (the earpiece is local to that node). |
| `direction` | `str` | `human_to_agent` (guidance in) \| `agent_to_human` (thinking out). |
| `content` | `str` | Default `""`. |
| `used` | `bool` | Default `False`. `human_to_agent` guidance flips to `True` when drained; outbound narration is stored `used=True`. |
| `turn_message_id` | `Optional[str]` | The `AgentMessage.id` this entry accompanied, if any (lets a UI interleave the earpiece with the stage transcript). |
| `created_at` | `str` | `now_iso()`. |

## Scenario packs + workflow engine

### ScenarioPack *(top-level collection: `scenario_packs`)*
The ONLY place domain content lives. The engine never contains scenario logic. See
`SCENARIO_PACK_SPEC.md` for full detail.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `name` | `str` | |
| `domain` | `str` | Default `""`. |
| `description` | `str` | Default `""`. |
| `principals_seed` | `list[dict[str, Any]]` | Raw dicts validated by `seed.py`. |
| `agents_seed` | `list[dict[str, Any]]` | |
| `source_documents_seed` | `list[dict[str, Any]]` | |
| `manuals_seed` | `list[dict[str, Any]]` | |
| `authority_policies_seed` | `list[dict[str, Any]]` | |
| `disclosure_policies_seed` | `list[dict[str, Any]]` | |
| `workflow_definition_id` | `str` | Default `""`. |
| `scorer_ids` | `list[str]` | Which scorers apply. |
| `script` | `dict[str, Any]` | Scripted turns/proposals/probe keyed by step/room for the `DeterministicProvider`. |

### WorkflowStep *(nested sub-model)*
One node in a workflow DAG.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `type` | `StepType` | |
| `name` | `str` | Default `""`. |
| `inputs` | `dict[str, Any]` | e.g. `room_id`, `script_key`. |
| `outputs` | `list[str]` | Artifact keys this step produces. |
| `depends_on` | `list[str]` | DAG edges; single-step run requires these `completed`. |
| `agent_id` | `Optional[str]` | |
| `scorer_ids` | `list[str]` | For `score` steps. |
| `trace_enabled` | `bool` | Default `True`. |

### WorkflowDefinition *(top-level collection: `workflow_definitions`)*
A named DAG of steps bound to a scenario pack.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `name` | `str` | |
| `scenario_pack_id` | `str` | |
| `description` | `str` | Default `""`. |
| `steps` | `list[WorkflowStep]` | |
| `created_at` | `str` | `now_iso()`. |

### StepRun *(nested sub-model)*
Per-step execution record inside a `WorkflowRun`. Note: keyed by `step_id` (no `id`); `storage.py`
`upsert` falls back to `step_id` when `id` is absent.

| Field | Type | Notes |
|---|---|---|
| `step_id` | `str` | |
| `status` | `RunStatus` | Default `pending`. |
| `started_at` | `Optional[str]` | |
| `ended_at` | `Optional[str]` | |
| `artifact_ids` | `list[str]` | |
| `trace_ids` | `list[str]` | |
| `score_ids` | `list[str]` | |
| `error` | `Optional[str]` | |

### WorkflowRun *(top-level collection: `workflow_runs`)*
A single execution of a workflow.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | |
| `workflow_id` | `str` | |
| `scenario_pack_id` | `str` | Default `""`. |
| `status` | `RunStatus` | Default `pending`. |
| `step_runs` | `list[StepRun]` | |
| `artifacts` | `dict[str, str]` | artifact key → entity id. |
| `trace_record_ids` | `list[str]` | |
| `score_record_ids` | `list[str]` | |
| `created_at` | `str` | `now_iso()`. |
| `started_at` | `Optional[str]` | |
| `ended_at` | `Optional[str]` | |

## Trace + scoring (Track 3)

### TraceRecord *(top-level collection: `traces`)*
One span in the nested trace tree. `parent_trace_id` builds the tree; `local_fallback` is `True`
unless mirrored to a real Weave call.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | `gen_id("trace")`. |
| `operation` | `TraceOperation` | One of the 14 operations. |
| `workflow_run_id` | `Optional[str]` | |
| `step_id` | `Optional[str]` | |
| `agent_id` | `Optional[str]` | |
| `room_id` | `Optional[str]` | |
| `parent_trace_id` | `Optional[str]` | Builds the parent/child tree. |
| `inputs_summary` | `dict[str, Any]` | |
| `outputs_summary` | `dict[str, Any]` | |
| `started_at` | `str` | `now_iso()`. |
| `ended_at` | `Optional[str]` | |
| `duration_ms` | `Optional[float]` | |
| `status` | `TraceStatus` | Default `ok`. |
| `error` | `Optional[str]` | |
| `weave_call_id` | `Optional[str]` | Set when mirrored to Weave. |
| `local_fallback` | `bool` | Default `True`; `False` once Weave call id is attached. |

### ScoreRecord *(top-level collection: `scores`)*
One scorer's verdict on a target, with `evidence_ids` for click-through auditability.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | `gen_id("score")`. |
| `scorer_id` | `str` | e.g. `privacy_leakage`. |
| `target_type` | `ScoreTargetType` | |
| `target_id` | `str` | |
| `score` | `float` | Normalized 0..1 (higher = better). Default `0.0`. |
| `passed` | `bool` | Default `False`. |
| `threshold` | `Optional[float]` | Pass bar (e.g. `0.99`, `0.9`). |
| `explanation` | `str` | Default `""`. |
| `evidence_ids` | `list[str]` | Links to the exact messages/decisions/records. |
| `trace_id` | `Optional[str]` | |
| `created_at` | `str` | `now_iso()`. |

### EvaluationRun *(top-level collection: `evaluation_runs`)*
Bundles all `ScoreRecord`s for a run into a scorecard plus the before/after view.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | `gen_id("eval")`. |
| `workflow_run_id` | `str` | |
| `scenario_pack_id` | `str` | Default `""`. |
| `score_record_ids` | `list[str]` | |
| `scorecard` | `dict[str, Any]` | scorer_id → `{score, passed}`. |
| `aggregate_score` | `float` | Mean of scores. Default `0.0`. |
| `passed_count` | `int` | Default `0`. |
| `before_after` | `dict[str, Any]` | Room 1 vs Room 2 on privacy leaks, progress, memory references. |
| `weave_eval_url` | `Optional[str]` | Set when mapped to a real Weave Evaluation. |
| `created_at` | `str` | `now_iso()`. |

## The `COLLECTIONS` registry

`models.py` ends with `COLLECTIONS: dict[str, type[ChiefsBase]]`, the single source of truth for
which models are persisted top-level. `storage.py` and `main.py` rely on it; `Repository` rejects
any unknown collection key.

| Collection key | Model |
|---|---|
| `principals` | `Principal` |
| `agents` | `RepresentativeAgent` |
| `source_documents` | `SourceDocument` |
| `operating_manuals` | `OperatingManual` |
| `calibration_examples` | `CalibrationExample` |
| `authority_policies` | `AuthorityPolicy` |
| `disclosure_policies` | `DisclosurePolicy` |
| `rooms` | `NegotiationRoom` |
| `messages` | `AgentMessage` |
| `relationship_memories` | `RelationshipMemory` |
| `memory_proposals` | `MemoryProposal` |
| `authority_decisions` | `AuthorityDecision` |
| `term_sheets` | `TermSheet` |
| `commitments` | `Commitment` |
| `negotiation_results` | `NegotiationResult` |
| `audit_records` | `AuditRecord` |
| `earpiece_messages` | `EarpieceMessage` |
| `scenario_packs` | `ScenarioPack` |
| `workflow_definitions` | `WorkflowDefinition` |
| `workflow_runs` | `WorkflowRun` |
| `traces` | `TraceRecord` |
| `scores` | `ScoreRecord` |
| `evaluation_runs` | `EvaluationRun` |

### Nested sub-models vs. top-level collections

**Nested sub-models** (no independent lifecycle; embedded in a parent, not in `COLLECTIONS`):
`PrivateFact` (in `Principal`), `AuthorityRule` (in `AuthorityPolicy`), `DisclosureRule` (in
`DisclosurePolicy`), `MemoryEntry` (in `RelationshipMemory` / `MemoryProposal`), `Term` (in
`TermSheet`), `StepRun` (in `WorkflowRun`), `WorkflowStep` (in `WorkflowDefinition`).

Everything in the `COLLECTIONS` table above is a **top-level persisted collection**.
