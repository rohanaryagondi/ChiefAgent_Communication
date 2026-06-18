# Session 3 — Memory System

## Role & goal
Chiefs is a social negotiation harness for **representative agents** ("Chiefs") that negotiate on
behalf of principals, remember counterparties across meetings, and protect private context under
auditable authority boundaries. Backend is Python 3.11+, FastAPI, Pydantic v2, JSON persistence,
optional W&B Weave. You own the **Memory System**: relationship memory, memory-proposal extraction,
the **Memory Judge** (accepted / rejected / uncertain with rationale), real provenance from
transcript/source ids, and the **second-meeting retrieval** that makes Room 2 measurably better than
Room 1. This is what turns Chiefs from a one-shot chat into a harness with cross-meeting learning —
and the judge gate is a distinct *agent* in the multi-agent story (Agent Orchestration) and a
governance feature judges reward. The before/after lift (Room 2 references accepted memory, Room 1
does not) is the centerpiece of the `MemoryUsefulness` scorer. Deterministic-first.

## Read first
- Plan (authoritative): `/Users/rohanaryagondi/.claude/plans/text-you-are-claude-reflective-sundae.md`
- `chiefs/docs/ARCHITECTURE.md` — "Why it is multi-agent" (the Memory Judge) and the `retrieve_memory` stage of the pipeline.
- `chiefs/docs/DATA_MODEL.md`, `chiefs/docs/WORKFLOW_SPEC.md` (reference by path; may not exist yet — fall back to the plan + modules).
- Modules: `chiefs/backend/models.py`, `chiefs/backend/storage.py`, `chiefs/backend/providers.py` (the proposal/judge interface), `chiefs/backend/traces.py`, `chiefs/backend/scenario_packs.py` (the `consolidate_memory` script block).

## Contracts you CONSUME (do not change)
From `models.py` (frozen):
- `MemoryEntry(id, kind, content, confidence, provenance, status, source_room_id?, created_at)` — `MemoryKind` ∈ `preference|fact|commitment|style|boundary`; `MemoryStatus` ∈ `pending|accepted|rejected|uncertain`. `provenance` is a list of **real** message/source ids.
- `RelationshipMemory(id, owner_agent_id, counterparty_agent_id, summary, entries: list[MemoryEntry], version, updated_at)`.
- `MemoryProposal(id, owner_agent_id, counterparty_agent_id, room_id, proposed_entry: MemoryEntry, judge_decision?, status, created_at)`.
- `AuditRecord(...)` for judge decisions; `AgentMessage`, `SourceDocument` (to validate provenance ids exist).

From `storage.py`: `get_repo()` + `Repository.get/list/model/models/upsert/upsert_many`; collection keys `relationship_memories`, `memory_proposals`, `messages`, `source_documents`, `audit_records`. `gen_id`, `now_iso` from `models.py`.

From `traces.py` (frozen): `trace(operation, *, workflow_run_id, step_id, agent_id, room_id, inputs)`; `TraceOperation` values you emit: `construct_memory_proposals`, `judge_memory_proposals`, `update_relationship_memory`, and `retrieve_memory` (inside Room 2's pipeline). Nest these under the step span Session 2 opens.

From `providers.py` (frozen — REAL signatures):
- `AgentProvider.construct_memory_proposals(*, consolidate_script) -> list[dict]` — `DeterministicProvider` returns `consolidate_script["proposals"]` (each dict has `id`, `owner_agent_id`, `counterparty_agent_id`, `entry`, and a `judge` block with `status`/`decision`).
- `AgentProvider.judge_memory_proposals(*, proposals) -> list[dict]` — `DeterministicProvider` returns `[{id, status, decision}]` from each proposal's `judge` block.
- `get_provider()` selects deterministic by default; `ClaudeProvider` may replace these later behind the same interface.

From `scenario_packs.py`: `get_pack(INSURANCE_PACK_ID)["script"]["consolidate_memory"]` provides `room_id`, `summary`, and `proposals`. The scripted proposals are deliberately mixed: `me_style`, `me_boundary`, `me_probe` → **accepted** (with real `msg_r1_*` provenance); `me_capacity` → **uncertain** (no provenance, low confidence); `me_desperate` → **rejected** (speculative). Preserve this distribution — it is the demo's evidence that the judge gate works.

## ACTUAL IMPLEMENTED SURFACE (read before you build)
`chiefs/backend/workflow.py` already exists with a working `handle_consolidate_memory(repo, run, wf, pack, step) -> dict[str, str]` and a module-level `retrieve_memory(repo, owner_agent_id, counterparty_agent_id, *, run_id, room_id=None)` that the room pipeline already calls (currently keyed off `turn["uses_memory"]` in the pack script). There is **no `ctx` object and no `StepResult` class** — handlers take `(repo, run, wf, pack, step)` and return `{artifact_key: entity_id}`. So: put your memory logic in a new helper module `chiefs/backend/memory.py` (you own it), **deepen the existing `handle_consolidate_memory`** to call it, and **fill in `retrieve_memory`** so it returns accepted `MemoryEntry` ids. Keep both names + signatures stable so Session 2's engine keeps working.

## What you build
Create `chiefs/backend/memory.py` (you own it); enrich the existing `handle_consolidate_memory` and `retrieve_memory` in `workflow.py`. Deliverables:

1. **Proposal extraction** — `construct_proposals(repo, provider, consolidate_script, room_id, run) -> list[MemoryProposal]`. Call `provider.construct_memory_proposals(consolidate_script=...)`, validate each into a `MemoryProposal` whose `proposed_entry` is a `MemoryEntry` with `source_room_id=room_id` and `status=pending`. Wrap in `trace(TraceOperation.construct_memory_proposals, ...)`.
2. **Provenance integrity** — `validate_provenance(repo, entry) -> list[str]`: every id in `MemoryEntry.provenance` MUST resolve to a real `messages` or `source_documents` record. Drop unknown ids (do not fabricate). Proposals with empty provenance are allowed but should bias the judge toward `uncertain`. This keeps "click from a memory to the message that justifies it" truthful in the UI.
3. **The Memory Judge** — `judge_proposals(repo, provider, proposals, run) -> list[MemoryProposal]`. Call `provider.judge_memory_proposals(proposals=...)`, map each result onto its proposal's `status` (`accepted|rejected|uncertain`) and `judge_decision` (the rationale). For each decision append an `AuditRecord(event_type="memory_accepted"|"memory_rejected"|"memory_uncertain", actor_agent_id=owner, subject_type="memory_entry", subject_id=<entry id>, evidence_ids=<provenance>, summary=<rationale>)`. Wrap in `trace(TraceOperation.judge_memory_proposals, ...)`. The judge is a real gate: only `accepted` entries are eligible for retrieval.
4. **Relationship memory update** — `update_relationship_memory(repo, owner_agent_id, counterparty_agent_id, proposals, summary, room_id) -> RelationshipMemory`. Find-or-create the `RelationshipMemory` for the (owner, counterparty) pair; append every judged entry (keep `accepted`, `uncertain`, and `rejected` so the UI can show the full gate, but mark status from the judge); set the `summary`; bump `version`; set `updated_at`. Wrap in `trace(TraceOperation.update_relationship_memory, ...)`.
5. **Deepen `handle_consolidate_memory`** — keep its real signature `handle_consolidate_memory(repo, run, wf, pack, step) -> dict[str, str]`. Read `step.inputs["script_key"]` (= `consolidate_memory`) and `room_id`; run extract → validate provenance → judge → update (via `memory.py`); persist proposals + the relationship memory; **return `{step.outputs[0]: relationship_memory_id}`** so the engine records the artifact. Do not change the signature or its `HANDLERS` registration.
6. **Fill in `retrieve_memory`** — the existing module-level function `retrieve_memory(repo, owner_agent_id, counterparty_agent_id, *, run_id, room_id=None) -> list[str]` (keep this signature). Return the **accepted** `MemoryEntry` ids relevant to the counterparty, wrapped in `trace(TraceOperation.retrieve_memory, ...)`. For Room 1 (no prior memory) it returns `[]`; for Room 2 it returns the accepted entry ids (e.g. `me_style`, `me_boundary`, and `me_probe` for the probe), which Session 2's room pipeline attaches to `AgentMessage.references`. (Confirm with Session 2 whether retrieval should also fire when a turn has no explicit `uses_memory`.)

7. **Theory-of-mind memory** — use the `theory_of_mind` `MemoryKind` for **second-order beliefs about the counterparty** (what the counterparty believes/intends, e.g. "Harbor believes Morgan is time-pressured"), distinct from first-order `fact`/`preference` entries. The insurance pack seeds one (`me_tom`, accepted) and the privacy-probe response references it; treat it like any other accepted entry for retrieval.

8. **STRETCH — relationship `trust`/`sentiment`.** `RelationshipMemory` now carries optional `trust: float` (`[0,1]`) and `sentiment: str` (`warm` | `neutral` | `strained`). Populate and update them across meetings in `update_relationship_memory` so the before/after view can show the relationship **warming Room 1 → Room 2**. Optional — keep the deterministic demo stable if you skip it.

9. **Conflict surfacing** — when sources disagree, **keep both observations with their provenance** rather than silently resolving the conflict. Preserving conflicting entries (each with real provenance) is more honest than collapsing them and lets the UI show the disagreement.

**Acceptance criteria**
- After a full run, `GET /agents/agent_morgan_chief/relationship-memory` returns a `RelationshipMemory` about `agent_harbor_chief` with: ≥3 `accepted` entries (real `msg_r1_*` provenance), ≥1 `uncertain`, ≥1 `rejected`, plus the summary.
- Every `accepted`/`uncertain`/`rejected` entry has a matching `AuditRecord`.
- Room 2 messages reference accepted memory ids (visible in `AgentMessage.references`), Room 1 messages do not → `MemoryUsefulness` (Session 4) passes with Room 2 > Room 1.
- No memory entry has a provenance id that doesn't resolve to a real message/source.

## Interfaces you must NOT break
- `models.py` field names/enums (especially `MemoryStatus`, `MemoryKind`); the `Repository` surface; the `AgentProvider.construct_memory_proposals`/`judge_memory_proposals` signatures; the `trace()` contract.
- `handle_consolidate_memory` and `retrieve_memory` must keep their implemented signatures and registrations (Session 2 owns the engine loop). Deepen their bodies; do not change the engine.
- Keep provenance ids real — Session 4's `MemoryUsefulness` and `AuditCompleteness` scorers and Session 5's UI both depend on it.

## Verification
```bash
cd chiefs/backend && source .venv/bin/activate
uvicorn main:app --reload --port 8000 &
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run >/dev/null
curl localhost:8000/agents/agent_morgan_chief/relationship-memory | python -m json.tool
# expect accepted/uncertain/rejected mix + provenance msg ids
curl "localhost:8000/audit-records?workflow_run_id=$(curl -s localhost:8000/demo/state | python -c 'import sys,json;print(json.load(sys.stdin)["workflow_runs"][-1])')" | python -m json.tool
curl "localhost:8000/rooms/room_2/transcript" | python -m json.tool   # references include accepted memory ids
```
If `main.py` isn't ready, unit-test `memory.py` against a `Repository` on a temp `state.json` seeded from the pack.

## Out of scope / hand-offs
- Room turns, term sheets, the probe, and the engine loop itself: **Session 2** (you deepen `handle_consolidate_memory` and `retrieve_memory` inside the existing `workflow.py`).
- Formation-time rule proposals/gate: **Session 1** (distinct from your Memory Judge).
- The `MemoryUsefulness` scorer body + `EvaluationRun` + real Weave: **Session 4** (you make the data it scores correct).
- Frontend memory-gate view: **Session 5** (consumes `/agents/{id}/relationship-memory`).
