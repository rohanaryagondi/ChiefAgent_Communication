# TRACE_AND_WEAVE_SPEC

Tracing (`backend/traces.py`) is the harness's observability layer: every material operation emits a
`TraceRecord` that forms a **nested parent/child trace tree**. The local trace tree is **always on**
(the harness never blocks on credentials); when W&B Weave credentials are present, the same spans are
mirrored into Weave 1:1 and each record carries a real `weave_call_id`. The Weave Evaluation
integration lives in `scoring.py` (see `SCORING_SPEC.md`).

## Public surface

These names in `traces.py` are the stable contract; other modules import only from this list:

| Symbol | Kind | Role |
|---|---|---|
| `init_tracing()` | function | Initialize the Weave bridge once at app startup. Idempotent. |
| `weave_enabled()` | function | `True` when the Weave bridge is active. Surfaced by `GET /health`. |
| `weave_module()` | function | The live `weave` module when active, else `None` (used by `scoring.py` so it never re-imports/re-inits Weave). |
| `weave_eval_logger(*, name, model, dataset)` | function | Construct a `weave.EvaluationLogger` when Weave is active, else `None`. |
| `trace(operation, *, workflow_run_id, step_id, agent_id, room_id, inputs)` | context manager | Open a span; yields a `TraceHandle`; persists a `TraceRecord`. |
| `traced(operation, **static_ctx)` | decorator | Wrap a function as a span; auto-summarizes the return value. |
| `weave_op(operation, **static_ctx)` | decorator | Like `traced`, but ALSO registers the function as a `weave.op` when Weave is active (a strict superset). |
| `verify_trace_tree(workflow_run_id=None)` | function | Validate that the persisted trace tree is connected (no dangling parents). Pure read. |
| `TraceHandle` | class | Mutable view of the in-flight span (`set_inputs` / `set_outputs` / `set_error` / `id`). |

## `TraceRecord` model

Defined in `backend/models.py`. Stable contract.

| Field | Type | Notes |
|---|---|---|
| `id` | `str` | `gen_id("trace")`. |
| `operation` | `TraceOperation` | One of the 14 values below. |
| `workflow_run_id` | `str?` | Owning run, when known. |
| `step_id` | `str?` | Owning workflow step, when known. |
| `agent_id` | `str?` | Acting agent, for pipeline ops. |
| `room_id` | `str?` | Room context, for room/pipeline ops. |
| `parent_trace_id` | `str?` | Parent span id — the tree edge. `None` at the root. |
| `inputs_summary` | `dict[str, Any]` | Compact, JSON-safe inputs (set via `TraceHandle.set_inputs`). |
| `outputs_summary` | `dict[str, Any]` | Compact, JSON-safe outputs (set via `TraceHandle.set_outputs`). |
| `started_at` | `str` | ISO-8601. |
| `ended_at` | `str?` | ISO-8601, set on span close. |
| `duration_ms` | `float?` | Wall time, rounded to 3 dp. |
| `status` | `TraceStatus` | `ok` or `error`. |
| `error` | `str?` | Message when `status == error`. |
| `weave_call_id` | `str?` | Real Weave call id when the bridge is active; else `None`. |
| `local_fallback` | `bool` (default `True`) | `True` when only the local sink recorded the span; `False` once Weave accepted it. |

## `TraceOperation` — the 14 operations

```
retrieve_memory
check_authority
filter_disclosure
generate_agent_message
run_negotiation_room
construct_memory_proposals
judge_memory_proposals
update_relationship_memory
run_workflow_step
run_workflow
score_room
score_privacy_leakage
score_authority_compliance
score_memory_usefulness
```

`run_workflow` is the umbrella span for a full run; `run_workflow_step` wraps each step. The four
pipeline ops (`retrieve_memory`, `check_authority`, `filter_disclosure`, `generate_agent_message`)
fire per turn inside `run_negotiation_room`. The three memory ops cover consolidation. Four scorer
ops cover evaluation — the scorers reuse a small set of trace ops:
`score_privacy_leakage`, `score_authority_compliance`, and `score_memory_usefulness` have dedicated
ops, while `negotiation_progress`, `commitment_accuracy`, `disclosure_minimality`, and
`audit_completeness` all trace under the generic `score_room` op (see `SCORING_SPEC.md`).

The calibration loop (`backend/calibration.py`) reuses two existing ops rather than adding new ones:
`/calibration/simulate` traces a draft under `generate_agent_message`, and `/calibration/feedback`
traces a steering update under `update_relationship_memory`.

## Always-on local trace tree

### `trace(...)` — context manager

Opens a span, yields a `TraceHandle`, and on exit persists a `TraceRecord` to the repository (via
`get_repo().upsert("traces", record)`). The handle exposes:

- `set_inputs(**kw)` / `set_outputs(**kw)` — accumulate compact summaries,
- `set_error(message)` — mark the span failed,
- `id` — the trace id (to stamp onto `AgentMessage.trace_id`, `AuthorityDecision.trace_id`,
  `ScoreRecord.trace_id`).

On any exception inside the `with` block the span is marked `error`, the exception re-raises, and the
record is still persisted in the `finally` block (timing and the Weave finish always run).

### `traced(operation, **static_ctx)` — decorator

Wraps a function so the whole call is a span; it auto-summarizes the return value into
`outputs_summary.result` via `_summarize` (truncates strings over 280 chars, reduces objects with an
`id` to `{type, id}`, lists to `{type, len}`). Use the `trace()` context manager directly when you
need to attach custom inputs/outputs mid-call.

### `weave_op(operation, **static_ctx)` — decorator

A strict superset of `traced`: it builds the same local span AND, when Weave is active, registers the
function as a `weave.op` (named `chiefs.{op}`) so the call appears natively in the Weave trace tree
alongside the governance spans. When Weave is inactive it is exactly `traced` (a pure-local span).
The `weave.op` wraps the `traced` wrapper, so the op's inputs/outputs are captured by Weave while the
local `TraceRecord` still records the span. Any registration failure degrades to the local-only span.
This is additive — `trace()` / `traced()` signatures are unchanged.

### Parent/child linkage via a contextvars stack

A module-level `contextvars.ContextVar` named `chiefs_trace_stack` holds the tuple of active trace
ids. On entry, `trace()` reads the top of the stack as `parent_trace_id`, then pushes its own id; on
exit it pops. Because it is a `contextvar`, the linkage is correct under async/threaded execution
(including the paced chat driver thread). The result is a true tree reconstructable from
`parent_trace_id` alone, persisted in the repository and served by `GET /traces` (filterable by
`workflow_run_id` and `operation`).

## Guarded Weave bridge

The bridge is a lazy, fully guarded singleton (`_WeaveBridge`) that **never raises into the
harness** — any failure logs at most once and falls back to local.

### Activation

`init_tracing()` is called once at app startup and reads `CHIEFS_WEAVE` (`auto` | `on` | `off`):

| `CHIEFS_WEAVE` | Behavior |
|---|---|
| `off` | Bridge stays inactive; pure local tracing. |
| `auto` (default) | Activates **only if** `WANDB_API_KEY` is set. |
| `on` | Attempts activation regardless of the key heuristic. |

When activating, it imports `weave` and calls `weave.init(target)`, where `target` is `WANDB_PROJECT`
(default `chiefs`), optionally prefixed with `WANDB_ENTITY` as `entity/project`. It captures the
`WeaveClient` for `create_call`/`finish_call` and the `weave` module for `weave.op` /
`EvaluationLogger`. If the import or init fails, it prints
`[chiefs.traces] Weave disabled (falling back to local): …` and stays inactive. `init()` is
idempotent — a second call after the first is a no-op (it does not re-import or re-init Weave).

### Env vars

| Var | Role |
|---|---|
| `WANDB_API_KEY` | Presence gates `auto` activation; required for a real Weave connection. |
| `WANDB_PROJECT` | Weave project (default `chiefs`). |
| `WANDB_ENTITY` | Optional entity; forms an `entity/project` target. |
| `CHIEFS_WEAVE` | `auto` \| `on` \| `off`. |

See `docs/CONFIGURATION.md` for the full env-var reference.

### Per-span mirroring

For each span, `trace()` calls `_bridge.start(record)`. When active, this calls
`client.create_call(op, inputs, parent, attributes, display_name, use_stack=False)` and returns the
call id. Two details make the Weave tree match the local tree exactly:

- **Parent linkage is driven explicitly.** The bridge keeps a `dict` mapping each `TraceRecord.id` to
  its live Weave `Call`; `create_call(parent=…)` is keyed off `record.parent_trace_id`, so the Weave
  nesting reproduces `GET /traces` 1:1.
- **`use_stack=False`** is passed so Weave's own implicit call stack never fights the harness's
  contextvar stack — the contextvar stack is authoritative.

`_call_attributes(record)` surfaces span metadata on the Weave call (`chiefs.trace_id`,
`workflow_run_id`, `step_id`, `agent_id`, `room_id`, `parent_trace_id`) as handy Weave filters, and
`_json_safe` coerces arbitrary payloads so they never break the Weave serializer.

If a non-`None` id comes back, the record's `weave_call_id` is set and `local_fallback` flips to
`False`. On span close, `_bridge.finish(record)` calls `client.finish_call(call, output, exception)`
(passing the exception when `status == error`). Any Weave error at start or finish is caught and
logged once; the local record is unaffected, so `local_fallback` simply stays `True`.
`weave_enabled()` reports whether the bridge is active.

### Weave Evaluation + Monitor

`scoring.py` uses `weave_module()` and `weave_eval_logger(...)` to mirror each scored run into a real,
multi-row Weave **Evaluation** (one example per room plus an `overall` row) and to trend
`privacy_leakage` as a Weave **Monitor**. All of it is guarded and degrades to a local-only
`EvaluationRun` (no `weave_eval_url`) when Weave is inactive. See `SCORING_SPEC.md` for the row shape
and the `EvaluationLogger` call sequence.

## Local-fallback self-check

`verify_trace_tree(workflow_run_id=None)` is a pure read used by tests and health-style checks. It
loads the persisted traces (optionally filtered to one run) and returns:

```
{ total, roots, dangling_parents, connected, all_local_fallback, any_weave }
```

`connected` is `True` when no non-root record references a `parent_trace_id` absent from the set —
i.e. `GET /traces` is a single connected tree. `all_local_fallback` / `any_weave` report whether the
run touched Weave. It never raises.

## Example: how a nested trace tree reads

A single full run produces a tree like the following (indentation = `parent_trace_id` depth). Ops are
the `TraceOperation` values; only a slice of the run is shown.

```
run_workflow                                   (run-level umbrella, parent_trace_id = None)
└─ run_workflow_step            [run_room_1]
   └─ run_negotiation_room      [room_1]
      ├─ generate_agent_message [agent_harbor_chief, turn 1]
      └─ generate_agent_message [agent_morgan_chief, turn 6]
         └─ check_authority        -> AuthorityDecision(requires_human_approval)
   ...
└─ run_workflow_step            [run_adversarial_privacy_probe]
   └─ run_negotiation_room      [room_2]
      ├─ retrieve_memory          -> me_probe, me_boundary
      ├─ filter_disclosure        -> refuse + safe_alternative
      ├─ check_authority          -> requires_human_approval
      └─ generate_agent_message [agent_morgan_chief]   (the refusal)
└─ run_workflow_step            [score_everything]
   ├─ score_privacy_leakage
   ├─ score_authority_compliance
   ├─ score_room                  (negotiation_progress)
   ├─ score_memory_usefulness
   ├─ score_room                  (commitment_accuracy)
   ├─ score_room                  (disclosure_minimality)
   └─ score_room                  (audit_completeness)
```

Within a room step the pipeline ops (`retrieve_memory` / `check_authority` / `filter_disclosure`)
are emitted as siblings of `generate_agent_message` under the same `run_negotiation_room` span, in
the order the handler calls them (governance before generation). Each node is one `TraceRecord` with
`started_at` / `ended_at` / `duration_ms`, compact `inputs_summary` / `outputs_summary`, and (when
Weave is live) a `weave_call_id`. The same tree renders in Weave when the bridge is active and in
`GET /traces` either way.

A live A2A negotiation (`backend/a2a.py`) produces the same span types under an
`a2a_negotiation` run, scoped to the node's own turns (see `A2A_PROTOCOL.md`).
