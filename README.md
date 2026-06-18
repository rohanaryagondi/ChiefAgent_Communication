# Chiefs

**A social negotiation harness for representative agents.**

Chiefs is not a chatbot. It is a **harness**: the runtime, memory, verification, and governance
layer that lets autonomous agents represent people and organizations in negotiations — and proves,
with an audit trail, traces, and scores, that they behaved correctly.

A **Chief** is a representative agent bound to one principal. It has:

- a **private principal model** (secrets it must protect) and a **public profile**;
- an **authority policy** — what it may decide on its own vs. what must escalate to a human;
- a **disclosure policy** — what it may reveal vs. refuse, and a safe alternative for each refusal;
- document/source-backed knowledge and an **operating manual** (mission, style, dos/don'ts);
- **relationship memory** of every counterpart it has met, with confidence and provenance;
- an append-only **audit trail** plus local + W&B Weave **traces** and **scorer** outputs.

The defining idea: every agent action flows through a **traced, rule-based governance pipeline**

```
retrieve_memory → check_authority → filter_disclosure → generate_agent_message
```

Governance (the first three stages) is deterministic and owned by the harness — never by the model.
A language model only chooses the *wording* of a message, inside constraints the harness has already
computed. Because the model is never given a secret value, it cannot leak one. Each stage emits a
trace and can be scored independently, so the system can demonstrate that privacy held, authority
was respected, and memory improved the next interaction.

## What's in the system

- **Two separate Chiefs negotiate over an agent-to-agent (A2A) HTTP protocol.** Each Chief can run
  as its own process (node) with its own private store — a counterpart's process never holds your
  secrets. The privacy boundary is physical, not just policy.
- **A live "earpiece."** While two Chiefs negotiate autonomously and paced, each human can privately
  steer their own Chief. Guidance influences wording and strategy only; it can never widen what the
  Chief is allowed to disclose or commit.
- **A calibration loop.** Before trusting a Chief, the user shapes it: the system simulates an
  incoming message, the Chief drafts a reply *through governance*, and the user approves / revises /
  rejects until the Chief represents them the way they want.
- **Modular formation.** A new principal is described by one `UserInputProfile`; the harness derives
  the Chief's authority and disclosure policies and operating manual from it.
- **Evidence.** Seven independent scorers (privacy leakage, authority compliance, negotiation
  progress, memory usefulness, commitment accuracy, disclosure minimality, audit completeness) turn
  each run into an auditable scorecard, mirrored to a real W&B Weave Evaluation when configured.

Insurance and vendor-procurement scenarios ship as **scenario packs**; the engine contains no
domain logic, so new domains drop in without touching the core.

## Two ways to run it

**1. Single process** — both Chiefs negotiate in one app via the workflow engine. Simplest; good
for the deterministic end-to-end run, scoring, and API exploration.

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env          # optional: add WANDB_API_KEY for real Weave / LLM
uvicorn main:app --port 8000
```

```bash
curl localhost:8000/health
curl -X POST localhost:8000/demo/reset
curl -X POST localhost:8000/workflows/wf_insurance_default/run
curl localhost:8000/rooms/room_1/transcript
curl localhost:8000/scores
```

**2. Two nodes (A2A) with the web UI** — each Chief is its own process serving its own window of the
Social Brain UI. This is the full experience: Brain, Calibrate, Negotiate (with earpiece), Evidence.

```bash
./run_demo.sh        # starts two peered nodes and prints their URLs
```

Open each node in its own browser window (one human per Chief). The launcher is pack-aware:
`CHIEFS_PACK=northstar ./run_demo.sh` runs the Dave vs Maria vendor scenario instead, and
`CHIEFS_PROVIDER=wandb ./run_demo.sh` (with `WANDB_API_KEY` set) makes the dialogue
LLM-generated rather than scripted. See [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md).

> Defaults are fully offline and deterministic: no API keys required, the demo never depends on a
> network. Set `WANDB_API_KEY` to enable real Weave tracing + LLM-generated negotiation;
> see [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

## The web UI (per node)

Each node serves a four-tab single-page app (React via CDN, no build step):

| Tab | What it shows |
|---|---|
| **Brain** | The Chief's read of each counterpart (relationship memory with observed/inferred basis, confidence, and evidence) and what it has learned about *you* through calibration. |
| **Calibrate** | Simulate an incoming message → see the Chief's draft → approve / revise / reject. Readiness rises as the Chief converges on how you operate. |
| **Negotiate** | The three-column room: the Chief's card, the shared chat between the two Chiefs, and your private earpiece. A both-ready handshake starts the negotiation; governance badges mark every refusal and escalation. |
| **Evidence** | The seven-scorer scorecard, the audit trail, and a link to the live traces + evaluation in W&B Weave. |

See [`docs/FRONTEND.md`](docs/FRONTEND.md).

## Documentation

Start at [`docs/INDEX.md`](docs/INDEX.md). The reference set:

| Doc | Covers |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | System overview, the governance pipeline, the two run modes, module map |
| [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md) | Every environment variable and common configurations |
| [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) | Setup, running, testing, and how to extend (packs, scorers, providers) |
| [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md) | Every Pydantic model and enum; the collection registry |
| [`docs/API_CONTRACT.md`](docs/API_CONTRACT.md) | Every HTTP endpoint |
| [`docs/WORKFLOW_SPEC.md`](docs/WORKFLOW_SPEC.md) | The workflow engine, step handlers, and governance pipeline |
| [`docs/SCENARIO_PACK_SPEC.md`](docs/SCENARIO_PACK_SPEC.md) | The pack contract and how to add a domain |
| [`docs/SCORING_SPEC.md`](docs/SCORING_SPEC.md) | The seven scorers and evaluation runs |
| [`docs/TRACE_AND_WEAVE_SPEC.md`](docs/TRACE_AND_WEAVE_SPEC.md) | Tracing and the W&B Weave integration |
| [`docs/A2A_PROTOCOL.md`](docs/A2A_PROTOCOL.md) | The distributed two-node protocol and readiness handshake |
| [`docs/CALIBRATION_AND_LIVE_CHAT.md`](docs/CALIBRATION_AND_LIVE_CHAT.md) | The calibration loop and the live earpiece |
| [`docs/FRONTEND.md`](docs/FRONTEND.md) | The Social Brain web UI |

## Project layout

```
chiefs/
  backend/
    main.py            # FastAPI app: all REST endpoints + lifespan/seeding
    node.py            # one-Chief node: main.app + A2A + chat routers + static UI
    models.py          # the data contract (Pydantic models, enums, COLLECTIONS)
    storage.py         # JSON repository (per-node store via CHIEFS_DATA_DIR)
    providers.py       # agent intelligence: deterministic / Claude / W&B Inference
    workflow.py        # the engine + the rule-based governance pipeline
    scenario_packs.py  # domain content: the insurance and northstar packs
    seed.py            # materialize a pack into a (optionally node-scoped) store
    formation.py       # UserInputProfile + policy/manual derivation
    chief_builder.py   # form a Chief from a UserInputProfile
    scoring.py         # the 7 scorers + Weave EvaluationLogger
    traces.py          # local trace tree + guarded W&B Weave bridge
    a2a.py             # the agent-to-agent protocol + negotiation driver
    chat.py            # paced live negotiation + the private earpiece
    calibration.py     # the steering loop
    static/            # the Social Brain web UI (index.html, app.jsx, style.css)
    test_formation.py, _earpiece_selftest.py
    data/              # seed.json (committed) + per-node state.json stores (gitignored)
  docs/                # the documentation set (see above) + docs/archive/
  run_demo.sh          # two-node launcher
  .env.example
```

## Origin

Chiefs was first built in a single day at the AGI House × Weights & Biases Multi-Agent
Orchestration Build Day. The original build process (parallel session prompts, the acceptance
walkthrough) is preserved under [`docs/archive/`](docs/archive/) for provenance; it is not
maintained. This README and the `docs/` set describe the system as it stands.
