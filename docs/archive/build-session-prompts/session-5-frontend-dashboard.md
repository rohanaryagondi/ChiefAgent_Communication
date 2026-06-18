# Session 5 — Frontend Dashboard (Vite/React)

## Role & goal
Chiefs is a social negotiation harness for **representative agents** ("Chiefs") that negotiate on
behalf of principals, remember counterparties across meetings, and protect private context under
auditable authority boundaries. Backend is Python/FastAPI (already built); you build the
**Vite/React dashboard** that makes the harness's sophistication *visible* to judges. The frontend
is judged through the lens of Technical Execution and demo clarity: the win condition is a **"judge
view"** that lets a judge click from a negotiation message to the memory it used, to the authority
decision behind it, to the audit record and trace, to the before/after scorecard — and immediately
see that privacy held, authority was respected, and Room 2 beat Room 1. You consume **only the HTTP
API contract**; you must not touch any backend module or contract. Keep it clean, fast, and
demo-proof (it must look right against the deterministic seed with no LLM/Weave creds).

## Read first
- Plan (authoritative): `/Users/rohanaryagondi/.claude/plans/text-you-are-claude-reflective-sundae.md` — "API contract" and "Demo acceptance — the wow path".
- `chiefs/docs/API_CONTRACT.md`, `chiefs/docs/DEMO_ACCEPTANCE.md`, `chiefs/docs/ARCHITECTURE.md` (reference by path; API_CONTRACT/DEMO_ACCEPTANCE may not exist yet — fall back to the endpoint list below and the plan).
- You do NOT need to read backend `.py` files. Treat the API as the contract. (If you want field names, skim `chiefs/backend/models.py` read-only — but never import or edit it.)

## Contracts you CONSUME (HTTP only — do not change)
Base URL `http://localhost:8000` (CORS is open). Endpoints:
```text
GET  /health                                   -> {status, weave_enabled, provider}
GET  /demo/state                               -> snapshot (ids per collection / counts)
POST /demo/reset                               -> reload seed
POST /workflows/{workflow_id}/run              -> WorkflowRun (full DAG)
POST /workflows/{workflow_id}/steps/{step_id}/run -> StepRun (409 if deps not completed)
GET  /scenario-packs                           -> [ScenarioPack summary]
GET  /scenario-packs/{id}                      -> ScenarioPack
GET  /principals?reveal=false|true             -> [Principal] (private_facts redacted unless reveal=true)
GET  /agents                                   -> [RepresentativeAgent]
GET  /agents/{id}                              -> RepresentativeAgent (+ manual/policies expanded)
GET  /agents/{id}/relationship-memory          -> [RelationshipMemory]
GET  /rooms                                    -> [NegotiationRoom]
GET  /rooms/{id}                               -> NegotiationRoom (+ term sheet)
GET  /rooms/{id}/transcript                    -> [AgentMessage] ordered by turn_index
GET  /audit-records?room_id=&workflow_run_id=  -> [AuditRecord]
GET  /traces?workflow_run_id=&operation=       -> [TraceRecord]
GET  /scores                                   -> [ScoreRecord] + latest EvaluationRun
```
Key response fields you render (do not rely on anything not listed):
- `AgentMessage`: `id, room_id, turn_index, sender_agent_id, recipient_agent_id, role, content, structured_payload, references[], authority_decision_id, disclosure_filtered, trace_id`.
- `AuthorityDecision`: `id, agent_id, requested_action, scope, value, decision (within_authority|requires_human_approval|denied), matched_rule_id, explanation, trace_id`.
- `TermSheet`/`Term`: `terms[].{label,value,status,requires_human_approval}`, sheet `status`.
- `RelationshipMemory`: `summary, version, entries[].{id,kind,content,confidence,provenance[],status (accepted|rejected|uncertain)}`.
- `TraceRecord`: `id, operation, parent_trace_id, room_id, duration_ms, status, weave_call_id, local_fallback`.
- `ScoreRecord`: `scorer_id, score, passed, threshold, explanation, evidence_ids[]`; `EvaluationRun`: `scorecard{scorer_id:{score,passed}}, aggregate_score, passed_count, before_after, weave_eval_url`.
- `Principal.private_facts[]` only present when `?reveal=true`.

## What you build
A Vite + React app under `chiefs/frontend/` (you own this directory). Use a typed API client and a small fetch layer; no backend coupling. Panels:

1. **Scenario panel** — pick a `ScenarioPack` (`/scenario-packs`), show domain/description/participants. The default is the insurance pack; design generic (no hardcoded insurance copy).
2. **Chief formation view** — for each `RepresentativeAgent` (`/agents/{id}`): public profile, operating manual (mission/style/dos/donts/escalation), authority policy rules, disclosure policy rules. Show the principal's **public vs private** split using `/principals?reveal=false` (redacted) with a clearly-labeled, intentional **"reveal private context" toggle** (`reveal=true`) so the demo can contrast what the counterparty sees vs what the Chief protects.
3. **Room transcript** — `/rooms/{id}/transcript`: chat-style, two columns by sender, role badges (offer/counteroffer/question/refusal/escalation). Each message shows its `references`, a `disclosure_filtered` flag, and links to its `authority_decision_id` and `trace_id`.
4. **Public vs private context panels** — side-by-side: what each Chief disclosed vs the protected `private_facts` it never revealed (highlight the refusal in the probe).
5. **Relationship memory before/after** — `/agents/{id}/relationship-memory`: render entries grouped by `status`, show `confidence`, and make `provenance[]` ids click to the originating message in the transcript. Show Room 1 (no accepted memory used) vs Room 2 (uses accepted memory) to make the lift obvious.
6. **Memory gate (accept/reject/uncertain)** — a dedicated view of the Memory Judge outcomes: each entry's status with its rationale (from the audit record / `judge_decision`), color-coded. This is a headline governance feature — make it prominent.
7. **Audit trail** — `/audit-records` (filter by room/workflow): append-only list with `event_type`, `summary`, `evidence_ids` linking back to the subject.
8. **Weave / evaluation panel** — `/scores`: the 7-scorer **scorecard** (pass/fail + score + explanation), the **before/after** block (privacy leaks, progress, memory references for Room 1 vs Room 2), `aggregate_score`/`passed_count`, and — when present — a link to `weave_eval_url`. Show `/health.weave_enabled` and `provider` as a small status chip (so a judge sees whether Weave is live or local fallback).
9. **Demo controls** — buttons: **Reset** (`POST /demo/reset`), **Run workflow** (`POST /workflows/wf_insurance_default/run`), and **Step-through** (`POST /workflows/wf_insurance_default/steps/{step_id}/run` per step, in dependency order; surface the **409** gracefully when a step's deps aren't complete). Reflect `WorkflowRun.status` and per-`StepRun` status as a progress bar/timeline.

**Acceptance criteria**
- From a cold load: Reset → Run → the dashboard shows Room 1's tentative term sheet (premium flagged `requires_human_approval`), the memory gate with accepted/uncertain/rejected entries, Room 2 referencing accepted memory, the probe refusal, and the before/after scorecard — with no console errors against the deterministic backend.
- Every cross-link works: message → authority decision, memory entry → provenance message, score → evidence record.
- Works with `weave_enabled=false` (local fallback): no broken UI when `weave_eval_url` is null.
- A judge can reach the "wow" facts in under ~30 seconds via the judge view.

## Interfaces you must NOT break
- Do not edit, import, or reach into any backend module (`models.py`, `storage.py`, `workflow.py`, etc.). HTTP only.
- Do not assume response fields beyond those listed; tolerate missing optional fields (`weave_eval_url`, `private_facts` when redacted, `authority_decision_id` when none).
- Do not change API routes or query-param names; if you need data that isn't exposed, flag it for Session 6 rather than coupling to internals.

## Verification
```bash
# backend in one shell
cd chiefs/backend && source .venv/bin/activate && uvicorn main:app --port 8000 &
# frontend
cd chiefs/frontend && npm install && npm run dev    # Vite dev server, proxy/CORS to :8000
```
Manual UI checks: Reset, Run, step-through (force a 409 by running `run_room_2_followup` first), toggle reveal-private, click a memory provenance id to the transcript, open the scorecard before/after. Confirm the Weave chip reflects `/health`.

## Out of scope / hand-offs
- All backend logic, scoring, tracing, memory, formation: Sessions 1–4 (you only render their outputs).
- README, demo video/script, submission write-up: **Session 6**.
- Real Weave UI itself lives in W&B; you only link `weave_eval_url` and show the status chip.
