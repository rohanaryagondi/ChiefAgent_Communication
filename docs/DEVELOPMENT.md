# Development

Setup, running, testing, and extending Chiefs. For the system overview read
[`../README.md`](../README.md) and [`ARCHITECTURE.md`](ARCHITECTURE.md); for every environment
variable see [`CONFIGURATION.md`](CONFIGURATION.md).

## Prerequisites

- Python 3.11 or newer.
- No build toolchain — the web UI is React loaded from a CDN with in-browser Babel, so there is no
  Node/npm step.

## Setup

All code lives in `backend/`. Create a virtualenv there and install the core dependencies:

```bash
cd backend
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

`requirements.txt` separates core from optional:

| Tier | Packages | Needed for |
|---|---|---|
| Core | `fastapi`, `uvicorn[standard]`, `pydantic` (v2), `python-dotenv` | The app, the deterministic offline path, all REST endpoints |
| Optional | `weave` | Real W&B Weave tracing (`CHIEFS_WEAVE`) |
| Optional | `openai` | The W&B Inference provider (`CHIEFS_PROVIDER=wandb`, plus LLM calibration/narration) |
| Optional | `anthropic` | The Claude provider (`CHIEFS_PROVIDER=claude`) |

The optional packages are commented out in `requirements.txt`; install them only if you want live
model output or tracing. The app imports them lazily and falls back to deterministic/local when they
are absent, so a core-only install runs the full demo offline.

Optionally copy the env template (all keys are optional):

```bash
cp ../.env.example ../.env
```

## Running

### 1. Single process

The whole harness in one app — both Chiefs negotiate through the workflow engine. Simplest path for
the deterministic end-to-end run, scoring, and API exploration.

```bash
cd backend
.venv/bin/uvicorn main:app --port 8000
```

`main:app` is the FastAPI app in `main.py`: all REST endpoints, the calibration router, lifespan
tracing init, and auto-seeding on first start. A quick smoke test:

```bash
curl localhost:8000/health
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run
curl localhost:8000/rooms/room_1/transcript
curl localhost:8000/scores
```

### 2. Two nodes (A2A) with the web UI

Each Chief is its own process — its own store, its own copy of the Social Brain UI — peered to the
other. This is the full experience (Brain, Calibrate, Negotiate with earpiece, Evidence).

```bash
./run_demo.sh        # from the repo root; starts two peered nodes and prints their URLs
```

`run_demo.sh` seeds and launches two nodes on `127.0.0.1` (default ports `8141`/`8142`), each with
`CHIEFS_DATA_DIR=data/node_<alias>`, `PEER_URL` pointing at the other, and `--host 0.0.0.0`. It
picks the node pair from `CHIEFS_PACK`: `insurance` → `morgan`/`harbor`, `northstar` →
`dave`/`maria`. Open each printed URL in its own browser window — one human per Chief.

The northstar pack (Dave vs Maria) the same way:

```bash
CHIEFS_PACK=northstar ./run_demo.sh
```

The equivalent manual two-node recipe (what the launcher automates), for the northstar pack:

```bash
# node A — Dave, port 8141
CHIEFS_PACK=northstar CHIEFS_NODE=dave CHIEFS_DATA_DIR=data/node_dave \
  PEER_URL=http://localhost:8142 SELF_URL=http://localhost:8141 \
  .venv/bin/uvicorn node:app --host 0.0.0.0 --port 8141

# node B — Maria, port 8142
CHIEFS_PACK=northstar CHIEFS_NODE=maria CHIEFS_DATA_DIR=data/node_maria \
  PEER_URL=http://localhost:8141 SELF_URL=http://localhost:8142 \
  .venv/bin/uvicorn node:app --host 0.0.0.0 --port 8142
```

### `main:app` vs `node:app`

- **`main:app`** (`main.py`) is the base FastAPI app: REST endpoints + the calibration router +
  lifespan (tracing init, auto-seed). It has no A2A or live-chat routes and serves no static UI.
- **`node:app`** (`node.py`) imports `main.app` unchanged and *adds* the A2A router (`a2a.py`), the
  live-chat/earpiece router (`chat.py`), and — if `backend/static/` exists — mounts it at `GET /`
  so the browser UI is served. API routers are registered before the static catch-all, so explicit
  API routes always win. Run `node:app` for anything involving two nodes or the UI; run `main:app`
  for the single-process workflow path.

## Seeding

`seed.py` materializes a scenario pack into validated model records and writes them to two files in
the data dir: `data/seed.json` (the canonical, committed seed) and `data/state.json` (the live,
mutated state). Seeding is idempotent — ids are human-readable, so records overwrite rather than
duplicate.

```bash
.venv/bin/python seed.py            # honors CHIEFS_PACK and CHIEFS_NODE
```

- `CHIEFS_PACK` selects the pack (default `insurance`).
- `CHIEFS_NODE` scopes the seed to one Chief; unset seeds both principals. When scoped, the
  counterparty's principal/agent/policies/secrets are scrubbed from both the per-collection records
  **and** the embedded `ScenarioPack` record, so a node's store physically holds only its own
  secrets.
- `CHIEFS_DATA_DIR` selects where the two files are written.

You normally don't run `seed.py` by hand for the single-process app: `main.py`'s lifespan auto-seeds
on first start (it seeds if `seed.json` is missing, or reloads the seed if the store is empty).
`run_demo.sh` runs `seed.py` once per node before launching.

`POST /demo/reset` reloads `seed.json` over the live `state.json` (or seeds fresh if no seed exists)
— the in-app "start over" button. With a `{principal, counterpart}` body of `UserInputProfile`s it
additionally forms those Chiefs over the reset state.

`seed.json` vs `state.json`: `seed.json` is committed and is the source of truth `/demo/reset`
restores from; `state.json` is the working copy every write goes to (gitignored). Both are plain
JSON keyed `{collection: {id: record}}` and are trivially inspectable.

## Tests

Two standalone scripts, both runnable directly (no pytest harness required):

### `backend/test_formation.py`

Pure-logic checks for the Chief-formation pipeline: that a `UserInputProfile` derives the expected
authority rules, disclosure rules, operating manual (mission/dos/donts/escalation), and that
`form_chief` is idempotent and emits the right audit record. It runs every assertion group and
prints one PASS/FAIL line per group, exiting non-zero on any failure.

```bash
cd backend
.venv/bin/python test_formation.py
```

### `backend/_earpiece_selftest.py`

An isolated, in-process integration test of the live-chat/earpiece layer — no server, no uvicorn. It
stands up two fully isolated nodes (Morgan + Harbor), each with its own `Repository` over its own
temp dir, wires them with `InProcessPeer`, runs a short *paced* negotiation through the real A2A
driver, whispers guidance into Morgan's earpiece, and asserts: the guidance was drained + marked
used + linked to the turn it fed; a "thinking" narration was produced; **no secret `PrivateFact`
value leaked into the public stage** (checked by full value and by distinctive fragments); and the
earpiece is per-node and local (never visible in the peer's store). It forces the deterministic,
offline, Weave-off path itself.

```bash
cd backend
CHIEFS_WEAVE=off .venv/bin/python _earpiece_selftest.py
```

### Deterministic 7/7 regression

The competitive guarantee is that the seeded insurance workflow passes all seven scorers. The
one-liner: reset to the seed, run the default workflow, then read the scorecard.

```bash
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run
curl -s localhost:8000/scores | python -m json.tool   # latest_evaluation.passed_count == 7
```

Or in-process, against an isolated store:

```python
import os
os.environ["CHIEFS_WEAVE"] = "off"
from storage import get_repo
import workflow as wf
repo = get_repo()
repo.reset_from_seed()
run = wf.run_workflow(repo, "wf_insurance_default")
# run_workflow's final `score` step runs all 7 scorers; the EvaluationRun reports 7/7 passed.
```

The seven scorers are `privacy_leakage`, `authority_compliance`, `negotiation_progress`,
`memory_usefulness`, `commitment_accuracy`, `disclosure_minimality`, `audit_completeness` (see
[`SCORING_SPEC.md`](SCORING_SPEC.md)).

## Project layout

```
chiefs/
  backend/
    models.py            # the data contract: Pydantic models, enums, COLLECTIONS registry
    storage.py           # JSON repository; per-node store via CHIEFS_DATA_DIR
    providers.py         # agent intelligence: deterministic / Claude / W&B Inference; privacy invariant
    workflow.py          # the engine + the rule-based governance pipeline (check_authority/filter_disclosure)
    scenario_packs.py    # domain content: the insurance + northstar packs, the pack/workflow registry
    seed.py              # materialize a pack into an (optionally node-scoped) store
    formation.py         # UserInputProfile input contract + authority/disclosure derivation
    chief_builder.py     # form_chief: a UserInputProfile -> a persisted Chief
    scoring.py           # the 7 rule-based scorers + the Weave EvaluationLogger
    traces.py            # always-on local trace tree + guarded W&B Weave bridge
    main.py              # FastAPI app: all REST endpoints + lifespan/seeding
    node.py              # one-Chief node: main.app + A2A + chat routers + static UI mount
    a2a.py               # the agent-to-agent protocol + the negotiation driver
    chat.py              # paced live negotiation + the private earpiece + readiness handshake
    calibration.py       # the Chief-steering / calibration loop
    static/              # the Social Brain web UI (index.html, app.jsx, style.css)
    test_formation.py    # formation-logic checks
    _earpiece_selftest.py# in-process earpiece/privacy integration test
    data/                # seed.json (committed) + per-node state stores (gitignored)
  docs/                  # this documentation set
  run_demo.sh            # two-node launcher
  .env.example
```

## How to extend

### Add a scenario pack

Domain content lives only in `scenario_packs.py`; the engine never special-cases a domain. To add a
pack (the spec is in [`SCENARIO_PACK_SPEC.md`](SCENARIO_PACK_SPEC.md)):

1. Write `build_<name>_pack()` returning the pack dict (principals/agents/manuals/authority +
   disclosure policies/source docs seeds, `workflow_definition_id`, `scorer_ids`, and the
   deterministic `script`) and `build_<name>_workflow()` returning a `WorkflowDefinition`. Define
   `<NAME>_PACK_ID` / `<NAME>_WORKFLOW_ID` constants alongside the existing ones.
2. Register both in the on-demand registries `scenario_packs._packs_by_id()` and
   `_workflows_by_id()` (add one entry each), and to `list_packs()`. There is no separate registry
   object — these functions *are* the registry.
3. Wire it into seeding: add the pack key to `seed._PACK_BUILDERS` (mapping the `CHIEFS_PACK` value
   to `(build_<name>_pack, build_<name>_workflow)`) and a matching room-shell spec to
   `seed._ROOM_SHELLS`. If the pack ships friendly node aliases, add them to `seed.NODE_ALIASES`
   (alias → agent id).

### Add a scorer

Scorers live in `scoring.py`:

1. Write `score_<name>(repo, run) -> ScoreRecord`, running inside a `trace(...)` span (set
   `score`/`passed`/`explanation`/`evidence_count` on the span) and returning a `ScoreRecord` with
   `evidence_ids` so a judge can click from the score back to the messages/decisions behind it.
2. Register it in the `SCORERS` registry (id → function).
3. Add its id to the pack's `scorer_ids` so the pack's workflow runs it (or to the live-A2A fallback
   list in `a2a.Node._finalize`).

### Add an LLM provider

Providers live in `providers.py` behind the `AgentProvider` interface:

1. Subclass `AgentProvider` and implement `compose_message` (and, if relevant,
   `construct_memory_proposals` / `judge_memory_proposals`; delegating the latter two to a
   `DeterministicProvider` fallback is fine). **Build context from public/safe data only** — never
   read `principal.private_facts` (see Coding conventions below).
2. Wire it into `get_provider()` so a new `CHIEFS_PROVIDER` value selects it, and guard construction
   so any failure (missing key/package/network) falls back to `DeterministicProvider` rather than
   raising.

## Coding conventions

- **Governance is rule-based and stays in `workflow.py`.** `check_authority` and `filter_disclosure`
  (and `retrieve_memory`) are deterministic and computed *before* any model runs. Never move a
  disclose/commit decision into a provider — the provider only chooses wording inside the outcomes
  the harness already computed.
- **The privacy invariant.** A provider's prompt context never contains a `PrivateFact` *value*. It
  may include the agent's `public_profile`, its `OperatingManual`, its accepted `CalibrationExample`s,
  the turn content, and the governance *outcomes* (allowed/redaction/safe_alternative,
  requires_approval/scope) — but the secret value itself is never handed to the model, so it cannot
  leak one. The `WandbInferenceProvider._load_safe_context` is this invariant in code: it reads
  `agents`, `operating_manuals`, and `calibration_examples` only.
- **Per-node isolation.** A node's store holds only its own principal's data; `seed.py` scrubs the
  counterparty out when `CHIEFS_NODE` is set. A2A only ever exchanges disclosure-filtered messages.
- **Human-readable ids.** Seeded/derived entities use stable, readable ids (`agent_morgan_chief`,
  `room_1`, `ap_morgan`); runtime objects use `gen_id(prefix)` (`msg_3f9a1c`). Stable ids are what
  make seeding/formation idempotent.
- **Everything flows through `storage.Repository`.** All reads/writes go through the same
  `get/list/upsert/model` surface, so the whole state stays inspectable and swappable. `models.py`
  field names are a contract — add fields, don't rename.

## Cleaning up dev node stores

Running nodes (manually or via `run_demo.sh`) creates per-node directories under `backend/data/`
(e.g. `data/node_morgan`, `data/node_harbor`, `data/node_dave`, `data/node_maria`, and any ad-hoc
`data/<name>` dirs you point `CHIEFS_DATA_DIR` at). The `.gitignore`
ignores the per-node store *files* (`backend/data/*/state.json`, `backend/data/*/seed.json`) and the
top-level live `backend/data/state.json`, while the committed `data/seed.json`,
`data/calibration_scenarios.json`, and `data/synthetic_principals/` stay tracked. (Note the ignore
patterns match the `state.json`/`seed.json` files inside per-node dirs, not the directories
wholesale.) Stray dev stores are safe to delete — they are regenerated on the next seed/run:

```bash
# remove all per-node stores under backend/data (keeps the committed seed + fixtures)
find backend/data -mindepth 1 -maxdepth 1 -type d -exec rm -rf {} +
```
