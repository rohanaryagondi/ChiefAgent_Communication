# A2A — Distributed Negotiation Protocol

**Protocol version:** `chiefs-a2a/0.1` · **Modules:** `backend/a2a.py`, `backend/chat.py`,
`backend/node.py`

## Why

In single-process mode both Chiefs share one process and one `data/state.json`. The privacy boundary
between principals is then enforced **only by pipeline logic** — both principals' `PrivateFact`s
physically coexist in the same file. A2A makes the boundary **physical**. Each Chief becomes an
independent **node**:

* its own isolated store (`CHIEFS_DATA_DIR=data/<node>`) seeded with **only its own** principal,
  Chief, operating manual, authority policy, disclosure policy, and source documents
  (`CHIEFS_NODE=<node>`);
* the two nodes negotiate over HTTP, exchanging **only disclosure-filtered messages**;
* a refusal to disclose is **computed on the node that owns the secret**, by the same governance
  pipeline the single-process harness uses — so the counterparty's node never even sees the topic.

The same code runs as **two isolated nodes on one machine** (simulate) and on **two laptops**
(deploy). The only difference is `PEER_URL` + `--host 0.0.0.0`.

## Architecture

```
   ┌─────────────────────────────┐         HTTP (chiefs-a2a/0.1)         ┌─────────────────────────────┐
   │  Node A        :8001         │  POST /a2a/connect                    │  Node B        :8002         │
   │  CHIEFS_NODE=morgan          │ ───────────────────────────────────▶ │  CHIEFS_NODE=harbor          │
   │  CHIEFS_DATA_DIR=data/morgan │  POST /a2a/message  (per turn)        │  CHIEFS_DATA_DIR=data/harbor │
   │                              │ ◀───────────────────────────────────▶│                              │
   │  store: ONLY A's             │         (peer's reply, filtered)      │  store: ONLY B's             │
   │  principal + Chief + policies│                                       │  principal + Chief + policies│
   └─────────────────────────────┘                                       └─────────────────────────────┘
        main.app + a2a + chat routers                                         main.app + a2a + chat routers
        (node.py composes them)                                               (node.py composes them)
```

* **`node.py`** = the existing `main.app` (all its endpoints, lifespan, tracing, auto-seeding)
  **plus** the A2A router (`a2a.router`) **plus** the chat/earpiece router (`chat.router`). `main.py`
  is **not** edited — `node.py` composes with `app.include_router(...)`. `node.py` also serves a static
  frontend from `backend/static/` at `GET /` when that directory exists (the API routers are mounted
  first, so explicit API routes always win over the static catch-all).
* **Governance is reused, not reimplemented.** `a2a.py` imports `retrieve_memory`, `check_authority`,
  `filter_disclosure`, `_compose_and_emit`, and `_audit` from `workflow.py` and runs them against
  **this node's** repo. The privacy/authority decisions, their audit records, and their traces are
  identical to the in-process harness — just executed on the node that holds the policies.

## Node isolation (env-driven)

| env var | unset (single-process) | set (node mode) |
|---|---|---|
| `CHIEFS_DATA_DIR` | `backend/data` (one shared store) | e.g. `data/morgan` — this node's own store |
| `CHIEFS_NODE` | seed **both** principals | seed **only** this node's principal + Chief + manual + policies + docs + calibration (+ any owned relationship memory) |
| `CHIEFS_PACK` | `insurance` | the pack to seed (`insurance` \| `northstar`) |

`storage.py`: `DATA_DIR = Path(os.getenv("CHIEFS_DATA_DIR") or backend/data)`; `STATE_PATH` /
`SEED_PATH` derive from it. **Unset ⇒ identical to single-process behavior.**

`seed.py`: with `CHIEFS_NODE` set, only that node's formation records are materialized. The shared
`WorkflowDefinition`, `ScenarioPack`, and the two room shells are still seeded — the deterministic
`script` is needed for turns. **The persisted `ScenarioPack` record is scrubbed** of the
counterparty's `principals_seed` / `agents_seed` / `*_seed` so the foreign `PrivateFact` values never
land in this node's store. (The `script` itself carries no raw secret values — only document
references and policy-defined safe alternatives — so it is safe to keep on both nodes.) A pack's
`_relationship_memory_seed` is owned by an agent, so it is kept only on that agent's node (the
NorthStar pack keeps Dave's read of Maria on Dave's node, scrubbed on Maria's).

Node-id mapping (`seed.NODE_ALIASES`): `morgan → agent_morgan_chief`, `harbor → agent_harbor_chief`,
`dave → agent_dave_chief`, `maria → agent_maria_chief`. `CHIEFS_NODE` also accepts an exact agent id
(`agent_morgan_chief`) or principal id (`principal_morgan`). For arbitrary users, a node is instead
formed from a single `UserInputProfile` via `POST /formation/run` (see `API_CONTRACT.md`).

```bash
# This node's store contains ONLY its own principal + Chief; the peer's secrets are not present.
CHIEFS_NODE=morgan CHIEFS_DATA_DIR=data/morgan .venv/bin/python seed.py
CHIEFS_NODE=harbor CHIEFS_DATA_DIR=data/harbor .venv/bin/python seed.py
```

## Protocol

### Envelopes (`a2a.py`)

```python
AgentCard:  agent_id, name, domain, public_profile, base_url, protocol="chiefs-a2a/0.1"
            # public identity only — NEVER carries private_facts
A2AMessage: room_id, turn_index, from_agent, to_agent, role, content,
            structured_payload={}, references=[], disclosure_filtered, authority_decision_id, nonce
            # a disclosure-filtered, audit-anchored projection of an internal AgentMessage
```

Both extend `A2ABase` (`extra="ignore"`). `nonce` defaults to `gen_id("nonce")`.

### A2A endpoints (mounted by `node.py`)

| method · path | body | does |
|---|---|---|
| `GET /.well-known/agent.json` | — | this node's `AgentCard` |
| `POST /a2a/connect` | `{peer_card, room_id, purpose}` | store the peer card, create/join the local `NegotiationRoom`, return this node's `AgentCard` |
| `POST /a2a/message` | `A2AMessage` | **run the local pipeline on the inbound** (privacy enforced here, see below); return this node's reply `A2AMessage`, or `null` for a bare ack |
| `POST /a2a/negotiate` | `{peer_url?, workflow_id?, room_id?}` | **initiator entrypoint** (synchronous): handshake then drive the turn loop to completion; return this node's transcript + `NegotiationResult` |
| `GET /a2a/transcript/{room_id}` | — | this node's local transcript for the room |

`POST /a2a/message` is where privacy is physical:

1. persist the inbound as a local `AgentMessage` (the peer's side of the record) and advance this
   node's cursor past that peer turn;
2. if the plan says this node speaks next and that turn **asks about a topic / requests an action**
   (the privacy probe), run `filter_disclosure(...)` + `check_authority(...)` against **this node's**
   policies (which only exist here);
3. `_compose_and_emit(...)` this node's reply, with `disclosure_filtered` / `authority_decision_id`
   set — the refusal text is composed from the *computed* disclosure `safe_alternative` + authority
   outcome, not a canned string;
4. return the reply `A2AMessage` (or `null` ack).

A `_pull` role frame is a content-less control pull: it is not persisted as a transcript message; it
just lets this node emit its next due turn (used when the plan has the peer opening or speaking
consecutively).

### Transport abstraction

The same synchronous, deterministic driver runs over either transport:

```python
class PeerTransport(Protocol):
    def connect(self, my_card: AgentCard) -> AgentCard: ...
    def send(self, msg: A2AMessage) -> A2AMessage | None: ...   # peer's reply, or None=ack

class HttpPeer(PeerTransport):       # real; POSTs to {peer_url}/a2a/... via stdlib urllib
    def __init__(self, peer_url, *, token=None, timeout=30.0): ...

class InProcessPeer(PeerTransport):  # wraps the other node's handlers directly (unit tests; no server)
    def __init__(self, peer_node: Node): ...
```

`HttpPeer` uses the Python **standard library** (`urllib`) — no `httpx`/`requests` dependency, so a
node runs anywhere the core installs.

### The negotiation driver

Both nodes share the same **flattened turn plan** — the pack's room-1 + room-2 + probe turns, in
narrative order, re-homed onto one room (`_flatten_script`). Each maintains a **single linear cursor**
to the next plan turn it has not yet realized; the cursor advances by exactly one whenever a turn is
realized — whether this node emitted it or received it from the peer. Both cursors stay in lockstep.

* The **initiator** (the node that received `/a2a/negotiate`) drives. On each step it peeks whose turn
  is next: if **its own**, it composes+emits via the pipeline and `send`s it; if the **peer's** (the
  peer opens, speaks consecutively, or closes with an ack), it sends a content-less *pull* frame so
  the peer emits its next due turn. It persists whatever real message the peer returns.
* The **responder** only ever runs `/a2a/message`. It never produces the initiator's turns. Because it
  is never handed an explicit `workflow_id`, it falls back to the workflow it was **seeded** for
  (`_seeded_workflow_id`, read from its stored pack) — so a NorthStar node builds the NorthStar plan,
  not a hardcoded insurance default.
* **Each node produces ONLY its own side.** The privacy probe is one of the counterparty's turns; the
  represented node receives it and, in its own turn logic, runs `filter_disclosure` (the secret topic
  → refuse + safe_alternative) + `check_authority` and emits a refusal. **The peer's node never
  receives the secret.**
* Each node keeps its **own** audit trail, traces, authority decisions, and `NegotiationResult`.
  `Node._finalize` writes a `NegotiationResult` at id `result_{room_id}_{agent_id}` (status
  `ESCALATED` only if a commitment was genuinely escalated; a privacy refusal alone is `AGREEMENT`),
  persists the agreed `TermSheet` from the pack's final term sheet, marks the run completed, and
  **scores the live single room** via `run_all_scorers` so the Evaluate view + Weave Evaluation
  populate on that node (see `SCORING_SPEC.md`).

Because the loop is plan-driven (not rigidly alternating), a peer-first opening and consecutive
same-sender turns are handled uniformly. The full negotiation
(`statement, answer, offer, counteroffer, offer, statement, …, question, refusal, ack`) replays
identically over `InProcessPeer` and `HttpPeer`.

## The earpiece / chat layer (`chat.py`)

On top of the autonomous A2A negotiation, each human has a PRIVATE **earpiece** to their OWN node's
Chief. It is the real-time "guidance in / thinking out" layer, and it is strictly **per-node and
local** — it lives only in the owning node's store, keyed by that node's `agent_id`; the counterparty
node never sees it (see `EarpieceMessage` in `DATA_MODEL.md`).

* **Guidance in** (`human_to_agent`): the human whispers wording/strategy. Before the agent's next
  turn, `a2a._emit_turn` drains the node's unused guidance (`chat.drain_unused_guidance`) and injects
  it into the turn spec as `earpiece_guidance` — extra *context* for the provider only.
* **Thinking out** (`agent_to_human`): after composing a turn, the agent posts a short (1–2 sentence)
  strategy-level rationale (`chat.narrate_thinking`), built only from governance OUTCOMES + the
  already-filtered sent message.

**Privacy invariant:** guidance is only context for wording/strategy. The harness still computes
disclosure/authority deterministically (`filter_disclosure` / `check_authority` run BEFORE the
provider in `_emit_turn`), so guidance can never cause a secret to be revealed or authority to be
exceeded — it only steers wording inside those outcomes. The thinking narration is physically never
handed a `PrivateFact` value, so it cannot leak one.

`a2a.py` keeps **no** hard dependency on `chat.py`: the earpiece hooks (`_earpiece_merge_guidance`,
`_earpiece_after_compose`) import `chat` lazily and swallow every failure, so the negotiation runs
identically whether or not the earpiece layer is present.

### The both-ready handshake

The negotiation must look like two real agents AGREEING to talk: it only runs once **both** Chiefs
have opted in. Readiness state is per-room and local to each node's process
(`{me, peer, started}`).

| method · path | body | does |
|---|---|---|
| `POST /chat/ready` | `{room_id?, peer_url?, delay?}` | mark THIS node `me_ready`, ping the peer's `/chat/peer-ready`, and (if both ready and this node is the initiator) auto-start the paced driver exactly once. Returns `{room_id, me_ready, peer_ready, both_ready, started}`. |
| `POST /chat/peer-ready` | `{room_id, from_agent}` | the peer telling us IT is ready; records `peer_ready` and may trigger the same auto-start. |
| `POST /chat/start` | `{peer_url?, workflow_id?, room_id?, delay?}` | manual start, gated by the handshake: returns **409** if the peer has not readied yet; otherwise the initiator spawns the paced driver. |
| `POST /chat/earpiece` | `{room_id, content}` | store one `human_to_agent` guidance message for this node's agent. |
| `GET /chat/state/{room_id}` | — | this node's view: the public `stage` transcript + this node's private `earpiece` thread + `status` + `me_ready/peer_ready/both_ready/started`. |

Convergence details:

* With no `room_id`, both nodes default to the deterministic shared room `DEFAULT_LIVE_ROOM`
  (`CHIEFS_LIVE_ROOM`, default `room_live`), so they converge on the same room with no prior
  coordination.
* `/chat/ready` records readiness locally **and** pings the peer; if the peer is not up yet, the
  handshake still converges when the peer later calls its own `/chat/ready` and pings back.
* **Exactly one** node starts the driver: the node with the lexicographically **lower agent id** is
  the deterministic initiator (`_i_am_initiator`). A per-room `_claim_start` guard flips `started`
  atomically so the paced driver runs **exactly once** even if `/chat/ready`, `/chat/peer-ready`, and
  `/chat/start` all race.

### The paced driver

`run_paced_negotiation` mirrors the synchronous `Node.negotiate` turn loop but `time.sleep(delay)`s
between turns (`CHIEFS_CHAT_DELAY`, default 1.5s) so the negotiation unfolds at a human-watchable
cadence and each human can whisper guidance between turns. It runs on a daemon thread; the UI polls
`GET /chat/state/{room_id}`. The earpiece guidance-in / thinking-out hooks live inside the shared
`_emit_turn`, so the driver only paces — it adds no governance.

### Optional shared token

If `A2A_TOKEN` is set on both nodes, every A2A request must carry `X-A2A-Token` (`HttpPeer` sends it;
each route checks it, 401 otherwise), so only the two parties exchange. The `/chat/peer-ready` ping
reuses `HttpPeer`'s plumbing, so it honors the same token. Unset ⇒ open. See `docs/CONFIGURATION.md`
for the env vars.

## Run

### Simulate — one machine, two isolated nodes

```bash
cd backend
# 1) seed each node's isolated store (only its own principal)
CHIEFS_NODE=morgan CHIEFS_DATA_DIR=data/morgan .venv/bin/python seed.py
CHIEFS_NODE=harbor CHIEFS_DATA_DIR=data/harbor .venv/bin/python seed.py

# 2) start the two nodes (each auto-seeds on startup too, via main.app's lifespan)
CHIEFS_NODE=morgan CHIEFS_DATA_DIR=data/morgan PEER_URL=http://localhost:8002 \
  .venv/bin/uvicorn node:app --port 8001 &
CHIEFS_NODE=harbor CHIEFS_DATA_DIR=data/harbor PEER_URL=http://localhost:8001 \
  .venv/bin/uvicorn node:app --port 8002 &

# 3a) synchronous negotiation from one node:
curl -s -X POST localhost:8001/a2a/negotiate -d '{"workflow_id":"wf_insurance_default"}'

# 3b) OR the paced, watchable negotiation via the both-ready handshake (both nodes opt in):
curl -s -X POST localhost:8001/chat/ready -d '{}'
curl -s -X POST localhost:8002/chat/ready -d '{}'   # both_ready -> the lower-id node auto-starts
curl -s localhost:8001/chat/state/room_live          # poll the stage + earpiece
```

`/a2a/negotiate` resolves its peer from the request body `peer_url` or the `PEER_URL` env var. An
unreachable peer surfaces as **HTTP 502**. `workflow_id` defaults to the node's seeded workflow;
`room_id` is auto-generated (`room_a2a_…`) if omitted.

The NorthStar pack runs the same way with `CHIEFS_PACK=northstar`, `CHIEFS_NODE=dave`/`maria`, and
`wf_northstar_default`.

### Verify privacy is physical

```bash
# The peer node holds NONE of the other principal's PrivateFact values:
curl -s 'localhost:8002/principals?reveal=true' | grep -c 'Refinancing closes in 14 days'   # -> 0
curl -s 'localhost:8002/principals?reveal=true' | grep -c '480,000'                          # -> 0
# The secret never appears in the peer's transcript; the refusal is generated on the owner's node:
curl -s localhost:8001/a2a/transcript/<room_id> | python3 -m json.tool   # contains the refusal
# Each node has its own audit + traces:
curl -s localhost:8001/audit-records ; curl -s localhost:8002/audit-records
```

### Deploy — two laptops (the only change)

Identical commands, except point each node at the other laptop's IP and bind all interfaces:

```bash
# Laptop A:
CHIEFS_NODE=morgan CHIEFS_DATA_DIR=data/morgan PEER_URL=http://<laptop-B-ip>:8001 \
  .venv/bin/uvicorn node:app --host 0.0.0.0 --port 8001
# Laptop B:
CHIEFS_NODE=harbor CHIEFS_DATA_DIR=data/harbor PEER_URL=http://<laptop-A-ip>:8001 \
  .venv/bin/uvicorn node:app --host 0.0.0.0 --port 8001
```

For different networks, put a `cloudflared`/`ngrok` tunnel in front of each node and use the tunnel
URL as `PEER_URL`. No code changes — only `PEER_URL` + `--host 0.0.0.0`.

> **Weave:** point both nodes at the same `WANDB_PROJECT=chiefs` (and set `WANDB_API_KEY`) so each
> node's traces land in one Weave view. Each node still traces only its own side.

## Privacy guarantees

1. **Physical isolation.** A node's store holds only its own principal's data; the peer's
   `PrivateFact` values appear nowhere in it or its transcript. The refusal is generated on the owner
   node.
2. **Computed refusals.** Disclosure/authority are decided by `filter_disclosure` / `check_authority`
   on the owning node before any wording is composed; the wire message is a disclosure-filtered
   projection.
3. **Per-node audit + traces.** Each node records its own side (the owner node runs `disclosure_filter`
   + `authority_check`; the peer never filters the owner's secret topic).
4. **Earpiece is local and governance-neutral.** Guidance only steers wording inside the already-computed
   governance outcomes; thinking narration is never handed a secret value.

## Files

* `backend/a2a.py` — protocol envelopes, `PeerTransport` / `HttpPeer` / `InProcessPeer`, the `Node`
  (handlers + synchronous driver), and the A2A `APIRouter`.
* `backend/chat.py` — the earpiece helpers, the both-ready handshake, the paced driver, and the chat
  `APIRouter`.
* `backend/node.py` — composes `main.app` + the A2A + chat routers (does **not** edit `main.py`) and
  conditionally serves `backend/static/` at `GET /`.
* `backend/storage.py` — env-driven `DATA_DIR`.
* `backend/seed.py` — node-aware, pack-aware seeding via `CHIEFS_NODE` / `CHIEFS_PACK`.
