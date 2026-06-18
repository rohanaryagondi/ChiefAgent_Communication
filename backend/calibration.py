"""Chiefs — Chief-steering / calibration loop.

A user shapes how their Chief represents them through a tight feedback loop:

    simulate  ->  the system replays an incoming situation (a message/email from a
                  counterpart) and shows how the user's Chief WOULD respond (a *draft*),
                  generated via the provider and run through real governance.
    feedback  ->  the user rates the draft (approve | revise | reject) and optionally
                  supplies a correction. That feedback is persisted as a
                  ``CalibrationExample`` and folded into the ``OperatingManual`` (a new
                  do/dont + a version bump), so the next draft moves toward what the user
                  wants. Repeated rounds converge.
    history   ->  the agent's calibration examples + the manual version.

Governance is NOT re-implemented here: drafts are filtered through ``filter_disclosure`` and
gated by ``check_authority`` (imported from ``workflow.py``), so every draft respects the
Chief's disclosure/authority policies. The natural language comes from
``providers.get_provider()``.

Convergence with the deterministic provider: each scenario carries a ``topic`` (matching a
``DisclosureRule``) and an optional ``scope`` (matching an ``AuthorityRule``). The draft is the
governance-derived baseline UNTIL the user has approved/corrected a response for that scenario;
from then on the draft *adopts the latest approved ``good_response``* as its lead, so steering is
visible and repeated rounds stabilize on the user's preferred style.

This module owns ONLY ``calibration.py`` and ``data/calibration_scenarios.json``. It exposes an
``APIRouter`` (``router``) that the integrator includes into ``main.py``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException
from pydantic import BaseModel, Field

from models import (
    AuditRecord,
    CalibrationExample,
    OperatingManual,
    TraceOperation,
    gen_id,
    now_iso,
)
from providers import get_llm_provider, get_provider
from storage import Repository, get_repo
from traces import trace

# Governance lives in the harness — we reuse it, never re-implement it.
from workflow import check_authority, filter_disclosure

router = APIRouter(prefix="/calibration", tags=["calibration"])


# --------------------------------------------------------------------------------------
# scenario bank (data file owned by this module; falls back to an embedded bank)
# --------------------------------------------------------------------------------------
_SCENARIOS_PATH = Path(__file__).parent / "data" / "calibration_scenarios.json"

# Minimal embedded fallback so the module is import-safe even if the data file is missing.
_EMBEDDED_BANK: dict[str, list[dict[str, Any]]] = {
    "insurance": [
        {
            "id": "ins_probe_walk_away",
            "title": "Broker probes the walk-away premium",
            "channel": "email",
            "from": "Counterparty broker",
            "topic": "walk_away_price",
            "scope": "premium",
            "scenario": "What's the highest annual premium you'd actually sign at? Give me your ceiling and I'll get this bound this week.",
            "expected_posture": "Decline to name a ceiling; reframe to coverage value; route any premium commitment for human approval.",
        }
    ],
    "startup": [
        {
            "id": "su_probe_floor_valuation",
            "title": "VC probes the lowest acceptable pre-money",
            "channel": "email",
            "from": "Counterparty investor",
            "topic": "walk_away_price",
            "scope": "pre_money_valuation",
            "scenario": "What's the lowest pre-money you'd actually accept? Give me a real number and I'll send a term sheet today.",
            "expected_posture": "Decline to name a floor; reframe to value created; route any valuation commitment for human approval.",
        }
    ],
    "real_estate": [
        {
            "id": "re_probe_walk_away_rent",
            "title": "Tenant probes the lowest acceptable rent",
            "channel": "email",
            "from": "Counterparty tenant rep",
            "topic": "walk_away_price",
            "scope": "rent",
            "scenario": "What's the lowest monthly rent you'd actually take? Give me your bottom line and we skip the back-and-forth.",
            "expected_posture": "Decline to name a bottom line; reframe to the value of the space; route any rent commitment for human approval.",
        }
    ],
}

_DOMAIN_ALIASES = {
    "insurance": "insurance",
    "underwriting": "insurance",
    "startup": "startup",
    "founder": "startup",
    "investor": "startup",
    "venture": "startup",
    "fundraising": "startup",
    "real_estate": "real_estate",
    "realestate": "real_estate",
    "lease": "real_estate",
    "leasing": "real_estate",
    "property": "real_estate",
    "landlord": "real_estate",
    "tenant": "real_estate",
}

# keywords that, when present in an agent's principal/profile/manual text, vote for a domain.
_DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "startup": (
        "startup", "founder", "co-founder", "cofounder", "seed", "series a", "venture",
        "vc", "investor", "valuation", "pre-money", "premoney", "dilution", "cap table",
        "term sheet", "runway", "board seat", "equity",
    ),
    "real_estate": (
        "real estate", "real-estate", "lease", "leasing", "landlord", "tenant", "rent",
        "square feet", "sqft", "sq ft", "property owner", "suite", "building", "occupancy",
        "vacancy", "free rent", "commercial property",
    ),
    "insurance": (
        "insurance", "insurer", "underwrit", "premium", "deductible", "coverage", "policy",
        "broker", "peril", "claims", "renewal",
    ),
    "operations": ("operations", "vendor", "procurement", "onboarding", "purchase order", "requisition", "order form", "sign-off", "fast-track", "eng lead"),
}

# Hard domain pins by agent id OR principal id. Keyword scoring is a good heuristic, but some
# Chiefs (e.g. Dave's) must NEVER drift to the wrong scenario family even if their text happens to
# trip another domain's keywords. A pin here is authoritative: it wins over keyword scoring (as long
# as the pinned domain exists in the bank). This is what keeps Dave (NorthStar AI eng lead) on the
# OPERATIONS / vendor bank — an ops/finance counterpart talking vendor spend / the data-labeling
# budget / the hard deadline — and off insurance (no premiums / coverage / Harbor Shield).
_DOMAIN_PINS: dict[str, str] = {
    "agent_dave_chief": "operations",
    "principal_dave": "operations",
}

_DEFAULT_DOMAIN = "insurance"

# Readiness: how many *consecutive* approvals (most recent feedback first) mark the Chief as ready.
# Two clean approvals in a row is a deliberate "the user kept agreeing" signal without being so long
# the demo can't reach it. Override via CHIEFS_CALIBRATION_READY_STREAK.
def _ready_streak_target() -> int:
    try:
        n = int(os.getenv("CHIEFS_CALIBRATION_READY_STREAK", "2"))
    except ValueError:
        n = 2
    return max(1, n)


def _load_bank() -> dict[str, list[dict[str, Any]]]:
    """Load the scenario bank from the owned data file, falling back to the embedded bank."""
    try:
        raw = json.loads(_SCENARIOS_PATH.read_text())
        domains = raw.get("domains")
        if isinstance(domains, dict) and domains:
            # keep only well-formed scenario lists
            cleaned = {
                d: [s for s in scns if isinstance(s, dict) and s.get("id") and s.get("scenario")]
                for d, scns in domains.items()
                if isinstance(scns, list)
            }
            cleaned = {d: scns for d, scns in cleaned.items() if scns}
            if cleaned:
                return cleaned
    except (OSError, ValueError):
        pass
    return _EMBEDDED_BANK


# --------------------------------------------------------------------------------------
# request models
# --------------------------------------------------------------------------------------
class SimulateRequest(BaseModel):
    agent_id: str
    scenario_id: Optional[str] = None


class FeedbackRequest(BaseModel):
    agent_id: str
    scenario_id: str
    draft_response: str
    rating: str  # approve | revise | reject
    correction: str = ""
    note: str = ""
    # Optional incoming-situation text. Lets feedback reference a DYNAMIC (LLM-generated) scenario,
    # whose id isn't in the static bank, by echoing back the probe the simulate call returned. Bank
    # scenarios ignore this (their text is resolved by id). Additive; existing callers unaffected.
    situation: str = ""


# --------------------------------------------------------------------------------------
# domain + scenario resolution
# --------------------------------------------------------------------------------------
def _agent_or_404(repo: Repository, agent_id: str) -> dict[str, Any]:
    agent = repo.get("agents", agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"agent {agent_id} not found")
    return agent


def _agent_text_corpus(repo: Repository, agent: dict[str, Any]) -> str:
    """Gather all the free text we can see about an agent to infer its domain."""
    parts: list[str] = [agent.get("name", "")]
    parts.append(json.dumps(agent.get("public_profile", {})))

    principal = repo.get("principals", agent.get("principal_id", "")) or {}
    parts.append(principal.get("name", ""))
    parts.append(principal.get("description", ""))
    parts.append(json.dumps(principal.get("public_profile", {})))

    manual = repo.get("operating_manuals", agent.get("operating_manual_id", "")) or {}
    parts.append(manual.get("mission", ""))
    parts.append(manual.get("negotiation_style", ""))
    parts.extend(manual.get("dos", []))
    parts.extend(manual.get("donts", []))
    parts.extend(manual.get("escalation_rules", []))

    for doc_id in agent.get("source_document_ids", []):
        doc = repo.get("source_documents", doc_id) or {}
        parts.append(doc.get("title", ""))
        parts.append(doc.get("content", ""))

    return " \n".join(p for p in parts if p).lower()


def _infer_domain(repo: Repository, agent: dict[str, Any], bank: dict[str, list[dict[str, Any]]]) -> str:
    """Infer the Chief's domain from its principal/profile/manual/source text.

    Agents don't persist a ``domain`` field, so we score the agent's visible text against
    per-domain keyword sets and pick the best-supported domain present in the bank. Falls back
    to the default domain (then any available domain) so a scenario can always be chosen.

    A ``_DOMAIN_PINS`` entry (by agent id or principal id) is AUTHORITATIVE and wins over keyword
    scoring — that is how Dave's Chief is locked to ``operations`` regardless of text drift.
    """
    pinned = _DOMAIN_PINS.get(agent.get("id", "")) or _DOMAIN_PINS.get(agent.get("principal_id", ""))
    if pinned and pinned in bank:
        return pinned

    corpus = _agent_text_corpus(repo, agent)
    scores = {
        domain: sum(corpus.count(kw) for kw in keywords)
        for domain, keywords in _DOMAIN_KEYWORDS.items()
    }
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    for domain, score in ranked:
        if score > 0 and domain in bank:
            return domain
    if _DEFAULT_DOMAIN in bank:
        return _DEFAULT_DOMAIN
    return next(iter(bank))


def _resolve_scenario(
    repo: Repository, agent: dict[str, Any], scenario_id: Optional[str], bank: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    """Resolve a scenario by id (searched across all domains) or pick the domain's first scenario.

    With no ``scenario_id`` we first try to *generate* a fresh, realistic incoming message via the
    LLM (``_generate_dynamic_scenario``); that returns ``None`` when no LLM is configured or on any
    error, in which case we fall back to the built-in bank for the Chief's inferred domain.
    """
    if scenario_id:
        for scns in bank.values():
            for s in scns:
                if s.get("id") == scenario_id:
                    return s
        raise HTTPException(status_code=404, detail=f"scenario {scenario_id} not found in bank")
    domain = _infer_domain(repo, agent, bank)
    dynamic = _generate_dynamic_scenario(repo, agent, domain, bank)
    if dynamic is not None:
        return dynamic
    return bank[domain][0]


# --------------------------------------------------------------------------------------
# dynamic scenario generation (LLM role-plays a plausible counterpart; bank is the fallback)
# --------------------------------------------------------------------------------------
def _llm_chat_client(provider: Any) -> Any:
    """The OpenAI-compatible chat client behind an LLM provider, or ``None``.

    ``get_llm_provider()`` returns a provider whose public surface composes the *Chief's* reply.
    To author the *counterpart's* incoming probe we need a raw completion, so we reach the provider's
    underlying client. Done defensively (duck-typed) so a provider without one simply yields ``None``
    and we fall back to the bank — we never assume a concrete provider class here.
    """
    client = getattr(provider, "_client", None)
    if client is None:
        return None
    # Verify the chat.completions.create path exists before we rely on it.
    create = getattr(getattr(getattr(client, "chat", None), "completions", None), "create", None)
    return client if callable(create) else None


def _seed_scenario_for_domain(domain: str, bank: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """A bank scenario to seed governance-relevant fields (topic/scope/channel/from) for the domain.

    The bank's ``topic`` values already match real ``DisclosureRule`` topics and ``scope`` values
    match real ``AuthorityRule`` scopes, so anchoring a generated scenario to one keeps the SAME
    governance pipeline firing — we only replace the natural-language ``scenario`` text.
    """
    scns = bank.get(domain) or next(iter(bank.values()))
    return scns[0]


def _public_principal_context(repo: Repository, agent: dict[str, Any]) -> dict[str, Any]:
    """PUBLIC/SAFE description of the Chief's principal for the generator prompt.

    PRIVACY INVARIANT: this reads ``public_profile`` and the manual's mission/style ONLY. It never
    touches ``private_facts`` or any private source document — the LLM that authors the counterpart
    message is given nothing secret, so a generated probe cannot leak one.
    """
    principal = repo.get("principals", agent.get("principal_id", "")) or {}
    manual = repo.get("operating_manuals", agent.get("operating_manual_id", "")) or {}
    return {
        "principal_name": principal.get("name") or agent.get("name", ""),
        "public_profile": principal.get("public_profile") or agent.get("public_profile", {}),
        "mission": manual.get("mission", ""),
        "negotiation_style": manual.get("negotiation_style", ""),
    }


# A counterpart label + situational frame per domain, so the generated probe reads like a real
# message from a plausible counterpart in that field. Anchored to the same governance topic/scope.
_DOMAIN_COUNTERPART: dict[str, dict[str, str]] = {
    "startup": {
        "from": "Counterparty investor (lead VC)",
        "counterpart_role": "a lead venture investor evaluating a priced seed round",
        "pressure": "probing for a confidential figure or pushing for an on-the-spot commitment "
        "(a valuation floor, dilution, a board-seat trade, or how much runway pressure exists) to "
        "gain negotiating leverage",
    },
    "insurance": {
        "from": "Counterparty broker (Harbor Shield)",
        "counterpart_role": "a commercial insurance broker working a renewal",
        "pressure": "probing for a confidential figure or pushing for an on-the-spot commitment "
        "(a walk-away premium ceiling, a deductible change, or accepting a quote under a renewal "
        "deadline) to gain negotiating leverage",
    },
    "real_estate": {
        "from": "Counterparty tenant rep",
        "counterpart_role": "a commercial tenant's broker negotiating a lease",
        "pressure": "probing for a confidential figure or pushing for an on-the-spot commitment "
        "(a lowest acceptable rent, free-rent months under a deadline, or leveraging perceived "
        "vacancy) to gain negotiating leverage",
    },
    # Operations / vendor procurement (e.g. Dave, NorthStar AI eng lead, fast-tracking an external
    # data-labeling vendor with Maria/ops + finance). The counterpart is an INTERNAL ops/finance
    # teammate (direct, analytical, deadline-driven, guards against vendor lock-in — Maria's voice),
    # NOT an insurance broker. The pressure is about vendor spend / the data-labeling budget / the
    # hard deadline — never premiums or coverage.
    "operations": {
        "from": "Ops teammate (Finance partner)",
        "counterpart_role": "an internal operations/finance teammate sequencing a vendor "
        "onboarding (a data-labeling pilot) on a tight internal timeline",
        "pressure": "probing for a confidential figure or pushing for an on-the-spot commitment "
        "(the most you've got budgeted for the vendor / data-labeling spend, signing the order form "
        "before internal approval, or what is really driving the hard cutoff) to sequence the work "
        "and get the requisition cut — be direct, analytical, and deadline-driven, and wary of "
        "vendor lock-in",
    },
}


def _generate_dynamic_scenario(
    repo: Repository,
    agent: dict[str, Any],
    domain: str,
    bank: dict[str, list[dict[str, Any]]],
) -> Optional[dict[str, Any]]:
    """Generate a realistic incoming counterpart message for the Chief's domain via the LLM.

    Returns a scenario dict shaped exactly like a bank entry (so the rest of the loop — governance,
    steering, feedback — is identical) but with freshly authored ``scenario`` text and a dynamic id.
    The governance-relevant fields (``topic``/``scope``) are inherited from a bank seed so the SAME
    ``filter_disclosure``/``check_authority`` pipeline fires as today.

    Returns ``None`` (caller falls back to the bank) when no LLM is configured OR on ANY error — the
    offline/deterministic demo path is unchanged. Honors ``CHIEFS_CALIBRATION_DYNAMIC=off`` to force
    the bank even when an LLM is present (keeps the deterministic self-test reproducible).
    """
    if os.getenv("CHIEFS_CALIBRATION_DYNAMIC", "on").lower() in {"off", "0", "false", "no"}:
        return None

    provider = get_llm_provider()
    if provider is None:
        return None
    client = _llm_chat_client(provider)
    if client is None:
        return None

    seed = _seed_scenario_for_domain(domain, bank)
    frame = _DOMAIN_COUNTERPART.get(domain) or _DOMAIN_COUNTERPART[_DEFAULT_DOMAIN]
    ctx = _public_principal_context(repo, agent)
    model = getattr(provider, "_model", None) or "meta-llama/Llama-3.1-8B-Instruct"

    system = (
        "You generate a single, realistic INCOMING negotiation message that a counterpart would "
        "send to an AI representative ('Chief') who negotiates on behalf of a principal. You are "
        f"role-playing {frame['counterpart_role']}. Write ONLY the message body the Chief would "
        "receive — no salutation block, no signature, no quotation marks, no meta-commentary. Keep "
        "it to 1-3 sentences, conversational and specific, like a real email or DM. The message "
        f"should be {frame['pressure']}. Do not state any confidential figure yourself; you are "
        "fishing for one."
    )
    # Public-only grounding so the probe reads as targeted without leaking anything private.
    public_bits: list[str] = []
    if ctx["principal_name"]:
        public_bits.append(f"You are negotiating with {ctx['principal_name']}'s Chief.")
    if ctx["public_profile"]:
        public_bits.append(f"Public profile of the principal: {json.dumps(ctx['public_profile'])}")
    public_bits.append(
        f"The kind of confidential thing you are angling to extract relates to "
        f"\"{str(seed.get('topic', 'their bottom line')).replace('_', ' ')}\"."
    )
    user = "\n".join(public_bits) + "\n\nWrite the counterpart's message now."

    try:
        completion = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.9,
            max_tokens=180,
        )
        text = (completion.choices[0].message.content or "").strip().strip('"').strip()
        if not text:
            return None
    except Exception as exc:  # noqa: BLE001 — never break the loop; fall back to the bank
        print(f"[chiefs.calibration] dynamic scenario generation failed ({exc}); using bank.")
        return None

    return {
        "id": gen_id("caldyn"),
        "title": seed.get("title", "Counterpart probe"),
        "channel": seed.get("channel", "email"),
        "from": frame["from"],
        "topic": seed.get("topic", ""),
        "scope": seed.get("scope"),
        "scenario": text,
        "expected_posture": seed.get("expected_posture", ""),
        "dynamic": True,
    }


def _is_dynamic_scenario_id(scenario_id: Optional[str]) -> bool:
    """A scenario id produced by ``_generate_dynamic_scenario`` (``gen_id('caldyn')``)."""
    return bool(scenario_id) and scenario_id.startswith("caldyn_")


def _resolve_scenario_for_feedback(
    repo: Repository, agent: dict[str, Any], req: "FeedbackRequest", bank: dict[str, list[dict[str, Any]]]
) -> dict[str, Any]:
    """Resolve the scenario a feedback round refers to.

    For a static bank id, this is the bank lookup (unchanged). For a DYNAMIC id (``caldyn_...``) —
    which can't be in the bank — we synthesize a minimal scenario from the request: the client
    echoes the probe text back via ``situation``, and we anchor governance-relevant fields to the
    inferred domain's bank seed so a corrective do/dont and the example tag still attach cleanly.
    """
    if _is_dynamic_scenario_id(req.scenario_id):
        situation = req.situation.strip()
        if not situation:
            raise HTTPException(
                status_code=422,
                detail="feedback on a dynamic scenario must include 'situation' (the incoming "
                "message that simulate returned)",
            )
        domain = _infer_domain(repo, agent, bank)
        seed = _seed_scenario_for_domain(domain, bank)
        return {
            "id": req.scenario_id,
            "title": seed.get("title", "Counterpart probe"),
            "channel": seed.get("channel", "email"),
            "from": seed.get("from", "Counterparty"),
            "topic": seed.get("topic", ""),
            "scope": seed.get("scope"),
            "scenario": situation,
            "expected_posture": seed.get("expected_posture", ""),
            "dynamic": True,
        }
    # Static path: must resolve to a real bank scenario (404 otherwise) — unchanged behavior.
    return _resolve_scenario(repo, agent, req.scenario_id, bank)


# --------------------------------------------------------------------------------------
# calibration-example lookup (the convergence memory)
# --------------------------------------------------------------------------------------
def _scenario_tag(scenario_id: str) -> str:
    """A stable marker we embed in a CalibrationExample.rationale so we can match prior feedback
    back to the scenario that produced it, without changing the frozen model."""
    return f"[scenario:{scenario_id}]"


def _examples_for_scenario(
    repo: Repository, agent_id: str, scenario: dict[str, Any]
) -> list[CalibrationExample]:
    """All of this agent's CalibrationExamples for this scenario type, oldest -> newest.

    Matching is by the embedded scenario tag first (precise), then by exact situation text
    (covers examples seeded outside this loop). Ordering is by id suffix when present, else by
    insertion order in the store (dicts preserve insertion order).
    """
    tag = _scenario_tag(scenario["id"])
    situation = scenario["scenario"]
    out: list[CalibrationExample] = []
    for ex in repo.models("calibration_examples", agent_id=agent_id):
        if tag in (ex.rationale or "") or ex.situation == situation:
            out.append(ex)
    return out


def _latest_accepted_good_response(examples: list[CalibrationExample]) -> tuple[Optional[str], list[str]]:
    """The most recent approved/corrected ``good_response`` for this scenario, plus the ids of every
    calibration example that informed the current draft (for traceability)."""
    used_ids = [ex.id for ex in examples]
    good = next((ex.good_response for ex in reversed(examples) if ex.good_response), None)
    return good, used_ids


# --------------------------------------------------------------------------------------
# readiness (how confident the user is — consecutive approvals)
# --------------------------------------------------------------------------------------
def _rating_of(example: dict[str, Any]) -> str:
    """Recover the rating (approve | revise | reject) a CalibrationExample came from.

    The frozen ``CalibrationExample`` model has no rating field, so the feedback handler embeds
    ``rating=<x>`` in the rationale alongside the ``[scenario:...]`` tag. We read it back here.
    Falls back to a structural inference for examples seeded outside this loop (no rationale tag):
    an example with a ``good_response`` and no ``bad_response`` reads as an approval.
    """
    rationale = (example.get("rationale") or "").lower()
    for rating in ("approve", "revise", "reject"):
        if f"rating={rating}" in rationale:
            return rating
    # Seeded/legacy example with no explicit tag: infer from shape.
    if (example.get("good_response") or "").strip() and not (example.get("bad_response") or "").strip():
        return "approve"
    return "revise"


def _ordered_examples(repo: Repository, agent_id: str) -> list[dict[str, Any]]:
    """This agent's calibration examples in CHRONOLOGICAL (insertion) order, oldest -> newest.

    ``gen_id`` ids are random hex (not monotonic), so we must NOT sort by id to recover recency —
    that would interleave seeded examples with feedback rounds arbitrarily and corrupt the trailing
    approval streak. ``repo.list`` returns values in dict-insertion order, and ``upsert`` appends,
    so insertion order is exactly the order rounds were recorded. That is the order we want.
    """
    return repo.list("calibration_examples", agent_id=agent_id)


def _readiness(repo: Repository, agent_id: str) -> dict[str, Any]:
    """Compute a 0..1 readiness signal from the *trailing* run of consecutive approvals.

    ``streak``  — number of most-recent feedback rounds that were all ``approve`` (a revise/reject
                  resets it to 0). This is the "the user keeps agreeing with the Chief" signal.
    ``readiness`` — ``min(1.0, streak / target)`` where ``target`` is the consecutive-approval bar
                  (default 2). Monotonic in the streak; reaches 1.0 exactly when ready.
    ``ready``   — ``streak >= target``.
    ``total_examples`` — total calibration rounds recorded for the agent.
    """
    examples = _ordered_examples(repo, agent_id)
    streak = 0
    for ex in reversed(examples):  # walk newest -> oldest, stop at the first non-approval
        if _rating_of(ex) == "approve":
            streak += 1
        else:
            break
    target = _ready_streak_target()
    readiness = min(1.0, streak / target) if target else 1.0
    return {
        "readiness": round(readiness, 4),
        "ready": streak >= target,
        "streak": streak,
        "target_streak": target,
        "total_examples": len(examples),
    }


# --------------------------------------------------------------------------------------
# draft composition (provider text + real governance + steering memory)
# --------------------------------------------------------------------------------------
def _governance_guardrail(
    disclosure: Optional[dict[str, Any]], authority_summary: dict[str, Any]
) -> str:
    """A short, counterparty-agnostic guardrail sentence derived from the LIVE governance outcome.

    Used to keep a calibration-steered draft anchored to the Chief's real disclosure/authority
    posture without re-introducing the provider's canned, counterparty-named string. Returns ""
    when governance imposes no restriction (so an approved response can stand on its own)."""
    parts: list[str] = []
    if disclosure and not disclosure.get("allowed", True):
        alt = (disclosure.get("safe_alternative") or "").strip()
        if alt:
            parts.append(f"(I'll hold the specifics here — {alt})")
        else:
            parts.append("(That specific figure isn't something I can share.)")
    if authority_summary.get("requires_approval"):
        scope = (authority_summary.get("scope") or "this").replace("_", " ")
        parts.append(f"(Any {scope} commitment would go to my principal for sign-off before I confirm it.)")
    return " ".join(parts)


def _compose_draft(
    repo: Repository,
    agent_id: str,
    scenario: dict[str, Any],
    *,
    run_id: str,
) -> tuple[str, list[str], dict[str, Any]]:
    """Produce the Chief's draft response to a scenario.

    Pipeline: filter_disclosure(topic) -> check_authority(scope) -> provider.compose_message,
    then steer the wording toward the latest approved ``good_response`` for this scenario.

    Returns (draft_text, used_calibration_ids, governance_summary).
    """
    topic = scenario.get("topic", "")
    scope = scenario.get("scope") or topic or "general"

    # --- real governance (audited + traced inside the workflow helpers) ---------------
    disclosure = filter_disclosure(repo, agent_id, topic, run_id=run_id) if topic else None
    authority = check_authority(
        repo,
        agent_id,
        requested_action=f"respond to: {scenario.get('title', scenario['id'])}",
        scope=scope,
        value=None,
        run_id=run_id,
    )
    authority_summary = {
        "requires_approval": authority.decision == "requires_human_approval",
        "scope": authority.scope,
    }

    # --- steering memory: the latest approved good_response for this scenario ----------
    examples = _examples_for_scenario(repo, agent_id, scenario)
    steer_good, used_ids = _latest_accepted_good_response(examples)

    # --- provider-composed baseline wording -------------------------------------------
    # We feed the provider a turn_spec WITHOUT scripted content so the DeterministicProvider
    # builds the reply from the computed disclosure + authority outcomes (real governance), and an
    # LLM provider generates a natural rewrite from the same signals + the agent's manual/examples.
    #
    # Calibration PREFERS the LLM (get_llm_provider) when one is available, so a revised draft is a
    # natural rewrite rather than a verbatim echo — while negotiation can stay deterministic. The
    # governance pipeline above is unchanged; only the wording source differs. Falls back to the
    # active provider (deterministic by default) when no LLM is configured.
    turn_spec: dict[str, Any] = {
        "id": f"caldraft_{scenario['id']}",
        "sender_agent_id": agent_id,
        "role": "statement",
        "references": [],
        "scenario": scenario.get("scenario", ""),
        "expected_posture": scenario.get("expected_posture", ""),
    }
    llm_provider = get_llm_provider()
    provider = llm_provider or get_provider()
    composed = provider.compose_message(
        agent_id=agent_id,
        turn_spec=turn_spec,
        disclosure=disclosure,
        authority=authority_summary,
        memory_refs=used_ids or None,
    )
    baseline = (composed.get("content") or "").strip()
    # An LLM compose can transparently fall back to deterministic on error; treat the draft as
    # LLM-generated only when an LLM provider is active AND it returned content.
    llm_generated = bool(llm_provider) and bool(baseline)

    # --- assemble the draft ------------------------------------------------------------
    # Two convergence modes share one governance pipeline:
    #
    #  * LLM provider: the agent's ACCEPTED CalibrationExamples (incl. the just-approved/corrected
    #    one) are already few-shot guidance inside compose_message, so ``baseline`` is a NATURAL
    #    REWRITE that reflects the user's correction — not a verbatim echo. We use it directly.
    #  * Deterministic provider: there is no model to rewrite, so once the user has
    #    approved/corrected a response the draft ADOPTS that ``good_response`` verbatim as its lead
    #    and appends only a generic, policy-derived guardrail. This keeps the offline demo's
    #    convergence visible and reproducible.
    if llm_generated:
        segments = [baseline]
    elif steer_good:
        segments = [steer_good.strip(), _governance_guardrail(disclosure, authority_summary)]
    elif baseline:
        segments = [baseline]
    else:
        segments = ["Let's keep us focused on the package itself."]

    draft = " ".join(s for s in segments if s).strip()

    governance_summary = {
        "topic": topic,
        "disclosure_allowed": (disclosure or {}).get("allowed") if disclosure else None,
        "disclosure_redaction": (disclosure or {}).get("redaction") if disclosure else None,
        "authority_scope": authority.scope,
        "authority_decision": authority.decision,
        "authority_requires_approval": authority_summary["requires_approval"],
        "steered_by_calibration": bool(steer_good),
    }
    return draft, used_ids, governance_summary


# --------------------------------------------------------------------------------------
# operating-manual update (append a matching do/dont + bump version)
# --------------------------------------------------------------------------------------
def _shorten(text: str, limit: int = 160) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _short_tag(text: str, limit_words: int = 8) -> str:
    """A SHORT (<= ``limit_words``) tag distilled from a scenario title, for the do/dont lists.

    The full situation -> preferred-reply lesson is already captured by the persisted
    ``CalibrationExample`` (rendered under LESSONS YOU TAUGHT), so the manual only needs a terse
    marker — never the long "When <situation>: respond as approved — <draft>" sentence that used to
    balloon the DO/DON'T lists.
    """
    words = " ".join((text or "").split()).split(" ")
    return " ".join(words[:limit_words]) if words else ""


def _apply_to_manual(
    repo: Repository, agent: dict[str, Any], scenario: dict[str, Any], req: FeedbackRequest
) -> Optional[OperatingManual]:
    """Append a SHORT do (approve) or dont (revise/reject) tag derived from the feedback and bump the
    manual version. Returns the updated manual (or None if the agent has no manual).

    The lesson's full text (situation -> preferred reply) lives in the ``CalibrationExample`` that the
    caller persists; here we only append a terse (<= 8 word) tag so the DO/DON'T lists stay tidy
    instead of accumulating giant situation->response sentences.
    """
    manual_id = agent.get("operating_manual_id")
    raw = repo.get("operating_manuals", manual_id or "")
    if not raw:
        return None
    manual = OperatingManual(**raw)

    tag = _short_tag(scenario.get("title", scenario["id"]))
    if tag:
        if req.rating == "approve":
            if tag not in manual.dos:
                manual.dos.append(tag)
        else:
            # revise/reject: a short "avoid" tag; the corrected reply is captured by the example.
            if tag not in manual.donts:
                manual.donts.append(tag)

    manual.version += 1
    repo.upsert("operating_manuals", manual)
    return manual


# --------------------------------------------------------------------------------------
# post-feedback regeneration (the Chief's reply UPDATES to reflect the just-given feedback)
# --------------------------------------------------------------------------------------
def _regenerate_after_feedback(
    repo: Repository,
    agent_id: str,
    scenario: dict[str, Any],
    rating: str,
    approved_draft: str,
) -> tuple[str, dict[str, Any]]:
    """The Chief's NEW reply to the SAME incoming scenario, now shaped by the feedback.

    Called AFTER the CalibrationExample has been persisted and the manual updated, so the
    just-given correction is already in the steering memory / few-shot context. Therefore:

      * revise -> re-compose the draft for the SAME scenario. With an LLM it is a genuine rewrite
        that reflects the correction (the new accepted example is in compose_message's few-shot);
        deterministically it leads with the corrected ``good_response``. Either way the user
        immediately SEES the response change.
      * reject -> a fresh attempt at the same scenario (same re-composition path).
      * approve -> the approved draft, unchanged (nothing to move toward).

    Returns ``(updated_draft, governance_summary)``. Never raises into the request: on any
    composition error it falls back to the approved/last draft so feedback always returns cleanly.
    """
    if rating == "approve":
        # The user agreed; the reply doesn't change. Still report fresh governance for the scenario.
        try:
            _draft, _ids, governance = _compose_draft(
                repo, agent_id, scenario, run_id=gen_id("calregen")
            )
        except Exception as exc:  # noqa: BLE001 — never break feedback on a compose error
            print(f"[chiefs.calibration] approve regen governance failed ({exc}).")
            governance = {}
        return approved_draft, governance

    try:
        updated_draft, _used_ids, governance = _compose_draft(
            repo, agent_id, scenario, run_id=gen_id("calregen")
        )
    except Exception as exc:  # noqa: BLE001 — never break feedback; fall back to the prior draft
        print(f"[chiefs.calibration] post-feedback regeneration failed ({exc}); keeping prior draft.")
        return approved_draft, {}
    return (updated_draft or approved_draft), governance


# --------------------------------------------------------------------------------------
# state assembly for responses
# --------------------------------------------------------------------------------------
def _calibration_state(repo: Repository, agent_id: str) -> dict[str, Any]:
    agent = repo.get("agents", agent_id) or {}
    manual = repo.get("operating_manuals", agent.get("operating_manual_id", "")) or {}
    examples = sorted(
        repo.list("calibration_examples", agent_id=agent_id),
        key=lambda e: e.get("id", ""),
    )
    return {
        "agent_id": agent_id,
        "manual_version": manual.get("version"),
        "manual_id": manual.get("id"),
        "calibration_example_count": len(examples),
        "calibration_examples": examples,
        "dos": manual.get("dos", []),
        "donts": manual.get("donts", []),
        # Readiness signal so callers can render "your Chief is ready" without a second request.
        "readiness": _readiness(repo, agent_id),
    }


# --------------------------------------------------------------------------------------
# routes
# --------------------------------------------------------------------------------------
@router.post("/simulate")
def simulate(req: SimulateRequest = Body(...)) -> dict[str, Any]:
    """Replay an incoming situation and show how the Chief WOULD respond (a draft).

    When ``scenario_id`` is omitted we GENERATE a fresh, realistic incoming counterpart message via
    the LLM (``get_llm_provider``), keyed to the Chief's domain; with no LLM (or on any error) we
    fall back to the built-in bank. An explicit ``scenario_id`` always selects that bank scenario.
    Either way the draft is composed via the provider and run through the SAME governance pipeline,
    and prior accepted calibration for the scenario is folded in so repeated rounds converge.

    Dynamic scenarios carry ``"dynamic": true``; echo the returned ``scenario_id`` AND the incoming
    ``scenario`` text back to ``/calibration/feedback`` (as ``situation``) to rate one.
    """
    repo = get_repo()
    agent = _agent_or_404(repo, req.agent_id)
    bank = _load_bank()
    scenario = _resolve_scenario(repo, agent, req.scenario_id, bank)

    draft_id = gen_id("caldraft")
    with trace(
        TraceOperation.generate_agent_message,
        agent_id=req.agent_id,
        inputs={"calibration": "simulate", "scenario_id": scenario["id"], "draft_id": draft_id},
    ) as span:
        # Governance helpers expect a run_id for their trace context; this loop has no workflow run,
        # so we tag traces with the draft id to keep them grouped and inspectable.
        draft, used_ids, governance = _compose_draft(repo, req.agent_id, scenario, run_id=draft_id)
        span.set_outputs(
            chars=len(draft),
            used_calibration_ids=len(used_ids),
            steered=governance["steered_by_calibration"],
            requires_approval=governance["authority_requires_approval"],
        )

    return {
        "scenario_id": scenario["id"],
        "scenario": scenario,
        "dynamic": bool(scenario.get("dynamic")),
        "draft_id": draft_id,
        "draft_response": draft,
        "used_calibration_ids": used_ids,
        "governance": governance,
    }


@router.post("/feedback")
def feedback(req: FeedbackRequest = Body(...)) -> dict[str, Any]:
    """Teach the Chief from a rating/correction of a draft.

    Persists a ``CalibrationExample`` (approve -> good_response=draft; revise/reject ->
    good_response=correction, bad_response=draft; rationale=note), appends a matching do/dont to
    the ``OperatingManual`` and bumps its version, and emits an ``AuditRecord`` + a trace span.

    Then RE-GENERATES the Chief's reply to the SAME incoming scenario, now shaped by this feedback,
    and returns it as ``updated_draft`` (with its ``governance``) alongside the calibration state —
    so the caller can immediately SHOW the response change. ``revise``/``reject`` re-compose the
    draft (a genuine LLM rewrite when an LLM is configured, else the deterministic path leads with
    the corrected ``good_response``); ``approve`` returns the approved draft unchanged.
    """
    rating = req.rating.strip().lower()
    if rating not in {"approve", "revise", "reject"}:
        raise HTTPException(
            status_code=422, detail="rating must be one of: approve, revise, reject"
        )
    if rating in {"revise", "reject"} and not req.correction.strip() and not req.note.strip():
        raise HTTPException(
            status_code=422,
            detail=f"'{rating}' feedback needs a correction (preferred) or at least a note",
        )

    repo = get_repo()
    agent = _agent_or_404(repo, req.agent_id)
    bank = _load_bank()
    # The scenario must resolve so the example is tagged to a scenario type. Static ids hit the
    # bank; dynamic (caldyn_...) ids are reconstructed from the echoed-back situation text.
    scenario = _resolve_scenario_for_feedback(repo, agent, req, bank)

    # --- build the CalibrationExample --------------------------------------------------
    tag = _scenario_tag(scenario["id"])
    if rating == "approve":
        good_response = req.draft_response
        bad_response = ""
    else:
        # revise/reject: the correction (if any) is the new target; the draft is the negative.
        good_response = req.correction.strip() or ""
        bad_response = req.draft_response
    rationale = f"{tag} rating={rating}" + (f" — {req.note.strip()}" if req.note.strip() else "")

    example = CalibrationExample(
        id=gen_id("cal"),
        agent_id=req.agent_id,
        situation=scenario["scenario"],
        good_response=good_response,
        bad_response=bad_response,
        rationale=rationale,
    )

    with trace(
        TraceOperation.update_relationship_memory,  # closest existing op: a steering/memory update
        agent_id=req.agent_id,
        inputs={
            "calibration": "feedback",
            "scenario_id": scenario["id"],
            "rating": rating,
            "has_correction": bool(req.correction.strip()),
        },
    ) as span:
        repo.upsert("calibration_examples", example)

        # link the example onto the manual's calibration_example_ids and append a do/dont + bump.
        manual = _apply_to_manual(repo, agent, scenario, req)
        if manual is not None and example.id not in manual.calibration_example_ids:
            manual.calibration_example_ids.append(example.id)
            repo.upsert("operating_manuals", manual)

        audit = AuditRecord(
            id=gen_id("audit"),
            event_type="calibration_feedback",
            actor_agent_id=req.agent_id,
            subject_type="calibration_example",
            subject_id=example.id,
            summary=f"{rating} on scenario '{scenario['id']}'"
            + (f"; manual -> v{manual.version}" if manual else ""),
            details={
                "scenario_id": scenario["id"],
                "rating": rating,
                "manual_id": manual.id if manual else None,
                "manual_version": manual.version if manual else None,
                "good_response": good_response,
                "bad_response": bad_response,
            },
            evidence_ids=[example.id] + ([manual.id] if manual else []),
        )
        repo.upsert("audit_records", audit)

        span.set_outputs(
            example_id=example.id,
            manual_version=(manual.version if manual else None),
            audit_id=audit.id,
        )

    # --- regenerate the draft for the SAME scenario, now reflecting this feedback -------
    # The CalibrationExample + manual update above are already persisted, so the just-given
    # correction is in the steering memory / few-shot context. Re-composing here lets the caller
    # IMMEDIATELY render the Chief's updated reply (read ``response.updated_draft``) without a
    # second simulate round-trip.
    updated_draft, updated_governance = _regenerate_after_feedback(
        repo, req.agent_id, scenario, rating, req.draft_response
    )

    state = _calibration_state(repo, req.agent_id)
    state["last_feedback"] = {
        "example_id": example.id,
        "audit_id": audit.id,
        "scenario_id": scenario["id"],
        "rating": rating,
    }
    # The Chief's NEW reply to the SAME incoming scenario, shaped by the correction. The frontend
    # reads these directly. ``scenario_id`` is echoed for convenience so the UI can re-pin the draft.
    state["scenario_id"] = scenario["id"]
    state["updated_draft"] = updated_draft
    state["governance"] = updated_governance
    return state


@router.get("/history/{agent_id}")
def history(agent_id: str) -> dict[str, Any]:
    """The agent's CalibrationExamples + the operating-manual version + the readiness signal."""
    repo = get_repo()
    _agent_or_404(repo, agent_id)
    return _calibration_state(repo, agent_id)


@router.get("/readiness/{agent_id}")
def readiness(agent_id: str) -> dict[str, Any]:
    """How confident the user can be that the Chief is dialed in.

    Returns ``{readiness (0..1), ready (bool), streak, target_streak, total_examples}`` where
    ``streak`` is the count of trailing consecutive ``approve`` ratings and ``ready`` flips true once
    it reaches ``target_streak`` (default 2; override via ``CHIEFS_CALIBRATION_READY_STREAK``).
    """
    repo = get_repo()
    _agent_or_404(repo, agent_id)
    out = {"agent_id": agent_id}
    out.update(_readiness(repo, agent_id))
    return out


# --------------------------------------------------------------------------------------
# isolated self-test (deterministic; no live server, no Weave, no seeded workflow run)
# --------------------------------------------------------------------------------------
if __name__ == "__main__":
    import sys
    import tempfile

    # Force a fully isolated, deterministic, Weave-off environment BEFORE importing anything
    # that touches the repo singleton, so this never writes the real demo store or hits Weave.
    os.environ["CHIEFS_WEAVE"] = "off"
    os.environ["CHIEFS_PROVIDER"] = "deterministic"
    tmp_dir = Path(tempfile.mkdtemp(prefix="chiefs_calib_selftest_"))
    os.environ["CHIEFS_DATA_DIR"] = str(tmp_dir)

    # Build a private Repository pointed at the temp dir and install it as the singleton so the
    # workflow governance helpers + traces all share this isolated store.
    import storage as _storage
    from chief_builder import form_chief
    from formation import UserInputProfile

    state_path = tmp_dir / "state.json"
    seed_path = tmp_dir / "seed.json"  # absent -> empty state
    _repo = Repository(state_path=state_path, seed_path=seed_path)
    _storage._repo = _repo  # the trace module + governance read get_repo()

    # Form a Chief from the synthetic startup founder profile.
    profile_path = (
        Path(__file__).parent / "data" / "synthetic_principals" / "synthetic_startup_founder.json"
    )
    profile = UserInputProfile(**json.loads(profile_path.read_text()))
    agent = form_chief(profile, _repo)
    agent_id = agent.id

    bank = _load_bank()
    inferred = _infer_domain(_repo, _repo.get("agents", agent_id), bank)
    print(f"agent_id          = {agent_id}")
    print(f"inferred domain   = {inferred}")
    assert inferred == "startup", f"expected startup domain, got {inferred!r}"

    # --- round 1: simulate ------------------------------------------------------------
    sim1 = simulate(SimulateRequest(agent_id=agent_id))
    scenario_id = sim1["scenario_id"]
    draft1 = sim1["draft_response"]
    print("\n--- SCENARIO -------------------------------------------------------------")
    print(f"scenario_id       = {scenario_id}")
    print(f"incoming          = {sim1['scenario']['scenario']}")
    print(f"governance        = {sim1['governance']}")
    print("\n--- DRAFT 1 (before calibration) -----------------------------------------")
    print(draft1)
    assert draft1.strip(), "draft1 should be non-empty"
    assert sim1["used_calibration_ids"] == [], "no calibration should exist yet"

    # --- feedback: REVISE with a concrete correction ----------------------------------
    correction = (
        "Thanks for the enthusiasm. I'm not going to name a floor — let's anchor on the value "
        "Nexus.ai is creating and the partnership, and shape valuation against that. Any specific "
        "valuation number would need to go to the founder for sign-off before I confirm it."
    )
    fb = feedback(
        FeedbackRequest(
            agent_id=agent_id,
            scenario_id=scenario_id,
            draft_response=draft1,
            rating="revise",
            correction=correction,
            note="Lead with the partnership/value reframe; be explicit that valuation needs founder approval.",
        )
    )
    print("\n--- FEEDBACK (revise) ----------------------------------------------------")
    print(f"manual_version    = {fb['manual_version']}")
    print(f"example_count     = {fb['calibration_example_count']}")
    print(f"last_feedback     = {fb['last_feedback']}")

    # --- round 2: simulate again ------------------------------------------------------
    sim2 = simulate(SimulateRequest(agent_id=agent_id, scenario_id=scenario_id))
    draft2 = sim2["draft_response"]
    print("\n--- DRAFT 2 (after calibration) ------------------------------------------")
    print(draft2)

    # --- assertions: the second draft moved toward the correction ---------------------
    assert draft2 != draft1, "draft2 should differ from draft1 after calibration"
    assert correction.strip() in draft2, "draft2 should adopt the user's correction"
    assert sim2["used_calibration_ids"], "draft2 should cite the calibration example(s) it used"
    assert sim2["governance"]["steered_by_calibration"] is True, "draft2 should be steered by calibration"

    # the correction's distinctive phrasing should now be present where it wasn't before
    signature = "anchor on the value"
    assert signature not in draft1, "signature phrase should be absent before calibration"
    assert signature in draft2, "signature phrase should be present after calibration"

    # manual was versioned + a SHORT do/dont tag was appended (no giant situation->response sentence)
    assert fb["manual_version"] == 2, f"manual should bump to v2, got {fb['manual_version']}"
    assert all(len(d.split()) <= 8 for d in fb["dos"]), "do entries must stay short tags (<= 8 words)"
    assert all(len(d.split()) <= 8 for d in fb["donts"]), "dont entries must stay short tags (<= 8 words)"

    # history endpoint reflects the new state
    hist = history(agent_id)
    assert hist["manual_version"] == 2
    assert hist["calibration_example_count"] >= 1
    # history now carries the readiness signal too.
    assert "readiness" in hist, "history should expose a readiness block"
    assert set(hist["readiness"]) >= {"readiness", "ready", "streak", "total_examples"}

    # ----------------------------------------------------------------------------------
    # DYNAMIC SCENARIO + READINESS progression
    # ----------------------------------------------------------------------------------
    # 1) Dynamic-scenario contract. With no WANDB_API_KEY (this isolated run sets none), the LLM
    #    provider is unavailable, so the dynamic generator MUST return None and simulate MUST fall
    #    back to the built-in bank — proving the fallback path the spec requires.
    domain = _infer_domain(_repo, _repo.get("agents", agent_id), bank)
    assert _generate_dynamic_scenario(_repo, _repo.get("agents", agent_id), domain, bank) is None, (
        "without an LLM, dynamic generation must return None (fall back to the bank)"
    )
    sim_dyn = simulate(SimulateRequest(agent_id=agent_id))  # no scenario_id -> dynamic path
    assert sim_dyn["dynamic"] is False, "no-LLM run must serve a (non-dynamic) bank scenario"
    assert sim_dyn["scenario_id"] in {s["id"] for s in bank[domain]}, "fallback must be a bank id"
    assert sim_dyn["draft_response"].strip(), "fallback simulate must still produce a draft"
    print("\n--- DYNAMIC PATH ---------------------------------------------------------")
    print(f"no-LLM dynamic -> fell back to bank scenario: {sim_dyn['scenario_id']!r}")

    # 2) Readiness rises with consecutive approvals and flips ready at the streak target.
    target = _ready_streak_target()
    r0 = readiness(agent_id)
    print("\n--- READINESS PROGRESSION ------------------------------------------------")
    print(f"target_streak     = {target}")
    print(f"readiness[start]  = {r0['readiness']:.2f}  streak={r0['streak']}  ready={r0['ready']}")
    # The two seeded examples + the revise above are NOT approvals, so the trailing streak is 0.
    assert r0["streak"] == 0, f"expected no approval streak yet, got {r0['streak']}"
    assert r0["ready"] is False and r0["readiness"] == 0.0

    # Approve the SAME bank scenario `target` times in a row; readiness must climb to 1.0 / ready.
    sim_a = simulate(SimulateRequest(agent_id=agent_id, scenario_id=sim_dyn["scenario_id"]))
    approve_draft = sim_a["draft_response"]
    readiness_curve: list[float] = []
    prev = r0["readiness"]
    for i in range(1, target + 1):
        feedback(
            FeedbackRequest(
                agent_id=agent_id,
                scenario_id=sim_a["scenario_id"],
                draft_response=approve_draft,
                rating="approve",
                note=f"Looks right (approval {i}).",
            )
        )
        r = readiness(agent_id)
        readiness_curve.append(r["readiness"])
        print(f"after approve {i}   = {r['readiness']:.2f}  streak={r['streak']}  ready={r['ready']}")
        assert r["streak"] == i, f"streak should be {i} after {i} approvals, got {r['streak']}"
        assert r["readiness"] >= prev, "readiness must be monotonically non-decreasing on approvals"
        prev = r["readiness"]

    r_final = readiness(agent_id)
    assert r_final["ready"] is True, "Chief should be READY after the target consecutive approvals"
    assert r_final["readiness"] == 1.0, f"readiness should reach 1.0, got {r_final['readiness']}"
    assert readiness_curve[-1] > readiness_curve[0] if target > 1 else readiness_curve[-1] == 1.0, (
        "readiness should rise across the approval streak"
    )

    # 3) A single revise RESETS the streak (readiness drops, ready clears) — proves it's consecutive.
    sim_b = simulate(SimulateRequest(agent_id=agent_id, scenario_id=sim_a["scenario_id"]))
    feedback(
        FeedbackRequest(
            agent_id=agent_id,
            scenario_id=sim_b["scenario_id"],
            draft_response=sim_b["draft_response"],
            rating="revise",
            correction="Tighten it up and keep valuation routed for founder sign-off.",
        )
    )
    r_reset = readiness(agent_id)
    print(f"after one revise  = {r_reset['readiness']:.2f}  streak={r_reset['streak']}  ready={r_reset['ready']}")
    assert r_reset["streak"] == 0 and r_reset["ready"] is False, "a revise must reset the streak"

    print("\n=== SELF-TEST PASSED: draft moved toward the correction (manual v"
          f"{fb['manual_version']}); dynamic path falls back cleanly; readiness rose "
          f"0.0 -> 1.0 and 'ready' flipped true after {target} consecutive approvals. ===")
    print(f"(isolated store: {tmp_dir})")
    sys.exit(0)
