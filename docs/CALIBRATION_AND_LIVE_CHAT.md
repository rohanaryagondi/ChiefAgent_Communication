# Calibration and live chat

Chiefs has two interactive subsystems that wrap the core negotiation harness: **calibration**
(shaping a Chief before you trust it) and the **live chat / earpiece** (steering it, privately,
while it negotiates). Both reuse the harness's rule-based governance rather than re-implementing it,
so privacy and authority hold throughout.

For the env vars referenced here see [`CONFIGURATION.md`](CONFIGURATION.md); for the underlying A2A
protocol see [`A2A_PROTOCOL.md`](A2A_PROTOCOL.md); for the UI that drives both see
[`FRONTEND.md`](FRONTEND.md).

## Part 1 — Calibration (`calibration.py`)

Calibration is a tight steering loop: simulate an incoming situation, see how the Chief *would*
respond, and approve / revise / reject until it represents you the way you want. The module owns only
`calibration.py` and `data/calibration_scenarios.json`, and exposes an `APIRouter`
(prefix `/calibration`) that `main.py` includes.

### The loop

1. **Simulate** (`POST /calibration/simulate`, body `{agent_id, scenario_id?}`). The system resolves
   a scenario for the agent's domain, then composes a draft reply through the provider and **runs it
   through real governance** — `filter_disclosure` on the scenario's `topic` and `check_authority`
   on its `scope` (both imported from `workflow.py`). The response carries the scenario, the
   `draft_response`, a `governance` block, and a `dynamic` flag. The governance block is what the UI
   renders as pills:

   | Field | Meaning |
   |---|---|
   | `topic` | The disclosure topic probed |
   | `disclosure_allowed` | Whether disclosure is permitted (false → the draft refuses + offers a safe alternative) |
   | `authority_requires_approval` | Whether a commitment on `scope` needs human sign-off |
   | `authority_scope` | The authority scope in play |
   | `steered_by_calibration` | True once an approved `good_response` exists for this scenario and leads the draft |

   Scenarios are **dynamic** (LLM-generated for the agent's domain) when `CHIEFS_CALIBRATION_DYNAMIC`
   is on *and* an LLM provider is available; otherwise they come from
   `data/calibration_scenarios.json` (or an embedded fallback bank). Either way the draft itself is
   composed by `get_llm_provider() or get_provider()`, so it is a natural rewrite under an LLM
   provider and the scripted/templated reply under the deterministic one.

2. **Feedback** (`POST /calibration/feedback`, body `{agent_id, scenario_id, draft_response, rating,
   correction?, note?, situation?}`). `rating` is `approve | revise | reject`. The handler:
   - persists a `CalibrationExample` for the scenario — `approve` stores the draft as the
     `good_response`; `revise` stores the correction (the Chief adopts it) as the `good_response`;
     `reject` stores the draft as a `bad_response` with the note;
   - appends a **short imperative tag** to the operating manual's dos (approve/revise) or donts
     (reject) — deliberately a crisp tag, *not* the full correction sentence — and **bumps the
     manual `version`**;
   - recomputes **readiness** from the consecutive-approval streak;
   - returns an `updated_draft`: a fresh recompose for the same scenario that already reflects the
     correction (because the approved `good_response` now leads the draft). Under the LLM provider
     this is a natural rewrite, not a verbatim echo of the correction.

   The `situation` field lets feedback reference a dynamic scenario (whose id isn't in the static
   bank) by echoing back the probe text the simulate call returned; bank scenarios resolve by id and
   ignore it.

3. **History / readiness** (`GET /calibration/history/{agent_id}`,
   `GET /calibration/readiness/{agent_id}`). History returns the agent's calibration examples, the
   manual version, and readiness. Readiness is the count of consecutive most-recent approvals over a
   target streak, with a `ready` flag that flips at the target. The target is
   `CHIEFS_CALIBRATION_READY_STREAK` (default 2, minimum 1).

### Why drafts stay safe

Because every draft is filtered through `filter_disclosure` and gated by `check_authority` before the
provider composes wording, a calibration draft can never reveal a secret or commit beyond authority —
exactly like a real negotiation turn. The provider sees only public/safe context plus the governance
outcomes (the privacy invariant in [`DEVELOPMENT.md`](DEVELOPMENT.md)).

### Domain resolution and pinning

A scenario's domain is resolved per agent (`_infer_domain`): a hard **domain pin** wins if present,
otherwise keyword scoring over the agent's text corpus (name, profile, manual, source docs) picks the
best-matching domain, defaulting to `insurance`. The pins (`_DOMAIN_PINS`) are authoritative — e.g.
`agent_dave_chief` / `principal_dave` are pinned to **operations**, so Dave's Chief always draws
operations/vendor scenarios (vendor spend, the data-labeling budget, the hard deadline) and never
drifts to insurance even if his text trips an insurance keyword. The shipped bank domains are
`insurance`, `startup`, `real_estate`, and `operations`.

## Part 2 — Live chat / earpiece (`chat.py` + `a2a.py`)

The live chat layer sits *on top of* the A2A protocol: two Chiefs negotiate autonomously and
**paced** while each human privately steers their own Chief through an earpiece. `chat.py` owns the
pacing, the earpiece, and the readiness handshake; it reuses `a2a.py`'s driver and governance. Its
`APIRouter` (prefix `/chat`) is mounted by `node.py`.

### Paced, autonomous negotiation

The driver (`run_paced_negotiation`) is the A2A initiator turn loop with `time.sleep(delay)` before
each step, so the UI can render the conversation unfolding (about one turn every
`CHIEFS_CHAT_DELAY` seconds, default 1.5). It runs in a background thread. The per-turn earpiece
injection and the "thinking" narration happen inside `a2a._emit_turn` (shared by both the initiator
and the responder), so the driver itself only paces and persists.

### The both-ready handshake

The negotiation only starts once **both** Chiefs have opted in — it must look like two real agents
agreeing to talk. With no `room_id`, both nodes converge on the deterministic shared room
`CHIEFS_LIVE_ROOM` (default `room_live`).

- `POST /chat/ready` marks **this** node ready and pings the peer's `POST /chat/peer-ready` (derived
  from `PEER_URL`), so each side learns the other's readiness.
- `POST /chat/peer-ready` records that the peer is ready.
- When both flags are set, the paced driver auto-starts **exactly once**: only the node with the
  **lower agent id** initiates it (`_lower_agent_starts`), guarded by a per-room `started` flag that
  flips a single time. So the negotiation can never double-start, and there is exactly one initiator.

`POST /chat/start` is a legacy direct-start (no readiness gate) kept for back-compat; the UI uses the
readiness handshake.

### The private earpiece

Each human has a per-node, local earpiece — `EarpieceMessage` rows in *this* node's store, keyed by
this node's own `agent_id`. The peer never sees it. Two directions:

- **Guidance in** (`human_to_agent`, `POST /chat/earpiece`): the human whispers wording/strategy. It
  is stored unused, then **drained before this node's next turn** (`drain_unused_guidance`, called
  from `a2a._emit_turn`), merged into the turn spec as `earpiece_guidance`, and marked `used` (and
  linked to the turn it fed). It influences **wording only**.
- **Thinking out** (`agent_to_human`): after composing a turn, the agent posts a short (1–2
  sentence) strategy-level "thinking" narration to its own human (`narrate_thinking`). It is built
  from the governance outcomes + the already-filtered sent message — it is never handed a
  `PrivateFact` value, so it cannot leak one. It prefers a natural line from the LLM provider and
  falls back to a deterministic templated line.

### The privacy boundary (the load-bearing guarantee)

Guidance can **never** widen disclosure or authority. By the time guidance is merged, the harness has
already computed `filter_disclosure` and `check_authority` deterministically from *this* node's own
policies (inside `a2a._emit_turn`, before the provider runs). Guidance only steers wording inside
those fixed outcomes, so it can never cause a secret to be revealed or a commitment to exceed the
Chief's mandate. The earpiece is also strictly per-node: it lives only in the owning node's store and
is never visible to the peer — verified by `_earpiece_selftest.py`, which asserts no secret value
reaches the public stage and that one node's earpiece never appears in the other's store.

### Reading room state

`GET /chat/state/{room_id}` returns, for this node: the public `stage` transcript, this node's
private `earpiece` thread (both directions), the driver `status`, the readiness flags (`me_ready`,
`peer_ready`, `both_ready`, `started`), and the discovered `peer_agent_id`. The UI polls it every
800 ms (see [`FRONTEND.md`](FRONTEND.md)).
