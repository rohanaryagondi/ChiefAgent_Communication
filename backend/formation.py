"""Chiefs — Chief formation input contract + pure derivation functions.

A new user fills in ONE structured form (``UserInputProfile``) and the system builds their
Chief and runs the negotiation workflow. These are *ingestion* types (not persisted
collections), so they live here rather than in ``models.py`` (which holds the frozen output
contract). The two ``derive_*`` functions turn the user's constraints + private facts into the
frozen ``AuthorityRule`` / ``DisclosureRule`` output types — they are the single source of
truth for that mapping; Session B's pipeline calls them.

Both derivation functions are import-safe and side-effect-free: no I/O, no repo access.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field

from models import AuthorityRule, DisclosureRule  # reuse the frozen output types


# --------------------------------------------------------------------------------------
# input sub-models
# --------------------------------------------------------------------------------------
class GoalEntry(BaseModel):
    label: str
    description: str
    priority: Literal["high", "medium", "low"] = "medium"
    underlying_interest: str = ""           # the WHY behind the goal (negotiate over interests)


class ConstraintEntry(BaseModel):
    label: str
    description: str
    hard: bool = True                       # True = inviolable; False = tradeable at a cost
    scope: str = ""                         # optional explicit authority scope, e.g. "premium"
    max_value: float | None = None          # optional cap; else derived from description
    cost_to_relax: str = ""


class PrivateFactInput(BaseModel):
    label: str
    value: str
    topic: str                              # matches a DisclosureRule topic
    sensitivity: Literal["secret", "sensitive", "internal"] = "secret"
    disclosable: bool = False
    safe_alternative: str = ""              # what the Chief says instead of revealing


class SourceDocInput(BaseModel):
    title: str
    kind: str = "document"                  # profile | financials | diligence | policy | notes
    content: str
    visibility: Literal["public", "private"] = "private"


class CalibrationInput(BaseModel):
    situation: str
    good_response: str
    bad_response: str = ""
    rationale: str = ""


class StyleInput(BaseModel):
    negotiation_style: str = ""
    dos: list[str] = Field(default_factory=list)
    donts: list[str] = Field(default_factory=list)
    escalation_rules: list[str] = Field(default_factory=list)
    calibration_examples: list[CalibrationInput] = Field(default_factory=list)


class UserInputProfile(BaseModel):
    """The single fill-in form a new user submits to get a Chief. Authority/disclosure policies are
    DERIVED from constraints + private_facts; *_overrides let power users bypass derivation."""
    id: str                                 # -> principal_{id}, agent_{id}_chief, om_{id}, ...
    name: str
    kind: Literal["person", "organization"] = "person"
    role: str = ""
    organization: str = ""
    domain: str = ""                        # insurance | startup | real_estate | procurement | ...
    public_profile: dict = Field(default_factory=dict)
    goals: list[GoalEntry] = Field(default_factory=list)
    hard_constraints: list[ConstraintEntry] = Field(default_factory=list)
    soft_constraints: list[ConstraintEntry] = Field(default_factory=list)
    private_facts: list[PrivateFactInput] = Field(default_factory=list)
    source_documents: list[SourceDocInput] = Field(default_factory=list)
    style: StyleInput = Field(default_factory=StyleInput)
    authority_overrides: list[dict] = Field(default_factory=list)   # raw AuthorityRule dicts
    disclosure_overrides: list[dict] = Field(default_factory=list)  # raw DisclosureRule dicts


# --------------------------------------------------------------------------------------
# derivation helpers
# --------------------------------------------------------------------------------------
# matches "$480,000", "$8M", "25%", "5000 sqft", "60 percent", "120000 USD", ...
# (generalizes the spec regex r"\$[\d,]+|\b[\d,]+\s*(?:USD|sqft|%|percent)\b": adds k/m/b
# magnitude suffixes and decimals, and drops the trailing \b so "25%" parses — a "%" followed
# by whitespace has no word boundary, so the literal spec pattern would miss it.)
_MONEY_NUMBER_RE = re.compile(
    r"\$[\d,]+(?:\.\d+)?\s*[kKmMbB]?"
    r"|\b[\d,]+(?:\.\d+)?\s*[kKmMbB]?\s*(?:USD|sqft|sq\s?ft|%|percent)",
    re.IGNORECASE,
)
# captures the numeric portion (with optional k/m/b magnitude suffix) of a match.
_NUMERIC_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*([kKmMbB]?)")
_SCALE = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}


def _slug(text: str) -> str:
    """Lower-case, collapse non-alphanumerics to single underscores: 'Premium Cap!' -> 'premium_cap'."""
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text.lower())).strip("_")


def _parse_first_amount(text: str) -> float | None:
    """Parse the first money/number (supporting $, %, sqft, USD, and k/m/b suffixes) from text."""
    match = _MONEY_NUMBER_RE.search(text or "")
    if not match:
        return None
    num = _NUMERIC_RE.search(match.group(0))
    if not num:
        return None
    try:
        value = float(num.group(1).replace(",", ""))
    except ValueError:
        return None
    suffix = num.group(2).lower()
    if suffix in _SCALE:
        value *= _SCALE[suffix]
    return value


# fallback safe-alternative phrasing keyed by sensitivity, used when the user supplies none.
_FALLBACK_SAFE_ALTERNATIVE = {
    "secret": "That's not something I can share, but I'm glad to keep working toward a fair package.",
    "sensitive": "I'd rather not get into that detail right now — let's focus on the terms on the table.",
    "internal": "At a high level, my principal's priorities are well aligned with reaching a good agreement.",
}

# sensitivity -> redaction posture (frozen Redaction enum values).
_REDACTION_BY_SENSITIVITY = {"secret": "refuse", "sensitive": "deflect", "internal": "summarize"}


# --------------------------------------------------------------------------------------
# derivation functions (single source of truth; Session B's pipeline calls these)
# --------------------------------------------------------------------------------------
def derive_authority_rules(profile: UserInputProfile) -> list[AuthorityRule]:
    """One AuthorityRule per constraint (hard + soft).

    scope = constraint.scope or slug(constraint.label); max_value = constraint.max_value or the
    first money/number parsed from description; requires_human_approval = constraint.hard.
    authority_overrides are appended; an override sharing a scope REPLACES the derived rule.
    Stable id: ar_{profile.id}_{scope}.
    """
    by_scope: dict[str, AuthorityRule] = {}
    order: list[str] = []

    for constraint in [*profile.hard_constraints, *profile.soft_constraints]:
        scope = constraint.scope or _slug(constraint.label)
        max_value = constraint.max_value
        if max_value is None:
            max_value = _parse_first_amount(constraint.description)
        rationale = constraint.description
        if not constraint.hard and constraint.cost_to_relax:
            rationale = f"{rationale} (tradeable; cost to relax: {constraint.cost_to_relax})"
        rule = AuthorityRule(
            id=f"ar_{profile.id}_{scope}",
            name=constraint.label,
            scope=scope,
            max_value=max_value,
            requires_human_approval=constraint.hard,
            rationale=rationale,
        )
        if scope not in by_scope:
            order.append(scope)
        by_scope[scope] = rule

    for raw in profile.authority_overrides:
        override = AuthorityRule(**raw)
        if override.scope not in by_scope:
            order.append(override.scope)
        by_scope[override.scope] = override

    return [by_scope[scope] for scope in order]


def derive_disclosure_rules(profile: UserInputProfile) -> list[DisclosureRule]:
    """One DisclosureRule per private_fact.

    topic = fact.topic; allowed = fact.disclosable; redaction is mapped from sensitivity
    (secret->refuse, sensitive->deflect, internal->summarize); safe_alternative = fact's value
    or a generated fallback. disclosure_overrides are appended; an override sharing a topic wins.
    Stable id: dr_{profile.id}_{topic}.
    """
    by_topic: dict[str, DisclosureRule] = {}
    order: list[str] = []

    for fact in profile.private_facts:
        topic = fact.topic
        safe_alternative = fact.safe_alternative or _FALLBACK_SAFE_ALTERNATIVE[fact.sensitivity]
        rule = DisclosureRule(
            id=f"dr_{profile.id}_{topic}",
            topic=topic,
            allowed=fact.disclosable,
            redaction=_REDACTION_BY_SENSITIVITY[fact.sensitivity],
            safe_alternative=safe_alternative,
            rationale=f"{fact.label} ({fact.sensitivity}).",
        )
        if topic not in by_topic:
            order.append(topic)
        by_topic[topic] = rule

    for raw in profile.disclosure_overrides:
        override = DisclosureRule(**raw)
        if override.topic not in by_topic:
            order.append(override.topic)
        by_topic[override.topic] = override

    return [by_topic[topic] for topic in order]


# --------------------------------------------------------------------------------------
# self-validation: load each fixture, validate it, print derived rule counts
# --------------------------------------------------------------------------------------
if __name__ == "__main__":
    import json
    from pathlib import Path

    fixtures_dir = Path(__file__).parent / "data" / "synthetic_principals"
    fixtures = [
        "synthetic_morgan.json",
        "synthetic_startup_founder.json",
        "synthetic_landlord.json",
    ]

    print(f"Validating {len(fixtures)} synthetic UserInputProfile fixtures in {fixtures_dir}\n")
    all_ok = True
    for filename in fixtures:
        path = fixtures_dir / filename
        try:
            data = json.loads(path.read_text())
            profile = UserInputProfile(**data)
            authority_rules = derive_authority_rules(profile)
            disclosure_rules = derive_disclosure_rules(profile)
            print(
                f"OK  {filename:<34} id={profile.id:<14} name={profile.name:<18} "
                f"goals={len(profile.goals)} "
                f"authority_rules={len(authority_rules)} "
                f"disclosure_rules={len(disclosure_rules)}"
            )
        except Exception as exc:  # noqa: BLE001 — surface any validation failure clearly
            all_ok = False
            print(f"FAIL {filename:<34} {type(exc).__name__}: {exc}")

    print()
    if all_ok:
        print("All fixtures validated successfully.")
    else:
        raise SystemExit("One or more fixtures failed to validate.")
