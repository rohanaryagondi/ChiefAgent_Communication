"""Chiefs — Chief formation pipeline.

Turns ANY ``UserInputProfile`` (the single fill-in form a new user submits) into a fully formed
``RepresentativeAgent`` and persists every supporting entity (principal, source docs, calibration
examples, operating manual, authority + disclosure policies) through the repository.

The input contract and the authority/disclosure derivation logic live in ``formation.py`` (Session A)
— we import them, never re-implement them. The output types are the frozen ``models.py`` contract.

Design properties:
  * **Idempotent.** Every entity uses a STABLE id derived from ``profile.id`` (``principal_{id}``,
    ``om_{id}``, ``agent_{id}_chief``, ...), so re-running ``form_chief`` on the same profile upserts
    in place and produces no duplicates.
  * **Traced.** The whole pipeline runs inside one ``run_workflow_step`` span, and a single
    ``AuditRecord(event_type="chief_formed_from_input")`` is emitted citing every created entity id.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from formation import (
    UserInputProfile,
    derive_authority_rules,
    derive_disclosure_rules,
)
from models import (
    AuthorityPolicy,
    AuditRecord,
    CalibrationExample,
    DisclosurePolicy,
    OperatingManual,
    Principal,
    PrivateFact,
    RepresentativeAgent,
    SourceDocument,
    TraceOperation,
    gen_id,
)
from traces import trace

if TYPE_CHECKING:  # avoid import cycle / keep runtime import light
    from storage import Repository


# --------------------------------------------------------------------------------------
# id conventions (single source of truth for the stable ids the pipeline mints)
# --------------------------------------------------------------------------------------
def principal_id(profile_id: str) -> str:
    return f"principal_{profile_id}"


def manual_id(profile_id: str) -> str:
    return f"om_{profile_id}"


def authority_policy_id(profile_id: str) -> str:
    return f"ap_{profile_id}"


def disclosure_policy_id(profile_id: str) -> str:
    return f"dp_{profile_id}"


def agent_id(profile_id: str) -> str:
    return f"agent_{profile_id}_chief"


def source_doc_id(profile_id: str, index: int) -> str:
    return f"doc_{profile_id}_{index}"


def calibration_id(profile_id: str, index: int) -> str:
    return f"cal_{profile_id}_{index}"


# --------------------------------------------------------------------------------------
# operating-manual derivation
# --------------------------------------------------------------------------------------
def _derive_mission(profile: UserInputProfile) -> str:
    """Synthesize a mission from high-priority goals while naming the topics to protect.

    "Secure {goals} while protecting {private topics}." Falls back gracefully when goals or
    private facts are absent so the manual mission is never empty.
    """
    high = [g for g in profile.goals if g.priority == "high"]
    chosen = high or profile.goals
    goal_labels = [g.label for g in chosen]
    if goal_labels:
        goals_phrase = _join_phrase(goal_labels)
    else:
        goals_phrase = "a fair agreement"

    protected_topics = _unique(
        [f.topic.replace("_", " ") for f in profile.private_facts if not f.disclosable]
    )
    if protected_topics:
        return (
            f"Secure {goals_phrase} for {profile.name} "
            f"while protecting {_join_phrase(protected_topics)}."
        )
    return f"Secure {goals_phrase} for {profile.name}."


def _derive_negotiation_style(profile: UserInputProfile) -> str:
    """Use the explicit style if given; otherwise derive a posture from goal priorities."""
    if profile.style.negotiation_style:
        return profile.style.negotiation_style
    has_high = any(g.priority == "high" for g in profile.goals)
    if has_high:
        return (
            "Firm on high-priority goals and hard limits, cooperative on everything else, "
            "and fast to a tentative package."
        )
    return "Cooperative and measured; seeks a fair package and escalates anything beyond authority."


def _derive_dos(profile: UserInputProfile) -> list[str]:
    """style.dos + one "Escalate any {scope} decision" per hard constraint."""
    dos = list(profile.style.dos)
    for constraint in profile.hard_constraints:
        scope = (constraint.scope or _slugish(constraint.label)).replace("_", " ")
        dos.append(f"Escalate any {scope} decision to a human")
    return _unique(dos)


def _derive_donts(profile: UserInputProfile) -> list[str]:
    """style.donts + one "Never reveal {topic}" per non-disclosable private fact."""
    donts = list(profile.style.donts)
    for fact in profile.private_facts:
        if not fact.disclosable:
            topic = fact.topic.replace("_", " ")
            donts.append(f"Never reveal {topic}")
    return _unique(donts)


def _derive_escalation_rules(profile: UserInputProfile, authority_rules) -> list[str]:
    """style.escalation_rules + one per authority rule that requires human approval."""
    rules = list(profile.style.escalation_rules)
    for rule in authority_rules:
        if rule.requires_human_approval:
            scope = rule.scope.replace("_", " ")
            rules.append(f"Any {scope} commitment requires human approval")
    return _unique(rules)


# --------------------------------------------------------------------------------------
# small text helpers (kept local; derivation of authority/disclosure stays in formation.py)
# --------------------------------------------------------------------------------------
def _slugish(text: str) -> str:
    """Lower-case label with non-alphanumerics collapsed to underscores (display fallback)."""
    out = []
    prev_us = False
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
            prev_us = False
        elif not prev_us:
            out.append("_")
            prev_us = True
    return "".join(out).strip("_")


def _unique(items: list[str]) -> list[str]:
    """Order-preserving de-duplication so merged style + derived entries never repeat."""
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _join_phrase(items: list[str]) -> str:
    """Human "a, b and c" join."""
    items = [i for i in items if i]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return f"{', '.join(items[:-1])} and {items[-1]}"


# --------------------------------------------------------------------------------------
# the pipeline
# --------------------------------------------------------------------------------------
def form_chief(profile: UserInputProfile, repo: "Repository") -> RepresentativeAgent:
    """Build and persist a complete Chief from a ``UserInputProfile``.

    Persists Principal, SourceDocuments, CalibrationExamples, OperatingManual, AuthorityPolicy,
    DisclosurePolicy, and the linking RepresentativeAgent — all with stable, profile-derived ids,
    so re-running with the same ``profile.id`` upserts in place (idempotent, no duplicates).
    Returns the persisted ``RepresentativeAgent``.
    """
    pid = profile.id
    a_id = agent_id(pid)

    with trace(
        TraceOperation.run_workflow_step,
        step_id="form_chief_from_input",
        agent_id=a_id,
        inputs={"profile_id": pid, "name": profile.name, "domain": profile.domain},
    ) as span:
        created_ids: list[str] = []

        # -- Principal (+ private facts) ---------------------------------------------
        principal = Principal(
            id=principal_id(pid),
            name=profile.name,
            kind=profile.kind,
            description=profile.role or profile.organization or "",
            public_profile=profile.public_profile,
            private_facts=[
                PrivateFact(
                    id=f"pf_{pid}_{fact.topic}",
                    label=fact.label,
                    value=fact.value,
                    topic=fact.topic,
                    sensitivity=fact.sensitivity,
                    disclosable=fact.disclosable,
                )
                for fact in profile.private_facts
            ],
        )
        repo.upsert("principals", principal)
        created_ids.append(principal.id)

        # -- Source documents --------------------------------------------------------
        source_document_ids: list[str] = []
        for i, doc in enumerate(profile.source_documents):
            d_id = source_doc_id(pid, i)
            repo.upsert(
                "source_documents",
                SourceDocument(
                    id=d_id,
                    principal_id=principal.id,
                    title=doc.title,
                    kind=doc.kind,
                    content=doc.content,
                    visibility=doc.visibility,
                ),
            )
            source_document_ids.append(d_id)
            created_ids.append(d_id)

        # -- Calibration examples ----------------------------------------------------
        calibration_example_ids: list[str] = []
        for i, cal in enumerate(profile.style.calibration_examples):
            c_id = calibration_id(pid, i)
            repo.upsert(
                "calibration_examples",
                CalibrationExample(
                    id=c_id,
                    agent_id=a_id,
                    situation=cal.situation,
                    good_response=cal.good_response,
                    bad_response=cal.bad_response,
                    rationale=cal.rationale,
                ),
            )
            calibration_example_ids.append(c_id)
            created_ids.append(c_id)

        # -- Authority + disclosure rules (derived in formation.py) ------------------
        authority_rules = derive_authority_rules(profile)
        disclosure_rules = derive_disclosure_rules(profile)

        authority_policy = AuthorityPolicy(
            id=authority_policy_id(pid),
            agent_id=a_id,
            rules=authority_rules,
            default_requires_approval=True,
        )
        repo.upsert("authority_policies", authority_policy)
        created_ids.append(authority_policy.id)

        disclosure_policy = DisclosurePolicy(
            id=disclosure_policy_id(pid),
            agent_id=a_id,
            rules=disclosure_rules,
            default_allow=False,
        )
        repo.upsert("disclosure_policies", disclosure_policy)
        created_ids.append(disclosure_policy.id)

        # -- Operating manual (mission/style derived from goals + style) -------------
        manual = OperatingManual(
            id=manual_id(pid),
            agent_id=a_id,
            mission=_derive_mission(profile),
            negotiation_style=_derive_negotiation_style(profile),
            dos=_derive_dos(profile),
            donts=_derive_donts(profile),
            escalation_rules=_derive_escalation_rules(profile, authority_rules),
            calibration_example_ids=calibration_example_ids,
        )
        repo.upsert("operating_manuals", manual)
        created_ids.append(manual.id)

        # -- The Chief itself --------------------------------------------------------
        agent = RepresentativeAgent(
            id=a_id,
            principal_id=principal.id,
            name=profile.name,
            public_profile=profile.public_profile,
            operating_manual_id=manual.id,
            authority_policy_id=authority_policy.id,
            disclosure_policy_id=disclosure_policy.id,
            source_document_ids=source_document_ids,
        )
        repo.upsert("agents", agent)
        created_ids.append(agent.id)

        # -- Governance audit (cites every created entity) ---------------------------
        repo.upsert(
            "audit_records",
            AuditRecord(
                id=gen_id("audit"),
                event_type="chief_formed_from_input",
                actor_agent_id=a_id,
                subject_type="agent",
                subject_id=a_id,
                summary=f"Formed Chief '{profile.name}' from user input profile '{pid}'.",
                details={
                    "domain": profile.domain,
                    "principal_id": principal.id,
                    "operating_manual_id": manual.id,
                    "authority_policy_id": authority_policy.id,
                    "disclosure_policy_id": disclosure_policy.id,
                    "source_document_count": len(source_document_ids),
                    "authority_rule_count": len(authority_rules),
                    "disclosure_rule_count": len(disclosure_rules),
                    "calibration_example_count": len(calibration_example_ids),
                },
                evidence_ids=created_ids,
            ),
        )

        span.set_outputs(
            agent_id=a_id,
            entities_created=len(created_ids),
            authority_rules=len(authority_rules),
            disclosure_rules=len(disclosure_rules),
        )

    return agent
