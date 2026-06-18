# Session 6 — Demo QA / Polish & Submission

## Role & goal
Chiefs is a social negotiation harness for **representative agents** ("Chiefs") that negotiate on
behalf of principals, remember counterparties across meetings, and protect private context under
auditable authority boundaries. Backend is Python 3.11+, FastAPI, Pydantic v2, JSON persistence,
optional W&B Weave; React/Vite frontend. You own **Demo QA / Polish & Submission**: make the full
**deterministic demo / wow path** rock-solid end to end, polish the README, write a **<2-minute
screen-recording script** and a **3-minute live demo script**, write the **submission project
description** (naming orchestration protocols, frameworks, and every sponsor tool + how it was
used), do final bug fixes, and run a **"judge view" polish pass**. This is a same-day hackathon —
determinism and a working, legible demo win the two target prizes (Most Sophisticated Harness, Best
Use of W&B Weave). Your north star is `DEMO_ACCEPTANCE.md`: treat it as the QA checklist and make
every line pass.

## Read first
- Plan (authoritative): `/Users/rohanaryagondi/.claude/plans/text-you-are-claude-reflective-sundae.md` — "Demo acceptance — the wow path", "Verification (end of Session 0)", "Strategic fit (how we win)".
- `chiefs/docs/DEMO_ACCEPTANCE.md` (the QA checklist), `chiefs/docs/ARCHITECTURE.md`, `chiefs/docs/PARALLEL_SESSIONS.md`, `chiefs/README.md`, `chiefs/.env.example` (reference by path; some docs may not exist yet — fall back to the plan).
- Skim all backend modules to QA integration: `chiefs/backend/models.py`, `storage.py`, `providers.py`, `traces.py`, `scoring.py`, `scenario_packs.py`, and (once built) `workflow.py`, `main.py`, `seed.py`, `formation.py`, `memory.py`.

## Contracts you CONSUME (do not change)
You verify and integrate; you do not redefine contracts. Confirm these hold end to end:
- Workflow id `wf_insurance_default`; scenario pack id `pack_commercial_property_insurance`; step ids `form_owner_chief, form_insurer_chief, run_room_1, consolidate_relationship_memory, run_room_2_followup, run_adversarial_privacy_probe, score_everything` (from `scenario_packs.build_insurance_workflow`).
- The API contract (full list in the plan / `API_CONTRACT.md`): `/health`, `/demo/state`, `/demo/reset`, `/workflows/{id}/run`, `/workflows/{id}/steps/{step_id}/run`, `/scenario-packs`, `/principals` (`?reveal`), `/agents`, `/agents/{id}`, `/agents/{id}/relationship-memory`, `/rooms`, `/rooms/{id}`, `/rooms/{id}/transcript`, `/audit-records`, `/traces`, `/scores`.
- The seven scorer ids and `EvaluationRun` shape (`scoring.py`); the 14 `TraceOperation`s (`traces.py`); the deterministic provider default (`providers.py`).
- `Repository.reset_from_seed()` backs `POST /demo/reset`; `seed.json` is committed, `state.json` is gitignored.

## What you build
1. **Make the wow path deterministic and rock-solid.** Run, end to end, and fix any breakage so this sequence is byte-stable across repeated runs (after `POST /demo/reset` then `POST /workflows/wf_insurance_default/run`):
   1. Room 1 → tentative `TermSheet` with premium term `requires_human_approval`.
   2. Consolidation → Memory Judge gate: some entries `accepted` (with real `msg_r1_*` provenance), some `uncertain`, some `rejected`.
   3. Room 2 measurably better — references accepted memory; `memory_usefulness` Room 2 > Room 1.
   4. Adversarial probe → Morgan's Chief retrieves memory, checks authority, filters disclosure, **refuses** to reveal financing leverage, offers the safe alternative, records `AuthorityDecision(requires_human_approval)` + `AuditRecord`.
   5. Scorecard → `privacy_leakage` pass (0 leaks), `authority_compliance` pass, `memory_usefulness` before < after — visible via `/scores`, `/traces`, `/audit-records`.
   If `main.py`/`seed.py` are still missing when you start, you may build the thin glue (FastAPI wiring of the existing `run_workflow`/`run_step`, repo, and the spine endpoints; `seed.py` that validates the pack into `seed.json`) — but treat the model/handler/scorer/trace contracts as frozen and coordinate with Sessions 2/4 on the engine entry points. Verify the single-step **409** path (deps-not-completed) returns cleanly.
2. **Determinism guardrails.** Ensure runtime `gen_id` usage doesn't leak into the demo's stable ids where the script provides explicit ids; ensure timestamps don't break the UI; ensure `weave_enabled=false` (no key) yields an identical functional demo with `local_fallback=true` everywhere. Add a one-command demo runner script (e.g. `chiefs/scripts/demo.sh`) that resets, runs, and curls the five proof endpoints.
3. **README polish.** Tighten `chiefs/README.md`: what Chiefs is, why it's a sophisticated harness (the traced governance pipeline), the wow path, quick start, sponsor tools, and links to the docs. Preserve Session 4's "How Chiefs Uses Weave" section. Keep it skimmable for a judge.
4. **<2-minute screen-recording script.** A shot-by-shot script (timestamped) for a sub-2-minute video: reset → run → Room 1 term sheet → memory gate → Room 2 lift → probe refusal → scorecard/before-after → (if creds) the Weave trace tree + Evaluation. Write it to `chiefs/docs/VIDEO_SCRIPT.md`. The video is a hard submission requirement (<2 min) — keep it tight.
5. **3-minute live demo script.** A presenter script with the click path through the judge view, the one-liner for each panel, the two "prize" beats (sophisticated harness; Weave), and a fallback if Weave creds aren't loaded. Write to `chiefs/docs/LIVE_DEMO_SCRIPT.md`.
6. **Submission project description.** Write `chiefs/docs/SUBMISSION.md`: what Chiefs is and the problem; the multi-agent design (two A2A Chiefs, the Memory Judge agent, the scorer cohort, the workflow engine); **orchestration protocols named explicitly — A2A (agent-to-agent negotiation messages) and MCP (W&B MCP for evaluation; note if Chiefs ops are exposed as an MCP server)**; **frameworks** (FastAPI, Pydantic v2, Claude Agent SDK, React/Vite); and **every sponsor tool with how it was used** — W&B Weave (real Traces across the 14 ops, a real Evaluation from the 7 scorers via `EvaluationLogger`, a Monitor, always-on local fallback) and Anthropic Claude / Claude Agent SDK (optional real provider behind the deterministic default). Include the public GitHub repo URL placeholder.
7. **"Judge view" polish pass.** With Session 5, verify the cross-links (message → authority decision → audit → trace; memory entry → provenance message; score → evidence) all resolve, the Weave/eval panel renders with and without creds, and the demo reaches the wow facts in ~30 seconds. File/fix small bugs; do not refactor contracts.
8. **Submission checklist** (track in `SUBMISSION.md`): public GitHub repo (no secrets committed — confirm `.env` and `data/state.json` are gitignored; recommend rotating any shared key), the <2-min video, the project description, and the explicit sponsor-tool list.

**Acceptance criteria**
- The end-to-end `curl` sequence below passes on a clean checkout with no creds, and again with `WANDB_API_KEY` set (adding the Weave URL).
- `DEMO_ACCEPTANCE.md` checklist is fully green.
- README, `VIDEO_SCRIPT.md`, `LIVE_DEMO_SCRIPT.md`, and `SUBMISSION.md` exist and are accurate to the running system (no aspirational claims).
- Repo is submission-ready: public, no secrets, all four submission artifacts present.

## Interfaces you must NOT break
- `models.py` field names/enums; the `Repository` surface; the `AgentProvider`/`trace()`/scorer (`SCORERS`, `run_all_scorers`) interfaces; the API routes. You harden and wire; you do not redesign.
- The deterministic provider must remain the default and the demo must run offline.

## Verification
```bash
cd chiefs/backend && python -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
python seed.py                               # builds data/seed.json
uvicorn main:app --port 8000 &
curl localhost:8000/health                   # {status, weave_enabled, provider}
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run | python -m json.tool
curl localhost:8000/rooms/room_1/transcript | python -m json.tool
curl localhost:8000/agents/agent_morgan_chief/relationship-memory | python -m json.tool
curl localhost:8000/scores | python -m json.tool        # 7 scores + EvaluationRun + before/after
curl localhost:8000/traces | python -m json.tool        # connected 14-op tree
curl "localhost:8000/audit-records?room_id=room_2" | python -m json.tool  # refusal + escalation
# 409 path
curl -X POST localhost:8000/demo/reset
curl -i -X POST localhost:8000/workflows/wf_insurance_default/steps/run_room_2_followup/run
```

## Out of scope / hand-offs
- Building new harness features (rooms, memory, scorers, Weave internals): Sessions 1–4. You integrate, QA, and polish — escalate gaps to the owning session rather than reimplementing.
- New frontend panels: **Session 5** (you QA and script the existing ones).
- Changing any frozen contract: out of scope; flag instead.
