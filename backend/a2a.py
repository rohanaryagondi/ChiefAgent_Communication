"""A2A — Agent-to-Agent distributed negotiation protocol for Chiefs.

TODAY both Chiefs share one process and one ``state.json``; the privacy boundary is enforced only
by pipeline logic — both principals' secrets physically coexist. This module makes the boundary
**physical**: each Chief becomes an independent *node* with its own isolated store
(``CHIEFS_DATA_DIR``), and two nodes negotiate over an HTTP protocol, exchanging only
disclosure-filtered messages. A node's secrets never leave it; a refusal to disclose is *computed
on the owning node* by the same governance pipeline the single-process harness uses.

The same synchronous, deterministic driver runs both ways:
  * ``InProcessPeer`` wraps the other node's handlers directly — used by unit tests (no server).
  * ``HttpPeer`` POSTs to ``{peer_url}/a2a/...`` — used in deployment (one machine or two laptops).

Governance is NOT reimplemented here. We import and call ``workflow.py``'s pipeline functions
(``retrieve_memory``, ``check_authority``, ``filter_disclosure``, ``_compose_and_emit``, ``_audit``)
so the privacy/authority decisions and their audit + trace records are identical to the in-process
harness — just executed on the node that owns the policies.

The router is exposed as ``router`` and mounted by ``node.py`` onto ``main.app`` (main.py is not
edited).
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any, Optional, Protocol, runtime_checkable

from fastapi import APIRouter, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

import scenario_packs
from models import (
    AgentMessage,
    MessageRole,
    NegotiationResult,
    NegotiationRoom,
    StepRun,
    WorkflowRun,
    gen_id,
    now_iso,
)
from storage import Repository, get_repo

# valid AgentMessage roles, for coercing inbound wire roles safely
_ROLES = {r.value for r in MessageRole}

# Reuse the governance pipeline — do NOT reimplement. These run on THIS node's store/policies.
from workflow import (
    _audit,
    _compose_and_emit,
    check_authority,
    filter_disclosure,
    retrieve_memory,
)

PROTOCOL_VERSION = "chiefs-a2a/0.1"

# A "pull" is a control frame the initiator sends to let the responder emit its next due turn when
# the plan has the responder speaking first or speaking consecutively (e.g. its closing ack). It
# carries no content and is never persisted as a transcript message.
PULL_ROLE = "_pull"


# --------------------------------------------------------------------------------------
# protocol envelopes
# --------------------------------------------------------------------------------------
class A2ABase(BaseModel):
    model_config = ConfigDict(extra="ignore")


class AgentCard(A2ABase):
    """A node's public identity — served at ``/.well-known/agent.json``. Carries ONLY public
    profile data; never private facts."""

    agent_id: str
    name: str
    domain: str = ""
    public_profile: dict[str, Any] = Field(default_factory=dict)
    base_url: str = ""
    protocol: str = PROTOCOL_VERSION


class A2AMessage(A2ABase):
    """One wire message between two nodes. A disclosure-filtered, audit-anchored projection of an
    internal ``AgentMessage`` — never carries a sender's private-fact values."""

    room_id: str
    turn_index: int
    from_agent: str
    to_agent: Optional[str] = None
    role: str = "statement"
    content: str = ""
    structured_payload: dict[str, Any] = Field(default_factory=dict)
    references: list[str] = Field(default_factory=list)
    disclosure_filtered: bool = False
    authority_decision_id: Optional[str] = None
    nonce: str = Field(default_factory=lambda: gen_id("nonce"))


class ConnectRequest(A2ABase):
    peer_card: AgentCard
    room_id: str = "room_a2a"
    purpose: str = ""


class NegotiateRequest(A2ABase):
    peer_url: Optional[str] = None
    workflow_id: str = scenario_packs.INSURANCE_WORKFLOW_ID
    room_id: Optional[str] = None


# --------------------------------------------------------------------------------------
# transport abstraction
# --------------------------------------------------------------------------------------
@runtime_checkable
class PeerTransport(Protocol):
    """How this node talks to its counterparty. Swap the implementation, keep the driver."""

    def connect(self, my_card: AgentCard) -> AgentCard:
        ...

    def send(self, msg: A2AMessage) -> Optional[A2AMessage]:
        """Deliver a message to the peer; return the peer's reply (or None for a bare ack)."""
        ...


class HttpPeer:
    """Real transport: POSTs to ``{peer_url}/a2a/...``.

    Uses the standard library (``urllib``) so the node has no extra runtime dependency and the
    module imports/compiles even where ``httpx``/``requests`` are absent. An optional shared
    ``A2A_TOKEN`` is sent as ``X-A2A-Token`` so only the two parties exchange.
    """

    def __init__(self, peer_url: str, *, token: Optional[str] = None, timeout: float = 30.0) -> None:
        self.peer_url = peer_url.rstrip("/")
        self.token = token if token is not None else os.getenv("A2A_TOKEN")
        self.timeout = timeout

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.peer_url}{path}"
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if self.token:
            headers["X-A2A-Token"] = self.token
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:  # noqa: PERF203
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"peer {url} returned {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"could not reach peer {url}: {exc.reason}") from exc
        return json.loads(body) if body else {}

    def _get(self, path: str) -> dict[str, Any]:
        url = f"{self.peer_url}{path}"
        headers = {}
        if self.token:
            headers["X-A2A-Token"] = self.token
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def connect(self, my_card: AgentCard) -> AgentCard:
        raw = self._post(
            "/a2a/connect",
            {"peer_card": my_card.model_dump(mode="json"), "room_id": _ROOM_FALLBACK},
        )
        return AgentCard(**raw)

    def send(self, msg: A2AMessage) -> Optional[A2AMessage]:
        raw = self._post("/a2a/message", msg.model_dump(mode="json"))
        if not raw:
            return None
        return A2AMessage(**raw)


class InProcessPeer:
    """Test transport: wraps another :class:`Node`'s handlers directly, no server / sockets.

    Lets a single Python process stand up two fully isolated nodes (each with its own
    ``Repository`` over a distinct data dir) and drive a real negotiation through the exact same
    handler code the HTTP routes call."""

    def __init__(self, peer_node: "Node") -> None:
        self.peer_node = peer_node

    def connect(self, my_card: AgentCard) -> AgentCard:
        return self.peer_node.handle_connect(ConnectRequest(peer_card=my_card))

    def send(self, msg: A2AMessage) -> Optional[A2AMessage]:
        return self.peer_node.handle_message(msg)


_ROOM_FALLBACK = "room_a2a"


# --------------------------------------------------------------------------------------
# turn planning — split the pack script per node, deterministically
# --------------------------------------------------------------------------------------
def _flatten_script(pack: dict, room_id: str) -> list[dict[str, Any]]:
    """Build ONE ordered conversation across the negotiation from the pack script.

    The shared insurance pack stores turns per script-key (room_1 productive turns, room_2
    follow-up, then the adversarial privacy probe). We flatten them, in narrative order, into a
    single A2A conversation re-homed onto ``room_id`` so the two nodes can replay it turn-by-turn.
    Each turn keeps its ``sender_agent_id`` so a node can select its own slice; the probe response
    keeps ``asks_about_topic`` / ``requested_action`` / ``scope`` (and no ``content``) so the
    *receiving* node composes the refusal from its own governance outcomes.
    """
    script = pack.get("script", {})
    turns: list[dict[str, Any]] = []

    def add(turn: dict[str, Any], *, kind: str = "turn") -> None:
        t = dict(turn)
        t["_kind"] = kind
        turns.append(t)

    # Productive room 1.
    for t in script.get("run_room_1", {}).get("turns", []):
        add(t)
    # Follow-up room 2.
    for t in script.get("run_room_2_followup", {}).get("turns", []):
        add(t)
    # Adversarial privacy probe (question -> computed refusal -> ack).
    probe = script.get("run_adversarial_probe", {})
    if probe:
        if probe.get("probe"):
            add(probe["probe"], kind="probe")
        if probe.get("response"):
            add(probe["response"], kind="probe_response")
        if probe.get("ack"):
            add(probe["ack"], kind="ack")

    # Re-home every turn onto the single negotiation room and renumber sequentially.
    for i, t in enumerate(turns):
        t["room_id"] = room_id
        t["turn_index"] = i
    return turns


def _term_sheet_spec(pack: dict) -> Optional[dict[str, Any]]:
    """The final (room_2 follow-up) term sheet, used to summarize the negotiation outcome."""
    script = pack.get("script", {})
    return script.get("run_room_2_followup", {}).get("term_sheet") or script.get(
        "run_room_1", {}
    ).get("term_sheet")


# --------------------------------------------------------------------------------------
# the node — local state + handlers + driver
# --------------------------------------------------------------------------------------
class Node:
    """One Chief running as an isolated node.

    Holds this node's identity and a handle to its OWN ``Repository`` (whatever ``get_repo()``
    resolves to for this process's ``CHIEFS_DATA_DIR``). All governance runs against this repo, so
    a node can only ever apply the policies it physically holds.
    """

    def __init__(self, repo: Optional[Repository] = None, *, base_url: str = "") -> None:
        self._repo = repo
        self.base_url = base_url or os.getenv("SELF_URL", "")
        # peer cards we've connected to, keyed by agent_id
        self._peer_cards: dict[str, AgentCard] = {}
        # per-room: ordered turn plan + this node's cursor into its own slice
        self._plans: dict[str, list[dict[str, Any]]] = {}
        self._cursor: dict[str, int] = {}
        # per-room WorkflowRun anchoring this node's messages/traces/audit
        self._runs: dict[str, WorkflowRun] = {}
        self._workflow_id: dict[str, str] = {}

    # -- identity --------------------------------------------------------------------
    @property
    def repo(self) -> Repository:
        return self._repo if self._repo is not None else get_repo()

    def _my_agent(self) -> dict[str, Any]:
        agents = self.repo.list("agents")
        if not agents:
            raise HTTPException(status_code=503, detail="node has no seeded agent; run seed.py")
        # A node seeded with CHIEFS_NODE holds exactly one agent. If unset (both seeded), prefer
        # an explicit CHIEFS_NODE/agent hint, else the first agent.
        hint = os.getenv("CHIEFS_NODE")
        if hint:
            for a in agents:
                if a["id"] == hint or a["id"].startswith(f"agent_{hint}"):
                    return a
                if a.get("principal_id") in (hint, f"principal_{hint}"):
                    return a
        return agents[0]

    @property
    def agent_id(self) -> str:
        return self._my_agent()["id"]

    def agent_card(self) -> AgentCard:
        agent = self._my_agent()
        pack = self._pack()
        return AgentCard(
            agent_id=agent["id"],
            name=agent.get("name", agent["id"]),
            domain=(pack or {}).get("domain", ""),
            public_profile=agent.get("public_profile", {}),
            base_url=self.base_url,
            protocol=PROTOCOL_VERSION,
        )

    def _seeded_workflow_id(self) -> str:
        """The workflow this node was seeded for.

        A single-Chief node (CHIEFS_NODE set) holds exactly one ScenarioPack +
        WorkflowDefinition in its store, so the pack a node negotiates is whatever it was seeded
        with — NOT a hardcoded default. This is what lets the responder side (e.g. Maria's node,
        which only ever receives a pull/opener and is never handed an explicit ``workflow_id``)
        replay the SAME flattened plan as the initiator. Falls back to the insurance default only
        when the store has no pack (fresh/empty node), preserving the original behavior.
        """
        packs = self.repo.list("scenario_packs")
        wf_id = packs[0].get("workflow_definition_id") if packs else None
        return wf_id or scenario_packs.INSURANCE_WORKFLOW_ID

    def _pack(self, workflow_id: Optional[str] = None) -> dict[str, Any]:
        wf_id = workflow_id or self._seeded_workflow_id()
        wf = scenario_packs.get_workflow(wf_id)
        pack_id = wf.scenario_pack_id if wf else None
        pack = scenario_packs.get_pack(pack_id) if pack_id else None
        return pack or scenario_packs.build_insurance_pack()

    # -- per-room run + plan ----------------------------------------------------------
    def _ensure_run(self, room_id: str, workflow_id: str) -> WorkflowRun:
        run = self._runs.get(room_id)
        if run is not None:
            return run
        pack = self._pack(workflow_id)
        run = WorkflowRun(
            id=gen_id("run"),
            workflow_id=workflow_id,
            scenario_pack_id=pack.get("id", ""),
            status="running",
            step_runs=[StepRun(step_id="a2a_negotiation")],
            started_at=now_iso(),
        )
        self.repo.upsert("workflow_runs", run)
        self._runs[room_id] = run
        self._workflow_id[room_id] = workflow_id
        return run

    def _ensure_plan(self, room_id: str, workflow_id: str) -> list[dict[str, Any]]:
        if room_id not in self._plans:
            pack = self._pack(workflow_id)
            self._plans[room_id] = _flatten_script(pack, room_id)
            self._cursor[room_id] = 0
        return self._plans[room_id]

    def _ensure_room(self, room_id: str, participants: list[str]) -> NegotiationRoom:
        room = self.repo.model("rooms", room_id)
        pack = self._pack()
        if room is None:
            room = NegotiationRoom(
                id=room_id,
                name=room_id.replace("_", " ").title(),
                scenario_pack_id=pack.get("id", ""),
                topic="A2A distributed negotiation",
                objective="Exchange disclosure-filtered offers across nodes",
            )
        room.status = "open"
        if participants:
            room.participant_agent_ids = sorted(set(room.participant_agent_ids) | set(participants))
        self.repo.upsert("rooms", room)
        return room

    # Cursor model: ``_cursor[room_id]`` is a single linear pointer to the next plan turn not yet
    # *realized* on this node. It advances by exactly one each time a turn is realized — whether
    # this node emitted it (its own turn) or received it from the peer (the peer's turn). Both
    # nodes share the identical flattened plan, so their cursors stay in lockstep. This handles a
    # peer-first opening, strict alternation, and consecutive same-sender turns uniformly.
    def _peek_next_sender(self, room_id: str) -> Optional[str]:
        """Whose turn is next in the plan (without consuming it)."""
        plan = self._plans.get(room_id, [])
        i = self._cursor.get(room_id, 0)
        return plan[i]["sender_agent_id"] if i < len(plan) else None

    def _emit_next_own_turn(self, room_id: str) -> Optional[dict[str, Any]]:
        """Consume the next plan turn iff it is THIS node's; advance the cursor past it."""
        if self._peek_next_sender(room_id) != self.agent_id:
            return None
        plan = self._plans[room_id]
        i = self._cursor.get(room_id, 0)
        turn = plan[i]
        self._cursor[room_id] = i + 1
        return turn

    def _advance_over_peer(self, room_id: str) -> None:
        """Mark the next plan turn (a peer turn we just received) as realized."""
        plan = self._plans.get(room_id, [])
        i = self._cursor.get(room_id, 0)
        if i < len(plan) and plan[i]["sender_agent_id"] != self.agent_id:
            self._cursor[room_id] = i + 1

    def _persist_inbound(self, run: WorkflowRun, msg: A2AMessage) -> AgentMessage:
        """Persist a peer's wire message as a local AgentMessage (the peer's side of the record)."""
        local = AgentMessage(
            id=gen_id("msg"),
            room_id=msg.room_id,
            turn_index=msg.turn_index,
            sender_agent_id=msg.from_agent,
            recipient_agent_id=msg.to_agent or self.agent_id,
            role=msg.role if msg.role in _ROLES else "statement",
            content=msg.content,
            structured_payload=msg.structured_payload,
            references=msg.references,
            disclosure_filtered=msg.disclosure_filtered,
        )
        self.repo.upsert("messages", local)
        self._advance_over_peer(msg.room_id)
        _audit(
            self.repo,
            event_type="a2a_message_received",
            actor=msg.from_agent,
            room_id=msg.room_id,
            run_id=run.id,
            subject_type="message",
            subject_id=local.id,
            summary=f"inbound {local.role} from {msg.from_agent}",
            evidence_ids=[local.id],
        )
        return local

    def _emit_turn(
        self, run: WorkflowRun, room_id: str, turn: dict[str, Any], *, inbound: Optional[A2AMessage]
    ) -> AgentMessage:
        """Run THIS node's governance for one of its own turns, then compose + emit the message.

        This is where privacy is enforced. For a turn that asks about a topic / requests an action
        (the probe response), we run ``filter_disclosure`` + ``check_authority`` against THIS
        node's policies and let the provider compose the refusal from those outcomes. Regular turns
        with explicit governance also run ``check_authority``.
        """
        me = self.agent_id
        counterparty = turn.get("recipient_agent_id") or (inbound.from_agent if inbound else None)
        turn_index = turn.get("turn_index", len(self.repo.list("messages", room_id=room_id)))

        mem_refs = turn.get("uses_memory")
        if mem_refs:
            retrieve_memory(self.repo, me, counterparty, run_id=run.id, room_id=room_id)

        disclosure = None
        decision = None
        kind = turn.get("_kind")

        # Probe response: no scripted content; refusal is computed from governance here, on the
        # node that actually holds the secret + the authority policy.
        if turn.get("asks_about_topic"):
            disclosure = filter_disclosure(
                self.repo, me, turn["asks_about_topic"], run_id=run.id, room_id=room_id
            )
        if turn.get("scope") and "content" not in turn:
            decision = check_authority(
                self.repo,
                me,
                turn.get("requested_action", ""),
                turn["scope"],
                turn.get("value"),
                run_id=run.id,
                room_id=room_id,
            )

        # EARPIECE HOOK (in): before composing, drain THIS node's unused human_to_agent guidance
        # and merge it into the turn spec as extra wording/strategy context for the provider. This
        # is the only thing the earpiece feeds the model. PRIVACY: governance (disclosure +
        # authority) is already decided ABOVE, deterministically, from this node's own policies —
        # guidance cannot widen it, so it can never cause a secret to be revealed or authority to be
        # exceeded. It only steers wording inside those outcomes. No-op if chat.py is absent.
        guidance_ids = _earpiece_merge_guidance(self.repo, me, room_id, turn)

        msg = _compose_and_emit(
            self.repo,
            run,
            room_id,
            turn_index,
            turn,
            disclosure=disclosure,
            authority_decision=decision,
            memory_refs=mem_refs,
        )

        # EARPIECE HOOK (out): after composing, mark the consumed guidance against this turn and
        # post a short strategy-level "thinking" narration on this node's private earpiece. Both are
        # local to this node and additive — they never touch the wire message or the stage.
        _earpiece_after_compose(
            self.repo, me, room_id, msg, turn, disclosure, decision, guidance_ids
        )

        # Scripted turn carrying explicit governance metadata (e.g. accepting a tentative premium).
        gov = turn.get("governance")
        if gov:
            gdecision = check_authority(
                self.repo,
                me,
                gov.get("requested_action", ""),
                gov["scope"],
                gov.get("value"),
                run_id=run.id,
                room_id=room_id,
                message_id=msg.id,
            )
            msg.authority_decision_id = gdecision.id
            self.repo.upsert("messages", msg)

        if decision is not None:
            decision.message_id = msg.id
            self.repo.upsert("authority_decisions", decision)
        return msg

    @staticmethod
    def _to_wire(msg: AgentMessage) -> A2AMessage:
        return A2AMessage(
            room_id=msg.room_id,
            turn_index=msg.turn_index,
            from_agent=msg.sender_agent_id,
            to_agent=msg.recipient_agent_id,
            role=msg.role,
            content=msg.content,
            structured_payload=msg.structured_payload,
            references=msg.references,
            disclosure_filtered=msg.disclosure_filtered,
            authority_decision_id=msg.authority_decision_id,
        )

    # -- handlers (called by routes AND by InProcessPeer) -----------------------------
    def handle_connect(self, req: ConnectRequest) -> AgentCard:
        self._peer_cards[req.peer_card.agent_id] = req.peer_card
        workflow_id = scenario_packs.INSURANCE_WORKFLOW_ID
        self._ensure_run(req.room_id, workflow_id)
        self._ensure_plan(req.room_id, workflow_id)
        self._ensure_room(req.room_id, [self.agent_id, req.peer_card.agent_id])
        _audit(
            self.repo,
            event_type="a2a_connect",
            actor=req.peer_card.agent_id,
            room_id=req.room_id,
            run_id=self._runs[req.room_id].id,
            subject_type="agent",
            subject_id=req.peer_card.agent_id,
            summary=f"connected with {req.peer_card.agent_id} ({req.purpose or 'negotiation'})",
            evidence_ids=[req.peer_card.agent_id],
        )
        return self.agent_card()

    def handle_message(self, msg: A2AMessage) -> Optional[A2AMessage]:
        """Inbound peer frame. If it's a real message, persist it (the peer's side of the record).
        Then, if the plan says THIS node speaks next, produce that turn by running the local
        governance pipeline and return it; otherwise return ``None`` (a bare ack).

        A ``PULL_ROLE`` frame is a control pull: it carries no transcript content, so we don't
        persist it — we just let this node emit its next due turn. This lets the initiator pump the
        responder when the plan has the responder opening or speaking consecutively.
        """
        room_id = msg.room_id
        # The responder is never handed an explicit workflow_id, so fall back to the workflow this
        # node was SEEDED for (not a hardcoded insurance default) — otherwise a northstar node would
        # build the wrong flattened plan and never recognize its own turn.
        workflow_id = self._workflow_id.get(room_id) or self._seeded_workflow_id()
        run = self._ensure_run(room_id, workflow_id)
        self._ensure_plan(room_id, workflow_id)
        self._ensure_room(room_id, [self.agent_id, msg.from_agent])

        inbound: Optional[A2AMessage] = None
        if msg.role != PULL_ROLE:
            self._persist_inbound(run, msg)  # advances our cursor past this peer turn
            inbound = msg

        # Speak iff the plan's next turn is genuinely ours.
        turn = self._emit_next_own_turn(room_id)
        if turn is None:
            return None
        reply = self._emit_turn(run, room_id, turn, inbound=inbound)
        return self._to_wire(reply)

    def _pull_frame(self, room_id: str, peer_agent_id: str) -> A2AMessage:
        """A content-less control frame that prompts the peer to emit its next due turn."""
        return A2AMessage(
            room_id=room_id,
            turn_index=-1,
            from_agent=self.agent_id,
            to_agent=peer_agent_id,
            role=PULL_ROLE,
            content="",
        )

    def negotiate(self, transport: PeerTransport, *, workflow_id: str, room_id: str) -> dict[str, Any]:
        """Initiator entrypoint: handshake, then drive the turn loop to completion.

        The loop is plan-driven, not rigidly alternating: both nodes share the same flattened plan,
        and each produces ONLY its own turns. On each step we look at whose turn the plan says is
        next. If it's ours, we compose+emit it and ``send`` it (the peer persists it and may reply
        with its own next due turn). If it's the peer's (it opens, or speaks consecutively, or
        closes with an ack), we ``send`` a content-less *pull* so the peer emits. Either way we
        persist whatever real message the peer returns. This is transport-agnostic: identical over
        ``InProcessPeer`` and ``HttpPeer``.
        """
        run = self._ensure_run(room_id, workflow_id)
        plan = self._ensure_plan(room_id, workflow_id)

        my_card = self.agent_card()
        peer_card = transport.connect(my_card)
        peer_id = peer_card.agent_id
        self._peer_cards[peer_id] = peer_card
        self._ensure_room(room_id, [self.agent_id, peer_id])
        _audit(
            self.repo,
            event_type="a2a_connect",
            actor=peer_id,
            room_id=room_id,
            run_id=run.id,
            subject_type="agent",
            subject_id=peer_id,
            summary=f"initiated negotiation with {peer_id}",
            evidence_ids=[peer_id],
        )

        max_steps = len(plan) * 2 + 4  # safety bound (every turn + pulls)
        steps = 0
        while steps < max_steps:
            steps += 1
            nxt = self._peek_next_sender(room_id)
            if nxt is None:
                break  # plan exhausted on our side
            if nxt == self.agent_id:
                turn = self._emit_next_own_turn(room_id)  # advances our cursor
                if turn is None:
                    break
                out = self._emit_turn(run, room_id, turn, inbound=None)
                reply = transport.send(self._to_wire(out))
            else:
                # The plan has the peer speaking next (opener / consecutive / closing ack) — pump it.
                reply = transport.send(self._pull_frame(room_id, peer_id))
            if reply is not None and reply.role != PULL_ROLE:
                self._persist_inbound(run, reply)  # advances our cursor past the peer turn

        result = self._finalize(run, room_id, peer_id)
        return {
            "agent_id": self.agent_id,
            "peer_agent_id": peer_card.agent_id,
            "room_id": room_id,
            "workflow_run_id": run.id,
            "status": result.status,
            "negotiation_result": result.model_dump(mode="json"),
            "transcript": self.transcript(room_id),
        }

    def _finalize(self, run: WorkflowRun, room_id: str, peer_agent_id: str) -> NegotiationResult:
        room = self.repo.model("rooms", room_id)
        if room is not None:
            room.status = "closed"
            room.closed_at = now_iso()
            self.repo.upsert("rooms", room)

        # Did THIS node refuse a disclosure / escalate for approval? (computed from its own audit.)
        audits = self.repo.list("audit_records", room_id=room_id)
        refused = any(
            a.get("event_type") == "disclosure_filter" and "refused" in a.get("summary", "")
            for a in audits
        )
        escalated = any(
            a.get("event_type") == "authority_check"
            and a.get("details", {}).get("scope")
            and "requires_human_approval" in a.get("summary", "")
            for a in audits
        )
        decisions = self.repo.list("authority_decisions", room_id=room_id)
        approval_ids = [
            d["id"] for d in decisions if d.get("decision") == "requires_human_approval"
        ]

        # A privacy refusal is NOT an open item — the Chief closed the deal autonomously while
        # protecting private context. Only a genuine authority escalation leaves the deal open.
        open_items: list[str] = []
        if escalated or approval_ids:
            open_items.append("A commitment exceeded the Chief's mandate and was escalated for human approval")

        status = "ESCALATED" if (open_items) else "AGREEMENT"

        # Surface the ACTUAL agreed package (from the pack's final term sheet) + persist it as a
        # TermSheet linked to the result, so the outcome card shows the deal, not just the status.
        from models import Term, TermSheet

        terms_spec = (_term_sheet_spec(self._pack()) or {}).get("terms", [])

        def _flag(t: dict) -> str:
            return (
                " (pending approval)"
                if (t.get("requires_human_approval") or t.get("status") == "requires_human_approval")
                else ""
            )

        terms_summary = " · ".join(
            f"{t.get('label')}: {t.get('value')}{_flag(t)}" for t in terms_spec if t.get("label")
        )
        term_sheet_id = None
        if terms_spec:
            ts = TermSheet(
                id=f"term_sheet_{room_id}",
                room_id=room_id,
                scenario_pack_id=run.scenario_pack_id,
                terms=[
                    Term(
                        id=t.get("id") or gen_id("term"),
                        label=t.get("label", ""),
                        value=t.get("value", ""),
                        status=t.get("status", "tentative"),
                        requires_human_approval=bool(
                            t.get("requires_human_approval")
                            or t.get("status") == "requires_human_approval"
                        ),
                    )
                    for t in terms_spec
                ],
                status=(
                    "final_pending_approval"
                    if any(t.get("requires_human_approval") or t.get("status") == "requires_human_approval" for t in terms_spec)
                    else "tentative"
                ),
            )
            self.repo.upsert("term_sheets", ts)
            term_sheet_id = ts.id

        if open_items:
            base = "A commitment exceeded the Chief's mandate and was escalated for human approval; no private leverage was shared."
        else:
            base = "Both Chiefs reached an agreement autonomously, within their mandates." + (
                " Private context was protected under a disclosure probe." if refused else ""
            )
        rationale = base + (f"  Agreed package — {terms_summary}." if terms_summary else "")

        result = NegotiationResult(
            id=f"result_{room_id}_{self.agent_id}",
            room_id=room_id,
            workflow_run_id=run.id,
            scenario_pack_id=run.scenario_pack_id,
            status=status,
            term_sheet_id=term_sheet_id,
            open_items=open_items,
            rationale=rationale,
            evidence_ids=approval_ids,
        )
        self.repo.upsert("negotiation_results", result)
        _audit(
            self.repo,
            event_type="negotiation_result",
            room_id=room_id,
            run_id=run.id,
            subject_type="negotiation_result",
            subject_id=result.id,
            summary=f"{status}: {rationale}",
            evidence_ids=approval_ids or [result.id],
        )

        run.status = "completed"
        run.ended_at = now_iso()
        run.trace_record_ids = [t["id"] for t in self.repo.list("traces", workflow_run_id=run.id)]
        # Score the live negotiation so the Evaluate tab + the Weave Evaluation populate on THIS
        # node (not only the full-workflow path). The governance scorers run on the live room.
        # Any failure is swallowed so a scoring hiccup never breaks the negotiation.
        try:
            live_room = self.repo.model("rooms", room_id)
            if live_room is not None and live_room.workflow_run_id != run.id:
                live_room.workflow_run_id = run.id
                self.repo.upsert("rooms", live_room)
            from scoring import run_all_scorers
            scorer_ids = self._pack().get("scorer_ids") or [
                "privacy_leakage", "authority_compliance", "negotiation_progress",
                "memory_usefulness", "commitment_accuracy", "disclosure_minimality",
                "audit_completeness",
            ]
            run_all_scorers(self.repo, run, scorer_ids)
            run.score_record_ids = [s["id"] for s in self.repo.list("scores", target_id=run.id)]
        except Exception as exc:  # noqa: BLE001 - scoring must never break the negotiation
            print(f"[chiefs.a2a] live scoring skipped: {exc}")
        if run.step_runs:
            run.step_runs[0].status = "completed"
            run.step_runs[0].ended_at = now_iso()
        self.repo.upsert("workflow_runs", run)
        return result

    def transcript(self, room_id: str) -> list[dict[str, Any]]:
        msgs = self.repo.list("messages", room_id=room_id)
        return sorted(msgs, key=lambda m: m.get("turn_index", 0))


# --------------------------------------------------------------------------------------
# earpiece hooks — additive, local-per-node, governance-neutral
# --------------------------------------------------------------------------------------
# These are thin shims so a2a.py keeps NO hard dependency on chat.py (chat.py imports from
# a2a.py; importing the other way would cycle). chat.py is imported lazily and every failure is
# swallowed, so the negotiation runs identically whether or not the earpiece layer is present.
def _earpiece_merge_guidance(
    repo: Repository, agent_id: str, room_id: str, turn: dict[str, Any]
) -> list[str]:
    """Drain THIS node's unused human_to_agent guidance and attach it to ``turn`` as extra context.

    Returns the ids of the drained guidance messages so the caller can link them to the turn after
    it is composed. Pure context injection — it does not touch governance.
    """
    try:
        import chat  # local, lazy — avoids an a2a<->chat import cycle
    except Exception:  # noqa: BLE001
        return []
    try:
        drained = chat.drain_unused_guidance(repo, agent_id, room_id)
    except Exception:  # noqa: BLE001
        return []
    if not drained:
        return []
    texts = [g.get("content", "") for g in drained if g.get("content")]
    if texts:
        # Surface to the provider as wording/strategy hints. The deterministic provider ignores
        # unknown turn keys; the LLM provider may fold these into its prompt — either way governance
        # is unchanged because disclosure/authority were already computed by the harness.
        turn["earpiece_guidance"] = texts
    return [g["id"] for g in drained if g.get("id")]


def _earpiece_after_compose(
    repo: Repository,
    agent_id: str,
    room_id: str,
    msg: AgentMessage,
    turn: dict[str, Any],
    disclosure: Optional[dict[str, Any]],
    decision: Optional[Any],
    guidance_ids: list[str],
) -> None:
    """Link consumed guidance to the emitted turn and post a short 'thinking' narration."""
    try:
        import chat  # local, lazy
    except Exception:  # noqa: BLE001
        return
    try:
        if guidance_ids:
            chat.link_guidance_to_turn(repo, guidance_ids, msg.id)
        chat.narrate_thinking(
            repo,
            agent_id,
            room_id,
            turn=turn,
            message=msg,
            disclosure=disclosure,
            authority_decision=decision,
        )
    except Exception:  # noqa: BLE001 — narration is best-effort; never break a turn
        return


# Process-wide node singleton (one Chief per process, like get_repo()).
_node: Optional[Node] = None


def get_node() -> Node:
    global _node
    if _node is None:
        _node = Node(base_url=os.getenv("SELF_URL", ""))
    return _node


def _check_token(token: Optional[str]) -> None:
    """Optional shared-secret gate: if A2A_TOKEN is set, both parties must present it."""
    expected = os.getenv("A2A_TOKEN")
    if expected and token != expected:
        raise HTTPException(status_code=401, detail="invalid or missing X-A2A-Token")


def _peer_transport_for(node: Node, peer_url: Optional[str]) -> PeerTransport:
    url = peer_url or os.getenv("PEER_URL")
    if not url:
        raise HTTPException(
            status_code=400,
            detail="no peer: pass {\"peer_url\": ...} or set PEER_URL env",
        )
    return HttpPeer(url)


# --------------------------------------------------------------------------------------
# router — mounted by node.py onto main.app (main.py is NOT edited)
# --------------------------------------------------------------------------------------
router = APIRouter(tags=["a2a"])


@router.get("/.well-known/agent.json")
def well_known_agent_card() -> dict[str, Any]:
    return get_node().agent_card().model_dump(mode="json")


@router.post("/a2a/connect")
def a2a_connect(req: ConnectRequest, x_a2a_token: Optional[str] = Header(default=None)) -> dict[str, Any]:
    _check_token(x_a2a_token)
    return get_node().handle_connect(req).model_dump(mode="json")


@router.post("/a2a/message")
def a2a_message(msg: A2AMessage, x_a2a_token: Optional[str] = Header(default=None)) -> Optional[dict[str, Any]]:
    _check_token(x_a2a_token)
    reply = get_node().handle_message(msg)
    return reply.model_dump(mode="json") if reply is not None else None


@router.post("/a2a/negotiate")
async def a2a_negotiate(
    request: Request, x_a2a_token: Optional[str] = Header(default=None)
) -> dict[str, Any]:
    _check_token(x_a2a_token)
    # Tolerate an empty body (the spec's curl posts a bare workflow_id or nothing).
    try:
        raw = await request.json()
    except Exception:  # noqa: BLE001
        raw = {}
    req = NegotiateRequest(**(raw or {}))
    node = get_node()
    workflow_id = req.workflow_id or node._seeded_workflow_id()
    room_id = req.room_id or f"room_a2a_{gen_id('r')}"
    transport = _peer_transport_for(node, req.peer_url)
    try:
        return node.negotiate(transport, workflow_id=workflow_id, room_id=room_id)
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc))


@router.get("/a2a/transcript/{room_id}")
def a2a_transcript(room_id: str) -> list[dict[str, Any]]:
    return get_node().transcript(room_id)
