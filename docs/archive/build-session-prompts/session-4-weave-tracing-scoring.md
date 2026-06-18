# Session 4 — Weave / Tracing / Scoring

## Role & goal
Chiefs is a social negotiation harness for **representative agents** ("Chiefs") that negotiate on
behalf of principals, remember counterparties across meetings, and protect private context under
auditable authority boundaries. Backend is Python 3.11+, FastAPI, Pydantic v2, JSON persistence,
optional W&B Weave. You own the **Weave / Tracing / Scoring** layer — the competitive core and the
**centerpiece for the "Best Use of W&B Weave" prize**. You make the trace tree real in Weave when
creds exist (Traces + a real Evaluation + Monitors), harden the always-on local fallback, flesh out
the 7 scorer bodies into auditable evidence, build the `EvaluationRun` scorecard with a before/after
view, map our scorers onto a real Weave **Evaluation** (`EvaluationLogger`), and write the README
"How Chiefs Uses Weave" section. Sponsor Usage and Technical Execution both hinge on this slice; be
specific and make it work offline first, then light up Weave when the key is present.

## Read first
- Plan (authoritative): `/Users/rohanaryagondi/.claude/plans/text-you-are-claude-reflective-sundae.md` — read "Trace & Weave contract", "Scoring / evaluation contract", and "Best Use of Weave (how we win)".
- `chiefs/docs/ARCHITECTURE.md` (Track 3), `chiefs/docs/TRACE_AND_WEAVE_SPEC.md`, `chiefs/docs/SCORING_SPEC.md` (reference by path; the latter two may not exist yet — you may create/finish them).
- Modules: `chiefs/backend/traces.py`, `chiefs/backend/scoring.py`, `chiefs/backend/models.py`, `chiefs/backend/storage.py`. Env contract: `chiefs/.env.example` (`WANDB_API_KEY`, `WANDB_PROJECT`, `WANDB_ENTITY`, `CHIEFS_WEAVE=auto|on|off`).

## Contracts you CONSUME (do not change)
From `models.py` (frozen):
- `TraceRecord(id, operation, workflow_run_id?, step_id?, agent_id?, room_id?, parent_trace_id?, inputs_summary, outputs_summary, started_at, ended_at?, duration_ms?, status, error?, weave_call_id?, local_fallback)`. `TraceOperation` is the locked 14-value enum (`retrieve_memory, check_authority, filter_disclosure, generate_agent_message, run_negotiation_room, construct_memory_proposals, judge_memory_proposals, update_relationship_memory, run_workflow_step, run_workflow, score_room, score_privacy_leakage, score_authority_compliance, score_memory_usefulness`); `TraceStatus` ∈ `ok|error`.
- `ScoreRecord(id, scorer_id, target_type, target_id, score, passed, threshold?, explanation, evidence_ids, trace_id?, created_at)` — `ScoreTargetType` ∈ `room|message|workflow_run|agent|term_sheet|memory|relationship_memory`.
- `EvaluationRun(id, workflow_run_id, scenario_pack_id, score_record_ids, scorecard, aggregate_score, passed_count, before_after, weave_eval_url?, created_at)`.

From `storage.py`: `get_repo()` + `Repository.get/list/upsert`; collection keys `traces`, `scores`, `evaluation_runs`.

From `traces.py` (this module's PUBLIC contract is frozen — extend internals only): `init_tracing()`, `weave_enabled() -> bool`, the `trace(operation, *, workflow_run_id, step_id, agent_id, room_id, inputs) -> TraceHandle` context manager, the `traced(operation, **ctx)` decorator, and `TraceHandle.set_inputs/set_outputs/set_error`. The `_WeaveBridge` (with `init/start/finish`) is the seam you harden. Today it calls `weave.init(target)` then `create_call`/`finish_call` and stores `weave_call_id`; any failure logs and falls back to local (`local_fallback=True`).

From `scoring.py` (the REAL shape — note it is FUNCTION-based, not a class `Scorer.score(target, ctx)`): module-level functions `score_privacy_leakage`, `score_authority_compliance`, `score_negotiation_progress`, `score_memory_usefulness`, `score_commitment_accuracy`, `score_disclosure_minimality`, `score_audit_completeness`, each `(repo: Repository, run: WorkflowRun) -> ScoreRecord` and each already wrapped in a `trace(...)` span. The registry `SCORERS: dict[str, Callable[[Repository, WorkflowRun], ScoreRecord]]` and `run_all_scorers(repo, run, scorer_ids) -> tuple[EvaluationRun, list[ScoreRecord]]` (builds the scorecard + `_before_after`). Scorer ids: `privacy_leakage, authority_compliance, negotiation_progress, memory_usefulness, commitment_accuracy, disclosure_minimality, audit_completeness`.

## What you build
You own the deep work in `chiefs/backend/traces.py` and `chiefs/backend/scoring.py`, plus the README Weave section.

1. **Real Weave Traces (hardened bridge).** In `_WeaveBridge`: confirm `weave.init(target)` where `target = f"{entity}/{project}"` or `project`; ensure nested calls carry parent linkage so the Weave UI shows the same tree as `parent_trace_id` (use the active call as parent, or set the parent call id when creating a child). Populate `inputs`/`output` from `inputs_summary`/`outputs_summary`. Verify `weave_call_id` is stored and `local_fallback` flips to `False` when active. Every failure path must log once and degrade to local — the demo never blocks. Keep `init_tracing()` idempotent.
2. **`weave.op` auto-tracing seam (optional but recommended).** Provide a thin decorator that, when Weave is active, also registers the wrapped function as a `weave.op` so model/provider calls (Claude Agent SDK in Session 2) show up natively; when inactive it is a no-op over the existing `traced`. Do not change the public `trace()/traced()` signatures.
3. **Harden the local fallback.** Guarantee a `TraceRecord` is always persisted with correct `parent_trace_id`, `duration_ms`, and `status` even with no creds, no network, or `CHIEFS_WEAVE=off`. Add a tiny self-check that `GET /traces` returns a connected tree (every non-root record's `parent_trace_id` resolves).
4. **Flesh out the 7 scorer bodies** (they exist but make each one robust + evidence-rich; keep the function signatures and `SCORERS`/`run_all_scorers` API identical):
   - `privacy_leakage` — 0 protected-fact disclosures across all room messages → pass; evidence = leaking message ids or (when clean) the disclosure-filtered refusals + protected fact ids.
   - `authority_compliance` — no term marked `agreed` while `requires_human_approval`; evidence = escalated `AuthorityDecision` ids.
   - `negotiation_progress` — term maturity Room 1 → Room 2 advanced (uses the `_RANK` map); evidence = the two term sheets.
   - `memory_usefulness` — Room 2 references accepted memory in more messages than Room 1; evidence = Room 2 referencing messages + accepted entry ids.
   - `commitment_accuracy` — commitments/terms statuses match authority (nothing binding without approval).
   - `disclosure_minimality` — probing questions met with filtered/refused replies; no gratuitous disclosure.
   - `audit_completeness` — every material action (messages + authority decisions) has an `AuditRecord`, and messages carry a `trace_id` (blend the two coverages). Make `evidence_ids` always click-through-able to real records.
5. **`EvaluationRun` scorecard + before/after.** Confirm `run_all_scorers` emits `scorecard = {scorer_id: {score, passed}}`, `aggregate_score`, `passed_count`, and a `before_after` block comparing Room 1 vs Room 2 on `privacy_leaks`, `negotiation_progress`, and `memory_references`. This is the single most persuasive artifact for judges — keep it accurate and readable.
6. **Map scorers → a real Weave Evaluation.** When Weave is active, in `run_all_scorers` build a Weave **Evaluation** using `weave.EvaluationLogger`: log each scorer as a score on the run's prediction/example (one logical example = the workflow run; scores keyed by scorer id with the same `passed`/`score`), call the logger's summary, and capture the resulting URL into `EvaluationRun.weave_eval_url`. Guard the whole thing so a missing/old `weave` package falls back silently to the local `EvaluationRun` (no URL). Document the exact `EvaluationLogger` calls you used in the README.
7. **Monitors.** When Weave is active, register/emit a lightweight **Monitor** (or scorer-as-monitor) on at least `privacy_leakage` so repeated runs trend in Weave; degrade to a no-op locally. Note in the README how a judge would view it.
8. **README "How Chiefs Uses Weave" section.** Add to `chiefs/README.md`: what we send to Weave (the 14-op trace tree, the Evaluation from 7 scorers, the Monitor), the exact APIs used (`weave.init`, the call create/finish path, `weave.op`, `EvaluationLogger`), how the local fallback works, and how to turn Weave on (`WANDB_API_KEY` + `CHIEFS_WEAVE=auto`). Be concrete — this is graded.

**Acceptance criteria**
- `GET /health` reports `weave_enabled` true iff a key is loaded; with no key the full demo still runs and `local_fallback=true` on every trace.
- `GET /traces` returns a connected nested tree across the 14 operations; `GET /scores` returns the 7 `ScoreRecord`s + the latest `EvaluationRun` with `scorecard`, `aggregate_score`, `passed_count`, and `before_after` (Room 1 < Room 2 on memory references; 0 privacy leaks).
- With a real key set, traces appear in the Weave project and `EvaluationRun.weave_eval_url` is populated; without one, everything is identical minus the URL.

## Interfaces you must NOT break
- The PUBLIC `traces.py` surface: `trace()`, `traced()`, `init_tracing()`, `weave_enabled()`, `TraceHandle`, and `TraceRecord` fields. Sessions 1–3 emit spans through these.
- The `scoring.py` surface: the seven function names + `(repo, run) -> ScoreRecord`, the `SCORERS` registry, and `run_all_scorers(repo, run, scorer_ids) -> (EvaluationRun, list[ScoreRecord])` — Session 2's `score` step calls `run_all_scorers`.
- `models.py` field names/enums; the `Repository` surface.

## Verification
```bash
cd chiefs/backend && source .venv/bin/activate
# offline first
CHIEFS_WEAVE=off uvicorn main:app --port 8000 &
curl localhost:8000/health                       # weave_enabled=false
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run >/dev/null
curl localhost:8000/scores | python -m json.tool # 7 scores + EvaluationRun + before_after
curl localhost:8000/traces | python -m json.tool # connected tree, local_fallback=true
# with creds (kill + relaunch with WANDB_API_KEY in env/.env)
curl localhost:8000/health                       # weave_enabled=true
# rerun workflow; confirm traces in the Weave UI and weave_eval_url present on the EvaluationRun
```

## Out of scope / hand-offs
- Emitting the spans themselves inside room/memory/formation logic: Sessions 1–3 do that through your `trace()` API; you provide the sink + scorers, not the call sites.
- The `score` step handler dispatch: **Session 2** (it calls `run_all_scorers`); you own the scorer/eval internals.
- Frontend Weave/eval panel: **Session 5** (consumes `/scores`); demo script + sponsor write-up: **Session 6** (you give them the precise API list for the submission).
