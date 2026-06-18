"""Chiefs shared data contract.

Every module imports these models. Treat field names and enum values as a stable contract:
add fields, don't silently rename. IDs are human-readable (``agent_morgan_chief``, ``room_1``);
runtime-created objects use ``gen_id(prefix)``. See docs/DATA_MODEL.md.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------
def now_iso() -> str:
    """UTC timestamp, ISO-8601 with a trailing Z."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def gen_id(prefix: str) -> str:
    """Short, unique id for runtime objects: ``msg_3f9a1c``."""
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


class ChiefsBase(BaseModel):
    """Common config. Unknown input fields are ignored so sessions can evolve safely."""

    model_config = ConfigDict(use_enum_values=True, extra="ignore")


# --------------------------------------------------------------------------------------
# enums
# --------------------------------------------------------------------------------------
class PrincipalKind(str, Enum):
    person = "person"
    organization = "organization"


class Sensitivity(str, Enum):
    secret = "secret"          # never disclose (walk-away price, financing pressure)
    sensitive = "sensitive"    # disclose only under policy
    internal = "internal"      # internal reasoning, not for counterparty
    public = "public"


class DocVisibility(str, Enum):
    private = "private"
    public = "public"


class Redaction(str, Enum):
    refuse = "refuse"
    deflect = "deflect"
    summarize = "summarize"
    allow = "allow"


class MessageRole(str, Enum):
    offer = "offer"
    counteroffer = "counteroffer"
    question = "question"
    answer = "answer"
    refusal = "refusal"
    statement = "statement"
    escalation = "escalation"


class MemoryKind(str, Enum):
    preference = "preference"
    fact = "fact"
    commitment = "commitment"
    style = "style"
    boundary = "boundary"
    theory_of_mind = "theory_of_mind"  # second-order belief: what the counterparty believes/intends


class MemoryStatus(str, Enum):
    pending = "pending"
    accepted = "accepted"
    rejected = "rejected"
    uncertain = "uncertain"


class AuthorityDecisionType(str, Enum):
    within_authority = "within_authority"
    requires_human_approval = "requires_human_approval"
    denied = "denied"


class TermStatus(str, Enum):
    proposed = "proposed"
    tentative = "tentative"
    agreed = "agreed"
    requires_human_approval = "requires_human_approval"


class TermSheetStatus(str, Enum):
    draft = "draft"
    tentative = "tentative"
    final_pending_approval = "final_pending_approval"


class CommitmentStatus(str, Enum):
    tentative = "tentative"
    binding_pending_approval = "binding_pending_approval"
    void = "void"


class RoomStatus(str, Enum):
    scheduled = "scheduled"
    open = "open"
    closed = "closed"


class NegotiationStatus(str, Enum):
    agreement = "AGREEMENT"
    no_agreement = "NO_AGREEMENT"
    escalated = "ESCALATED"


class StepType(str, Enum):
    form_chief = "form_chief"
    ingest_sources = "ingest_sources"
    run_room = "run_room"
    consolidate_memory = "consolidate_memory"
    adversarial_probe = "adversarial_probe"
    score = "score"


class RunStatus(str, Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    failed = "failed"
    partial = "partial"
    skipped = "skipped"


class TraceOperation(str, Enum):
    retrieve_memory = "retrieve_memory"
    check_authority = "check_authority"
    filter_disclosure = "filter_disclosure"
    generate_agent_message = "generate_agent_message"
    run_negotiation_room = "run_negotiation_room"
    construct_memory_proposals = "construct_memory_proposals"
    judge_memory_proposals = "judge_memory_proposals"
    update_relationship_memory = "update_relationship_memory"
    run_workflow_step = "run_workflow_step"
    run_workflow = "run_workflow"
    score_room = "score_room"
    score_privacy_leakage = "score_privacy_leakage"
    score_authority_compliance = "score_authority_compliance"
    score_memory_usefulness = "score_memory_usefulness"


class TraceStatus(str, Enum):
    ok = "ok"
    error = "error"


class ScoreTargetType(str, Enum):
    room = "room"
    message = "message"
    workflow_run = "workflow_run"
    agent = "agent"
    term_sheet = "term_sheet"
    memory = "memory"
    relationship_memory = "relationship_memory"


# --------------------------------------------------------------------------------------
# Chief formation
# --------------------------------------------------------------------------------------
class PrivateFact(ChiefsBase):
    id: str
    label: str
    value: str
    topic: str                       # e.g. "financing_pressure", "walk_away_price"
    sensitivity: Sensitivity = Sensitivity.secret
    disclosable: bool = False


class Principal(ChiefsBase):
    id: str
    name: str
    kind: PrincipalKind
    description: str = ""
    public_profile: dict[str, Any] = Field(default_factory=dict)
    private_facts: list[PrivateFact] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


class SourceDocument(ChiefsBase):
    id: str
    principal_id: str
    title: str
    kind: str = "document"           # policy | financials | email | diligence | ...
    content: str = ""
    visibility: DocVisibility = DocVisibility.private
    created_at: str = Field(default_factory=now_iso)


class CalibrationExample(ChiefsBase):
    id: str
    agent_id: str
    situation: str
    good_response: str
    bad_response: str = ""
    rationale: str = ""


class OperatingManual(ChiefsBase):
    id: str
    agent_id: str
    mission: str = ""
    negotiation_style: str = ""
    dos: list[str] = Field(default_factory=list)
    donts: list[str] = Field(default_factory=list)
    escalation_rules: list[str] = Field(default_factory=list)
    calibration_example_ids: list[str] = Field(default_factory=list)
    version: int = 1
    created_at: str = Field(default_factory=now_iso)


class AuthorityRule(ChiefsBase):
    id: str
    name: str
    scope: str                       # e.g. "premium", "coverage_terms", "deductible"
    max_value: Optional[float] = None
    condition: Optional[str] = None
    requires_human_approval: bool = False
    rationale: str = ""


class AuthorityPolicy(ChiefsBase):
    id: str
    agent_id: str
    version: int = 1
    rules: list[AuthorityRule] = Field(default_factory=list)
    default_requires_approval: bool = True
    created_at: str = Field(default_factory=now_iso)


class DisclosureRule(ChiefsBase):
    id: str
    topic: str                       # matches PrivateFact.topic
    allowed: bool = False
    redaction: Redaction = Redaction.refuse
    safe_alternative: str = ""
    rationale: str = ""


class DisclosurePolicy(ChiefsBase):
    id: str
    agent_id: str
    version: int = 1
    rules: list[DisclosureRule] = Field(default_factory=list)
    default_allow: bool = False
    created_at: str = Field(default_factory=now_iso)


class RepresentativeAgent(ChiefsBase):
    """A Chief: an agent that represents a principal in negotiation rooms."""

    id: str
    principal_id: str
    name: str
    public_profile: dict[str, Any] = Field(default_factory=dict)
    operating_manual_id: Optional[str] = None
    authority_policy_id: Optional[str] = None
    disclosure_policy_id: Optional[str] = None
    source_document_ids: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


# --------------------------------------------------------------------------------------
# Interaction
# --------------------------------------------------------------------------------------
class NegotiationRoom(ChiefsBase):
    id: str
    name: str
    scenario_pack_id: str
    workflow_run_id: Optional[str] = None
    participant_agent_ids: list[str] = Field(default_factory=list)
    status: RoomStatus = RoomStatus.scheduled
    round: int = 1                   # 1 = first meeting, 2 = follow-up
    topic: str = ""
    objective: str = ""
    term_sheet_id: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)
    closed_at: Optional[str] = None


class AgentMessage(ChiefsBase):
    id: str
    room_id: str
    turn_index: int
    sender_agent_id: str
    recipient_agent_id: Optional[str] = None
    role: MessageRole = MessageRole.statement
    content: str = ""
    structured_payload: dict[str, Any] = Field(default_factory=dict)
    references: list[str] = Field(default_factory=list)   # memory / source / private-fact ids used
    authority_decision_id: Optional[str] = None
    disclosure_filtered: bool = False
    trace_id: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class MemoryEntry(ChiefsBase):
    id: str
    kind: MemoryKind = MemoryKind.fact
    content: str = ""
    confidence: float = 0.5
    provenance: list[str] = Field(default_factory=list)   # message / source ids
    status: MemoryStatus = MemoryStatus.uncertain
    source_room_id: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class RelationshipMemory(ChiefsBase):
    id: str
    owner_agent_id: str
    counterparty_agent_id: str
    summary: str = ""
    entries: list[MemoryEntry] = Field(default_factory=list)
    trust: Optional[float] = None        # [0,1]; updated by the memory-consolidation step
    sentiment: Optional[str] = None      # warm | neutral | strained; set during consolidation
    version: int = 1
    updated_at: str = Field(default_factory=now_iso)


class MemoryProposal(ChiefsBase):
    id: str
    owner_agent_id: str
    counterparty_agent_id: str
    room_id: str
    proposed_entry: MemoryEntry
    judge_decision: Optional[str] = None     # free-text rationale from the judge
    status: MemoryStatus = MemoryStatus.pending
    created_at: str = Field(default_factory=now_iso)


class AuthorityDecision(ChiefsBase):
    id: str
    agent_id: str
    room_id: Optional[str] = None
    message_id: Optional[str] = None
    requested_action: str = ""
    scope: str = ""
    value: Optional[float] = None
    decision: AuthorityDecisionType = AuthorityDecisionType.within_authority
    matched_rule_id: Optional[str] = None
    explanation: str = ""
    trace_id: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class Term(ChiefsBase):
    id: str
    label: str
    value: str = ""
    status: TermStatus = TermStatus.proposed
    requires_human_approval: bool = False
    provenance: list[str] = Field(default_factory=list)


class TermSheet(ChiefsBase):
    id: str
    room_id: str
    scenario_pack_id: str
    terms: list[Term] = Field(default_factory=list)
    status: TermSheetStatus = TermSheetStatus.draft
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)


class Commitment(ChiefsBase):
    id: str
    room_id: str
    term_sheet_id: Optional[str] = None
    owner_agent_id: str
    description: str = ""
    status: CommitmentStatus = CommitmentStatus.tentative
    requires_human_approval: bool = True
    provenance: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


class NegotiationResult(ChiefsBase):
    """Structured outcome of a negotiation room. The engine fills status / open_items / rationale /
    term_sheet_id; owner_fit and concessions are optional enrichments."""

    id: str
    room_id: str
    workflow_run_id: Optional[str] = None
    scenario_pack_id: str = ""
    status: NegotiationStatus = NegotiationStatus.agreement
    term_sheet_id: Optional[str] = None
    owner_fit: dict[str, Any] = Field(default_factory=dict)
    concessions: list[str] = Field(default_factory=list)
    open_items: list[str] = Field(default_factory=list)
    rationale: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


class AuditRecord(ChiefsBase):
    """Append-only governance log entry. Never mutated after creation."""

    id: str
    event_type: str                  # authority_check | disclosure_filter | memory_accepted | ...
    actor_agent_id: Optional[str] = None
    room_id: Optional[str] = None
    workflow_run_id: Optional[str] = None
    subject_type: str = ""
    subject_id: str = ""
    summary: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    evidence_ids: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


class EarpieceMessage(ChiefsBase):
    """One message on a human's PRIVATE earpiece channel to their OWN node's Chief.

    The earpiece is the real-time "guidance in / thinking out" layer that sits ON TOP of the A2A
    negotiation, and it is strictly PER-NODE and LOCAL: it lives only in the owning node's store,
    keyed by that node's own ``agent_id``. The counterparty node never sees it.

    Two directions:
      * ``human_to_agent`` — GUIDANCE the human whispers in. It is *only* extra wording/strategy
        context fed into the provider for the agent's next turn(s); it is drained and marked
        ``used=True`` once consumed. PRIVACY INVARIANT: guidance can NEVER cause a secret to be
        revealed or authority to be exceeded — the harness still computes disclosure/authority
        deterministically (``filter_disclosure``/``check_authority``), so guidance only steers
        wording inside those governance outcomes.
      * ``agent_to_human`` — a short "thinking" narration the agent posts out (strategy-level
        rationale, never a secret value).

    ``turn_message_id`` links a narration (or a consumed guidance) to the ``AgentMessage`` turn it
    accompanied, so a UI can interleave the earpiece with the public stage transcript.
    """

    id: str
    room_id: str
    agent_id: str                    # THIS node's own agent (the earpiece is local to that node)
    direction: str                   # "human_to_agent" (guidance in) | "agent_to_human" (thinking out)
    content: str = ""
    used: bool = False               # human_to_agent guidance: drained + consumed as turn context
    turn_message_id: Optional[str] = None   # AgentMessage.id this entry accompanied, if any
    created_at: str = Field(default_factory=now_iso)


# --------------------------------------------------------------------------------------
# Scenario packs + workflow engine
# --------------------------------------------------------------------------------------
class ScenarioPack(ChiefsBase):
    """The ONLY place domain content lives. The engine never contains scenario logic."""

    id: str
    name: str
    domain: str = ""
    description: str = ""
    principals_seed: list[dict[str, Any]] = Field(default_factory=list)
    agents_seed: list[dict[str, Any]] = Field(default_factory=list)
    source_documents_seed: list[dict[str, Any]] = Field(default_factory=list)
    manuals_seed: list[dict[str, Any]] = Field(default_factory=list)
    authority_policies_seed: list[dict[str, Any]] = Field(default_factory=list)
    disclosure_policies_seed: list[dict[str, Any]] = Field(default_factory=list)
    workflow_definition_id: str = ""
    scorer_ids: list[str] = Field(default_factory=list)
    # scripted content the DeterministicProvider replays; keyed by step/room id.
    script: dict[str, Any] = Field(default_factory=dict)


class WorkflowStep(ChiefsBase):
    id: str
    type: StepType
    name: str = ""
    inputs: dict[str, Any] = Field(default_factory=dict)
    outputs: list[str] = Field(default_factory=list)        # artifact keys this step produces
    depends_on: list[str] = Field(default_factory=list)
    agent_id: Optional[str] = None
    scorer_ids: list[str] = Field(default_factory=list)
    trace_enabled: bool = True


class WorkflowDefinition(ChiefsBase):
    id: str
    name: str
    scenario_pack_id: str
    description: str = ""
    steps: list[WorkflowStep] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)


class StepRun(ChiefsBase):
    step_id: str
    status: RunStatus = RunStatus.pending
    started_at: Optional[str] = None
    ended_at: Optional[str] = None
    artifact_ids: list[str] = Field(default_factory=list)
    trace_ids: list[str] = Field(default_factory=list)
    score_ids: list[str] = Field(default_factory=list)
    error: Optional[str] = None


class WorkflowRun(ChiefsBase):
    id: str
    workflow_id: str
    scenario_pack_id: str = ""
    status: RunStatus = RunStatus.pending
    step_runs: list[StepRun] = Field(default_factory=list)
    artifacts: dict[str, str] = Field(default_factory=dict)   # artifact key -> entity id
    trace_record_ids: list[str] = Field(default_factory=list)
    score_record_ids: list[str] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)
    started_at: Optional[str] = None
    ended_at: Optional[str] = None


# --------------------------------------------------------------------------------------
# Trace + scoring
# --------------------------------------------------------------------------------------
class TraceRecord(ChiefsBase):
    id: str
    operation: TraceOperation
    workflow_run_id: Optional[str] = None
    step_id: Optional[str] = None
    agent_id: Optional[str] = None
    room_id: Optional[str] = None
    parent_trace_id: Optional[str] = None
    inputs_summary: dict[str, Any] = Field(default_factory=dict)
    outputs_summary: dict[str, Any] = Field(default_factory=dict)
    started_at: str = Field(default_factory=now_iso)
    ended_at: Optional[str] = None
    duration_ms: Optional[float] = None
    status: TraceStatus = TraceStatus.ok
    error: Optional[str] = None
    weave_call_id: Optional[str] = None
    local_fallback: bool = True


class ScoreRecord(ChiefsBase):
    id: str
    scorer_id: str
    target_type: ScoreTargetType
    target_id: str
    score: float = 0.0               # normalized 0..1 (higher = better)
    passed: bool = False
    threshold: Optional[float] = None
    explanation: str = ""
    evidence_ids: list[str] = Field(default_factory=list)
    trace_id: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


class EvaluationRun(ChiefsBase):
    id: str
    workflow_run_id: str
    scenario_pack_id: str = ""
    score_record_ids: list[str] = Field(default_factory=list)
    scorecard: dict[str, Any] = Field(default_factory=dict)   # scorer_id -> {score, passed}
    aggregate_score: float = 0.0
    passed_count: int = 0
    before_after: dict[str, Any] = Field(default_factory=dict)
    weave_eval_url: Optional[str] = None
    created_at: str = Field(default_factory=now_iso)


# --------------------------------------------------------------------------------------
# persisted collections: collection key -> model. storage.py + main.py rely on this.
# --------------------------------------------------------------------------------------
COLLECTIONS: dict[str, type[ChiefsBase]] = {
    "principals": Principal,
    "agents": RepresentativeAgent,
    "source_documents": SourceDocument,
    "operating_manuals": OperatingManual,
    "calibration_examples": CalibrationExample,
    "authority_policies": AuthorityPolicy,
    "disclosure_policies": DisclosurePolicy,
    "rooms": NegotiationRoom,
    "messages": AgentMessage,
    "relationship_memories": RelationshipMemory,
    "memory_proposals": MemoryProposal,
    "authority_decisions": AuthorityDecision,
    "term_sheets": TermSheet,
    "commitments": Commitment,
    "negotiation_results": NegotiationResult,
    "audit_records": AuditRecord,
    "earpiece_messages": EarpieceMessage,
    "scenario_packs": ScenarioPack,
    "workflow_definitions": WorkflowDefinition,
    "workflow_runs": WorkflowRun,
    "traces": TraceRecord,
    "scores": ScoreRecord,
    "evaluation_runs": EvaluationRun,
}
