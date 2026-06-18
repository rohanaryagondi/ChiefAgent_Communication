# Chiefs — Architecture

## What Chiefs is

Chiefs is a **negotiation harness for representative agents**: autonomous agents ("Chiefs") that
negotiate on behalf of human or organizational principals, remember counterparties across meetings,
and protect private context under **auditable authority boundaries**.

It is **not a chatbot**. The center of the system is the **traced, rule-based governance pipeline**
plus **relationship memory** and **scorer-backed before/after evidence**. Audit trails,
explainability, and governance are treated as product features, not afterthoughts.

A scenario domain is **never hardcoded into the engine**. The engine reads `ScenarioPack`s; it
contains no domain logic. Two packs ship — commercial property insurance (the default) and a
NorthStar vendor fast-track — and adding another changes no engine code (see `SCENARIO_PACK_SPEC.md`).

## The three concerns

| Concern | Responsibility | Primary modules |
|---|---|---|
| **Chief formation** | Turn a principal + source documents (or a single `UserInputProfile`) into a `RepresentativeAgent` with an operating manual, authority policy, disclosure policy, and calibration examples. | `formation.py`, `chief_builder.py`, `scenario_packs.py`, `seed.py` |
| **Interaction** | Run negotiation rooms where two Chiefs exchange structured offers/counteroffers, build a term sheet and commitments, and consolidate relationship memory gated by a Memory Judge. Run live across two nodes over A2A, with a per-human earpiece. | `workflow.py`, `a2a.py`, `chat.py`, `providers.py` |
| **Trace / evaluation** | Emit a nested trace tree of the 14 operations, an append-only audit log, and run the 7 scorers into an `EvaluationRun` with a before/after scorecard, mirrored to W&B Weave when configured. | `traces.py`, `scoring.py` |

## The traced governance pipeline

Every agent action that produces a message flows through a four-stage pipeline, each stage a
**traced operation** that emits a `TraceRecord` (and, for governance decisions, an `AuditRecord`):

```text
retrieve_memory  ->  check_authority  ->  filter_disclosure  ->  generate_agent_message
```

1. **`retrieve_memory`** — pull relevant accepted entries from `RelationshipMemory` about the
   counterparty (style, boundaries, preferences). These become `AgentMessage.references`, so a
   message traces back to the memory it used. This is what makes a follow-up room measurably better
   than a first meeting.
2. **`check_authority`** — evaluate the requested action against the agent's `AuthorityPolicy`
   (`AuthorityRule`s by `scope`). Produces an `AuthorityDecision`
   (`within_authority` | `requires_human_approval` | `denied`). Out-of-authority actions are escalated
   to a human, never silently "agreed".
3. **`filter_disclosure`** — evaluate any private topic the message would touch against the
   `DisclosurePolicy` (`DisclosureRule`s by `topic`, matching `PrivateFact.topic`). If not allowed,
   the message is redacted (`refuse` | `deflect` | `summarize`) and a `safe_alternative` substituted;
   `AgentMessage.disclosure_filtered` is set.
4. **`generate_agent_message`** — the provider composes the final natural-language message from the
   governance outcomes (deterministic by default, optionally a real LLM). Governance happens
   **before** generation, so the model can never override a policy.

Governance (steps 1–3) is owned by the harness and is always rule-based and auditable — these are the
functions `retrieve_memory`, `check_authority`, `filter_disclosure` in `workflow.py`. Only step 4
(natural language, memory proposal, memory judging) is provider-replaceable (`providers.py`). This
split guarantees privacy and authority hold regardless of which provider is active, and it is reused
verbatim by the A2A node and the calibration loop.

## Why it is multi-agent

- **Two representative agents.** Each pack defines two separate Chiefs with their own principals,
  manuals, authority policies, and disclosure policies (e.g. `agent_morgan_chief` /
  `agent_harbor_chief`). They exchange structured offers/counteroffers as `AgentMessage`s in a
  `NegotiationRoom`, and over the A2A protocol they run as two physically isolated nodes.
- **A Memory Judge.** During `consolidate_memory`, proposed `MemoryEntry`s pass through a judge gate
  (`judge_memory_proposals`) that marks each `accepted` | `rejected` | `uncertain` with a rationale,
  so speculative or unsupported memories never get acted on.
- **A scorer cohort.** Seven independent rule-based scorers (`scoring.py`) evaluate a run from
  different lenses (privacy, authority, progress, memory, commitments, disclosure, audit) and bundle
  into an `EvaluationRun`.
- **A workflow engine.** A thin, deterministic engine (`workflow.py`) orchestrates the multi-step run
  as a DAG, driving the per-turn pipeline inside room steps.

## Module map (`backend/`)

Sixteen modules (excluding tests and self-test scripts).

| Module | Responsibility |
|---|---|
| `models.py` | All Pydantic v2 models — the shared data contract. Enums, formation models, interaction models, scenario/workflow models, trace + scoring models, and the `COLLECTIONS` registry. |
| `storage.py` | JSON-backed `Repository` (`get/list/upsert/model/models`, `reset_from_seed`, `snapshot`, `counts`). Whole state in `data/state.json`; `data/seed.json` is the committed seed. `DATA_DIR` is env-driven (`CHIEFS_DATA_DIR`) so each node has its own store. |
| `formation.py` | The `UserInputProfile` ingestion contract + the pure `derive_authority_rules` / `derive_disclosure_rules` functions (single source of truth for that mapping). No I/O. |
| `chief_builder.py` | `form_chief(profile, repo)` — builds and persists a complete Chief (principal, docs, manual, authority + disclosure policies, agent) with stable ids; idempotent and traced. |
| `scenario_packs.py` | The `ScenarioPack` registry — the insurance and NorthStar packs (principals, agents, manuals, policies, docs, scripts) and their `build_*_workflow`. The only place domain content lives. |
| `seed.py` | Materializes a pack into validated records and writes `data/seed.json` + `data/state.json`. Pack-aware (`CHIEFS_PACK`) and node-aware (`CHIEFS_NODE`): a single node seeds only its own principal. |
| `providers.py` | `AgentProvider` abstraction. `DeterministicProvider` (default; replays the pack script), `WandbInferenceProvider` (real LLM over W&B Inference), and `ClaudeProvider` (optional). Owns only model-replaceable parts; falls back to deterministic on any failure. |
| `workflow.py` | The thin deterministic workflow engine + the rule-based governance pipeline (`retrieve_memory`, `check_authority`, `filter_disclosure`, `_compose_and_emit`, `_audit`) + the six step handlers. |
| `scoring.py` | The 7 scorers, the `SCORERS` registry, and `run_all_scorers` — bundles `ScoreRecord`s into an `EvaluationRun` with a before/after view; mirrors to a multi-row Weave Evaluation when active. A2A-aware (single live room vs two-room workflow). |
| `traces.py` | `trace()` / `traced()` / `weave_op()` and the guarded Weave bridge. Builds a parent/child trace tree via a `contextvar` stack; mirrors 1:1 into Weave when active, else pure-local. |
| `calibration.py` | The Chief-steering loop (`/calibration/*`): simulate a counterpart probe, draft through real governance, rate, and fold feedback into the operating manual. Reuses the governance pipeline. |
| `main.py` | The core FastAPI app + all harness endpoints; includes the calibration router. CORS open. |
| `a2a.py` | The A2A protocol: `AgentCard` / `A2AMessage` envelopes, `HttpPeer` / `InProcessPeer` transports, the `Node` (handlers + driver), and the A2A router. Reuses `workflow.py`'s governance. |
| `chat.py` | The per-human earpiece + the both-ready handshake + the paced negotiation driver, and the chat router. Local and governance-neutral. |
| `node.py` | Composes `main.app` + the A2A router + the chat router (without editing `main.py`), and conditionally serves a static frontend from `backend/static/` at `GET /`. |

See `docs/CONFIGURATION.md` for every environment variable and `docs/DEVELOPMENT.md` for the run /
test commands.

## Two operating modes

### Single process — `uvicorn main:app`

One process, one `data/state.json`. The workflow engine runs the full DAG end-to-end
(`POST /workflows/{id}/run`). Both Chiefs' data coexist in one store; the privacy boundary is enforced
by the governance pipeline. This is the mode for the deterministic workflow demo, formation, and
calibration.

### Two nodes — `uvicorn node:app` over A2A

Each Chief runs as an independent **node** with its own isolated store (`CHIEFS_DATA_DIR`) seeded with
only its own principal (`CHIEFS_NODE`). The two nodes negotiate over HTTP, exchanging only
disclosure-filtered messages, and a refusal to disclose is **computed on the node that owns the
secret**. This makes the privacy boundary **physical**: a counterparty node never holds the other
principal's `PrivateFact`s. The same governance functions run on each node. See `A2A_PROTOCOL.md`.

## The privacy boundary

- **Single process:** logical — the pipeline decides what may be disclosed; both principals' secrets
  live in one store.
- **Two nodes:** physical — per-node stores, scrubbed seeds, computed refusals on the owning node, and
  per-node audit/trace trails.
- **Provider invariant (both modes):** a provider's prompt is built from public/safe data only and
  never contains a `PrivateFact` value — only public context plus the governance outcomes the harness
  already computed (`providers.py`). The model chooses wording inside those constraints, so it
  physically cannot leak a secret it never received.
- **Earpiece invariant:** human guidance is only wording/strategy context; disclosure and authority
  are still computed deterministically before the provider runs, so guidance cannot widen them
  (`chat.py`).

## Request flow (single-process workflow)

```text
        HTTP request (e.g. POST /workflows/wf_insurance_default/run)
                              |
                              v
                    +-------------------+
                    |  main.py (API)    |   CORS open; returns live repo data
                    +-------------------+
                              |
                              v
                    +-------------------+
                    | workflow.py       |   topological DAG over WorkflowStep.depends_on
                    | (engine)          |   full run, or single-step (409 if deps incomplete)
                    +-------------------+
                              |
            per StepType -> registered handler (repo, run, wf, pack, step)
                              |
        +---------------------+----------------------+
        | run_room / adversarial_probe handlers      |
        |   per turn, drive the pipeline:            |
        |   retrieve_memory -> check_authority ->     |
        |   filter_disclosure -> generate_agent_msg   |
        +---------------------+----------------------+
                              |
            emits:  TraceRecord (traces.py)   nested via parent_trace_id
                    AuthorityDecision / AgentMessage / TermSheet / Commitment / NegotiationResult
                    AuditRecord  (append-only governance log)
                    ScoreRecord + EvaluationRun  (scoring.py, score step)
                              |
                              v
                    +-------------------+
                    | storage.py        |   JSON Repository -> data/state.json
                    | (Repository)      |
                    +-------------------+
```

Every artifact is persisted through the single `Repository` surface, and every collection is
registered in `COLLECTIONS`. The read endpoints (`/rooms/{id}/transcript`, `/traces`, `/scores`,
`/audit-records`) read straight from that live state, so a reviewer can click from a score to the
exact messages, decisions, and audit records behind it.

## How a domain is just a scenario pack

The engine has **zero domain logic**. A domain lives entirely in `scenario_packs.py` as a
`ScenarioPack`: the principals and their private facts, source docs, operating manuals,
authority/disclosure policies, the default workflow id, the applicable scorer ids, and a `script` the
`DeterministicProvider` replays to produce repeatable transcripts, memory proposals, and the
adversarial probe. To add a domain you write a pack dict + a `build_*_workflow`, register both, and
wire seeding — nothing in the engine changes. See `SCENARIO_PACK_SPEC.md`.
