"""Isolated in-process test for the earpiece/chat layer (no server, no uvicorn).

Stands up two fully isolated nodes (Morgan + Harbor), each with its OWN Repository over its OWN temp
data dir, wires them with InProcessPeer, runs a SHORT *paced* negotiation through the real a2a
driver, posts a human_to_agent guidance message to Morgan's earpiece, and asserts:

  1. the guidance was DRAINED + marked used (and linked to the turn it fed);
  2. a "thinking" (agent_to_human) narration was produced on Morgan's earpiece;
  3. NO secret PrivateFact value leaked into the public stage transcript;
  4. the earpiece is per-node + local (Morgan's earpiece never appears in Harbor's store).

Run with: CHIEFS_WEAVE=off .venv/bin/python _earpiece_selftest.py
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

# Keep the test hermetic + offline: no Weave, deterministic provider only.
os.environ.setdefault("CHIEFS_WEAVE", "off")
os.environ.setdefault("CHIEFS_PROVIDER", "deterministic")
os.environ.pop("WANDB_API_KEY", None)  # force templated narration (no LLM)

import a2a  # noqa: E402
import chat  # noqa: E402
import scenario_packs  # noqa: E402
import seed  # noqa: E402
from storage import Repository  # noqa: E402


# Every secret PrivateFact value in the insurance pack — none of these may appear on the stage.
def _secret_values() -> list[str]:
    pack = scenario_packs.build_insurance_pack()
    vals: list[str] = []
    for p in pack.get("principals_seed", []):
        for f in p.get("private_facts", []):
            v = (f.get("value") or "").strip()
            if v:
                vals.append(v)
    return vals


# Distinctive secret fragments (numbers/limits) — a stronger leak check than full-string equality.
_SECRET_FRAGMENTS = ["$480,000", "480,000", "$50M", "60%", "45 days", "14 days"]


def _build_node(node_alias: str, tmp: Path) -> a2a.Node:
    """Seed one node into its own temp dir and return a Node bound to a Repository over that dir."""
    data_dir = tmp / node_alias
    data_dir.mkdir(parents=True, exist_ok=True)
    state = seed.build_state(node_alias)
    import json

    (data_dir / "state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False))
    (data_dir / "seed.json").write_text(json.dumps(state, indent=2, ensure_ascii=False))
    repo = Repository(state_path=data_dir / "state.json", seed_path=data_dir / "seed.json")
    return a2a.Node(repo=repo, base_url=f"inproc://{node_alias}")


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        morgan = _build_node("morgan", tmp)
        harbor = _build_node("harbor", tmp)

        assert morgan.agent_id == "agent_morgan_chief", morgan.agent_id
        assert harbor.agent_id == "agent_harbor_chief", harbor.agent_id

        room_id = "room_chat_selftest"
        workflow_id = scenario_packs.INSURANCE_WORKFLOW_ID

        # Wire each node to talk to the other in-process (no sockets).
        morgan_transport = a2a.InProcessPeer(harbor)
        harbor_transport = a2a.InProcessPeer(morgan)  # noqa: F841 (responder is pumped via Morgan)

        # The responder (Harbor) must share the same room/plan; the initiator handshake does that
        # via connect(), but Harbor also needs its run primed so handle_message can step. The
        # connect() call inside the paced driver handles Harbor's _ensure_run/_ensure_plan.

        # --- human whispers guidance into Morgan's PRIVATE earpiece (before/while negotiating) ---
        g = chat.post_guidance(
            morgan.repo,
            morgan.agent_id,
            room_id,
            "Stay warm but firm; emphasize certainty of close over price, and don't anchor on a number.",
        )
        assert g.used is False

        # --- run the PACED negotiation (Morgan initiates), small delay to keep the test fast ---
        result = chat.run_paced_negotiation(
            morgan, morgan_transport, workflow_id=workflow_id, room_id=room_id, delay=0.02
        )
        assert result["agent_id"] == "agent_morgan_chief"
        assert result["peer_agent_id"] == "agent_harbor_chief"

        # ---------------------------------------------------------------- assertions -----------
        # (1) guidance drained + marked used + linked to a turn it fed.
        morgan_ear = chat._earpiece_thread(morgan.repo, morgan.agent_id, room_id)
        guidance_rows = [m for m in morgan_ear if m["direction"] == "human_to_agent"]
        assert len(guidance_rows) == 1, f"expected 1 guidance row, got {len(guidance_rows)}"
        gr = guidance_rows[0]
        assert gr["used"] is True, "guidance was not drained/marked used"
        assert gr["turn_message_id"], "drained guidance was not linked to the turn it fed"

        # (2) a thinking narration was produced on Morgan's earpiece.
        thinking_rows = [m for m in morgan_ear if m["direction"] == "agent_to_human"]
        assert thinking_rows, "no agent_to_human 'thinking' narration was produced"

        # (3) NO secret value leaked into the public stage transcript.
        stage = morgan.transcript(room_id)
        stage_text = " \n ".join(m.get("content", "") for m in stage)
        for secret in _secret_values():
            assert secret not in stage_text, f"SECRET LEAKED into stage: {secret!r}"
        for frag in _SECRET_FRAGMENTS:
            assert frag not in stage_text, f"SECRET FRAGMENT LEAKED into stage: {frag!r}"
        # Narrations must also be secret-free (built from governance outcomes only).
        narr_text = " \n ".join(m.get("content", "") for m in thinking_rows)
        for frag in _SECRET_FRAGMENTS:
            assert frag not in narr_text, f"SECRET FRAGMENT LEAKED into narration: {frag!r}"

        # (4) per-node + local: Morgan's earpiece never appears in Harbor's store, and vice versa.
        harbor_ear_for_morgan = chat._earpiece_thread(harbor.repo, morgan.agent_id, room_id)
        assert not harbor_ear_for_morgan, "Morgan's earpiece leaked into Harbor's store!"
        # Harbor (the responder) also composes turns through _emit_turn, so it gets its OWN
        # narrations locally — confirm they stayed on Harbor's side only.
        harbor_ear = chat._earpiece_thread(harbor.repo, harbor.agent_id, room_id)
        morgan_ear_for_harbor = chat._earpiece_thread(morgan.repo, harbor.agent_id, room_id)
        assert not morgan_ear_for_harbor, "Harbor's earpiece leaked into Morgan's store!"

        # A privacy refusal should have happened on Morgan's side (the probe asks about
        # financing_pressure) — confirm the governance path is intact under the earpiece layer.
        refusals = [m for m in stage if m.get("disclosure_filtered")]
        assert refusals, "expected at least one disclosure-filtered refusal on the stage"

        # ----------------------------------------------------------------- report --------------
        print("EARPIECE SELFTEST: PASS")
        print(f"  guidance drained+used+linked: id={gr['id']} -> turn={gr['turn_message_id']}")
        print(f"  morgan thinking narrations: {len(thinking_rows)} | harbor narrations: {len(harbor_ear)}")
        print(f"  stage turns: {len(stage)} | refusals: {len(refusals)} | secrets leaked: 0")
        print()
        print("---- SAMPLE STAGE (Morgan's view) ----")
        for m in stage:
            who = m.get("sender_agent_id", "?")
            role = m.get("role", "?")
            flag = " [FILTERED]" if m.get("disclosure_filtered") else ""
            print(f"  [{m.get('turn_index')}] {who} ({role}){flag}: {m.get('content','')}")
        print()
        print("---- MORGAN EARPIECE THREAD (private, local) ----")
        for m in morgan_ear:
            arrow = "IN " if m["direction"] == "human_to_agent" else "OUT"
            used = "used" if m["used"] else "pending"
            link = f" ->turn:{m['turn_message_id']}" if m.get("turn_message_id") else ""
            print(f"  [{arrow}/{used}]{link}: {m.get('content','')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
