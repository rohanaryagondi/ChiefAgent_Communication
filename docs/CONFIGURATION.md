# Configuration

Every Chiefs runtime knob is an environment variable. There is no config file the app reads
directly; instead `backend/main.py` loads a repo-root `.env` at startup (via `python-dotenv`)
before any module reads `os.getenv` at import time:

```python
# backend/main.py
load_dotenv(Path(__file__).resolve().parent.parent / ".env")
```

So variables can be set either in the shell or in `chiefs/.env` (the repo root, one level above
`backend/`). Copy [`.env.example`](../.env.example) to `.env` to start. Every variable is optional:
with nothing set, the system runs fully offline and deterministic.

This document is the single reference for all of them. For setup and run recipes see
[`DEVELOPMENT.md`](DEVELOPMENT.md); for the two-node protocol see
[`A2A_PROTOCOL.md`](A2A_PROTOCOL.md); for tracing see
[`TRACE_AND_WEAVE_SPEC.md`](TRACE_AND_WEAVE_SPEC.md).

## Variable reference

| Variable | Default | Accepted values | Controls | Read by |
|---|---|---|---|---|
| `CHIEFS_PACK` | `insurance` | `insurance` \| `northstar` | Which scenario pack to seed. `insurance` → the commercial-property pack (`pack_commercial_property_insurance`, both principals, deterministic 7/7). `northstar` → the vendor fast-track pack (`pack_northstar_vendor`, Dave vs Maria; also seeds Dave's relationship-memory read of Maria). An unknown value raises `ValueError` at seed time. | `seed.py` (`_selected_pack_key`); `run_demo.sh` |
| `CHIEFS_NODE` | unset | a node alias (`morgan`, `harbor`, `dave`, `maria`), an exact agent id (`agent_morgan_chief`), or a principal id (`principal_morgan`) | Scopes a seed/run to **one** Chief. When set, only that principal + its agent + that agent's manual / authority policy / disclosure policy / source documents / calibration examples (and, for northstar, its relationship memory) are materialized — the counterparty's secrets never touch the store. When unset, both principals are seeded (single-process behavior). Also used by `a2a.py` to pick which seeded agent this node *is* when more than one is present. | `seed.py` (`_resolve_node_agent_id`, `main`); `a2a.py` (`Node._my_agent`) |
| `CHIEFS_DATA_DIR` | `backend/data` | any path | The JSON store directory for this process — `state.json` (live) and `seed.json` (canonical) live here. Set a distinct dir per node to give each Chief a physically isolated store. Resolved once at import; unset reproduces the historical `backend/data`. | `storage.py` (`DATA_DIR`) |
| `CHIEFS_PROVIDER` | `deterministic` | `deterministic` \| `wandb` \| `claude` | Selects the agent provider used for composing message wording. `deterministic` replays the pack script offline. `wandb` uses W&B Inference (needs `WANDB_API_KEY` + the `openai` package). `claude` requires `ANTHROPIC_API_KEY` + the `anthropic` package. Any failure to construct the chosen provider falls back to `deterministic` (logged, never fatal). The value is lower-cased. | `providers.py` (`get_provider`) |
| `CHIEFS_MODEL` | `meta-llama/Llama-3.1-8B-Instruct` | any model id served by W&B Inference | Model id for the W&B Inference provider (`WandbInferenceProvider`). Ignored by the deterministic provider. | `providers.py` (`WandbInferenceProvider`) |
| `CHIEFS_WEAVE` | `auto` | `auto` \| `on` \| `off` | W&B Weave tracing mode. `auto` enables Weave only if `WANDB_API_KEY` is present; `on` forces an attempt; `off` disables it entirely. Local `TraceRecord` tracing is always on regardless — this only governs the Weave mirror. The value is lower-cased; any Weave init failure degrades silently to local-only. | `traces.py` (`_WeaveBridge.init`) |
| `CHIEFS_CHAT_DELAY` | `1.5` | float seconds | Pause inserted before each turn in the paced live negotiation, so the UI shows the conversation unfolding (`time.sleep(delay)`). Read once at import as `DEFAULT_DELAY`. | `chat.py` |
| `CHIEFS_LIVE_ROOM` | `room_live` | any room id | The default room id both nodes converge on for the live earpiece negotiation when no `room_id` is supplied. Both nodes must agree, so leave it equal on the two sides. | `chat.py` (`DEFAULT_LIVE_ROOM`) |
| `CHIEFS_CALIBRATION_READY_STREAK` | `2` | positive integer | How many *consecutive* most-recent approvals mark a Chief "ready" in the calibration loop. Clamped to a minimum of 1; a non-integer value falls back to 2. | `calibration.py` (`_ready_streak_target`) |
| `CHIEFS_CALIBRATION_DYNAMIC` | `on` | `on` \| `off` \| `0` \| `false` \| `no` (case-insensitive; any other value = on) | When on, calibration scenarios are generated dynamically by the LLM provider for the agent's domain; when off (or when no LLM provider is available), scenarios come from `data/calibration_scenarios.json` (or the embedded fallback bank). | `calibration.py` (`_dynamic_enabled`) |
| `PEER_URL` | unset | URL of the peer node (e.g. `http://localhost:8142`) | The other node's base URL for A2A. Required for a real two-node negotiation; the `HttpPeer` transport and the live-chat readiness ping (`/chat/peer-ready`) are built from it. Absent → A2A/live-chat endpoints return HTTP 400 ("no peer"). | `a2a.py` (`_peer_transport_for`); `chat.py` (`_default_transport`, `_peer_ready_url`) |
| `SELF_URL` | `""` | this node's own base URL | This node's public base URL, embedded in its `AgentCard` (served at `/.well-known/agent.json`) so a peer can address it back. Optional; the negotiation works without it (the card just carries an empty `base_url`). | `a2a.py` (`Node.__init__`, `get_node`) |
| `A2A_TOKEN` | unset | any shared secret string | Optional shared secret. When set, every inbound A2A request must carry it as the `X-A2A-Token` header or it is rejected with HTTP 401; outbound requests (A2A + the readiness ping) include it. Both nodes must use the same value. | `a2a.py` (`HttpPeer`, `_check_token`); `chat.py` (`_post_json`) |
| `WANDB_API_KEY` | unset | a W&B API key | Enables W&B-backed features: it gates `CHIEFS_WEAVE=auto`, and it is required to construct the `wandb` provider. Get one at <https://wandb.ai/authorize>. | `traces.py`; `providers.py` |
| `WANDB_PROJECT` | `chiefs` | a W&B project name | The W&B project that Weave traces and the W&B Inference routing target. Defaults to `chiefs` in `traces.py`; in `providers.py` it is combined with `WANDB_ENTITY` as `{entity}/{project}` when both are set. | `traces.py`; `providers.py` |
| `WANDB_ENTITY` | unset | a W&B entity (team/user) | The W&B entity. When set, Weave inits `{entity}/{project}` and the W&B Inference client routes the project as `{entity}/{project}`. | `traces.py`; `providers.py` |
| `ANTHROPIC_API_KEY` | unset | an Anthropic API key | Required to construct the `claude` provider (`CHIEFS_PROVIDER=claude`); its absence makes that provider unavailable and falls back to deterministic. | `providers.py` (`ClaudeProvider`) |

Notes:

- **Provider vs. LLM provider.** `CHIEFS_PROVIDER` chooses the *negotiation* provider. Independently,
  `calibration.py` and the live-chat "thinking" narration call `get_llm_provider()`, which builds a
  W&B Inference provider whenever `WANDB_API_KEY` + `openai` are available — even if
  `CHIEFS_PROVIDER` is `deterministic`. So calibration drafts and earpiece narration can be natural
  LLM text while the negotiation itself stays deterministic.
- **Everything degrades.** A missing key, a missing optional package (`weave`, `openai`,
  `anthropic`), or any network failure never aborts the run — the code logs once and falls back to
  the deterministic, offline, local-trace path.

## Common configurations

### Fully offline, deterministic demo (the default)

Nothing to set. Useful for the reproducible end-to-end run, scoring, and API exploration.

```bash
cd backend
.venv/bin/uvicorn main:app --port 8000
```

Equivalent explicit `.env`:

```ini
CHIEFS_PROVIDER=deterministic
CHIEFS_WEAVE=off
```

### Real LLM negotiation via W&B Inference

```ini
WANDB_API_KEY=...           # required
WANDB_ENTITY=your-entity    # optional; routes the project as entity/project
WANDB_PROJECT=chiefs
CHIEFS_PROVIDER=wandb
CHIEFS_MODEL=meta-llama/Llama-3.1-8B-Instruct   # optional override
```

Requires the optional `openai` package (`pip install openai`). If it is absent or the call fails,
the provider falls back to deterministic per message.

### Real W&B Weave tracing

```ini
WANDB_API_KEY=...
WANDB_PROJECT=chiefs
WANDB_ENTITY=your-entity    # optional
CHIEFS_WEAVE=auto           # or on
```

Requires the optional `weave` package (`pip install weave`). With `auto`, Weave activates only
because `WANDB_API_KEY` is set; with `off` it never activates even if the key is present. The local
trace tree (`GET /traces`) is always populated either way.

### Two laptops (or two terminals) over A2A

Each node needs its own data dir, its own port, the peer's URL, and (for two machines) a bind on
`0.0.0.0` plus a tunnel/reachable address. `run_demo.sh` wires the single-machine case for you; for
two machines set, on node A:

```ini
CHIEFS_NODE=morgan
CHIEFS_DATA_DIR=data/node_morgan
CHIEFS_PACK=insurance
PEER_URL=http://<node-b-host>:8142
SELF_URL=http://<node-a-host>:8141
A2A_TOKEN=shared-secret      # optional but recommended across a network
```

```bash
.venv/bin/uvicorn node:app --host 0.0.0.0 --port 8141
```

Node B mirrors this with `CHIEFS_NODE=harbor`, its own data dir, and `PEER_URL`/`SELF_URL` swapped.
For the northstar pack use `CHIEFS_PACK=northstar` with `CHIEFS_NODE=dave` / `dave`'s peer `maria`.
See [`A2A_PROTOCOL.md`](A2A_PROTOCOL.md) and [`DEVELOPMENT.md`](DEVELOPMENT.md).
