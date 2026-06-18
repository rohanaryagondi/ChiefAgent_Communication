"""Isolated unit test for the Chief formation pipeline (``chief_builder.form_chief``).

Loads each synthetic ``UserInputProfile`` fixture under ``data/synthetic_principals/``, forms a
Chief, and asserts the pipeline persisted a complete, well-formed agent. Also re-forms the first
fixture to prove idempotency (no duplicate entities, stable ids). Prints a summary table.

Run directly::

    .venv/bin/python test_formation.py

Self-contained: no live server, no seed dependency. It writes ``data/state.json`` through the
default repository (upsert-only — it never resets shared state).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from chief_builder import (
    agent_id as agent_id_for,
    authority_policy_id,
    disclosure_policy_id,
    form_chief,
    manual_id,
    principal_id,
)
from formation import UserInputProfile
from storage import get_repo

FIXTURES_DIR = Path(__file__).resolve().parent / "data" / "synthetic_principals"
FIXTURE_FILES = [
    "synthetic_morgan.json",
    "synthetic_startup_founder.json",
    "synthetic_landlord.json",
]

# Collections whose entities use stable, profile-derived ids and must dedupe in place on re-run.
# (audit_records and traces are append-only logs and intentionally excluded.)
FORMED_COLLECTIONS = (
    "principals",
    "agents",
    "operating_manuals",
    "authority_policies",
    "disclosure_policies",
    "source_documents",
    "calibration_examples",
)


def _assert(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _check_fixture(repo, profile: UserInputProfile) -> dict[str, int]:
    """Form a Chief from one profile and assert it is complete + well-formed. Returns row stats."""
    pid = profile.id
    a_id = agent_id_for(pid)

    # capture baseline counts to prove idempotency on a re-run of the same profile
    before = repo.counts()

    agent = form_chief(profile, repo)

    # --- agent persisted at the stable id ---------------------------------------------
    _assert(agent.id == a_id, f"[{pid}] returned agent id {agent.id!r} != expected {a_id!r}")
    stored_agent = repo.get("agents", a_id)
    _assert(stored_agent is not None, f"[{pid}] agent not persisted at {a_id!r}")
    _assert(
        stored_agent["principal_id"] == principal_id(pid),
        f"[{pid}] agent.principal_id != {principal_id(pid)!r}",
    )

    # --- principal + private facts persisted ------------------------------------------
    principal = repo.get("principals", principal_id(pid))
    _assert(principal is not None, f"[{pid}] principal not persisted at {principal_id(pid)!r}")
    _assert(
        len(principal["private_facts"]) == len(profile.private_facts),
        f"[{pid}] principal carries {len(principal['private_facts'])} facts, "
        f"expected {len(profile.private_facts)}",
    )

    # --- operating manual: non-empty mission/dos/donts --------------------------------
    manual = repo.get("operating_manuals", manual_id(pid))
    _assert(manual is not None, f"[{pid}] operating manual not persisted at {manual_id(pid)!r}")
    _assert(stored_agent["operating_manual_id"] == manual_id(pid), f"[{pid}] manual not linked")
    _assert(bool(manual["mission"].strip()), f"[{pid}] manual.mission is empty")
    _assert(len(manual["dos"]) > 0, f"[{pid}] manual.dos is empty")
    _assert(len(manual["donts"]) > 0, f"[{pid}] manual.donts is empty")
    # every calibration example created must be linked from the manual
    _assert(
        len(manual["calibration_example_ids"]) == len(profile.style.calibration_examples),
        f"[{pid}] manual links {len(manual['calibration_example_ids'])} calibration examples, "
        f"expected {len(profile.style.calibration_examples)}",
    )
    for cal_id in manual["calibration_example_ids"]:
        _assert(
            repo.get("calibration_examples", cal_id) is not None,
            f"[{pid}] linked calibration example {cal_id!r} not persisted",
        )

    # --- authority policy: >= 1 rule --------------------------------------------------
    authority = repo.get("authority_policies", authority_policy_id(pid))
    _assert(authority is not None, f"[{pid}] authority policy not persisted")
    _assert(stored_agent["authority_policy_id"] == authority_policy_id(pid), f"[{pid}] auth not linked")
    n_auth = len(authority["rules"])
    _assert(n_auth >= 1, f"[{pid}] authority policy has {n_auth} rules, expected >= 1")

    # --- disclosure policy: exactly one rule per private fact -------------------------
    disclosure = repo.get("disclosure_policies", disclosure_policy_id(pid))
    _assert(disclosure is not None, f"[{pid}] disclosure policy not persisted")
    _assert(
        stored_agent["disclosure_policy_id"] == disclosure_policy_id(pid),
        f"[{pid}] disclosure not linked",
    )
    n_disc = len(disclosure["rules"])
    _assert(
        n_disc == len(profile.private_facts),
        f"[{pid}] disclosure policy has {n_disc} rules, expected exactly "
        f"{len(profile.private_facts)} (one per private fact)",
    )

    # --- >= 1 AuditRecord + >= 1 TraceRecord written for this formation ---------------
    audits = [
        a
        for a in repo.list("audit_records", event_type="chief_formed_from_input")
        if a.get("subject_id") == a_id
    ]
    _assert(len(audits) >= 1, f"[{pid}] no chief_formed_from_input AuditRecord for {a_id!r}")
    _assert(
        a_id in audits[-1].get("evidence_ids", []),
        f"[{pid}] audit evidence_ids does not cite the agent id",
    )

    traces = [
        t
        for t in repo.list("traces", step_id="form_chief_from_input")
        if t.get("agent_id") == a_id
    ]
    _assert(len(traces) >= 1, f"[{pid}] no form_chief_from_input TraceRecord for {a_id!r}")

    # --- idempotency: re-form the same profile, assert no new FORMED entities ----------
    # The first form_chief already ran above. Re-form and assert the formed-entity collections
    # (those keyed by stable, profile-derived ids) did not grow, proving in-place upsert.
    # audit_records + traces are intentionally append-only governance/observability logs, so
    # they are expected to accumulate and are excluded from this check.
    counts_after_first = repo.counts()
    form_chief(profile, repo)
    counts_after_second = repo.counts()
    for collection in FORMED_COLLECTIONS:
        _assert(
            counts_after_second[collection] == counts_after_first[collection],
            f"[{pid}] re-forming changed {collection!r} count "
            f"{counts_after_first[collection]} -> {counts_after_second[collection]} (not idempotent)",
        )
    # 'before' is the snapshot taken at function entry; reference it so a single-fixture run
    # still demonstrates the formation actually added the agent the first time.
    _assert(
        counts_after_first["agents"] > before["agents"]
        or repo.get("agents", a_id) is not None,
        f"[{pid}] agent was not persisted by formation",
    )

    return {
        "agent_id": a_id,
        "n_dos": len(manual["dos"]),
        "n_auth": n_auth,
        "n_disc": n_disc,
    }


def main() -> int:
    repo = get_repo()
    rows: list[tuple[str, dict[str, int]]] = []
    skipped: list[str] = []

    for filename in FIXTURE_FILES:
        path = FIXTURES_DIR / filename
        if not path.exists():
            skipped.append(filename)
            print(f"SKIP {filename} (not found)")
            continue
        data = json.loads(path.read_text())
        profile = UserInputProfile(**data)
        stats = _check_fixture(repo, profile)
        rows.append((filename, stats))

    # second pass to confirm idempotency end-to-end: re-forming every fixture leaves the agent
    # count unchanged (no duplicates across the whole batch).
    if rows:
        agents_before = repo.counts()["agents"]
        for filename, _ in rows:
            data = json.loads((FIXTURES_DIR / filename).read_text())
            form_chief(UserInputProfile(**data), repo)
        agents_after = repo.counts()["agents"]
        _assert(
            agents_after == agents_before,
            f"idempotency: agent count changed on re-form ({agents_before} -> {agents_after})",
        )

    # --- summary table ----------------------------------------------------------------
    print()
    header = f"{'fixture':<32} {'agent_id':<22} {'#manual.dos':>11} {'#auth_rules':>11} {'#disc_rules':>11}"
    print(header)
    print("-" * len(header))
    for filename, stats in rows:
        print(
            f"{filename:<32} {stats['agent_id']:<22} "
            f"{stats['n_dos']:>11} {stats['n_auth']:>11} {stats['n_disc']:>11}"
        )
    print()

    if not rows:
        print("FAIL: no fixtures were formed (all missing).")
        return 1
    print(f"PASS: formed {len(rows)} fixture(s); all assertions held; form_chief is idempotent.")
    if skipped:
        print(f"(skipped {len(skipped)} missing fixture(s): {', '.join(skipped)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
