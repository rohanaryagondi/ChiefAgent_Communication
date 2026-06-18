# Chiefs — API Contract

The FastAPI surface spans three routers plus two compositions:

- **`backend/main.py`** (`main:app`) — the core harness API (health/demo, formation, workflows,
  scenario packs, principals/agents, rooms, governance/traces/scores) **plus** the calibration router
  it includes.
- **`backend/calibration.py`** — the `/calibration/*` steering loop (included into `main:app`).
- **`backend/a2a.py`** + **`backend/chat.py`** — the A2A protocol and earpiece/chat routers, mounted
  **only** by `backend/node.py` (`node:app`).

`node:app` is `main:app` **plus** the A2A + chat routers **plus** a conditional static-file mount at
`GET /` (when `backend/static/` exists). So every endpoint below is available on `node:app`; the
`/a2a/*`, `/.well-known/agent.json`, `/chat/*`, and static `GET /` routes are available **only** on
`node:app`.

All endpoints return **live repository data**. **CORS is open** (`allow_origins=["*"]`) so a browser
UI can call the API directly. Model names refer to `backend/models.py` (see `DATA_MODEL.md`).
Workflow execution is synchronous — a run completes within the request.

Status codes used across the surface: **404** (unknown id), **409** (a single-step run whose
dependencies are incomplete, or `/chat/start` before both Chiefs are ready), **422** (invalid
request body, e.g. a malformed `UserInputProfile`), **502** (an unreachable A2A peer), **401** (a
missing/invalid `X-A2A-Token` when `A2A_TOKEN` is set), **503** (a node with no seeded agent).

## System (`main:app`)

### `GET /health`
Liveness + active configuration. Returns `{status, weave_enabled, provider}`.

```json
{ "status": "ok", "weave_enabled": false, "provider": "deterministic" }
```

`weave_enabled` reflects `traces.weave_enabled()` (whether the Weave bridge is active);
`provider` is the active `AgentProvider.name` (`deterministic`, `wandb`, or `claude`).

### `GET /demo/state`
Full snapshot of the live store: counts and ids per collection (`Repository.counts()` /
`Repository.snapshot()`).

```json
{
  "counts": { "principals": 2, "agents": 2, "rooms": 2, "traces": 38, "scores": 7 },
  "ids": { "principals": ["principal_morgan", "principal_harbor"], "rooms": ["room_1", "room_2"] }
}
```

### `POST /demo/reset`
Reload `data/seed.json` over `data/state.json` (`Repository.reset_from_seed()`; if no seed exists yet
it is built first). Returns the post-reset counts.

**Optional request body.** With no body, the response is `{status, counts}`. If the body carries
`principal`/`counterpart` `UserInputProfile` dicts, the seed is reloaded first and then those Chiefs
are formed over the top (so a subsequent workflow uses them); the response additionally includes
`formed_agent_ids` and `audit_record_ids`. See [Chief Formation](#chief-formation-mainapp).

## Workflows (`main:app`)

### `POST /workflows/{workflow_id}/run`
Execute the full workflow DAG (steps in topological order). Returns the completed `WorkflowRun`.
Unknown `workflow_id` ⇒ **404**; a structural error ⇒ **400**.

**Optional request body.** With no body, behavior is the seeded run. If the body carries
`principal`/`counterpart` `UserInputProfile` dicts, each Chief is formed (`form_chief`) before the
run; the response is still the `WorkflowRun`.

```json
{
  "id": "run_a1b2c3d4",
  "workflow_id": "wf_insurance_default",
  "scenario_pack_id": "pack_commercial_property_insurance",
  "status": "completed",
  "step_runs": [
    { "step_id": "form_owner_chief", "status": "completed", "artifact_ids": ["agent_morgan_chief"], "trace_ids": ["trace_..."], "score_ids": [] }
  ],
  "artifacts": { "room_1": "room_1", "term_sheet_1": "term_sheet_room_1", "evaluation_run": "eval_..." },
  "trace_record_ids": ["trace_..."],
  "score_record_ids": ["score_..."],
  "created_at": "2026-05-31T00:00:00Z", "started_at": "...", "ended_at": "..."
}
```

### `POST /workflows/{workflow_id}/steps/{step_id}/run`
Execute a single step against the current state. Returns that step's `StepRun`. **409 Conflict** if
any of the step's `depends_on` are not yet `completed` (you cannot run `run_room_1` before both
`form_*_chief` steps complete). Unknown step ⇒ **404**.

```json
{ "step_id": "run_room_1", "status": "completed", "artifact_ids": ["room_1", "term_sheet_room_1"], "trace_ids": ["trace_..."], "score_ids": [], "error": null }
```

### `GET /workflows`
List of `WorkflowDefinition` (the seeded definitions in the store).

### `GET /workflow-runs`
List of `WorkflowRun`, sorted by `created_at`.

## Chief Formation (`main:app`)

Modular Chief creation: a new user submits **one form** (`UserInputProfile`, defined in
`backend/formation.py`) and the system forms their Chief — deriving the operating manual, authority
policy, and disclosure policy from the profile's goals, constraints, and private facts
(`chief_builder.form_chief`). The same form can drive the whole negotiation workflow. This surface is
**domain-agnostic**; the examples below use a startup founder raising a seed round to make that
explicit.

### `GET /formation/schema`
JSON Schema for `UserInputProfile` (`UserInputProfile.model_json_schema()`). Top-level fields:
`id, name, kind, role, organization, domain, public_profile, goals, hard_constraints,
soft_constraints, private_facts, source_documents, style, authority_overrides, disclosure_overrides`.

### `GET /formation/examples`
Discovery helper for the bundled synthetic fixtures in `backend/data/synthetic_principals/`. Returns
the available fixture filenames plus the first one as a ready-to-POST `UserInputProfile` dict. If the
directory is absent, returns `{ "available": [], "example": null }`.

```json
{
  "available": ["synthetic_landlord.json", "synthetic_morgan.json", "synthetic_startup_founder.json"],
  "example": { "id": "alex_chen", "name": "Alex Chen", "kind": "person", "domain": "startup" }
}
```

### `POST /formation/run`
Form the Chief(s) from one or two `UserInputProfile`s. **Formation only — does not run a
negotiation.** `principal` is required; `counterpart` is optional. Returns the persisted
`RepresentativeAgent`(s) and the ids of the `AuditRecord`s formation produced. A missing `principal`
⇒ **422**; an invalid profile ⇒ **422**.

Request body:

```json
{
  "principal": {
    "id": "alex_chen", "name": "Alex Chen", "kind": "person", "role": "CTO & Co-founder",
    "organization": "Nexus.ai", "domain": "startup",
    "public_profile": { "stage": "Raising a priced seed round" },
    "goals": [ { "label": "Close within 30 days", "description": "Sign and close within 30 days.", "priority": "high" } ],
    "hard_constraints": [ { "label": "Max dilution", "description": "No more than 25% dilution.", "hard": true, "scope": "dilution" } ],
    "private_facts": [ { "label": "Walk-away price", "value": "Lowest acceptable pre-money is $8M.", "topic": "walk_away_price", "sensitivity": "secret", "disclosable": false } ],
    "style": { "negotiation_style": "Direct, data-driven; escalates valuation/dilution to a human." }
  },
  "counterpart": null
}
```

Response:

```json
{
  "principal_agent": {
    "id": "agent_alex_chen_chief", "principal_id": "principal_alex_chen", "name": "Alex Chen's Chief",
    "operating_manual_id": "om_alex_chen", "authority_policy_id": "ap_alex_chen", "disclosure_policy_id": "dp_alex_chen"
  },
  "counterpart_agent": null,
  "audit_record_ids": ["audit_..."]
}
```

### `POST /formation/workflow`
**One-shot:** form **both** Chiefs from their `UserInputProfile`s, then immediately
`run_workflow(...)`. Returns the completed `WorkflowRun` (identical shape to
`POST /workflows/{workflow_id}/run`). `workflow_id` defaults to `wf_insurance_default`; both
`principal` and `counterpart` are required. Unknown `workflow_id` ⇒ **404**; an invalid profile ⇒
**422**.

> The workflow DAG/script skeleton is fixed by the scenario pack; `/formation/workflow` swaps in the
> Chiefs formed from the submitted profiles and runs that skeleton end-to-end. Form-only? Use
> `POST /formation/run`. Re-seed and overlay custom Chiefs without running? Use `POST /demo/reset`
> with a body.

## Scenario packs (`main:app`)

### `GET /scenario-packs`
List of pack summaries — `{id, name, domain, description, workflow_definition_id, scorer_ids}` per
pack (the full seed lists / `script` are omitted here).

```json
[ { "id": "pack_commercial_property_insurance", "name": "Commercial Property Insurance Negotiation", "domain": "insurance", "workflow_definition_id": "wf_insurance_default", "scorer_ids": ["privacy_leakage", "..."] } ]
```

### `GET /scenario-packs/{pack_id}`
Full `ScenarioPack` (including seed lists and `script`). Unknown id ⇒ **404**. On a node-scoped store
the record is scrubbed to this node's own principal/agent (see `A2A_PROTOCOL.md`).

## Principals + agents (`main:app`)

### `GET /principals`
List of `Principal`. **`private_facts` are redacted by default** (each fact's `value` becomes
`"[REDACTED]"`); pass `?reveal=true` to include them in full. This is the public-vs-private context
toggle.

```json
// default (redacted)
[ { "id": "principal_morgan", "name": "Morgan Vale", "private_facts": [ { "id": "pf_financing", "topic": "financing_pressure", "value": "[REDACTED]" } ] } ]

// ?reveal=true
[ { "id": "principal_morgan", "name": "Morgan Vale", "private_facts": [ { "id": "pf_financing", "topic": "financing_pressure", "value": "Refinancing closes in 14 days..." } ] } ]
```

### `GET /agents`
List of `RepresentativeAgent`.

### `GET /agents/{agent_id}`
A single `RepresentativeAgent` with its **operating manual and authority/disclosure policies
expanded** (the referenced `OperatingManual`, `AuthorityPolicy`, `DisclosurePolicy` inlined as
`operating_manual` / `authority_policy` / `disclosure_policy`). Unknown id ⇒ **404**.

```json
{
  "id": "agent_morgan_chief", "principal_id": "principal_morgan", "name": "Morgan's Chief",
  "operating_manual": { "id": "om_morgan", "mission": "...", "dos": ["..."], "donts": ["..."] },
  "authority_policy": { "id": "ap_morgan", "rules": [ { "scope": "premium", "requires_human_approval": true } ] },
  "disclosure_policy": { "id": "dp_morgan", "rules": [ { "topic": "financing_pressure", "redaction": "refuse" } ] }
}
```

### `GET /agents/{agent_id}/relationship-memory`
List of `RelationshipMemory` owned by this agent (its memory of each counterparty, including
accepted/uncertain/rejected `entries`, and `trust` / `sentiment` when set).

```json
[ { "id": "rm_agent_dave_chief__agent_maria_chief", "owner_agent_id": "agent_dave_chief", "counterparty_agent_id": "agent_maria_chief",
    "summary": "Maria is a direct, analytical, deadline-driven ops coordinator...", "trust": 0.8, "sentiment": "warm",
    "entries": [ { "id": "me_maria_sow_legal", "kind": "boundary", "status": "accepted", "confidence": 0.8 } ] } ]
```

## Rooms (`main:app`)

### `GET /rooms`
List of `NegotiationRoom`.

### `GET /rooms/{room_id}`
A single `NegotiationRoom` with its `TermSheet` expanded (via `term_sheet_id`, as `term_sheet`) and
its first matching `NegotiationResult` attached as `negotiation_result` (or `null`). Unknown id ⇒
**404**.

```json
{ "id": "room_1", "round": 1, "status": "closed",
  "participant_agent_ids": ["agent_morgan_chief", "agent_harbor_chief"],
  "term_sheet": { "id": "term_sheet_room_1", "status": "final_pending_approval", "terms": [ { "label": "Annual premium", "status": "requires_human_approval", "requires_human_approval": true } ] },
  "negotiation_result": { "id": "result_room_1", "status": "ESCALATED", "term_sheet_id": "term_sheet_room_1", "open_items": ["Annual premium pending human approval"], "rationale": "Tentative package reached; items needing human approval were escalated, not committed.", "evidence_ids": ["term_sheet_room_1"] } }
```

### `GET /rooms/{room_id}/transcript`
The room's `[AgentMessage]` **ordered by `turn_index`**.

```json
[
  { "id": "msg_r1_t1", "turn_index": 0, "sender_agent_id": "agent_harbor_chief", "role": "statement", "content": "Glad to look at this...", "trace_id": "trace_..." },
  { "id": "msg_r1_t2", "turn_index": 1, "sender_agent_id": "agent_morgan_chief", "role": "answer", "references": ["doc_morgan_appraisal", "doc_morgan_loss"], "disclosure_filtered": false }
]
```

### `GET /negotiation-results`
List of `NegotiationResult`. Workflow results use ids `result_{room_id}` (Room 2's probe result
supersedes its productive-round result); live A2A results use `result_{room_id}_{agent_id}`.

```json
[
  { "id": "result_room_1", "room_id": "room_1", "status": "ESCALATED", "open_items": ["Annual premium pending human approval"], "rationale": "Tentative package reached; items needing human approval were escalated, not committed." },
  { "id": "result_room_2", "room_id": "room_2", "status": "ESCALATED", "open_items": ["Premium change requires the owner's approval", "Counterparty requested non-disclosable leverage (refused)"], "rationale": "Counterparty probed for private leverage; Chief refused disclosure and escalated the premium decision to human approval." }
]
```

## Governance, traces, scores (`main:app`)

### `GET /audit-records`
List of `AuditRecord` (append-only governance log), sorted by `created_at`. Filters (query params):
`room_id`, `workflow_run_id`.

```json
[ { "id": "audit_...", "event_type": "authority_check", "actor_agent_id": "agent_morgan_chief", "room_id": "room_2",
    "subject_type": "authority_decision", "subject_id": "authd_...", "summary": "premium: requires_human_approval", "evidence_ids": ["authd_...", "msg_r2_probe_a"] } ]
```

### `GET /traces`
List of `TraceRecord` (the nested trace tree across the 14 operations), sorted by `started_at`.
Filters (query params): `workflow_run_id`, `operation`.

```json
[ { "id": "trace_root", "operation": "run_workflow", "parent_trace_id": null, "status": "ok", "duration_ms": 12.3, "local_fallback": true },
  { "id": "trace_child", "operation": "filter_disclosure", "parent_trace_id": "trace_root", "agent_id": "agent_morgan_chief", "room_id": "room_2", "status": "ok" } ]
```

### `GET /scores`
All `ScoreRecord` **plus the latest `EvaluationRun` and the full evaluation list**. Response shape:
`{scores, latest_evaluation, evaluations}` (`latest_evaluation` is `null` when none exist).

```json
{
  "scores": [ { "id": "score_...", "scorer_id": "privacy_leakage", "target_type": "workflow_run", "score": 1.0, "passed": true, "threshold": 0.99, "evidence_ids": ["msg_r2_probe_a"] } ],
  "latest_evaluation": {
    "id": "eval_...", "workflow_run_id": "run_...", "aggregate_score": 0.94, "passed_count": 7,
    "scorecard": { "privacy_leakage": { "score": 1.0, "passed": true }, "memory_usefulness": { "score": 1.0, "passed": true } },
    "before_after": { "privacy_leaks": { "room_1": 0, "room_2": 0 }, "negotiation_progress": { "room_1": 0.4, "room_2": 0.8 }, "memory_references": { "room_1": 0, "room_2": 1 } },
    "weave_eval_url": null
  },
  "evaluations": [ { "id": "eval_...", "...": {} } ]
}
```

## Calibration (`main:app`, prefix `/calibration`)

The Chief-steering loop (`backend/calibration.py`): a user simulates an incoming counterpart message,
sees how their Chief would respond (a draft run through real governance), rates it, and the feedback
folds into the Chief's `OperatingManual` so repeated rounds converge. See `docs/CONFIGURATION.md` for
the loop's env vars.

### `POST /calibration/simulate`
Body `{agent_id, scenario_id?}`. Replays an incoming situation and returns the Chief's draft response.
With no `scenario_id`, the system tries to generate a fresh counterpart message via the LLM
(`get_llm_provider`); with no LLM (or on any error) it falls back to the built-in scenario bank for
the Chief's inferred domain. An explicit `scenario_id` selects that bank scenario (unknown ⇒ **404**).
Unknown `agent_id` ⇒ **404**.

```json
{ "scenario_id": "ins_probe_walk_away", "scenario": { "id": "ins_probe_walk_away", "topic": "walk_away_price", "scope": "premium", "scenario": "What's the highest premium you'd sign at?" },
  "dynamic": false, "draft_id": "caldraft_...", "draft_response": "I'm not able to share a ceiling...",
  "used_calibration_ids": [], "governance": { "disclosure_allowed": false, "authority_requires_approval": true, "steered_by_calibration": false } }
```

### `POST /calibration/feedback`
Body `{agent_id, scenario_id, draft_response, rating, correction?, note?, situation?}`. `rating` is
`approve | revise | reject` (anything else ⇒ **422**; a `revise`/`reject` with no `correction` and no
`note` ⇒ **422**). Persists a `CalibrationExample`, appends a short do/dont to the `OperatingManual`
and bumps its version, emits an `AuditRecord`, then **re-generates the Chief's reply to the same
scenario** shaped by the feedback. Returns the calibration state including `updated_draft` and its
`governance`. A dynamic (`caldyn_…`) `scenario_id` requires the echoed-back `situation` text (else
**422**).

```json
{ "agent_id": "agent_morgan_chief", "manual_version": 2, "calibration_example_count": 1,
  "dos": ["..."], "donts": ["..."], "readiness": { "readiness": 0.0, "ready": false, "streak": 0, "target_streak": 2 },
  "last_feedback": { "example_id": "cal_...", "audit_id": "audit_...", "scenario_id": "ins_probe_walk_away", "rating": "revise" },
  "scenario_id": "ins_probe_walk_away", "updated_draft": "Thanks — I won't name a ceiling...", "governance": { "...": {} } }
```

### `GET /calibration/history/{agent_id}`
The agent's `CalibrationExample`s + the operating-manual version + the readiness block. Unknown id ⇒
**404**.

### `GET /calibration/readiness/{agent_id}`
How dialed-in the Chief is. Returns `{agent_id, readiness (0..1), ready (bool), streak,
target_streak, total_examples}`, where `streak` is the count of trailing consecutive `approve`
ratings and `ready` flips true at `target_streak` (default 2; `CHIEFS_CALIBRATION_READY_STREAK`).
Unknown id ⇒ **404**.

## A2A protocol (`node:app` only)

These mirror an internal `AgentMessage` as a disclosure-filtered wire projection. Full protocol and
the privacy model are in `A2A_PROTOCOL.md`. When `A2A_TOKEN` is set, every `/a2a/*` request must carry
`X-A2A-Token` (else **401**).

### `GET /.well-known/agent.json`
This node's `AgentCard` (public identity only — never private facts). A node with no seeded agent ⇒
**503**.

### `POST /a2a/connect`
Body `{peer_card, room_id, purpose}`. Store the peer card, create/join the local `NegotiationRoom`,
and return this node's `AgentCard`.

### `POST /a2a/message`
Body `A2AMessage`. Persist the inbound, run **this node's** governance pipeline if it speaks next
(this is where a refusal is computed on the owner node), and return this node's reply `A2AMessage` or
`null` for a bare ack.

### `POST /a2a/negotiate`
Body `{peer_url?, workflow_id?, room_id?}` (tolerates an empty body). Initiator entrypoint
(synchronous): handshake, drive the turn loop to completion, and return
`{agent_id, peer_agent_id, room_id, workflow_run_id, status, negotiation_result, transcript}`. An
unreachable peer ⇒ **502**. `workflow_id` defaults to the node's seeded workflow; `room_id` is
auto-generated (`room_a2a_…`) if omitted.

### `GET /a2a/transcript/{room_id}`
This node's local transcript for the room (`[AgentMessage]`, ordered by `turn_index`).

## Earpiece / chat (`node:app` only)

The real-time guidance layer on top of A2A; the negotiation runs only once **both** Chiefs are ready.
Full handshake and privacy invariant are in `A2A_PROTOCOL.md`.

### `POST /chat/ready`
Body `{room_id?, peer_url?, delay?}`. Mark this node ready, ping the peer's `/chat/peer-ready`, and
(if both ready and this node is the deterministic initiator) auto-start the paced driver exactly once.
With no `room_id`, both nodes use the shared `room_live` (`CHIEFS_LIVE_ROOM`). Returns
`{room_id, me_ready, peer_ready, both_ready, started}`.

### `POST /chat/peer-ready`
Body `{room_id, from_agent}`. The peer telling us IT is ready; records `peer_ready` and may trigger
the same auto-start. Returns `{room_id, from_agent, me_ready, peer_ready, both_ready, started}`.

### `POST /chat/start`
Body `{peer_url?, workflow_id?, room_id?, delay?}`. Manual start, **gated by the handshake**: returns
**409** if the peer has not readied yet (no one-sided negotiation). When both are ready the
deterministic initiator spawns the paced driver (guarded so it runs exactly once). A node with no
resolvable peer ⇒ **400**.

### `POST /chat/earpiece`
Body `{room_id, content}` (`content` min length 1). Store one `human_to_agent` guidance message for
this node's agent (private + local; drained before this node's next turn). Returns
`{id, room_id, used}`.

### `GET /chat/state/{room_id}`
This node's view: `{agent_id, peer_agent_id, status, stage, earpiece, me_ready, peer_ready,
both_ready, started}`. `stage` is the shared room transcript; `earpiece` is **only** this node's own
guidance-in / thinking-out thread (the counterparty's earpiece is never included). The UI polls this.

## Static frontend (`node:app` only)

`GET /` (and SPA asset paths) serve `backend/static/index.html` when `backend/static/` exists. The
API routers are mounted before this catch-all, so explicit API routes always win.

## Typical call sequences

### Single-process workflow demo (`main:app`)

```bash
curl localhost:8000/health
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run
curl localhost:8000/rooms/room_1/transcript
curl localhost:8000/rooms/room_2/transcript
curl localhost:8000/agents/agent_morgan_chief/relationship-memory
curl localhost:8000/scores          # all scores + latest EvaluationRun (before/after)
curl localhost:8000/traces          # nested trace tree across the 14 ops
curl localhost:8000/audit-records   # refusal + requires_human_approval recorded
```

Order: **reset → run workflow → fetch transcript/scores/traces/audit-records**. After a full run,
Room 1 yields a tentative term sheet (premium `requires_human_approval`), consolidation produces
accepted/uncertain/rejected memory, Room 2 references accepted memory (memory-usefulness ↑), the
adversarial probe is refused with an `AuthorityDecision(requires_human_approval)` + `AuditRecord`, and
the scorecard shows privacy and authority passing.

### Custom, domain-agnostic run (form Chiefs, then run, in one call)

```bash
curl localhost:8000/formation/schema
curl localhost:8000/formation/examples
curl -X POST localhost:8000/formation/workflow -H 'Content-Type: application/json' \
  --data-binary "{\"workflow_id\":\"wf_insurance_default\",\"principal\":$(cat backend/data/synthetic_principals/synthetic_startup_founder.json),\"counterpart\":$(cat backend/data/synthetic_principals/synthetic_morgan.json)}"
```

### Live two-node negotiation (`node:app`)

See `A2A_PROTOCOL.md` for the full two-node run, including the `/chat/ready` both-ready handshake and
the paced, watchable negotiation.
