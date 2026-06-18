"""Chat / earpiece — the real-time guidance layer that sits ON TOP of the A2A protocol.

Two Chiefs negotiate autonomously and *paced* (about one turn every ~1.5s) over the existing
``a2a.py`` protocol. On top of that, each human has a PRIVATE "earpiece" to their OWN node's Chief:

  * GUIDANCE in (``human_to_agent``): the human whispers wording/strategy. It is drained before the
    agent's next turn and injected as ``turn_spec["earpiece_guidance"]`` — extra *context* only.
  * THINKING out (``agent_to_human``): after composing a turn, the agent posts a short (1–2 sentence)
    strategy-level rationale narration.

DESIGN (locked):
  * polling, not SSE — the UI polls ``GET /chat/state/{room_id}``;
  * two-window — each node serves its own UI and its earpiece is LOCAL to that node (the other node
    never sees it; it lives only in the owning node's store keyed by that node's ``agent_id``);
  * guidance-only — the earpiece never adds participants or side-channels to the wire.

PRIVACY INVARIANT (must not be violated): earpiece guidance is ONLY extra context for wording /
strategy passed into the provider. The harness still computes disclosure/authority deterministically
(``filter_disclosure`` / ``check_authority`` in workflow.py, called from ``a2a._emit_turn`` BEFORE
the provider runs), so guidance can NEVER cause a secret to be revealed or authority to be exceeded.
The "thinking" narration is built from governance OUTCOMES + public turn content only — it is
physically never handed a ``PrivateFact`` value, so it cannot leak one.

The pieces:
  * earpiece helpers (``post_guidance`` / ``drain_unused_guidance`` / ``link_guidance_to_turn`` /
    ``narrate_thinking``) — called by the FastAPI routes and by ``a2a._emit_turn``'s hooks;
  * a PACED background-thread driver (``run_paced_negotiation``) that runs the existing a2a initiator
    turn loop with ``time.sleep`` between turns; the per-turn earpiece injection/narration happen
    inside ``a2a._emit_turn`` (shared by initiator + responder), so this driver only has to pace;
  * a BOTH-AGENTS-READY handshake so the negotiation only runs once BOTH Chiefs have opted in (it
    must look like two real agents agreeing to talk): ``POST /chat/ready`` marks THIS node ready and
    pings the peer's ``POST /chat/peer-ready`` so each side learns the other's readiness; the paced
    driver auto-starts EXACTLY ONCE (only the lower-agent-id node initiates it, plus a per-room
    ``started`` guard) the moment ``both_ready`` becomes true.
  * an ``APIRouter`` (``router``) mounted by ``node.py``: ``POST /chat/start``, ``POST /chat/ready``,
    ``POST /chat/peer-ready``, ``POST /chat/earpiece``, ``GET /chat/state/{room_id}``.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

import scenario_packs
from models import AgentMessage, EarpieceMessage, gen_id
from storage import Repository, get_repo

# Default cadence (seconds) between paced turns — "about one turn every 1.5s".
DEFAULT_DELAY = float(os.getenv("CHIEFS_CHAT_DELAY", "1.5"))

# Secret-free fallback narration cap so a templated line stays short (1–2 sentences).
_MAX_NARRATION_CHARS = 320


# --------------------------------------------------------------------------------------
# earpiece helpers (per-node, local) — shared by the routes AND a2a._emit_turn's hooks
# --------------------------------------------------------------------------------------
def post_guidance(
    repo: Repository, agent_id: str, room_id: str, content: str
) -> EarpieceMessage:
    """Store one ``human_to_agent`` guidance message for THIS node's agent (unused until drained)."""
    msg = EarpieceMessage(
        id=gen_id("ear"),
        room_id=room_id,
        agent_id=agent_id,
        direction="human_to_agent",
        content=content.strip(),
        used=False,
    )
    repo.upsert("earpiece_messages", msg)
    return msg


def post_thinking(
    repo: Repository,
    agent_id: str,
    room_id: str,
    content: str,
    *,
    turn_message_id: Optional[str] = None,
) -> EarpieceMessage:
    """Store one ``agent_to_human`` 'thinking' narration on THIS node's earpiece."""
    msg = EarpieceMessage(
        id=gen_id("ear"),
        room_id=room_id,
        agent_id=agent_id,
        direction="agent_to_human",
        content=content.strip(),
        used=True,  # outbound narration is informational, not a queue item to consume
        turn_message_id=turn_message_id,
    )
    repo.upsert("earpiece_messages", msg)
    return msg


def _earpiece_thread(repo: Repository, agent_id: str, room_id: str) -> list[dict[str, Any]]:
    """THIS node's earpiece messages for a room, oldest first (both directions)."""
    msgs = [
        m
        for m in repo.list("earpiece_messages", room_id=room_id, agent_id=agent_id)
    ]
    return sorted(msgs, key=lambda m: (m.get("created_at", ""), m.get("id", "")))


def drain_unused_guidance(
    repo: Repository, agent_id: str, room_id: str
) -> list[dict[str, Any]]:
    """Return THIS node's unused ``human_to_agent`` guidance (oldest first) and mark it ``used``.

    Called by ``a2a._emit_turn`` immediately before the node composes one of its OWN turns, so the
    human's latest whispers become context for exactly that turn. Idempotent per message: once a
    guidance row is drained it is flagged ``used=True`` and never re-injected.
    """
    pending = [
        m
        for m in repo.list(
            "earpiece_messages",
            room_id=room_id,
            agent_id=agent_id,
            direction="human_to_agent",
            used=False,
        )
    ]
    pending.sort(key=lambda m: (m.get("created_at", ""), m.get("id", "")))
    for m in pending:
        m["used"] = True
        repo.upsert("earpiece_messages", m)
    return pending


def link_guidance_to_turn(
    repo: Repository, guidance_ids: list[str], message_id: str
) -> None:
    """Stamp ``turn_message_id`` on the drained guidance so a UI can align it with the turn."""
    for gid in guidance_ids:
        row = repo.get("earpiece_messages", gid)
        if row is not None and not row.get("turn_message_id"):
            row["turn_message_id"] = message_id
            repo.upsert("earpiece_messages", row)


# --------------------------------------------------------------------------------------
# "thinking" narration — strategy-level only, NEVER a secret value
# --------------------------------------------------------------------------------------
def _templated_narration(
    *,
    role: str,
    disclosure: Optional[dict[str, Any]],
    authority_decision: Optional[Any],
    used_guidance: bool,
) -> str:
    """A deterministic, secret-free rationale built ONLY from governance outcomes + role.

    It reads disclosure ``allowed``/``redaction`` and the authority ``decision``/``scope`` — never a
    ``PrivateFact`` value (it is never handed one). Strategy-level by construction.
    """
    parts: list[str] = []
    refused = bool(disclosure and not disclosure.get("allowed", True))
    if refused:
        parts.append(
            "Holding my principal's private context back and steering to a safe alternative."
        )
    decision = _decision_value(authority_decision)
    if decision == "requires_human_approval":
        scope = (_decision_scope(authority_decision) or "this point").replace("_", " ")
        parts.append(
            f"This touches {scope}, which is above my mandate — I'll route it for the owner's "
            "approval rather than commit here."
        )
    if not parts:
        if role in ("offer", "counteroffer"):
            parts.append("Advancing a tentative position within my delegated authority.")
        elif role in ("question",):
            parts.append("Probing for useful detail while keeping my own position guarded.")
        else:
            parts.append("Keeping us on the substance and staying inside my mandate.")
    if used_guidance:
        parts.append("Folding in the latest steer from my principal on how to phrase this.")
    text = " ".join(parts)
    return text[:_MAX_NARRATION_CHARS].rstrip()


def _decision_value(authority_decision: Optional[Any]) -> Optional[str]:
    if authority_decision is None:
        return None
    val = getattr(authority_decision, "decision", None)
    if val is None and isinstance(authority_decision, dict):
        val = authority_decision.get("decision")
    return val


def _decision_scope(authority_decision: Optional[Any]) -> Optional[str]:
    if authority_decision is None:
        return None
    val = getattr(authority_decision, "scope", None)
    if val is None and isinstance(authority_decision, dict):
        val = authority_decision.get("scope")
    return val


def _llm_narration(
    repo: Repository,
    agent_id: str,
    *,
    role: str,
    content: str,
    disclosure: Optional[dict[str, Any]],
    authority_decision: Optional[Any],
    used_guidance: bool,
) -> Optional[str]:
    """Try a natural 1–2 sentence rationale via the LLM provider. SAFE INPUTS ONLY.

    The prompt is built from the agent's PUBLIC name + the message it just SENT (already
    disclosure-filtered) + the governance OUTCOMES (allowed/refused, requires-approval/scope). It
    never receives a ``PrivateFact`` value, and it is explicitly told to stay strategy-level and to
    not state any confidential figure. Any failure returns ``None`` so we fall back to templated.
    """
    try:
        from providers import get_llm_provider
    except Exception:  # noqa: BLE001
        return None
    provider = None
    try:
        provider = get_llm_provider()
    except Exception:  # noqa: BLE001
        provider = None
    if provider is None:
        return None

    client = getattr(provider, "_client", None)
    model = getattr(provider, "_model", None)
    if client is None or model is None:
        return None

    refused = bool(disclosure and not disclosure.get("allowed", True))
    decision = _decision_value(authority_decision)
    scope = (_decision_scope(authority_decision) or "").replace("_", " ")

    name = ""
    try:
        agent = repo.get("agents", agent_id) or {}
        name = agent.get("name", "")
    except Exception:  # noqa: BLE001
        name = ""

    gov_lines: list[str] = []
    if refused:
        gov_lines.append("- You just declined to disclose a private detail and offered a safe alternative.")
    if decision == "requires_human_approval":
        gov_lines.append(
            f"- A commitment on {scope or 'this matter'} is above your authority and is being routed "
            "for your principal's approval."
        )
    if used_guidance:
        gov_lines.append("- Your principal just sent you private steering on how to phrase this turn.")
    gov = "\n".join(gov_lines) if gov_lines else "- A routine negotiation turn within your mandate."

    system = (
        f"You are {name or 'a principal'}'s Chief, narrating your own private thinking to your "
        "principal through an earpiece. Write ONE short, candid sentence (two at most) of "
        "strategy-level rationale for the turn you just sent. Speak in the first person to your "
        "principal. CRITICAL: never state any confidential figure, limit, walk-away price, or "
        "pressure — describe your reasoning at the level of strategy only, not specifics."
    )
    user_lines = ["The public message you just sent the counterpart:", f'"{(content or "").strip()}"']
    user_lines.append("\nWhat governs this turn:")
    user_lines.append(gov)
    user_lines.append(
        "\nNow write your private one-sentence rationale to your principal — no preamble, no "
        "quotation marks, no confidential numbers."
    )
    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": "\n".join(user_lines)},
            ],
            temperature=0.6,
            max_tokens=80,
        )
        out = (completion.choices[0].message.content or "").strip()
    except Exception:  # noqa: BLE001
        return None
    if not out:
        return None
    return out[:_MAX_NARRATION_CHARS].rstrip()


def narrate_thinking(
    repo: Repository,
    agent_id: str,
    room_id: str,
    *,
    turn: dict[str, Any],
    message: AgentMessage,
    disclosure: Optional[dict[str, Any]] = None,
    authority_decision: Optional[Any] = None,
) -> EarpieceMessage:
    """Compose + post a short strategy-level 'thinking' narration for a turn this node just sent.

    Prefers a natural 1–2 sentence line from ``get_llm_provider()``; otherwise a templated line.
    Built from governance OUTCOMES + the (already filtered) sent message only — never a secret value.
    """
    role = getattr(message, "role", None) or turn.get("role", "statement")
    content = getattr(message, "content", "") or ""
    used_guidance = bool(turn.get("earpiece_guidance"))

    text = _llm_narration(
        repo,
        agent_id,
        role=role,
        content=content,
        disclosure=disclosure,
        authority_decision=authority_decision,
        used_guidance=used_guidance,
    )
    if not text:
        text = _templated_narration(
            role=role,
            disclosure=disclosure,
            authority_decision=authority_decision,
            used_guidance=used_guidance,
        )
    return post_thinking(
        repo, agent_id, room_id, text, turn_message_id=getattr(message, "id", None)
    )


# --------------------------------------------------------------------------------------
# paced background-thread driver — runs the a2a initiator loop, one turn ~every `delay`s
# --------------------------------------------------------------------------------------
# Per-room driver status, so the UI can poll for liveness without a DB write per tick.
_drivers: dict[str, str] = {}            # room_id -> "running" | "completed" | "error"
_drivers_lock = threading.Lock()


def _set_status(room_id: str, status: str) -> None:
    with _drivers_lock:
        _drivers[room_id] = status


def driver_status(room_id: str) -> Optional[str]:
    with _drivers_lock:
        return _drivers.get(room_id)


# --------------------------------------------------------------------------------------
# both-agents-ready handshake — the negotiation only runs once BOTH Chiefs have opted in
# --------------------------------------------------------------------------------------
# Deterministic shared room id so two nodes converge on the SAME room with no prior coordination:
# a `POST /chat/ready` with no room_id uses this on both sides.
DEFAULT_LIVE_ROOM = os.getenv("CHIEFS_LIVE_ROOM", "room_live")

# Per-room readiness, local to THIS node's process. ``me_ready`` is set when this node calls
# /chat/ready; ``peer_ready`` is set when the peer pings our /chat/peer-ready. ``started`` flips
# exactly once when this node spawns the paced driver, so the negotiation can never double-start.
_ready: dict[str, dict[str, bool]] = {}   # room_id -> {"me": bool, "peer": bool, "started": bool}
_ready_lock = threading.Lock()


def _room_ready(room_id: str) -> dict[str, bool]:
    """Get (creating if needed) the readiness record for a room. Caller may hold ``_ready_lock``."""
    rec = _ready.get(room_id)
    if rec is None:
        rec = {"me": False, "peer": False, "started": False}
        _ready[room_id] = rec
    return rec


def _readiness_view(room_id: str) -> dict[str, Any]:
    """A snapshot of {me_ready, peer_ready, both_ready, started} for a room."""
    with _ready_lock:
        rec = _room_ready(room_id)
        me, peer, started = rec["me"], rec["peer"], rec["started"]
    return {
        "me_ready": me,
        "peer_ready": peer,
        "both_ready": bool(me and peer),
        "started": started,
    }


def _mark_ready(room_id: str, *, me: Optional[bool] = None, peer: Optional[bool] = None) -> dict[str, bool]:
    """Set the me/peer readiness flags for a room and return the updated record (a copy)."""
    with _ready_lock:
        rec = _room_ready(room_id)
        if me is not None:
            rec["me"] = me
        if peer is not None:
            rec["peer"] = peer
        return dict(rec)


def _claim_start(room_id: str) -> bool:
    """Atomically claim the right to start the driver for this room. Returns True for the FIRST
    caller only (flips ``started``); every later caller gets False. This is the per-room guard that
    makes the paced driver start EXACTLY ONCE even if /chat/ready, /chat/peer-ready and /chat/start
    all race to start it."""
    with _ready_lock:
        rec = _room_ready(room_id)
        if rec["started"]:
            return False
        rec["started"] = True
        return True


def _peer_url() -> Optional[str]:
    """The peer base URL (``PEER_URL`` env), or ``None`` if this node has no configured peer."""
    return os.getenv("PEER_URL")


def _ping_peer_ready(room_id: str, from_agent: str, *, peer_url: Optional[str] = None) -> bool:
    """Tell the peer that THIS node is ready, via the peer's ``POST /chat/peer-ready``.

    Reuses ``a2a.HttpPeer``'s stdlib HTTP plumbing (so it honors the shared ``A2A_TOKEN`` and adds
    no new dependency). Best-effort: returns True on a delivered ping, False if no peer is
    configured or the peer is unreachable — readiness is still recorded locally either way, and the
    peer will learn of us when IT calls /chat/ready (which pings us back), so the handshake still
    converges. Never raises into the request handler."""
    url = peer_url or _peer_url()
    if not url:
        return False
    try:
        import a2a

        peer = a2a.HttpPeer(url)
        peer._post("/chat/peer-ready", {"room_id": room_id, "from_agent": from_agent})
        return True
    except Exception as exc:  # noqa: BLE001 — a peer that is not up yet must not break our handler
        print(f"[chiefs.chat] peer-ready ping to {url} failed (will converge on peer's ready): {exc}")
        return False


def _i_am_initiator(node: "Any") -> bool:
    """Whether THIS node is the one that starts the driver when both sides are ready.

    Exactly one side must start it (otherwise two drivers race). We pick the node with the
    lexicographically LOWER agent id as the deterministic initiator — both nodes can evaluate this
    independently and agree without any extra coordination. If the peer agent id is not yet known
    (no card/transcript yet), we optimistically allow starting; the per-room ``started`` claim guard
    (``_claim_start``) still guarantees a single driver even in that window."""
    me = node.agent_id
    peer_ids = [cid for cid in node._peer_cards.keys() if cid != me]
    if not peer_ids:
        return True
    return me <= min(peer_ids)


def _maybe_autostart(room_id: str, *, delay: float = DEFAULT_DELAY) -> dict[str, Any]:
    """If both sides are ready and THIS node is the initiator, start the paced driver exactly once.

    Returns the readiness view (with ``started`` reflecting the post-call state). Safe to call from
    /chat/ready and /chat/peer-ready repeatedly: the ``_claim_start`` guard means only the very first
    eligible call actually spawns the thread."""
    import a2a

    view = _readiness_view(room_id)
    if not view["both_ready"]:
        return view
    node = a2a.get_node()
    if not _i_am_initiator(node):
        return view  # the OTHER (lower-id) node is responsible for starting; we just stay ready
    if not _claim_start(room_id):
        return _readiness_view(room_id)  # already started by an earlier call/handler
    workflow_id = node._seeded_workflow_id()
    _start_driver_thread(peer_url=_peer_url(), workflow_id=workflow_id, room_id=room_id, delay=delay)
    return _readiness_view(room_id)


def run_paced_negotiation(
    node: "Any",
    transport: "Any",
    *,
    workflow_id: str,
    room_id: str,
    delay: float = DEFAULT_DELAY,
) -> dict[str, Any]:
    """Initiator entrypoint, PACED. Mirrors ``a2a.Node.negotiate`` but sleeps between turns.

    The turn loop is identical to the synchronous driver — both nodes share one flattened plan and
    each emits only its OWN turns through ``node._emit_turn`` — except we ``time.sleep(delay)`` after
    each step so the negotiation unfolds at a human-watchable cadence. The earpiece guidance-in /
    thinking-out hooks already live INSIDE ``node._emit_turn`` (shared by the initiator loop here AND
    the responder's ``handle_message``), so this driver only has to pace; it adds no governance.
    """
    run = node._ensure_run(room_id, workflow_id)
    plan = node._ensure_plan(room_id, workflow_id)

    my_card = node.agent_card()
    peer_card = transport.connect(my_card)
    peer_id = peer_card.agent_id
    node._peer_cards[peer_id] = peer_card
    node._ensure_room(room_id, [node.agent_id, peer_id])

    max_steps = len(plan) * 2 + 4  # same safety bound as Node.negotiate
    steps = 0
    while steps < max_steps:
        steps += 1
        nxt = node._peek_next_sender(room_id)
        if nxt is None:
            break
        if nxt == node.agent_id:
            turn = node._emit_next_own_turn(room_id)
            if turn is None:
                break
            out = node._emit_turn(run, room_id, turn, inbound=None)  # earpiece hooks fire here
            reply = transport.send(node._to_wire(out))
        else:
            # Peer speaks next (opener / consecutive / closing ack) — pump it with a control pull.
            reply = transport.send(node._pull_frame(room_id, peer_id))
        if reply is not None and reply.role != _pull_role():
            node._persist_inbound(run, reply)
        time.sleep(max(0.0, delay))  # the pacing

    result = node._finalize(run, room_id, peer_id)
    return {
        "agent_id": node.agent_id,
        "peer_agent_id": peer_id,
        "room_id": room_id,
        "workflow_run_id": run.id,
        "status": result.status,
    }


def _pull_role() -> str:
    """The a2a control-pull role, fetched lazily to avoid a hard import-time coupling."""
    try:
        import a2a

        return a2a.PULL_ROLE
    except Exception:  # noqa: BLE001
        return "_pull"


def _start_driver_thread(
    *, peer_url: Optional[str], workflow_id: str, room_id: str, delay: float
) -> None:
    """Spawn the paced driver on a daemon thread bound to THIS process's node + repo."""
    import a2a

    node = a2a.get_node()
    transport = a2a._peer_transport_for(node, peer_url)

    def _run() -> None:
        _set_status(room_id, "running")
        try:
            run_paced_negotiation(
                node, transport, workflow_id=workflow_id, room_id=room_id, delay=delay
            )
            _set_status(room_id, "completed")
        except Exception as exc:  # noqa: BLE001 — surface via status; never crash the server
            print(f"[chiefs.chat] paced negotiation failed for {room_id}: {exc}")
            _set_status(room_id, "error")

    threading.Thread(target=_run, name=f"chat-driver-{room_id}", daemon=True).start()


# --------------------------------------------------------------------------------------
# request models + router — mounted by node.py onto main.app
# --------------------------------------------------------------------------------------
class ChatBase(BaseModel):
    model_config = ConfigDict(extra="ignore")


class StartRequest(ChatBase):
    peer_url: Optional[str] = None
    workflow_id: Optional[str] = None
    room_id: Optional[str] = None
    delay: Optional[float] = None


class ReadyRequest(ChatBase):
    # No room_id -> the deterministic shared live room (``DEFAULT_LIVE_ROOM``), so both nodes
    # converge on the SAME room with no prior coordination.
    room_id: Optional[str] = None
    peer_url: Optional[str] = None
    delay: Optional[float] = None


class PeerReadyRequest(ChatBase):
    room_id: str
    from_agent: str = ""


class EarpieceRequest(ChatBase):
    room_id: str
    content: str = Field(min_length=1)


router = APIRouter(tags=["chat"])


@router.post("/chat/ready")
def chat_ready(req: ReadyRequest) -> dict[str, Any]:
    """Mark THIS node ready to negotiate, ping the peer, and report the handshake state.

    The negotiation must look like two real agents AGREEING to talk: it only runs once BOTH sides
    have called ``/chat/ready``. With no ``room_id`` we use the deterministic shared room
    (``DEFAULT_LIVE_ROOM``) so the two nodes converge on the same room without coordination.

    Sets this node's ``me_ready``, then pings the peer's ``/chat/peer-ready`` so the peer learns we
    are ready (best-effort; if the peer is not up yet the handshake still converges when the peer
    later calls its own ``/chat/ready`` and pings us back). When both sides are ready the paced
    driver auto-starts EXACTLY ONCE — only the lower-agent-id node initiates it, guarded by a
    per-room ``started`` claim. Returns ``{room_id, me_ready, peer_ready, both_ready, started}``.
    """
    import a2a

    node = a2a.get_node()
    room_id = req.room_id or DEFAULT_LIVE_ROOM
    delay = req.delay if req.delay is not None else DEFAULT_DELAY

    _mark_ready(room_id, me=True)
    # Let the peer know we're ready (so its both_ready can flip even if it readied first).
    _ping_peer_ready(room_id, node.agent_id, peer_url=req.peer_url)
    # If the peer was already ready, this may be the moment we (as initiator) start the driver.
    view = _maybe_autostart(room_id, delay=delay)

    return {"room_id": room_id, **view}


@router.post("/chat/peer-ready")
def chat_peer_ready(req: PeerReadyRequest) -> dict[str, Any]:
    """Peer -> us: the counterpart node tells us IT is ready for ``room_id`` (handshake plumbing).

    Records ``peer_ready`` for the room. If that makes both sides ready and THIS node is the
    initiator, the paced driver auto-starts exactly once (same ``_claim_start`` guard as
    ``/chat/ready``). Returns this node's readiness view so the call is debuggable.
    """
    room_id = req.room_id or DEFAULT_LIVE_ROOM
    _mark_ready(room_id, peer=True)
    view = _maybe_autostart(room_id)
    return {"room_id": room_id, "from_agent": req.from_agent, **view}


@router.post("/chat/start")
def chat_start(req: StartRequest) -> dict[str, Any]:
    """Start the paced negotiation driver on this node — but ONLY once both Chiefs are ready.

    Preserves the manual-start entrypoint, now gated by the handshake: it requires ``both_ready``
    for the room and returns **409** with a clear message if the peer has not readied yet. The
    driver talks to the peer over the A2A protocol (``peer_url`` or ``PEER_URL``). Pacing makes the
    two Chiefs negotiate at a human-watchable cadence so each human can whisper guidance into their
    own earpiece between turns. Starting is guarded so the driver runs EXACTLY ONCE even if both
    nodes (or an auto-start from ``/chat/ready``) race here.
    """
    import a2a

    node = a2a.get_node()
    # Default to the workflow THIS node was seeded for (e.g. wf_northstar_default on a northstar
    # node) so the caller need not know the pack; an explicit req.workflow_id still wins.
    workflow_id = req.workflow_id or node._seeded_workflow_id()
    room_id = req.room_id or DEFAULT_LIVE_ROOM
    delay = req.delay if req.delay is not None else DEFAULT_DELAY
    # Validate we can resolve a peer up front (raises 400 if neither peer_url nor PEER_URL is set).
    a2a._peer_transport_for(node, req.peer_url)

    # Calling /chat/start is itself an explicit readiness signal for this node; record it and ping
    # the peer so a single /chat/start + a peer /chat/ready is enough to converge.
    _mark_ready(room_id, me=True)
    _ping_peer_ready(room_id, node.agent_id, peer_url=req.peer_url)

    view = _readiness_view(room_id)
    if not view["both_ready"]:
        # The peer has not agreed to talk yet — do NOT start a one-sided negotiation.
        raise HTTPException(
            status_code=409,
            detail=(
                "peer is not ready: both Chiefs must POST /chat/ready (or /chat/start) for "
                f"room '{room_id}' before the negotiation can begin"
            ),
        )

    # Both ready: exactly ONE driver must run for the room across the two nodes. Only the
    # deterministic initiator (lower agent id) actually spawns it; the responder's /chat/start just
    # confirms readiness (its initiator peer drives). The per-room ``_claim_start`` guard then makes
    # even the initiator's own /chat/start + auto-start race a single spawn.
    if _i_am_initiator(node):
        if _claim_start(room_id):
            _start_driver_thread(
                peer_url=req.peer_url, workflow_id=workflow_id, room_id=room_id, delay=delay
            )
    return {"room_id": room_id, **_readiness_view(room_id)}


@router.post("/chat/earpiece")
def chat_earpiece(req: EarpieceRequest) -> dict[str, Any]:
    """Store one ``human_to_agent`` guidance message for THIS node's agent (private + local).

    It is drained before this node's next turn and used purely as wording/strategy context — it can
    never widen disclosure or authority (those are computed deterministically by the harness).
    """
    import a2a

    node = a2a.get_node()
    msg = post_guidance(node.repo, node.agent_id, req.room_id, req.content)
    return {"id": msg.id, "room_id": msg.room_id, "used": msg.used}


@router.get("/chat/state/{room_id}")
def chat_state(room_id: str) -> dict[str, Any]:
    """This node's view: the public stage transcript + THIS node's private earpiece thread.

    ``stage`` is the room transcript (shared, disclosure-filtered messages). ``earpiece`` is ONLY
    this node's own guidance-in / thinking-out thread; the counterparty node's earpiece is never
    included (it lives only in the other node's store).
    """
    import a2a

    node = a2a.get_node()
    repo = node.repo
    me = node.agent_id

    stage = node.transcript(room_id)
    peer_agent_id = next(
        (
            m.get("sender_agent_id")
            for m in stage
            if m.get("sender_agent_id") and m.get("sender_agent_id") != me
        ),
        None,
    )
    if peer_agent_id is None:
        peer_agent_id = next(
            (cid for cid in node._peer_cards.keys() if cid != me), None
        )

    status = driver_status(room_id)
    if status is None:
        room = repo.get("rooms", room_id)
        status = (room or {}).get("status") if room else None

    # Handshake state so the frontend can gate the UI on both Chiefs agreeing to talk and show
    # whether the negotiation has begun. ``started`` reflects this node's per-room start claim.
    readiness = _readiness_view(room_id)

    return {
        "agent_id": me,
        "peer_agent_id": peer_agent_id,
        "status": status,
        "stage": stage,
        "earpiece": _earpiece_thread(repo, me, room_id),
        # both-agents-ready handshake (FIX 3): me_ready / peer_ready / both_ready / started.
        "me_ready": readiness["me_ready"],
        "peer_ready": readiness["peer_ready"],
        "both_ready": readiness["both_ready"],
        "started": readiness["started"],
    }
