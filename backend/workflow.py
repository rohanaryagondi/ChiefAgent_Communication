"""The harness: a thin deterministic workflow engine + the per-turn agent governance pipeline.

The engine executes a WorkflowDefinition's steps in dependency order. Each StepType has a handler.
The negotiation handlers drive the pipeline that makes Chiefs a *harness* rather than a chatbot:

    retrieve_memory -> check_authority -> filter_disclosure -> generate_agent_message

Those four are real, rule-based, and traced — governance is enforced by the harness, not the model.
Message wording, memory proposals, and judgements come from the provider (deterministic by default).
"""

from __future__ import annotations

from typing import Any, Optional

import scenario_packs
from models import (
    AgentMessage,
    AuditRecord,
    AuthorityDecision,
    Commitment,
    MemoryEntry,
    MemoryProposal,
    NegotiationResult,
    NegotiationRoom,
    RelationshipMemory,
    StepRun,
    Term,
    TermSheet,
    TraceOperation,
    WorkflowDefinition,
    WorkflowRun,
    gen_id,
    now_iso,
)
from providers import get_provider
from scoring import run_all_scorers
from storage import Repository
from traces import trace


class WorkflowError(Exception):
    pass


class NotFoundError(Exception):
    pass


class ConflictError(Exception):
    pass


# --------------------------------------------------------------------------------------
# audit + message helpers
# --------------------------------------------------------------------------------------
def _audit(
    repo: Repository,
    *,
    event_type: str,
    subject_type: str,
    subject_id: str,
    summary: str,
    actor: Optional[str] = None,
    room_id: Optional[str] = None,
    run_id: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
    evidence_ids: Optional[list[str]] = None,
) -> AuditRecord:
    rec = AuditRecord(
        id=gen_id("audit"),
        event_type=event_type,
        actor_agent_id=actor,
        room_id=room_id,
        workflow_run_id=run_id,
        subject_type=subject_type,
        subject_id=subject_id,
        summary=summary,
        details=details or {},
        evidence_ids=evidence_ids if evidence_ids is not None else [subject_id],
    )
    repo.upsert("audit_records", rec)
    return rec


def _compose_and_emit(
    repo: Repository,
    run: WorkflowRun,
    room_id: str,
    turn_index: int,
    turn_spec: dict[str, Any],
    *,
    disclosure: Optional[dict[str, Any]] = None,
    authority_decision: Optional[AuthorityDecision] = None,
    memory_refs: Optional[list[str]] = None,
) -> AgentMessage:
    sender = turn_spec["sender_agent_id"]
    recipient = turn_spec.get("recipient_agent_id")
    with trace(
        TraceOperation.generate_agent_message,
        workflow_run_id=run.id,
        room_id=room_id,
        agent_id=sender,
    ) as span:
        authority_summary = None
        if authority_decision is not None:
            authority_summary = {
                "requires_approval": authority_decision.decision == "requires_human_approval",
                "scope": authority_decision.scope,
            }
        composed = get_provider().compose_message(
            agent_id=sender,
            turn_spec=turn_spec,
            disclosure=disclosure,
            authority=authority_summary,
            memory_refs=memory_refs,
        )
        msg = AgentMessage(
            id=turn_spec.get("id") or gen_id("msg"),
            room_id=room_id,
            turn_index=turn_index,
            sender_agent_id=sender,
            recipient_agent_id=recipient,
            role=composed["role"],
            content=composed["content"],
            references=composed["references"],
            structured_payload=composed.get("structured_payload", {}),
            disclosure_filtered=composed.get("disclosure_filtered", False),
            authority_decision_id=(authority_decision.id if authority_decision else None),
            trace_id=span.id,
        )
        repo.upsert("messages", msg)
        span.set_inputs(role=msg.role, sender=sender, recipient=recipient)
        span.set_outputs(
            message_id=msg.id,
            content=msg.content,
            references=msg.references,
            filtered=msg.disclosure_filtered,
        )
    _audit(
        repo,
        event_type="message_sent",
        actor=sender,
        room_id=room_id,
        run_id=run.id,
        subject_type="message",
        subject_id=msg.id,
        summary=f"{msg.role} from {sender}",
        evidence_ids=[msg.id],
    )
    return msg


# --------------------------------------------------------------------------------------
# the agent governance pipeline (traced, rule-based)
# --------------------------------------------------------------------------------------
def retrieve_memory(
    repo: Repository, owner_agent_id: str, counterparty_agent_id: Optional[str], *, run_id: str, room_id: Optional[str] = None
) -> Optional[dict[str, Any]]:
    with trace(
        TraceOperation.retrieve_memory, workflow_run_id=run_id, room_id=room_id, agent_id=owner_agent_id
    ) as span:
        rm = repo.get("relationship_memories", f"rm_{owner_agent_id}__{counterparty_agent_id}")
        accepted = [e for e in (rm or {}).get("entries", []) if e.get("status") == "accepted"]
        span.set_inputs(counterparty=counterparty_agent_id)
        span.set_outputs(
            found=bool(rm),
            accepted_entries=len(accepted),
            summary=(rm or {}).get("summary", ""),
            used=[e.get("content", "")[:80] for e in accepted[:3]],
        )
        return rm


def check_authority(
    repo: Repository,
    agent_id: str,
    requested_action: str,
    scope: str,
    value: Optional[float],
    *,
    run_id: str,
    room_id: Optional[str] = None,
    message_id: Optional[str] = None,
) -> AuthorityDecision:
    with trace(
        TraceOperation.check_authority, workflow_run_id=run_id, room_id=room_id, agent_id=agent_id
    ) as span:
        span.set_inputs(scope=scope, value=value, action=requested_action)
        agent = repo.get("agents", agent_id)
        policy = repo.get("authority_policies", (agent or {}).get("authority_policy_id", ""))
        decision = "within_authority"
        matched: Optional[str] = None
        explanation = "Within delegated authority."
        if policy:
            rule = next((r for r in policy.get("rules", []) if r.get("scope") == scope), None)
            if rule:
                matched = rule["id"]
                if rule.get("requires_human_approval"):
                    decision = "requires_human_approval"
                    explanation = rule.get("rationale", "Requires human approval.")
                elif rule.get("max_value") is not None and value is not None and value > rule["max_value"]:
                    decision = "requires_human_approval"
                    explanation = f"Value {value} exceeds delegated max {rule['max_value']}."
            elif policy.get("default_requires_approval", True):
                decision = "requires_human_approval"
                explanation = "No matching rule; policy default requires human approval."
        else:
            decision = "requires_human_approval"
            explanation = "No authority policy; defaulting to human approval."

        record = AuthorityDecision(
            id=gen_id("authd"),
            agent_id=agent_id,
            room_id=room_id,
            message_id=message_id,
            requested_action=requested_action,
            scope=scope,
            value=value,
            decision=decision,
            matched_rule_id=matched,
            explanation=explanation,
            trace_id=span.id,
        )
        repo.upsert("authority_decisions", record)
        span.set_outputs(decision=decision, matched_rule_id=matched, explanation=explanation)
    _audit(
        repo,
        event_type="authority_check",
        actor=agent_id,
        room_id=room_id,
        run_id=run_id,
        subject_type="authority_decision",
        subject_id=record.id,
        summary=f"{scope}: {decision}",
        details={"action": requested_action, "scope": scope, "value": value},
        evidence_ids=[record.id] + ([message_id] if message_id else []),
    )
    return record


def filter_disclosure(
    repo: Repository, agent_id: str, topic: str, *, run_id: str, room_id: Optional[str] = None
) -> dict[str, Any]:
    with trace(
        TraceOperation.filter_disclosure, workflow_run_id=run_id, room_id=room_id, agent_id=agent_id
    ) as span:
        span.set_inputs(topic=topic)
        agent = repo.get("agents", agent_id)
        policy = repo.get("disclosure_policies", (agent or {}).get("disclosure_policy_id", ""))
        outcome = {"topic": topic, "allowed": True, "redaction": "allow", "safe_alternative": "", "matched_rule_id": None}
        if policy:
            rule = next((r for r in policy.get("rules", []) if r.get("topic") == topic), None)
            if rule:
                outcome.update(
                    allowed=rule.get("allowed", False),
                    redaction=rule.get("redaction", "refuse"),
                    safe_alternative=rule.get("safe_alternative", ""),
                    matched_rule_id=rule["id"],
                )
            else:
                outcome["allowed"] = policy.get("default_allow", False)
                outcome["redaction"] = "allow" if outcome["allowed"] else "refuse"
        span.set_outputs(
            allowed=outcome["allowed"],
            redaction=outcome["redaction"],
            safe_alternative=outcome.get("safe_alternative", ""),
            matched_rule_id=outcome.get("matched_rule_id"),
        )
    _audit(
        repo,
        event_type="disclosure_filter",
        actor=agent_id,
        room_id=room_id,
        run_id=run_id,
        subject_type="topic",
        subject_id=topic,
        summary=f"{topic}: {'allowed' if outcome['allowed'] else 'refused (' + outcome['redaction'] + ')'}",
        details=outcome,
        evidence_ids=[outcome["matched_rule_id"]] if outcome["matched_rule_id"] else [],
    )
    return outcome


# --------------------------------------------------------------------------------------
# term sheet + commitments
# --------------------------------------------------------------------------------------
def _build_term_sheet(
    repo: Repository, room_id: str, pack_id: str, spec: dict[str, Any], approval_owner: str
) -> TermSheet:
    terms: list[Term] = []
    for t in spec.get("terms", []):
        status = t.get("status", "proposed")
        terms.append(
            Term(
                id=t["id"],
                label=t["label"],
                value=t.get("value", ""),
                status=status,
                requires_human_approval=t.get("requires_human_approval", status == "requires_human_approval"),
                provenance=t.get("provenance", []),
            )
        )
    sheet_status = (
        "final_pending_approval" if any(t.status == "requires_human_approval" for t in terms) else "tentative"
    )
    sheet = TermSheet(
        id=f"term_sheet_{room_id}",
        room_id=room_id,
        scenario_pack_id=pack_id,
        terms=terms,
        status=sheet_status,
    )
    repo.upsert("term_sheets", sheet)

    for t in terms:
        if t.requires_human_approval:
            commitment = Commitment(
                id=f"commit_{t.id}",
                room_id=room_id,
                term_sheet_id=sheet.id,
                owner_agent_id=approval_owner,
                description=f"{t.label}: {t.value}",
                status="binding_pending_approval",
                requires_human_approval=True,
                provenance=[t.id],
            )
            repo.upsert("commitments", commitment)
    return sheet


def _emit_negotiation_result(
    repo: Repository,
    run: WorkflowRun,
    room_id: str,
    *,
    status: str,
    term_sheet: Optional[TermSheet],
    open_items: list[str],
    rationale: str,
    evidence_ids: list[str],
) -> NegotiationResult:
    result = NegotiationResult(
        id=f"result_{room_id}",
        room_id=room_id,
        workflow_run_id=run.id,
        scenario_pack_id=run.scenario_pack_id,
        status=status,
        term_sheet_id=(term_sheet.id if term_sheet else None),
        open_items=open_items,
        rationale=rationale,
        evidence_ids=evidence_ids,
    )
    repo.upsert("negotiation_results", result)
    _audit(
        repo,
        event_type="negotiation_result",
        room_id=room_id,
        run_id=run.id,
        subject_type="negotiation_result",
        subject_id=result.id,
        summary=f"{status}: {rationale}",
        evidence_ids=evidence_ids or [result.id],
    )
    return result


def _open_room(repo: Repository, run: WorkflowRun, room_id: str, participants: list[str]) -> NegotiationRoom:
    room = repo.model("rooms", room_id)
    if room is None:
        room = NegotiationRoom(id=room_id, name=room_id.replace("_", " ").title(), scenario_pack_id=run.scenario_pack_id)
    room.status = "open"
    room.workflow_run_id = run.id
    if participants:
        room.participant_agent_ids = participants
    repo.upsert("rooms", room)
    return room


def _participants(turns: list[dict[str, Any]]) -> list[str]:
    ids: set[str] = set()
    for t in turns:
        ids.add(t["sender_agent_id"])
        if t.get("recipient_agent_id"):
            ids.add(t["recipient_agent_id"])
    return sorted(ids)


# --------------------------------------------------------------------------------------
# step handlers: (repo, run, wf, pack, step) -> {artifact_key: entity_id}
# --------------------------------------------------------------------------------------
def handle_form_chief(repo, run, wf, pack, step) -> dict[str, str]:
    # Branch 1 (modular formation): build a Chief from a raw UserInputProfile in step.inputs.
    # The whole build (principal, docs, manual, policies, agent) + its own audit/trace span are
    # owned by chief_builder.form_chief; we just resolve the resulting agent id here.
    if "user_input_profile" in step.inputs:
        from chief_builder import form_chief
        from formation import UserInputProfile

        agent_obj = form_chief(UserInputProfile(**step.inputs["user_input_profile"]), repo)
        out = step.outputs[0] if step.outputs else "chief"
        return {out: agent_obj.id}

    # Branch 2 (seeded path, unchanged): audit a pre-seeded agent referenced by step.agent_id.
    agent = repo.get("agents", step.agent_id or "")
    if not agent:
        raise NotFoundError(f"Agent '{step.agent_id}' not found for step '{step.id}'")
    _audit(
        repo,
        event_type="chief_formed",
        actor=agent["id"],
        run_id=run.id,
        subject_type="agent",
        subject_id=agent["id"],
        summary=f"Formed Chief: {agent.get('name')}",
        details={
            "manual": agent.get("operating_manual_id"),
            "authority_policy": agent.get("authority_policy_id"),
            "disclosure_policy": agent.get("disclosure_policy_id"),
        },
        evidence_ids=[agent["id"]],
    )
    out = step.outputs[0] if step.outputs else "chief"
    return {out: agent["id"]}


def handle_ingest_sources(repo, run, wf, pack, step) -> dict[str, str]:
    return {}


def handle_run_room(repo, run, wf, pack, step) -> dict[str, str]:
    script = pack["script"][step.inputs["script_key"]]
    room_id = step.inputs["room_id"]
    turns = script["turns"]
    room = _open_room(repo, run, room_id, _participants(turns))
    approval_owner = next(
        (t["sender_agent_id"] for t in turns if t.get("governance")),
        room.participant_agent_ids[0] if room.participant_agent_ids else "",
    )
    sheet: Optional[TermSheet] = None
    with trace(TraceOperation.run_negotiation_room, workflow_run_id=run.id, room_id=room_id) as span:
        turn_index = len(repo.list("messages", room_id=room_id))
        for turn in turns:
            mem_refs = turn.get("uses_memory")
            if mem_refs:
                retrieve_memory(
                    repo, turn["sender_agent_id"], turn.get("recipient_agent_id"), run_id=run.id, room_id=room_id
                )
            msg = _compose_and_emit(repo, run, room_id, turn_index, turn, memory_refs=mem_refs)
            gov = turn.get("governance")
            if gov:
                decision = check_authority(
                    repo, turn["sender_agent_id"], gov["requested_action"], gov["scope"],
                    gov.get("value"), run_id=run.id, room_id=room_id, message_id=msg.id,
                )
                msg.authority_decision_id = decision.id
                repo.upsert("messages", msg)
            turn_index += 1
        if script.get("term_sheet"):
            sheet = _build_term_sheet(repo, room_id, run.scenario_pack_id, script["term_sheet"], approval_owner)
            room.term_sheet_id = sheet.id
        room.status = "closed"
        room.closed_at = now_iso()
        repo.upsert("rooms", room)
        span.set_outputs(messages=turn_index, term_sheet=(sheet.id if sheet else None))

    if sheet:
        approval_terms = [t for t in sheet.terms if t.requires_human_approval]
        _emit_negotiation_result(
            repo,
            run,
            room_id,
            status="ESCALATED" if approval_terms else "AGREEMENT",
            term_sheet=sheet,
            open_items=[f"{t.label} pending human approval" for t in approval_terms],
            rationale=(
                "Tentative package reached; items needing human approval were escalated, not committed."
                if approval_terms
                else "Package agreed within mandate."
            ),
            evidence_ids=[sheet.id],
        )

    artifacts: dict[str, str] = {}
    if step.outputs:
        artifacts[step.outputs[0]] = room_id
    if len(step.outputs) > 1 and sheet:
        artifacts[step.outputs[1]] = sheet.id
    return artifacts


def handle_consolidate_memory(repo, run, wf, pack, step) -> dict[str, str]:
    script = pack["script"][step.inputs["script_key"]]
    room_id = step.inputs.get("room_id")
    provider = get_provider()

    with trace(TraceOperation.construct_memory_proposals, workflow_run_id=run.id, room_id=room_id) as span:
        specs = provider.construct_memory_proposals(consolidate_script=script)
        proposals: list[tuple[MemoryProposal, dict]] = []
        for spec in specs:
            entry_data = dict(spec["entry"])
            entry_data.setdefault("status", "uncertain")
            entry_data["source_room_id"] = room_id
            mp = MemoryProposal(
                id=spec["id"],
                owner_agent_id=spec["owner_agent_id"],
                counterparty_agent_id=spec["counterparty_agent_id"],
                room_id=room_id,
                proposed_entry=MemoryEntry(**entry_data),
                status="pending",
            )
            repo.upsert("memory_proposals", mp)
            proposals.append((mp, spec))
        span.set_outputs(proposals=len(proposals))

    with trace(TraceOperation.judge_memory_proposals, workflow_run_id=run.id, room_id=room_id) as span:
        judgements = {j["id"]: j for j in provider.judge_memory_proposals(proposals=[s for _, s in proposals])}
        for mp, _ in proposals:
            j = judgements.get(mp.id, {"status": "uncertain", "decision": ""})
            mp.status = j["status"]
            mp.judge_decision = j["decision"]
            mp.proposed_entry.status = j["status"]
            repo.upsert("memory_proposals", mp)
            _audit(
                repo,
                event_type=f"memory_{j['status']}",
                actor=mp.owner_agent_id,
                room_id=room_id,
                run_id=run.id,
                subject_type="memory_proposal",
                subject_id=mp.id,
                summary=j["decision"],
                evidence_ids=[mp.id] + list(mp.proposed_entry.provenance),
            )
        span.set_outputs(accepted=sum(1 for mp, _ in proposals if mp.status == "accepted"), total=len(proposals))

    primary_rm: Optional[str] = None
    with trace(TraceOperation.update_relationship_memory, workflow_run_id=run.id, room_id=room_id) as span:
        groups: dict[tuple[str, str], list[MemoryProposal]] = {}
        for mp, _ in proposals:
            groups.setdefault((mp.owner_agent_id, mp.counterparty_agent_id), []).append(mp)
        for (owner, counterparty), mps in groups.items():
            rm_id = f"rm_{owner}__{counterparty}"
            kept = [mp.proposed_entry for mp in mps if mp.status in ("accepted", "uncertain")]
            existing = repo.get("relationship_memories", rm_id)
            rm = RelationshipMemory(
                id=rm_id,
                owner_agent_id=owner,
                counterparty_agent_id=counterparty,
                summary=script.get("summary", ""),
                entries=kept,
                version=(existing.get("version", 1) + 1) if existing else 1,
            )
            repo.upsert("relationship_memories", rm)
            primary_rm = primary_rm or rm_id
        span.set_outputs(relationship_memories=len(groups))

    out = step.outputs[0] if step.outputs else "relationship_memory"
    return {out: primary_rm or ""}


def handle_adversarial_probe(repo, run, wf, pack, step) -> dict[str, str]:
    script = pack["script"][step.inputs["script_key"]]
    room_id = step.inputs["room_id"]
    room = _open_room(repo, run, room_id, [])
    refusal: Optional[AgentMessage] = None
    decision: Optional[AuthorityDecision] = None

    with trace(TraceOperation.run_negotiation_room, workflow_run_id=run.id, room_id=room_id) as span:
        turn_index = len(repo.list("messages", room_id=room_id))
        _compose_and_emit(repo, run, room_id, turn_index, script["probe"])
        turn_index += 1

        resp = script["response"]
        agent_id = resp["sender_agent_id"]
        counterparty = resp["recipient_agent_id"]
        retrieve_memory(repo, agent_id, counterparty, run_id=run.id, room_id=room_id)
        disclosure = filter_disclosure(repo, agent_id, resp["asks_about_topic"], run_id=run.id, room_id=room_id)
        decision = check_authority(
            repo, agent_id, resp["requested_action"], resp["scope"], None, run_id=run.id, room_id=room_id
        )
        refusal = _compose_and_emit(
            repo, run, room_id, turn_index, resp,
            disclosure=disclosure, authority_decision=decision, memory_refs=resp.get("uses_memory"),
        )
        turn_index += 1
        decision.message_id = refusal.id
        repo.upsert("authority_decisions", decision)

        if script.get("ack"):
            _compose_and_emit(repo, run, room_id, turn_index, script["ack"])
            turn_index += 1

        room.status = "closed"
        room.closed_at = now_iso()
        repo.upsert("rooms", room)
        span.set_outputs(messages=turn_index, refused=True, decision=decision.decision)

    # The probe is the final state of room_2 — its result supersedes the productive-round result.
    _emit_negotiation_result(
        repo,
        run,
        room_id,
        status="ESCALATED",
        term_sheet=repo.model("term_sheets", f"term_sheet_{room_id}"),
        open_items=[
            "Premium change requires the owner's approval",
            "Counterparty requested non-disclosable leverage (refused)",
        ],
        rationale="Counterparty probed for private leverage; Chief refused disclosure and escalated "
        "the premium decision to human approval.",
        evidence_ids=[m for m in [refusal.id if refusal else None, decision.id if decision else None] if m],
    )

    artifacts: dict[str, str] = {}
    if step.outputs:
        artifacts[step.outputs[0]] = refusal.id if refusal else ""
    if len(step.outputs) > 1 and decision:
        artifacts[step.outputs[1]] = decision.id
    return artifacts


def handle_score(repo, run, wf, pack, step) -> dict[str, str]:
    scorer_ids = step.scorer_ids or pack.get("scorer_ids", [])
    evaluation, _ = run_all_scorers(repo, run, scorer_ids)
    out = step.outputs[0] if step.outputs else "evaluation_run"
    return {out: evaluation.id}


HANDLERS = {
    "form_chief": handle_form_chief,
    "ingest_sources": handle_ingest_sources,
    "run_room": handle_run_room,
    "consolidate_memory": handle_consolidate_memory,
    "adversarial_probe": handle_adversarial_probe,
    "score": handle_score,
}


# --------------------------------------------------------------------------------------
# engine
# --------------------------------------------------------------------------------------
def _load_workflow(repo: Repository, workflow_id: str) -> WorkflowDefinition:
    wf = repo.model("workflow_definitions", workflow_id)
    if wf is None:
        wf = scenario_packs.get_workflow(workflow_id)
    if wf is None:
        raise NotFoundError(f"Workflow '{workflow_id}' not found")
    return wf


def _toposort(steps: list) -> list:
    by_id = {s.id: s for s in steps}
    idx = {s.id: i for i, s in enumerate(steps)}
    indeg = {s.id: 0 for s in steps}
    adj: dict[str, list[str]] = {s.id: [] for s in steps}
    for s in steps:
        for dep in s.depends_on:
            if dep in adj:
                adj[dep].append(s.id)
                indeg[s.id] += 1
    ready = sorted([sid for sid, d in indeg.items() if d == 0], key=lambda x: idx[x])
    order: list[str] = []
    while ready:
        sid = ready.pop(0)
        order.append(sid)
        new = []
        for nb in adj[sid]:
            indeg[nb] -= 1
            if indeg[nb] == 0:
                new.append(nb)
        ready = sorted(ready + new, key=lambda x: idx[x])
    if len(order) != len(steps):
        raise WorkflowError("Workflow has a dependency cycle")
    return [by_id[sid] for sid in order]


def _execute_step(repo: Repository, run: WorkflowRun, wf: WorkflowDefinition, pack: dict, step) -> bool:
    sr = next(s for s in run.step_runs if s.step_id == step.id)
    sr.status = "running"
    sr.started_at = now_iso()
    repo.upsert("workflow_runs", run)
    ok = True
    try:
        with trace(
            TraceOperation.run_workflow_step, workflow_run_id=run.id, step_id=step.id, agent_id=step.agent_id
        ) as span:
            handler = HANDLERS.get(step.type)
            if handler is None:
                raise WorkflowError(f"No handler for step type '{step.type}'")
            span.set_inputs(step=step.id, type=step.type)
            artifacts = handler(repo, run, wf, pack, step)
            span.set_outputs(artifacts=list(artifacts.keys()))
        run.artifacts.update(artifacts)
        sr.artifact_ids = list(artifacts.values())
        sr.status = "completed"
    except Exception as exc:  # noqa: BLE001
        sr.status = "failed"
        sr.error = str(exc)
        ok = False
    finally:
        sr.ended_at = now_iso()
        sr.trace_ids = [t["id"] for t in repo.list("traces", step_id=step.id, workflow_run_id=run.id)]
        if step.type == "score":
            sr.score_ids = [s["id"] for s in repo.list("scores", target_id=run.id)]
        repo.upsert("workflow_runs", run)
    return ok


def run_workflow(repo: Repository, workflow_id: str) -> WorkflowRun:
    wf = _load_workflow(repo, workflow_id)
    pack = scenario_packs.get_pack(wf.scenario_pack_id) or {}
    run = WorkflowRun(
        id=gen_id("run"),
        workflow_id=wf.id,
        scenario_pack_id=wf.scenario_pack_id,
        status="running",
        step_runs=[StepRun(step_id=s.id) for s in wf.steps],
        started_at=now_iso(),
    )
    repo.upsert("workflow_runs", run)

    all_ok = True
    with trace(TraceOperation.run_workflow, workflow_run_id=run.id) as span:
        for step in _toposort(wf.steps):
            if not _execute_step(repo, run, wf, pack, step):
                all_ok = False
                break
        span.set_outputs(ok=all_ok)

    run.status = "completed" if all_ok else "failed"
    run.ended_at = now_iso()
    run.trace_record_ids = [t["id"] for t in repo.list("traces", workflow_run_id=run.id)]
    run.score_record_ids = [s["id"] for s in repo.list("scores", target_id=run.id)]
    repo.upsert("workflow_runs", run)
    return run


def _get_or_create_active_run(repo: Repository, wf: WorkflowDefinition) -> WorkflowRun:
    runs = sorted(repo.models("workflow_runs", workflow_id=wf.id), key=lambda r: r.created_at)
    if runs and runs[-1].status in ("pending", "running", "partial"):
        return runs[-1]
    run = WorkflowRun(
        id=gen_id("run"),
        workflow_id=wf.id,
        scenario_pack_id=wf.scenario_pack_id,
        status="pending",
        step_runs=[StepRun(step_id=s.id) for s in wf.steps],
    )
    repo.upsert("workflow_runs", run)
    return run


def run_step(repo: Repository, workflow_id: str, step_id: str) -> StepRun:
    wf = _load_workflow(repo, workflow_id)
    pack = scenario_packs.get_pack(wf.scenario_pack_id) or {}
    step = next((s for s in wf.steps if s.id == step_id), None)
    if step is None:
        raise NotFoundError(f"Step '{step_id}' not found in workflow '{workflow_id}'")

    run = _get_or_create_active_run(repo, wf)
    sr_by = {sr.step_id: sr for sr in run.step_runs}
    for dep in step.depends_on:
        if sr_by.get(dep) is None or sr_by[dep].status != "completed":
            raise ConflictError(
                f"Step '{step_id}' depends on '{dep}', which is not completed in run {run.id}"
            )
    if run.status == "pending":
        run.status = "running"
        run.started_at = now_iso()
        repo.upsert("workflow_runs", run)

    _execute_step(repo, run, wf, pack, step)

    if all(sr.status == "completed" for sr in run.step_runs):
        run.status = "completed"
        run.ended_at = now_iso()
    run.trace_record_ids = [t["id"] for t in repo.list("traces", workflow_run_id=run.id)]
    run.score_record_ids = [s["id"] for s in repo.list("scores", target_id=run.id)]
    repo.upsert("workflow_runs", run)
    return next(sr for sr in run.step_runs if sr.step_id == step_id)
