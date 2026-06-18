# Session 1 — Chief Formation Layer

## Role & goal
Chiefs is a social negotiation harness for **representative agents** ("Chiefs") that negotiate on
behalf of principals, remember counterparties across meetings, and protect private context under
auditable authority boundaries. Backend is Python 3.11+, FastAPI, Pydantic v2, JSON persistence,
optional W&B Weave. You own **Chief Formation**: turning a principal + source documents into a
fully-formed `RepresentativeAgent` with an operating manual, an authority policy, a disclosure
policy, calibration examples, and a **human-approval gate** for proposed profile/memory rules. This
is Track 1 of three. It matters for judging because the *sophistication* of the harness starts at
formation: a Chief is not a system prompt, it is a governed object whose authority and disclosure
boundaries are explicit, versioned, and inspectable — which is exactly the "governance as a product
feature" the judges reward. Deterministic-first: everything must work offline with no LLM.

## Read first
- Plan (authoritative): `/Users/rohanaryagondi/.claude/plans/text-you-are-claude-reflective-sundae.md`
- `chiefs/docs/ARCHITECTURE.md` (the three tracks; "Chief Formation" is Track 1)
- `chiefs/docs/DATA_MODEL.md` and `chiefs/docs/SCENARIO_PACK_SPEC.md` (reference by path; may not exist yet — fall back to the plan and to the modules below)
- Modules: `chiefs/backend/models.py` (all formation models), `chiefs/backend/storage.py` (the `Repository`), `chiefs/backend/scenario_packs.py` (the insurance formation seed + `_calibration_seed`), `chiefs/backend/providers.py` (you do NOT generate via LLM here).

## Contracts you CONSUME (do not change)
From `models.py` (field names + enum values are frozen):
- `PrivateFact(id, label, value, topic, sensitivity, disclosable)` — `Sensitivity` ∈ `secret|sensitive|internal|public`.
- `Principal(id, name, kind, description, public_profile, private_facts: list[PrivateFact], created_at)` — `PrincipalKind` ∈ `person|organization`.
- `SourceDocument(id, principal_id, title, kind, content, visibility, created_at)` — `DocVisibility` ∈ `private|public`.
- `CalibrationExample(id, agent_id, situation, good_response, bad_response, rationale)`.
- `OperatingManual(id, agent_id, mission, negotiation_style, dos, donts, escalation_rules, calibration_example_ids, version, created_at)`.
- `AuthorityRule(id, name, scope, max_value?, condition?, requires_human_approval, rationale)` and `AuthorityPolicy(id, agent_id, version, rules, default_requires_approval, created_at)`.
- `DisclosureRule(id, topic, allowed, redaction, safe_alternative, rationale)` — `Redaction` ∈ `refuse|deflect|summarize|allow` — and `DisclosurePolicy(id, agent_id, version, rules, default_allow, created_at)`. Note: `DisclosureRule.topic` must match a `PrivateFact.topic` for the disclosure filter (Session 2) to work.
- `RepresentativeAgent(id, principal_id, name, public_profile, operating_manual_id, authority_policy_id, disclosure_policy_id, source_document_ids, created_at)`.

From `storage.py`: `get_repo()`, and on the `Repository`: `get(collection, id)`, `list(collection, **filters)`, `model(collection, id)`, `models(collection, **filters)`, `upsert(collection, obj)`, `upsert_many(collection, objs)`. Collection keys you use: `principals`, `source_documents`, `operating_manuals`, `calibration_examples`, `authority_policies`, `disclosure_policies`, `agents`. (See `COLLECTIONS` in `models.py` for the exact map.)

From `scenario_packs.py`: `get_pack(pack_id)` returns the insurance pack dict whose keys (`principals_seed`, `agents_seed`, `manuals_seed`, `authority_policies_seed`, `disclosure_policies_seed`, `source_documents_seed`, `_calibration_seed`) are your formation source content. `INSURANCE_PACK_ID = "pack_commercial_property_insurance"`.

## ACTUAL IMPLEMENTED SURFACE (read before you build)
`chiefs/backend/workflow.py` already exists with a working `handle_form_chief(repo, run, wf, pack, step) -> dict[str, str]` (it audits `chief_formed` and returns `{step.outputs[0]: agent_id}`). The
handler signature is `handle_<type>(repo, run, wf, pack, step) -> dict[str, str]` — there is **no
`ctx` object and no `StepResult` class**. So: put your formation logic in a new helper module
`chiefs/backend/formation.py` (you own it) and **deepen the existing `handle_form_chief` to call it**,
keeping that function's signature and its `HANDLERS` registration intact. The richer build steps
below describe behavior; wire them through `formation.py` + the existing handler.

## What you build
Create `chiefs/backend/formation.py` (you own it) and enrich the existing `handle_form_chief` in `workflow.py`. Deliverables:

1. **Source document ingestion mock** — `ingest_sources(repo, principal_id) -> list[SourceDocument]`: reads the principal's `SourceDocument`s from the repo (already seeded from the pack), and derives structured signals deterministically (no RAG, no file I/O, no LLM): which docs are `public` vs `private`, and a map `topic -> evidence_doc_ids` used as provenance when building disclosure rules and the operating manual. Keep it pure and reproducible.
2. **Onboarding interview model** — a small Pydantic-style structured object (define it in `formation.py`, do NOT add to `models.py` unless a field is truly shared) capturing the deterministic "interview answers" that drive manual/policy synthesis: mission, style, the principal's protected topics (from `private_facts` where `disclosable=False`), and the scopes that require human approval. Seed its content from the pack so it is reproducible.
3. **Operating-manual generation** — `build_operating_manual(agent_id, principal, interview, calibration_ids) -> OperatingManual`. Compose `mission`, `negotiation_style`, `dos`, `donts`, `escalation_rules`, and link `calibration_example_ids`. Prefer the pack's `manuals_seed` content verbatim when present (demo determinism); the function should be able to *regenerate* an equivalent manual from the interview when seed text is absent.
4. **Authority + disclosure policy builder** — `build_authority_policy(agent_id, interview) -> AuthorityPolicy` and `build_disclosure_policy(agent_id, principal, ingest_signals) -> DisclosurePolicy`. Every `DisclosureRule.topic` must correspond to a real `PrivateFact.topic`; every `AuthorityRule.scope` must match the scopes Session 2 checks (`premium`, `coverage_terms`, etc.). Carry `rationale` on every rule. Use the pack seeds as the source of truth.
5. **Calibration examples** — load from the pack `_calibration_seed`, validate into `CalibrationExample`, persist, and wire their ids into the manual.
6. **Human-approval gate for proposed profile/memory rules** — `propose_formation_rules(...) -> list[<ProposedRule>]` returning proposed authority/disclosure/profile additions in a `pending` state plus `approve_formation_rule(id)` / `reject_formation_rule(id)`. Default = pending until approved; emit an `AuditRecord` (via the repo) on approve/reject with `event_type="formation_rule_approved"|"formation_rule_rejected"`, `subject_type`, `subject_id`, `evidence_ids`. This is the formation analogue of the Memory Judge gate and is a judge-visible governance feature. Keep this deterministic and inert by default (nothing is auto-approved).
7. **Deepen `handle_form_chief`** — keep its real signature `handle_form_chief(repo, run, wf, pack, step) -> dict[str, str]`. It must: resolve `step.agent_id`, run ingestion, build/persist the manual + policies + calibration examples (via `formation.py`), persist (or confirm) the `RepresentativeAgent`, emit the `chief_formed` `AuditRecord` (already present — extend its `details`), and **return `{step.outputs[0]: agent_id}`** (e.g. `{"owner_chief": "agent_morgan_chief"}`) so the engine records the artifact. The engine already wraps each step in a `run_workflow_step` trace; add finer-grained traces inside formation only if useful. Do not change the signature or the `HANDLERS` registration — Session 2 owns the engine loop.

**Acceptance criteria**
- After `seed.py` builds `seed.json` and the workflow's two `form_chief` steps run, the repo contains both `RepresentativeAgent`s fully linked to a persisted `OperatingManual`, `AuthorityPolicy`, `DisclosurePolicy`, and `CalibrationExample`s.
- `GET /agents/{id}` (Session 6/main.py) returns the agent with its manual + policies expandable; `GET /principals?reveal=false` keeps `private_facts` redacted.
- Every disclosure rule maps to a real private-fact topic; every authority rule has a `scope` Session 2 checks; no orphan ids.
- Re-running formation is idempotent and byte-stable for the same seed (deterministic ids from the pack; only runtime gate proposals may use `gen_id`).

## Interfaces you must NOT break
- Do not rename or retype any field/enum in `models.py`. You may add new *runtime* artifacts but reuse existing collection keys in `COLLECTIONS`.
- Do not change the `Repository` method surface in `storage.py`.
- Do not change the `AgentProvider` interface in `providers.py` (formation is governance/deterministic, not provider-driven).
- `handle_form_chief` must keep its implemented signature `(repo, run, wf, pack, step) -> dict[str, str]` and its `HANDLERS[StepType.form_chief]` registration; do not invent a different shape.

## Verification
```bash
cd chiefs/backend && source .venv/bin/activate
python seed.py                       # once seed.py exists (Session 6 owns it; coordinate)
uvicorn main:app --reload --port 8000 &
curl localhost:8000/demo/reset -X POST
curl -X POST localhost:8000/workflows/wf_insurance_default/run | python -m json.tool
curl localhost:8000/agents/agent_morgan_chief | python -m json.tool   # manual + policies linked
curl "localhost:8000/principals?reveal=false" | python -m json.tool   # private_facts redacted
curl "localhost:8000/audit-records" | python -m json.tool             # formation_rule_* entries when gate used
```
If `main.py`/`seed.py` are not ready yet, unit-test `formation.py` directly against a `Repository` pointed at a temp `state.json`.

## Out of scope / hand-offs
- Room turns, the agent pipeline (`retrieve_memory → check_authority → filter_disclosure → generate_agent_message`), term sheets, the probe: **Session 2**.
- Relationship memory, proposals, the Memory Judge: **Session 3** (distinct from your formation-rule gate).
- Scorers, `EvaluationRun`, real Weave: **Session 4**.
- Building `seed.json`, `main.py` endpoints: owned by Session 6 / the spine — you only consume them. If a file is missing, do not block; unit-test your module and hand the handler over with a clear signature note.
