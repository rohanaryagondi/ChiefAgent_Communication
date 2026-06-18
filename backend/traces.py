"""Tracing: a local trace tree that is ALWAYS on, plus a guarded W&B Weave bridge.

Design goals:
  * Every major harness operation emits a ``TraceRecord`` even with no Weave creds (local
    fallback) — the demo never blocks.
  * Records form a parent/child tree via a ``contextvars`` stack, so the negotiation reads as a
    nested call tree (room -> message -> retrieve_memory / check_authority / filter_disclosure).
  * If ``weave`` is installed and a key is present, the same spans are mirrored into Weave and the
    record carries the real ``weave_call_id`` (``local_fallback=False``).

The Weave bridge mirrors the local tree into Weave as a real nested ``create_call`` /
``finish_call`` tree, with a ``weave.op`` auto-tracing seam; the ``EvaluationLogger`` integration
lives in ``scoring.py``. Public contract: ``init_tracing()``, ``weave_enabled()``, ``trace()``,
``traced()``, ``weave_op()``, ``weave_eval_logger()``, ``verify_trace_tree()``, ``TraceHandle``,
and the ``TraceRecord`` fields. See docs/TRACE_AND_WEAVE_SPEC.md.
"""

from __future__ import annotations

import contextvars
import functools
import os
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional

from models import TraceOperation, TraceRecord, TraceStatus, gen_id, now_iso
from storage import get_repo

# Stack of active *trace ids* -> parent linkage for the local TraceRecord tree.
_trace_stack: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "chiefs_trace_stack", default=()
)


# --------------------------------------------------------------------------------------
# Weave bridge (lazy, fully guarded — never raises into the harness)
#
# Mirrors the local TraceRecord tree into W&B Weave 1:1. We drive parent linkage ourselves
# (``create_call(parent=...)`` keyed off ``parent_trace_id``) and pass ``use_stack=False`` so
# Weave's own implicit call stack never fights our contextvar stack — the Weave UI then shows the
# exact same nesting as ``GET /traces``. Every failure path logs at most once and degrades to a
# pure-local TraceRecord; the demo never blocks on Weave, the network, or creds.
# --------------------------------------------------------------------------------------
class _WeaveBridge:
    def __init__(self) -> None:
        self.active = False
        self._weave: Any = None          # the imported ``weave`` module (for op/EvaluationLogger)
        self._client: Any = None         # the WeaveClient returned by weave.init()
        self._calls: dict[str, Any] = {}  # TraceRecord.id -> live weave Call object
        self._init_done = False           # idempotency guard for init_tracing()
        self._warned = False              # collapse repeated runtime warnings to a single line

    # -- lifecycle --------------------------------------------------------------------
    def init(self) -> None:
        # Idempotent: re-calling init_tracing() must not re-import or re-init Weave.
        if self._init_done:
            return
        self._init_done = True

        mode = os.getenv("CHIEFS_WEAVE", "auto").lower()
        if mode == "off":
            return
        if mode == "auto" and not os.getenv("WANDB_API_KEY"):
            return
        try:
            import weave  # type: ignore

            project = os.getenv("WANDB_PROJECT", "chiefs")
            entity = os.getenv("WANDB_ENTITY")
            target = f"{entity}/{project}" if entity else project
            self._client = weave.init(target)
            self._weave = weave
            self.active = True
            print(f"[chiefs.traces] Weave active -> {target}")
        except Exception as exc:  # noqa: BLE001 - any failure => local fallback
            print(f"[chiefs.traces] Weave disabled (falling back to local): {exc}")
            self.active = False
            self._weave = None
            self._client = None

    def _warn(self, msg: str) -> None:
        if not self._warned:
            print(f"[chiefs.traces] {msg} (further Weave warnings suppressed)")
            self._warned = True

    # -- call tree --------------------------------------------------------------------
    def start(self, record: TraceRecord) -> Optional[str]:
        """Open a Weave call mirroring ``record`` and return its weave_call_id (or None)."""
        if not self.active or self._client is None:
            return None
        try:
            op = (
                record.operation
                if isinstance(record.operation, str)
                else record.operation.value
            )
            # Link to the parent weave Call so the Weave UI nests exactly like parent_trace_id.
            parent = (
                self._calls.get(record.parent_trace_id)
                if record.parent_trace_id
                else None
            )
            call = self._client.create_call(
                op=op,
                inputs=_json_safe(dict(record.inputs_summary)),
                parent=parent,
                attributes=_call_attributes(record),
                display_name=op,
                use_stack=False,  # our contextvar stack is authoritative
            )
            self._calls[record.id] = call
            return getattr(call, "id", None)
        except Exception as exc:  # noqa: BLE001
            self._warn(f"weave start failed: {exc}")
            return None

    def finish(self, record: TraceRecord) -> None:
        call = self._calls.pop(record.id, None)
        if not self.active or self._client is None or call is None:
            return
        try:
            exc: Optional[BaseException] = None
            if record.status == TraceStatus.error.value and record.error:
                exc = RuntimeError(record.error)
            self._client.finish_call(
                call,
                output=_json_safe(dict(record.outputs_summary)),
                exception=exc,
            )
        except Exception as exc:  # noqa: BLE001
            self._warn(f"weave finish failed: {exc}")


_bridge = _WeaveBridge()


def _call_attributes(record: TraceRecord) -> dict[str, Any]:
    """Span metadata surfaced on the Weave call (handy filters in the Weave UI)."""
    attrs = {
        "chiefs.trace_id": record.id,
        "workflow_run_id": record.workflow_run_id,
        "step_id": record.step_id,
        "agent_id": record.agent_id,
        "room_id": record.room_id,
        "parent_trace_id": record.parent_trace_id,
    }
    return {k: v for k, v in attrs.items() if v is not None}


def _json_safe(value: Any) -> Any:
    """Best-effort coercion so arbitrary payloads never break the Weave serializer."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return str(value)


def init_tracing() -> None:
    """Call once at app startup. Idempotent — safe to call again (no-op after the first)."""
    _bridge.init()


def weave_enabled() -> bool:
    return _bridge.active


def weave_module() -> Any:
    """The live ``weave`` module when active, else ``None``. Used by scoring.py for the
    EvaluationLogger so it does not re-import/re-init Weave on its own."""
    return _bridge._weave if _bridge.active else None


def weave_eval_logger(*, name: str, model: Any, dataset: Any) -> Any:
    """Construct a ``weave.EvaluationLogger`` when Weave is active, else return ``None``.

    Centralizes the guarded import so callers (scoring.py) stay free of Weave try/except noise.
    Any missing/old ``weave`` (no ``EvaluationLogger``) degrades silently to ``None``.
    """
    weave = weave_module()
    if weave is None:
        return None
    try:
        EvaluationLogger = getattr(weave, "EvaluationLogger", None)
        if EvaluationLogger is None:  # very old weave
            return None
        return EvaluationLogger(name=name, model=model, dataset=dataset)
    except Exception as exc:  # noqa: BLE001
        _bridge._warn(f"EvaluationLogger unavailable: {exc}")
        return None


# --------------------------------------------------------------------------------------
# trace handle + context manager
# --------------------------------------------------------------------------------------
class TraceHandle:
    """Mutable view of the in-flight trace. Set inputs/outputs as the operation runs."""

    def __init__(self, record: TraceRecord) -> None:
        self.record = record

    @property
    def id(self) -> str:
        return self.record.id

    def set_inputs(self, **kw: Any) -> None:
        self.record.inputs_summary.update(kw)

    def set_outputs(self, **kw: Any) -> None:
        self.record.outputs_summary.update(kw)

    def set_error(self, message: str) -> None:
        self.record.status = TraceStatus.error.value
        self.record.error = message


@contextmanager
def trace(
    operation: TraceOperation | str,
    *,
    workflow_run_id: Optional[str] = None,
    step_id: Optional[str] = None,
    agent_id: Optional[str] = None,
    room_id: Optional[str] = None,
    inputs: Optional[dict[str, Any]] = None,
) -> Iterator[TraceHandle]:
    """Open a traced span. Persists a ``TraceRecord`` locally (always) and mirrors to Weave
    when active. Nested ``trace()`` calls link via ``parent_trace_id``."""
    op_value = operation.value if isinstance(operation, TraceOperation) else operation
    stack = _trace_stack.get()
    parent_id = stack[-1] if stack else None

    record = TraceRecord(
        id=gen_id("trace"),
        operation=op_value,
        workflow_run_id=workflow_run_id,
        step_id=step_id,
        agent_id=agent_id,
        room_id=room_id,
        parent_trace_id=parent_id,
        inputs_summary=dict(inputs or {}),
        started_at=now_iso(),
        local_fallback=not _bridge.active,
    )
    weave_id = _bridge.start(record)
    if weave_id:
        record.weave_call_id = weave_id
        record.local_fallback = False

    token = _trace_stack.set(stack + (record.id,))
    started = time.perf_counter()
    handle = TraceHandle(record)
    try:
        yield handle
        if record.status != TraceStatus.error.value:
            record.status = TraceStatus.ok.value
    except Exception as exc:  # noqa: BLE001
        handle.set_error(str(exc))
        raise
    finally:
        _trace_stack.reset(token)
        record.ended_at = now_iso()
        record.duration_ms = round((time.perf_counter() - started) * 1000, 3)
        _bridge.finish(record)
        get_repo().upsert("traces", record)


def traced(
    operation: TraceOperation | str, **static_ctx: Any
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator form of :func:`trace`. The wrapped function receives no handle; use
    :func:`trace` directly when you need to attach inputs/outputs."""

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            with trace(operation, **static_ctx) as span:
                result = fn(*args, **kwargs)
                try:
                    span.set_outputs(result=_summarize(result))
                except Exception:  # noqa: BLE001 - summary must never break the call
                    pass
                return result

        return wrapper

    return decorate


def _summarize(value: Any) -> Any:
    """Compact, JSON-safe summary for trace payloads."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if len(value) <= 280 else value[:277] + "..."
    if hasattr(value, "id"):
        return {"type": type(value).__name__, "id": getattr(value, "id")}
    if isinstance(value, (list, tuple)):
        return {"type": "list", "len": len(value)}
    return {"type": type(value).__name__}


# --------------------------------------------------------------------------------------
# weave.op auto-tracing seam (optional, additive — never changes trace()/traced())
# --------------------------------------------------------------------------------------
def weave_op(
    operation: TraceOperation | str, **static_ctx: Any
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Like :func:`traced`, but ALSO registers the function as a ``weave.op`` when Weave is
    active so provider/model calls appear natively in the Weave trace tree alongside our
    governance spans. When Weave is inactive it is exactly
    :func:`traced` (a pure-local span). The public ``trace()``/``traced()`` signatures are
    unchanged; this is a strict superset callers may opt into.

    Decoration order matters: the ``weave.op`` wraps our ``traced`` wrapper, so the op's
    inputs/outputs are captured by Weave while the local ``TraceRecord`` still records the span.
    """

    def decorate(fn: Callable[..., Any]) -> Callable[..., Any]:
        local_wrapped = traced(operation, **static_ctx)(fn)
        weave = weave_module()
        if weave is None:
            return local_wrapped
        try:
            op_factory = getattr(weave, "op", None)
            if op_factory is None:
                return local_wrapped
            op_name = operation.value if isinstance(operation, TraceOperation) else operation
            try:
                return op_factory(name=f"chiefs.{op_name}")(local_wrapped)
            except TypeError:
                # Older signature: weave.op(fn) without a name kwarg.
                return op_factory(local_wrapped)
        except Exception as exc:  # noqa: BLE001 - never let instrumentation break a call
            _bridge._warn(f"weave.op registration failed: {exc}")
            return local_wrapped

    return decorate


# --------------------------------------------------------------------------------------
# local-fallback self-check (acceptance criterion: GET /traces is a connected tree)
# --------------------------------------------------------------------------------------
def verify_trace_tree(workflow_run_id: Optional[str] = None) -> dict[str, Any]:
    """Validate the persisted trace tree: every non-root record's ``parent_trace_id`` must
    resolve to a real record. Returns a small report (used by /health-style self-checks and
    tests). Pure read; never raises."""
    repo = get_repo()
    records = repo.list("traces")
    if workflow_run_id is not None:
        records = [r for r in records if r.get("workflow_run_id") == workflow_run_id]
    ids = {r["id"] for r in records}
    roots = [r["id"] for r in records if not r.get("parent_trace_id")]
    dangling = [
        r["id"]
        for r in records
        if r.get("parent_trace_id") and r["parent_trace_id"] not in ids
    ]
    return {
        "total": len(records),
        "roots": len(roots),
        "dangling_parents": dangling,
        "connected": not dangling,
        "all_local_fallback": all(r.get("local_fallback", True) for r in records) if records else True,
        "any_weave": any(r.get("weave_call_id") for r in records),
    }
