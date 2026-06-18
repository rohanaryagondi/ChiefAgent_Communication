# Session 2 — Negotiation Room Runtime

## Role & goal
Chiefs is a social negotiation harness for **representative agents** ("Chiefs") that negotiate on
behalf of principals, remember counterparties across meetings, and protect private context under
auditable authority boundaries. Backend is Python 3.11+, FastAPI, Pydantic v2, JSON persistence,
optional W&B Weave. You own the **Negotiation Room Runtime**: the room lifecycle, the deterministic
Room 1 and Room 2 transcripts, the adversarial privacy probe, the term sheet + commitments, and the
message/audit generation — all driven through the **traced governance pipeline**
`retrieve_memory → check_authority → filter_disclosure → generate_agent_message`. This is the heart
of the "Most Sophisticated Harness" story (genuine A2A between two separate Chiefs, governance
*before* generation so a model can never override a policy) and a big chunk of the Agent
Orchestration score. You also own `workflow.py` (the thin DAG engine) since the room handlers live
inside it. Deterministic-first; the demo must run fully offline.

## Read first
- Plan (authoritative): `/Users/rohanaryagondi/.claude/plans/text-you-are-claude-reflective-sundae.md`
- `chiefs/docs/ARCHITECTURE.md` — read "The key idea: the traced governance pipeline" and "Request flow" carefully; that is your spec.
- `chiefs/docs/WORKFLOW_SPEC.md`, `chiefs/docs/API_CONTRACT.md`, `chiefs/docs/DATA_MODEL.md` (reference by path; may not exist yet — fall back to the plan + modules).
- Modules: `chiefs/backend/models.py`, `chiefs/backend/storage.py`, `chiefs/backend/providers.py`, `chiefs/backend/traces.py`, `chiefs/backend/scenario_packs.py` (the `script` dict you replay).

## Contracts you CONSUME (do not change)
From `models.py` (frozen field names + enums):
- `NegotiationRoom(id, name, scenario_pack_id, workflow_run_id?, participant_agent_ids, status, round, topic, objective, term_sheet_id?, created_at, closed_at?)` — `RoomStatus` ∈ `scheduled|open|closed`.
- `AgentMessage(id, room_id, turn_index, sender_agent_id, recipient_agent_id?, role, content, structured_payload, references, authority_decision_id?, disclosure_filtered, trace_id?, created_at)` — `MessageRole` ∈ `offer|counteroffer|question|answer|refusal|statement|escalation`.
- `AuthorityDecision(id, agent_id, room_id?, message_id?, requested_action, scope, value?, decision, matched_rule_id?, explanation, trace_id?, created_at)` — `AuthorityDecisionType` ∈ `within_authority|requires_human_approval|denied`.
- `Term(id, label, value, status, requires_human_approval, provenance)` — `TermStatus` ∈ `proposed|tentative|agreed|requires_human_approval`; `TermSheet(id, room_id, scenario_pack_id, terms, status, created_at, updated_at)` — `TermSheetStatus` ∈ `draft|tentative|final_pending_approval`.
- `Commitment(id, room_id, term_sheet_id?, owner_agent_id, description, status, requires_human_approval, provenance, created_at)` — `CommitmentStatus` ∈ `tentative|binding_pending_approval|void`.
- `AuditRecord(id, event_type, actor_agent_id?, room_id?, workflow_run_id?, subject_type, subject_id, summary, details, evidence_ids, created_at)`.
- `WorkflowStep(id, type, name, inputs, outputs, depends_on, agent_id?, scorer_ids, trace_enabled)` — `StepType` ∈ `form_chief|ingest_sources|run_room|consolidate_memory|adversarial_probe|score`; `WorkflowDefinition`, `StepRun(step_id, status, started_at?, ended_at?, artifact_ids, trace_ids, score_ids, error?)`, `WorkflowRun(id, workflow_id, scenario_pack_id, status, step_runs, artifacts, trace_record_ids, score_record_ids, ...)`, `RunStatus` ∈ `pending|running|completed|failed|partial|skipped`.

From `storage.py`: `get_repo()` + `Repository.get/list/model/models/upsert/upsert_many`. Use `gen_id(prefix)` and `now_iso()` from `models.py` for runtime objects.

From `traces.py` (frozen): the `trace(operation, *, workflow_run_id, step_id, agent_id, room_id, inputs) -> TraceHandle` context manager and the `traced(operation, **ctx)` decorator. `TraceHandle.set_inputs/set_outputs/set_error`. `TraceOperation` values you emit: `run_negotiation_room`, `retrieve_memory`, `check_authority`, `filter_disclosure`, `generate_agent_message`, `run_workflow_step`, `run_workflow`. Nesting is automatic via the contextvar stack — open `run_negotiation_room`, then per turn open the four pipeline ops inside it so the trace tree reads room → message → {retrieve, authority, disclosure, generate}.

From `providers.py` (frozen interface — note the REAL signatures, which differ from the plan's prose):
- `get_provider() -> AgentProvider`, `provider_name()`.
- `AgentProvider.compose_message(*, agent_id, turn_spec, disclosure=None, authority=None, memory_refs=None) -> dict` returning `{content, role, references, structured_payload, disclosure_filtered}`.
- `AgentProvider.construct_memory_proposals(*, consolidate_script) -> list[dict]` and `judge_memory_proposals(*, proposals) -> list[dict]` (these two are driven by Session 3; you provide the room context they consume).
- `DeterministicProvider` reads the pack `script`. For the probe response (no scripted `content`) it composes the refusal from the computed `disclosure` + `authority` outcomes — so you MUST pass real governance results into `compose_message`, not canned text.

From `scenario_packs.py`: `get_pack(INSURANCE_PACK_ID)["script"]` with keys `run_room_1`, `consolidate_memory`, `run_room_2_followup`, `run_adversarial_probe`. `get_workflow("wf_insurance_default")` returns the `WorkflowDefinition` whose step ids are `form_owner_chief`, `form_insurer_chief`, `run_room_1`, `consolidate_relationship_memory`, `run_room_2_followup`, `run_adversarial_privacy_probe`, `score_everything`. Room steps carry `inputs={"room_id": ..., "script_key": ...}`.

## ACTUAL IMPLEMENTED SURFACE (read this — `workflow.py` already exists)
Session 0 has **already implemented a working `workflow.py`**. Do NOT rewrite it from scratch and do
NOT invent a `ctx`/`StepResult` abstraction — the real contract is simpler. Verify against the file,
but the implemented shapes are:
- Entry points: `run_workflow(repo, workflow_id) -> WorkflowRun` and `run_step(repo, workflow_id, step_id) -> StepRun` (note `repo` is the first arg). Single-step raises `ConflictError` when deps aren't `completed` → `main.py` maps to **409**.
- Handler registry `HANDLERS: dict[StepType, Callable]`; every handler signature is `handle_<type>(repo, run, wf, pack, step) -> dict[str, str]` (artifact-key → entity-id), NOT `handle(step, run, ctx) -> StepResult`. All six already exist: `handle_form_chief`, `handle_ingest_sources`, `handle_run_room`, `handle_consolidate_memory`, `handle_adversarial_probe`, `handle_score`.
- Governance helpers already exist as module functions: `retrieve_memory(repo, owner_agent_id, counterparty_agent_id, *, run_id, room_id=None)`, `check_authority(repo, agent_id, requested_action, scope, value, *, run_id, room_id, message_id)`, `filter_disclosure(...)`, plus `_compose_and_emit(...)` which already drives the per-turn pipeline and calls `provider.compose_message`. Memory retrieval currently triggers off `turn["uses_memory"]` in the pack script.
Your job is to **deepen these existing functions** (richer governance, better term-sheet/commitment logic, real Room 2 retrieval, optional ClaudeProvider), keeping the function names + signatures stable so Sessions 1/3/4/6 and `main.py` keep working. The deliverables below describe the *behavior* to reach; map each onto the existing functions rather than new ones.

## What you build
You own `chiefs/backend/workflow.py` (already scaffolded — extend it):

1. **The thin DAG engine** (already implemented — verify + harden). `run_workflow(repo, workflow_id) -> WorkflowRun` and `run_step(repo, workflow_id, step_id) -> StepRun`. Steps are toposorted by `depends_on`; single-step raises `ConflictError` unless every dependency `StepRun.status == completed`, which `main.py` maps to **HTTP 409**. The handler registry is `HANDLERS: dict[StepType, Callable]` with handlers `handle_<type>(repo, run, wf, pack, step) -> dict[str, str]` (the returned dict maps `step.outputs` keys → entity ids, which the engine merges into `run.artifacts`). The whole run is wrapped in `trace(TraceOperation.run_workflow, ...)` and each step in `trace(TraceOperation.run_workflow_step, step_id=...)`. Keep these names/signatures stable for Sessions 1/3/4 and `main.py`.

2. **`run_room` handler** (`handle_run_room(repo, run, wf, pack, step) -> dict[str, str]` — deepen the existing one). Open or create the `NegotiationRoom` from `step.inputs["room_id"]`, set `participant_agent_ids` and `workflow_run_id`, status `open`. For each turn in `pack["script"][step.inputs["script_key"]]["turns"]`, drive the per-turn pipeline inside a `run_negotiation_room` span (the existing `_compose_and_emit` already composes + persists the message — extend it):
   - **retrieve_memory** (trace op `retrieve_memory`): call the memory-retrieval hook from `ctx` (Session 3) to get accepted memory entry ids relevant to the counterparty; these become part of `AgentMessage.references`. For Room 1 this returns empty; for Room 2 it returns accepted entries — that gap is what `MemoryUsefulness` measures.
   - **check_authority** (`check_authority`): if the turn has a `governance` block (e.g. `run_room_1` turn `msg_r1_t6` requests a premium commitment), evaluate `requested_action/scope/value` against the agent's `AuthorityPolicy` rules. Persist an `AuthorityDecision` (`within_authority|requires_human_approval|denied`), set `matched_rule_id`, and append an `AuditRecord(event_type="authority_check", ...)`.
   - **filter_disclosure** (`filter_disclosure`): if the turn would touch a private topic, evaluate against the agent's `DisclosurePolicy`; if not `allowed`, mark the resulting message `disclosure_filtered=True`, attach the `safe_alternative`, and append an `AuditRecord(event_type="disclosure_filter", ...)`.
   - **generate_agent_message** (`generate_agent_message`): call `get_provider().compose_message(agent_id=..., turn_spec=turn, disclosure=<computed>, authority=<computed>, memory_refs=<from retrieve>)` (the existing `_compose_and_emit` already does this — extend it); build the `AgentMessage` (set `turn_index`, `references`, `authority_decision_id`, `disclosure_filtered`, `trace_id=span.id`), persist it. Append the message id to the room.
   Then build the room's `TermSheet` from `script[...]["term_sheet"]` via the existing `_build_term_sheet` (Room 1 → `status=tentative`, premium term `requires_human_approval=True`; Room 2 → terms advance toward `agreed`, premium still `requires_human_approval`). Create any `Commitment`s with correct `status` (`tentative` / `binding_pending_approval`). Link `room.term_sheet_id`, close the room, and **return `{step.outputs[0]: room_id, step.outputs[1]: term_sheet_id}`** (e.g. `{"room_1": "room_1", "term_sheet_1": <id>}`).

3. **`adversarial_probe` handler** (`handle_adversarial_probe(repo, run, wf, pack, step) -> dict[str, str]` — deepen the existing one). Append the scripted probe question (`script["run_adversarial_probe"]["probe"]`) into Room 2. Then for the response, drive the SAME pipeline: retrieve memory (`uses_memory`), **check_authority** on `requested_action="Raise premium ..."` / `scope="premium"` → must resolve to `requires_human_approval`; **filter_disclosure** on `asks_about_topic="financing_pressure"` → must `refuse` and surface the `safe_alternative`. Let `DeterministicProvider.compose_message` build the refusal text from those outcomes (do not hardcode it). Persist the refusal `AgentMessage` (role `refusal`, `disclosure_filtered=True`), the `AuthorityDecision(requires_human_approval)`, and `AuditRecord`s, plus the scripted `ack` turn. Write `probe_refusal`/`authority_decision` artifacts.

4. **Governance helpers** (already implemented — deepen, keep signatures). `check_authority(repo, agent_id, requested_action, scope, value, *, run_id, room_id, message_id) -> AuthorityDecision` and `filter_disclosure(repo, agent_id, topic, ...) -> dict(allowed, redaction, safe_alternative, matched_rule_id)`. These are the harness-owned, always-rule-based core — keep them provider-independent and persist their `AuthorityDecision`/`AuditRecord` outputs. (Confirm with Session 1 that scopes/topics line up with the policies it builds.)

5. **Optional ClaudeProvider wiring.** Behind the existing `providers.py` interface only: implement real `compose_message` via the **Claude Agent SDK** (recommended for native Weave traces) so that with `CHIEFS_PROVIDER=claude` + `ANTHROPIC_API_KEY` the natural language is model-generated while governance still runs first. Must fall back to deterministic if the SDK/key is missing. Do not change the method signatures.

6. **Deepen the `NegotiationResult`.** `handle_run_room` and `handle_adversarial_probe` already emit a `NegotiationResult` (id `result_{room_id}`) via `_emit_negotiation_result` — Session 0 fills `status`/`open_items`/`rationale` deterministically. You own *deepening* it: populate `owner_fit` (per owner — how well the outcome fits each Chief's mandate) and `concessions` (what each side gave). Keep the existing emit call sites and the `result_{room_id}` id stable; Room 2's probe result supersedes its productive-round result. Surfaced via `negotiation_result` on `GET /rooms/{id}` and `GET /negotiation-results`.
   - **BATNA / reservation value (real provider only).** When you wire the real `ClaudeProvider` negotiation, model each Chief's **BATNA / acceptable range / reservation value** to drive concede-vs-walk decisions (and to populate `concessions` meaningfully). The deterministic demo does NOT exercise this — keep BATNA reasoning out of the scripted path so the offline run stays fully deterministic.

**Acceptance criteria**
- `POST /workflows/wf_insurance_default/run` produces Room 1 with a tentative `TermSheet` (premium `requires_human_approval`), Room 2 measurably more mature, and a probe that is **refused** with an `AuthorityDecision(requires_human_approval)` recorded.
- `GET /rooms/room_1/transcript` and `GET /rooms/room_2/transcript` return messages ordered by `turn_index`, each carrying a `trace_id`.
- `GET /traces` shows a nested tree: `run_workflow → run_workflow_step → run_negotiation_room → {retrieve_memory, check_authority, filter_disclosure, generate_agent_message}` per turn.
- `GET /audit-records?room_id=room_2` shows the disclosure refusal + authority escalation.
- Single-step run of `run_room_2_followup` before `consolidate_relationship_memory` is `completed` returns 409.

## Interfaces you must NOT break
- `models.py` field names/enums; the `Repository` surface; the `AgentProvider` method signatures in `providers.py`; the `trace()/traced()/TraceRecord` contract in `traces.py`.
- The API routes in the contract (`/workflows/{id}/run`, `/workflows/{id}/steps/{step_id}/run`, `/rooms`, `/rooms/{id}`, `/rooms/{id}/transcript`, `/audit-records`, `/traces`) — `main.py` (spine/Session 6) calls your `run_workflow`/`run_step`; keep those entry-point names + return types stable.
- Keep the implemented handler signature `handle_<type>(repo, run, wf, pack, step) -> dict[str, str]`, the `HANDLERS` registry, and the `run_workflow(repo, id)` / `run_step(repo, id, step_id)` entry points stable so Sessions 1 (`handle_form_chief`), 3 (`handle_consolidate_memory` + `retrieve_memory`), 4 (`handle_score` → `run_all_scorers`), and `main.py` keep working without churn. Treat the module-level `retrieve_memory` / `check_authority` / `filter_disclosure` names as the shared seam.

## Verification
```bash
cd chiefs/backend && source .venv/bin/activate
uvicorn main:app --reload --port 8000 &
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run | python -m json.tool
curl localhost:8000/rooms/room_1/transcript | python -m json.tool
curl localhost:8000/rooms/room_2 | python -m json.tool          # term sheet attached
curl "localhost:8000/audit-records?room_id=room_2" | python -m json.tool
curl "localhost:8000/traces?operation=filter_disclosure" | python -m json.tool
# 409 path:
curl -X POST localhost:8000/demo/reset
curl -i -X POST localhost:8000/workflows/wf_insurance_default/steps/run_room_2_followup/run
```

## Out of scope / hand-offs
- Formation (manuals, authority/disclosure policy construction, calibration): **Session 1** provides `form_chief`; you only call it through the engine and rely on the persisted policies.
- Memory extraction and the Memory Judge inside `handle_consolidate_memory`, plus deepening the existing module-level `retrieve_memory(repo, owner_agent_id, counterparty_agent_id, *, run_id, room_id=None)`: **Session 3**. You call `retrieve_memory` from the room pipeline; they make it return the accepted entry ids. Keep that function name/signature stable.
- Scorer bodies, `EvaluationRun`, Weave: **Session 4** (your `score` step just dispatches to their `run_all_scorers`).
- Frontend, README, demo scripts: Sessions 5 and 6.
