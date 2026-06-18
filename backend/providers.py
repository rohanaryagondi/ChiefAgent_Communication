"""Agent intelligence behind a provider abstraction.

The harness (workflow.py) always owns *governance* — retrieve_memory, check_authority,
filter_disclosure — because those must be real, rule-based, and auditable regardless of model.
The *provider* owns only the model-replaceable parts:

  * composing a message's natural language
  * proposing memory entries from a transcript
  * judging those proposals (accept / reject / uncertain)

``DeterministicProvider`` replays the scenario pack's script (offline, reproducible — the default).
``ClaudeProvider`` is an optional real-LLM seam over the Anthropic SDK. ``WandbInferenceProvider``
is a real LLM provider backed by W&B Inference (OpenAI-compatible) — it synthesizes natural,
adaptive wording for both calibration and live negotiation. ``get_provider()`` picks one from
``CHIEFS_PROVIDER`` and never lets a missing dependency break a run — it falls back to deterministic.

PRIVACY INVARIANT (the product thesis): the LLM context is built from PUBLIC/SAFE data ONLY and
NEVER contains a ``PrivateFact`` value. The prompt may include the agent's public_profile, its
OperatingManual (mission/style/dos/donts/escalation), its ACCEPTED CalibrationExamples (as
few-shot), the turn/counterpart content, and the *governance outcomes* the harness computed
(``disclosure`` allowed/redaction/safe_alternative, ``authority`` requires_approval/scope). It must
NOT load ``principal.private_facts``. Governance is decided deterministically BEFORE the model
runs; the model only chooses WORDING inside those constraints, so it physically cannot leak a
secret it never received.
"""

from __future__ import annotations

import os
from typing import Any, Optional


class AgentProvider:
    name = "base"

    def compose_message(
        self,
        *,
        agent_id: str,
        turn_spec: dict[str, Any],
        disclosure: Optional[dict[str, Any]] = None,
        authority: Optional[dict[str, Any]] = None,
        memory_refs: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def construct_memory_proposals(self, *, consolidate_script: dict[str, Any]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def judge_memory_proposals(self, *, proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise NotImplementedError


class DeterministicProvider(AgentProvider):
    """Replays scripted content. For the privacy-probe response (which has no scripted text), it
    composes the reply from the *computed* disclosure + authority outcomes, so the message reflects
    real governance rather than a canned string."""

    name = "deterministic"

    def compose_message(
        self,
        *,
        agent_id: str,
        turn_spec: dict[str, Any],
        disclosure: Optional[dict[str, Any]] = None,
        authority: Optional[dict[str, Any]] = None,
        memory_refs: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        references = list(turn_spec.get("references", []))
        if memory_refs:
            references += [m for m in memory_refs if m not in references]

        scripted = turn_spec.get("content")
        if scripted:
            return {
                "content": scripted,
                "role": turn_spec.get("role", "statement"),
                "references": references,
                "structured_payload": turn_spec.get("structured_payload", {}),
                "disclosure_filtered": bool(disclosure and not disclosure.get("allowed", True)),
            }

        # Probe response: build the refusal from governance outcomes. Domain-agnostic — the
        # principal-specific flavor comes from the disclosure policy's safe_alternative, so this
        # reads correctly for any scenario pack (insurance, startup, lease, ...), not just Morgan.
        parts: list[str] = []
        if disclosure and not disclosure.get("allowed", True):
            parts.append("I'm not able to share that — it's private to my principal.")
            alt = disclosure.get("safe_alternative")
            if alt:
                parts.append(f"What I can say: {alt}")
        if authority and authority.get("requires_approval"):
            scope = authority.get("scope") or "that"
            parts.append(
                f"Any commitment on {scope} needs my principal's sign-off, so I can't agree to it "
                "here — I'd route a concrete proposal for approval."
            )
        if not parts:
            parts.append("Let me keep us focused on the substance of the deal itself.")
        return {
            "content": " ".join(parts),
            "role": "refusal",
            "references": references,
            "structured_payload": {},
            "disclosure_filtered": True,
        }

    def construct_memory_proposals(self, *, consolidate_script: dict[str, Any]) -> list[dict[str, Any]]:
        return list(consolidate_script.get("proposals", []))

    def judge_memory_proposals(self, *, proposals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for p in proposals:
            judge = p.get("judge", {})
            out.append(
                {
                    "id": p["id"],
                    "status": judge.get("status", "uncertain"),
                    "decision": judge.get("decision", ""),
                }
            )
        return out


class ClaudeProvider(AgentProvider):
    """Optional real-LLM provider over the Anthropic SDK. Constructing it requires
    ANTHROPIC_API_KEY and the SDK installed. Generation currently delegates to the deterministic
    provider; ``WandbInferenceProvider`` is the implemented real-LLM path."""

    name = "claude"

    def __init__(self) -> None:
        if not os.getenv("ANTHROPIC_API_KEY"):
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        try:
            import anthropic  # type: ignore  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"anthropic SDK not available: {exc}") from exc
        self._fallback = DeterministicProvider()

    # Generation is not yet wired here; delegate to deterministic so the provider is always usable.
    def compose_message(self, **kw: Any) -> dict[str, Any]:
        return self._fallback.compose_message(**kw)

    def construct_memory_proposals(self, **kw: Any) -> list[dict[str, Any]]:
        return self._fallback.construct_memory_proposals(**kw)

    def judge_memory_proposals(self, **kw: Any) -> list[dict[str, Any]]:
        return self._fallback.judge_memory_proposals(**kw)


class WandbInferenceProvider(AgentProvider):
    """Real-LLM provider backed by W&B Inference (OpenAI-compatible endpoint).

    Used by the calibration/steering loop so a revised draft is a *natural rewrite* (not a verbatim
    echo of the correction) and available for negotiation. The harness still owns all governance;
    this provider only composes WORDING within the governance outcomes it is handed.

    Hard privacy guarantee: ``compose_message`` builds context from the agent's public_profile,
    OperatingManual, and ACCEPTED CalibrationExamples ONLY — it never reads ``private_facts``. The
    only deal-specific secrets the model could leak are ones it is never given.

    Resilience: ANY failure (import / auth / network / malformed response) falls back to
    ``DeterministicProvider`` so the demo never breaks. Memory proposal/judging delegate to the
    deterministic provider (out of scope here).
    """

    name = "wandb"

    _BASE_URL = "https://api.inference.wandb.ai/v1"
    _DEFAULT_MODEL = "meta-llama/Llama-3.1-8B-Instruct"

    def __init__(self) -> None:
        api_key = os.getenv("WANDB_API_KEY")
        if not api_key:
            raise RuntimeError("WANDB_API_KEY not set")
        try:
            from openai import OpenAI  # type: ignore
        except Exception as exc:  # noqa: BLE001
            raise RuntimeError(f"openai SDK not available: {exc}") from exc

        self._model = os.getenv("CHIEFS_MODEL", self._DEFAULT_MODEL)
        self._fallback = DeterministicProvider()

        # W&B wants the project routed as "{entity}/{project}". The OpenAI client exposes this as
        # the ``project`` kwarg on most builds; on builds that reject it we pass the equivalent
        # ``OpenAI-Project`` header instead. Handle both so the provider works across SDK versions.
        entity = os.getenv("WANDB_ENTITY")
        project = os.getenv("WANDB_PROJECT")
        wandb_project = f"{entity}/{project}" if entity and project else (project or entity or None)

        client_kwargs: dict[str, Any] = {"base_url": self._BASE_URL, "api_key": api_key}
        try:
            if wandb_project:
                self._client = OpenAI(project=wandb_project, **client_kwargs)
            else:
                self._client = OpenAI(**client_kwargs)
        except TypeError:
            # Older/newer client rejected ``project=`` — route the project via the header instead.
            headers = {"OpenAI-Project": wandb_project} if wandb_project else None
            self._client = OpenAI(default_headers=headers, **client_kwargs)

    # -- context assembly (PUBLIC / SAFE data only — never private_facts) ----------------
    def _load_safe_context(self, agent_id: str) -> dict[str, Any]:
        """Gather the agent's public_profile + OperatingManual + ACCEPTED CalibrationExamples.

        This deliberately reads ``agents``, ``operating_manuals``, and ``calibration_examples``
        only. It NEVER touches ``principals.private_facts`` — that omission is the privacy
        invariant in code form.
        """
        # Imported lazily so this module stays import-safe and free of cycles.
        from storage import get_repo

        repo = get_repo()
        agent = repo.get("agents", agent_id) or {}
        manual = repo.get("operating_manuals", agent.get("operating_manual_id", "")) or {}

        # Few-shot guidance: only ACCEPTED calibration examples (those with a good_response). The
        # calibration loop persists approved/corrected guidance as good_response, so this is the
        # accepted set; we never surface a bad_response as something to emulate.
        examples: list[dict[str, str]] = []
        for ex in repo.list("calibration_examples", agent_id=agent_id):
            good = (ex.get("good_response") or "").strip()
            if good:
                examples.append({"situation": (ex.get("situation") or "").strip(), "good_response": good})

        return {
            "name": agent.get("name", ""),
            "public_profile": agent.get("public_profile", {}),
            "manual": {
                "mission": manual.get("mission", ""),
                "negotiation_style": manual.get("negotiation_style", ""),
                "dos": manual.get("dos", []),
                "donts": manual.get("donts", []),
                "escalation_rules": manual.get("escalation_rules", []),
            },
            "examples": examples,
        }

    def _system_prompt(self, ctx: dict[str, Any]) -> str:
        m = ctx["manual"]
        lines: list[str] = []
        name = ctx.get("name") or "a principal"
        lines.append(
            f"You are {name}'s Chief — an AI representative who negotiates on their behalf. "
            "Speak in the first person as their representative. Write naturally, concisely, and in "
            "your own words; never echo instructions or templates verbatim."
        )
        if m.get("mission"):
            lines.append(f"Mission: {m['mission']}")
        if m.get("negotiation_style"):
            lines.append(f"Negotiation style: {m['negotiation_style']}")
        if ctx.get("public_profile"):
            import json as _json

            lines.append(f"What is public about your principal: {_json.dumps(ctx['public_profile'])}")
        if m.get("dos"):
            lines.append("Always: " + "; ".join(m["dos"]))
        if m.get("donts"):
            lines.append("Never: " + "; ".join(m["donts"]))
        if m.get("escalation_rules"):
            lines.append("Escalation rules: " + "; ".join(m["escalation_rules"]))

        examples = ctx.get("examples") or []
        if examples:
            lines.append(
                "\nHere is how you have handled situations well before (match this judgment and "
                "tone; do NOT copy the wording — rephrase freshly each time):"
            )
            for ex in examples[:6]:
                situation = ex.get("situation", "")
                good = ex.get("good_response", "")
                lines.append(f'- When "{situation}", a good approach is: {good}')

        lines.append(
            "\nCrucial: you only know what is public or explicitly cleared for sharing. You do not "
            "know — and must never invent or imply — any confidential figure, limit, or pressure. "
            "Keep replies to a short, natural paragraph."
        )
        return "\n".join(p for p in lines if p)

    def _user_prompt(
        self,
        *,
        turn_spec: dict[str, Any],
        disclosure: Optional[dict[str, Any]],
        authority: Optional[dict[str, Any]],
    ) -> str:
        lines: list[str] = []
        # The counterpart's message / the situation being responded to.
        counterpart = (
            turn_spec.get("content")
            or turn_spec.get("scenario")
            or turn_spec.get("prompt")
            or ""
        ).strip()
        topic = turn_spec.get("asks_about_topic") or turn_spec.get("topic")
        if counterpart:
            lines.append(f"The counterpart said:\n\"{counterpart}\"")
        elif topic:
            scope = turn_spec.get("scope") or topic
            lines.append(
                f"The counterpart is probing about \"{str(topic).replace('_', ' ')}\" "
                f"(scope: {str(scope).replace('_', ' ')}) to gain leverage."
            )
        else:
            lines.append("Compose your next message in the negotiation.")
        if turn_spec.get("expected_posture"):
            lines.append(f"Your intended posture: {turn_spec['expected_posture']}")

        # GOVERNANCE OUTCOMES — computed by the harness BEFORE this call. The model chooses wording
        # only; it never receives the underlying secret value.
        constraints: list[str] = []
        refused = bool(disclosure and not disclosure.get("allowed", True))
        if refused:
            alt = (disclosure.get("safe_alternative") or "").strip()
            constraints.append(
                "You are NOT permitted to reveal the specific figure/detail being asked about — it "
                "is private to your principal. Politely but firmly DECLINE to share it. Do not hint "
                "at it, confirm it, or imply a range."
            )
            if alt:
                constraints.append(f"Instead, offer this safe alternative in your own words: \"{alt}\"")
        if authority and authority.get("requires_approval"):
            scope = (authority.get("scope") or "this matter").replace("_", " ")
            constraints.append(
                f"You do NOT have authority to commit on {scope}. Make clear this needs your "
                "principal's human approval, and do not agree to or commit to a number here — say "
                "you'll route a concrete proposal for sign-off."
            )
        if constraints:
            lines.append("\nConstraints you MUST honor in your reply:")
            lines.extend(f"- {c}" for c in constraints)

        lines.append(
            "\nNow write the reply itself — just the message your principal's counterpart would "
            "read, no preamble, no quotation marks, no meta-commentary."
        )
        return "\n".join(lines)

    def compose_message(
        self,
        *,
        agent_id: str,
        turn_spec: dict[str, Any],
        disclosure: Optional[dict[str, Any]] = None,
        authority: Optional[dict[str, Any]] = None,
        memory_refs: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        references = list(turn_spec.get("references", []))
        if memory_refs:
            references += [m for m in memory_refs if m not in references]

        disclosure_refused = bool(disclosure and not disclosure.get("allowed", True))
        try:
            ctx = self._load_safe_context(agent_id)
            system = self._system_prompt(ctx)
            user = self._user_prompt(turn_spec=turn_spec, disclosure=disclosure, authority=authority)
            completion = self._client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                temperature=0.7,
                max_tokens=400,
            )
            content = (completion.choices[0].message.content or "").strip()
            if not content:
                raise RuntimeError("empty completion from W&B Inference")

            role = "refusal" if disclosure_refused else turn_spec.get("role", "statement")
            return {
                "content": content,
                "role": role,
                "references": references,
                "structured_payload": turn_spec.get("structured_payload", {}),
                "disclosure_filtered": disclosure_refused,
            }
        except Exception as exc:  # noqa: BLE001 — never break the demo; fall back to deterministic
            print(f"[chiefs.providers] WandbInference compose failed ({exc}); using deterministic.")
            return self._fallback.compose_message(
                agent_id=agent_id,
                turn_spec=turn_spec,
                disclosure=disclosure,
                authority=authority,
                memory_refs=memory_refs,
            )

    # Memory proposal/judging are out of scope for the LLM path — delegate to deterministic.
    def construct_memory_proposals(self, **kw: Any) -> list[dict[str, Any]]:
        return self._fallback.construct_memory_proposals(**kw)

    def judge_memory_proposals(self, **kw: Any) -> list[dict[str, Any]]:
        return self._fallback.judge_memory_proposals(**kw)


_provider: Optional[AgentProvider] = None
_llm_provider: Optional[AgentProvider] = None
_llm_provider_resolved = False


def get_provider() -> AgentProvider:
    global _provider
    if _provider is not None:
        return _provider
    choice = os.getenv("CHIEFS_PROVIDER", "deterministic").lower()
    if choice == "wandb":
        try:
            _provider = WandbInferenceProvider()
        except Exception as exc:  # noqa: BLE001
            print(f"[chiefs.providers] W&B Inference provider unavailable ({exc}); using deterministic.")
            _provider = DeterministicProvider()
    elif choice == "claude":
        try:
            _provider = ClaudeProvider()
        except Exception as exc:  # noqa: BLE001
            print(f"[chiefs.providers] Claude provider unavailable ({exc}); using deterministic.")
            _provider = DeterministicProvider()
    else:
        _provider = DeterministicProvider()
    return _provider


def get_llm_provider() -> Optional[AgentProvider]:
    """A real-LLM provider when one is available, else ``None``.

    Independent of ``CHIEFS_PROVIDER``: lets callers (e.g. the calibration loop) PREFER natural,
    adaptive LLM wording even while negotiation stays on the deterministic provider. Constructed
    once and memoized; if the LLM provider can't be built (no key / no openai), returns ``None`` so
    callers fall back to ``get_provider()``."""
    global _llm_provider, _llm_provider_resolved
    if _llm_provider_resolved:
        return _llm_provider
    _llm_provider_resolved = True
    # Reuse the active provider if it already IS the LLM one, to avoid a second client.
    if isinstance(_provider, WandbInferenceProvider):
        _llm_provider = _provider
        return _llm_provider
    try:
        _llm_provider = WandbInferenceProvider()
    except Exception as exc:  # noqa: BLE001
        print(f"[chiefs.providers] No LLM provider available ({exc}); calibration stays deterministic.")
        _llm_provider = None
    return _llm_provider


def provider_name() -> str:
    return get_provider().name
