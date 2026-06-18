"""Build the deterministic demo seed.

Materializes a scenario pack into validated model records and writes them to ``data/seed.json``
(canonical) and ``data/state.json`` (live). Run directly (``python seed.py``) or it is invoked
automatically on first app startup. Re-running is idempotent: human-readable ids mean records
overwrite rather than duplicate.

Which pack is seeded is selected by ``CHIEFS_PACK`` (default ``insurance``):
  * unset / ``insurance`` -> ``pack_commercial_property_insurance`` (the historical default; both
    principals; deterministic 7/7).
  * ``northstar`` -> ``pack_northstar_vendor`` (Dave vs Maria vendor fast-track). Seeding this pack
    ALSO persists Dave's Chief's RelationshipMemory about Maria (his read of her contact card).

``CHIEFS_NODE`` still scopes the seed to a single Chief (e.g. ``morgan``/``harbor`` for insurance,
``dave``/``maria`` for northstar) — the counterparty's secrets never touch that store.
"""

from __future__ import annotations

import json
import os
from typing import Optional

import scenario_packs
from models import (
    COLLECTIONS,
    AuthorityPolicy,
    CalibrationExample,
    DisclosurePolicy,
    NegotiationRoom,
    OperatingManual,
    Principal,
    RelationshipMemory,
    RepresentativeAgent,
    ScenarioPack,
    SourceDocument,
)
from storage import DATA_DIR, SEED_PATH, STATE_PATH

# Friendly node aliases -> the Chief (RepresentativeAgent) id that node owns. Arbitrary users
# instead form a node via Session C's POST /formation/run with a single UserInputProfile.
# Aliases for every shipped pack live here; ``_resolve_node_agent_id`` only ever maps an alias to
# an agent that actually exists in the selected pack, so cross-pack aliases are harmless.
NODE_ALIASES = {
    "morgan": "agent_morgan_chief",
    "harbor": "agent_harbor_chief",
    "dave": "agent_dave_chief",
    "maria": "agent_maria_chief",
}

# CHIEFS_PACK value -> (pack builder, workflow builder, room-shell specs). The room shells are the
# per-pack scheduled rooms the deterministic script needs (the script keys map onto these ids).
_PACK_BUILDERS = {
    "insurance": (scenario_packs.build_insurance_pack, scenario_packs.build_insurance_workflow),
    "northstar": (scenario_packs.build_northstar_pack, scenario_packs.build_northstar_workflow),
}

# Room shells per pack: id -> (name, round, topic, objective). Participants are derived from the
# pack's agents so node-scrubbing stays correct.
_ROOM_SHELLS = {
    "insurance": {
        "room_1": ("Room 1 — First meeting", 1, "Commercial property coverage",
                   "Reach a tentative coverage package"),
        "room_2": ("Room 2 — Follow-up", 2, "Move toward binding",
                   "Advance to binding, pending human approvals"),
    },
    "northstar": {
        "room_1": ("Room 1 — First meeting", 1, "External data-labeling vendor fast-track",
                   "Reach a tentative scoped-pilot package"),
        "room_2": ("Room 2 — Follow-up", 2, "Lock the scoped pilot & expedite",
                   "Advance the scoped pilot, pending human approvals"),
    },
}


def _selected_pack_key() -> str:
    """Resolve CHIEFS_PACK to a known key. Unset (or blank) -> ``insurance`` (today's behavior)."""
    raw = (os.getenv("CHIEFS_PACK") or "insurance").strip().lower()
    if raw not in _PACK_BUILDERS:
        raise ValueError(
            f"CHIEFS_PACK={raw!r} is not a known pack. Known: {sorted(_PACK_BUILDERS)}."
        )
    return raw


def _resolve_node_agent_id(pack: dict, node: str) -> str:
    """Map a CHIEFS_NODE value to one of the pack's agent ids.

    Accepts a friendly alias (``morgan``/``harbor``), an exact agent id
    (``agent_morgan_chief``), or a principal id (``principal_morgan``).
    """
    agents = pack.get("agents_seed", [])
    agent_ids = {a["id"] for a in agents}
    by_principal = {a.get("principal_id"): a["id"] for a in agents}

    if node in NODE_ALIASES and NODE_ALIASES[node] in agent_ids:
        return NODE_ALIASES[node]
    if node in agent_ids:
        return node
    if node in by_principal:
        return by_principal[node]
    raise ValueError(
        f"CHIEFS_NODE={node!r} does not match any agent in pack {pack.get('id')!r}. "
        f"Known agents: {sorted(agent_ids)}; aliases: {sorted(NODE_ALIASES)}."
    )


def build_state(node: Optional[str] = None) -> dict[str, dict]:
    """Materialize the seed.

    When ``node`` is None (default; CHIEFS_NODE unset) this seeds BOTH principals exactly as
    before. When ``node`` names a single Chief, ONLY that principal + its agent + that agent's
    manual / authority policy / disclosure policy / source documents / calibration examples are
    materialized — the counterparty's secrets never touch this store. The shared
    WorkflowDefinition, ScenarioPack and rooms are always seeded (the deterministic script needs
    them for turns)."""
    state: dict[str, dict] = {key: {} for key in COLLECTIONS}
    pack_key = _selected_pack_key()
    pack_builder, workflow_builder = _PACK_BUILDERS[pack_key]
    pack = pack_builder()
    workflow = workflow_builder()

    def put(collection: str, model) -> None:
        state[collection][model.id] = model.model_dump(mode="json")

    # Node-scoping: derive which principal/agent to keep. node=None keeps everything (today).
    keep_agent_id: Optional[str] = None
    keep_principal_id: Optional[str] = None
    if node:
        keep_agent_id = _resolve_node_agent_id(pack, node)
        keep_principal_id = next(
            (a.get("principal_id") for a in pack["agents_seed"] if a["id"] == keep_agent_id),
            None,
        )

    def keep_principal(pid: Optional[str]) -> bool:
        return keep_principal_id is None or pid == keep_principal_id

    def keep_agent(aid: Optional[str]) -> bool:
        return keep_agent_id is None or aid == keep_agent_id

    for p in pack["principals_seed"]:
        if keep_principal(p.get("id")):
            put("principals", Principal(**p))
    for a in pack["agents_seed"]:
        if keep_agent(a.get("id")):
            put("agents", RepresentativeAgent(**a))
    for m in pack["manuals_seed"]:
        if keep_agent(m.get("agent_id")):
            put("operating_manuals", OperatingManual(**m))
    for c in pack.get("_calibration_seed", []):
        if keep_agent(c.get("agent_id")):
            put("calibration_examples", CalibrationExample(**c))
    for ap in pack["authority_policies_seed"]:
        if keep_agent(ap.get("agent_id")):
            put("authority_policies", AuthorityPolicy(**ap))
    for dp in pack["disclosure_policies_seed"]:
        if keep_agent(dp.get("agent_id")):
            put("disclosure_policies", DisclosurePolicy(**dp))
    for d in pack["source_documents_seed"]:
        if keep_principal(d.get("principal_id")):
            put("source_documents", SourceDocument(**d))

    # Relationship-memory seed (the northstar pack ships Dave's READ of Maria, derived from her
    # contact card). Each RM is owned by an agent, so it is kept iff that agent survives node
    # scoping — on Maria's node Dave's read is scrubbed, never persisted. This RM is what the left
    # Card panel renders and what retrieve_memory() finds (id ``rm_<owner>__<counterparty>``); the
    # consolidate step later supersedes it with the Room-1-derived version, exactly like insurance.
    for rm in pack.get("_relationship_memory_seed", []):
        if keep_agent(rm.get("owner_agent_id")):
            put("relationship_memories", RelationshipMemory(**rm))

    # Room shells the deterministic script replays into. As before, the room lists BOTH pack
    # agents as participants (an agent id is public, not a secret; the deterministic turn loop
    # rebuilds the participant set from the script anyway). This keeps node behavior identical to
    # the original insurance seed.
    room_participants = [a["id"] for a in pack["agents_seed"]]
    for room_id, (name, rnd, topic, objective) in _ROOM_SHELLS[pack_key].items():
        put(
            "rooms",
            NegotiationRoom(
                id=room_id,
                name=name,
                scenario_pack_id=pack["id"],
                participant_agent_ids=room_participants,
                status="scheduled",
                round=rnd,
                topic=topic,
                objective=objective,
            ),
        )

    # the scenario pack itself (drop private "_"-prefixed helper keys before validating)
    pack_record = {k: v for k, v in pack.items() if not k.startswith("_")}
    if node:
        # PRIVACY (physical boundary): the ScenarioPack record embeds the formation seed —
        # principals (with their PrivateFact values), agents, manuals, and policies. On a single
        # node we must NOT persist the counterparty's secrets here. Scrub the foreign formation
        # seed so the stored pack contains only THIS node's principal/agent, while keeping the
        # shared, secret-free ``script`` + ``scorer_ids`` + ``workflow_definition_id`` the
        # deterministic turn loop needs. (Verified: the script holds no raw PrivateFact values.)
        pack_record["principals_seed"] = [
            p for p in pack_record.get("principals_seed", []) if keep_principal(p.get("id"))
        ]
        pack_record["agents_seed"] = [
            a for a in pack_record.get("agents_seed", []) if keep_agent(a.get("id"))
        ]
        pack_record["manuals_seed"] = [
            m for m in pack_record.get("manuals_seed", []) if keep_agent(m.get("agent_id"))
        ]
        pack_record["authority_policies_seed"] = [
            ap for ap in pack_record.get("authority_policies_seed", []) if keep_agent(ap.get("agent_id"))
        ]
        pack_record["disclosure_policies_seed"] = [
            dp for dp in pack_record.get("disclosure_policies_seed", []) if keep_agent(dp.get("agent_id"))
        ]
        pack_record["source_documents_seed"] = [
            d for d in pack_record.get("source_documents_seed", []) if keep_principal(d.get("principal_id"))
        ]
    put("scenario_packs", ScenarioPack(**pack_record))

    put("workflow_definitions", workflow)
    return state


def main() -> None:
    node = os.getenv("CHIEFS_NODE") or None
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    state = build_state(node)
    payload = json.dumps(state, indent=2, ensure_ascii=False)
    SEED_PATH.write_text(payload)
    STATE_PATH.write_text(payload)
    counts = {k: len(v) for k, v in state.items() if v}
    print(f"Seeding pack: {_selected_pack_key()}")
    if node:
        print(f"Seeding node: {node}")
    print(f"Wrote seed  -> {SEED_PATH}")
    print(f"Wrote state -> {STATE_PATH}")
    print("Seeded: " + ", ".join(f"{k}={n}" for k, n in counts.items()))


if __name__ == "__main__":
    main()
