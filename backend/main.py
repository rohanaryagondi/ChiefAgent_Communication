"""Chiefs FastAPI app.

Thin HTTP surface over the harness. Every endpoint reads/writes through the JSON Repository, so the
whole state is inspectable. CORS is open so a browser UI can call it. Workflow execution is
synchronous and deterministic — a run completes within the request. See docs/API_CONTRACT.md.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

# Load the repo-root .env (WANDB_API_KEY etc.) before any module reads os.getenv at import time.
load_dotenv(Path(__file__).resolve().parent.parent / ".env")

from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

import calibration
import seed as seed_module
import workflow as wf
from chief_builder import form_chief
from formation import UserInputProfile
from providers import provider_name
from storage import SEED_PATH, get_repo
from traces import init_tracing, weave_enabled

# Directory of synthetic UserInputProfile fixtures (used by GET /formation/examples).
SYNTHETIC_PRINCIPALS_DIR = Path(__file__).parent / "data" / "synthetic_principals"


def _ensure_seeded() -> None:
    repo = get_repo()
    if not SEED_PATH.exists():
        seed_module.main()
        repo.reload()
    elif sum(repo.counts().values()) == 0:
        repo.reset_from_seed()


# --------------------------------------------------------------------------------------
# Chief formation helpers (shared by /formation/* and the extended demo/run endpoints)
# --------------------------------------------------------------------------------------
def _profile_from_dict(data: Any, *, field: str) -> UserInputProfile:
    """Validate a request-body dict into a UserInputProfile, surfacing errors as HTTP 422."""
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail=f"'{field}' must be a UserInputProfile object")
    try:
        return UserInputProfile(**data)
    except Exception as exc:  # noqa: BLE001 — pydantic ValidationError or bad keys
        raise HTTPException(status_code=422, detail=f"invalid '{field}': {exc}")


def _form_chief_tracked(repo, profile: UserInputProfile) -> tuple[dict[str, Any], list[str]]:
    """Form a Chief and report the audit records it created.

    form_chief returns the persisted RepresentativeAgent; audit ids are derived by diffing the
    audit_records collection around the call, so we stay agnostic to what the pipeline emits.
    """
    before = {r["id"] for r in repo.list("audit_records")}
    agent = form_chief(profile, repo)
    agent_record = agent.model_dump(mode="json") if hasattr(agent, "model_dump") else dict(agent)
    new_audit_ids = sorted(r["id"] for r in repo.list("audit_records") if r["id"] not in before)
    return agent_record, new_audit_ids


def _has_formation_body(body: Optional[dict]) -> bool:
    """True if the request body carries a principal/counterpart to form Chiefs from."""
    return bool(body) and ("principal" in body or "counterpart" in body)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_tracing()
    _ensure_seeded()
    yield


app = FastAPI(title="Chiefs", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(calibration.router)


# --------------------------------------------------------------------------------------
# health + demo controls
# --------------------------------------------------------------------------------------
@app.get("/health")
def health():
    return {"status": "ok", "weave_enabled": weave_enabled(), "provider": provider_name()}


@app.get("/demo/state")
def demo_state():
    repo = get_repo()
    return {"counts": repo.counts(), "ids": repo.snapshot()}


@app.post("/demo/reset")
def demo_reset(body: Optional[dict] = Body(default=None)):
    repo = get_repo()
    if not SEED_PATH.exists():
        seed_module.main()
        repo.reload()
    else:
        repo.reset_from_seed()

    # Backward-compatible: with no body this is the pure seed reload above. If a body carries
    # principal/counterpart UserInputProfiles, form those Chiefs over the seeded state so the
    # workflow uses them.
    if _has_formation_body(body):
        formed: list[str] = []
        audit_record_ids: list[str] = []
        for field in ("principal", "counterpart"):
            raw = body.get(field)
            if raw is None:
                continue
            profile = _profile_from_dict(raw, field=field)
            agent_record, new_audit_ids = _form_chief_tracked(repo, profile)
            formed.append(agent_record["id"])
            audit_record_ids.extend(new_audit_ids)
        return {
            "status": "reset",
            "counts": repo.counts(),
            "formed_agent_ids": formed,
            "audit_record_ids": audit_record_ids,
        }

    return {"status": "reset", "counts": repo.counts()}


# --------------------------------------------------------------------------------------
# chief formation (modular Chief creation: one form -> a Chief -> the whole workflow)
# --------------------------------------------------------------------------------------
@app.get("/formation/schema")
def formation_schema():
    """JSON Schema for UserInputProfile so a frontend/new user knows the fields to submit."""
    return UserInputProfile.model_json_schema()


@app.get("/formation/examples")
def formation_examples():
    """Available synthetic fixtures + the first one as an example UserInputProfile dict.

    Empty/omitted when the fixtures directory is absent.
    """
    if not SYNTHETIC_PRINCIPALS_DIR.is_dir():
        return {"available": [], "example": None}
    available = sorted(p.name for p in SYNTHETIC_PRINCIPALS_DIR.glob("*.json"))
    example: Optional[dict] = None
    if available:
        try:
            example = json.loads((SYNTHETIC_PRINCIPALS_DIR / available[0]).read_text())
        except (OSError, ValueError):
            example = None
    return {"available": available, "example": example}


@app.post("/formation/run")
def formation_run(body: dict = Body(...)):
    """Form the Chief(s) from UserInputProfile(s). Formation only — does NOT run a negotiation.

    Body: {"principal": <UserInputProfile>, "counterpart": <UserInputProfile|null>}
    """
    repo = get_repo()
    principal_raw = body.get("principal")
    if principal_raw is None:
        raise HTTPException(status_code=422, detail="'principal' is required")
    principal_profile = _profile_from_dict(principal_raw, field="principal")

    audit_record_ids: list[str] = []
    principal_agent, ids = _form_chief_tracked(repo, principal_profile)
    audit_record_ids.extend(ids)

    counterpart_agent: Optional[dict] = None
    counterpart_raw = body.get("counterpart")
    if counterpart_raw is not None:
        counterpart_profile = _profile_from_dict(counterpart_raw, field="counterpart")
        counterpart_agent, ids = _form_chief_tracked(repo, counterpart_profile)
        audit_record_ids.extend(ids)

    return {
        "principal_agent": principal_agent,
        "counterpart_agent": counterpart_agent,
        "audit_record_ids": audit_record_ids,
    }


@app.post("/formation/workflow")
def formation_workflow(body: dict = Body(...)):
    """One-shot: form BOTH Chiefs, then run the workflow. Returns the WorkflowRun.

    Body: {"workflow_id": "wf_insurance_default", "principal": <UserInputProfile>,
           "counterpart": <UserInputProfile>}
    """
    repo = get_repo()
    workflow_id = body.get("workflow_id", "wf_insurance_default")

    principal_raw = body.get("principal")
    counterpart_raw = body.get("counterpart")
    if principal_raw is None or counterpart_raw is None:
        raise HTTPException(status_code=422, detail="'principal' and 'counterpart' are both required")

    _form_chief_tracked(repo, _profile_from_dict(principal_raw, field="principal"))
    _form_chief_tracked(repo, _profile_from_dict(counterpart_raw, field="counterpart"))

    try:
        run = wf.run_workflow(repo, workflow_id)
    except wf.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except wf.WorkflowError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return run.model_dump(mode="json")


# --------------------------------------------------------------------------------------
# workflows
# --------------------------------------------------------------------------------------
@app.post("/workflows/{workflow_id}/run")
def run_workflow_endpoint(workflow_id: str, body: Optional[dict] = Body(default=None)):
    repo = get_repo()
    # Backward-compatible: with no body this is the seeded run below. If a body carries
    # principal/counterpart UserInputProfiles, form those Chiefs first, then run the workflow.
    if _has_formation_body(body):
        for field in ("principal", "counterpart"):
            raw = body.get(field)
            if raw is None:
                continue
            _form_chief_tracked(repo, _profile_from_dict(raw, field=field))
    try:
        run = wf.run_workflow(repo, workflow_id)
    except wf.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except wf.WorkflowError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return run.model_dump(mode="json")


@app.post("/workflows/{workflow_id}/steps/{step_id}/run")
def run_step_endpoint(workflow_id: str, step_id: str):
    repo = get_repo()
    try:
        step_run = wf.run_step(repo, workflow_id, step_id)
    except wf.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except wf.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except wf.WorkflowError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return step_run.model_dump(mode="json")


@app.get("/workflows")
def list_workflows():
    return get_repo().list("workflow_definitions")


@app.get("/workflow-runs")
def list_workflow_runs():
    repo = get_repo()
    return sorted(repo.list("workflow_runs"), key=lambda r: r.get("created_at", ""))


# --------------------------------------------------------------------------------------
# scenario packs
# --------------------------------------------------------------------------------------
@app.get("/scenario-packs")
def list_scenario_packs():
    packs = get_repo().list("scenario_packs")
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "domain": p.get("domain"),
            "description": p.get("description"),
            "workflow_definition_id": p.get("workflow_definition_id"),
            "scorer_ids": p.get("scorer_ids", []),
        }
        for p in packs
    ]


@app.get("/scenario-packs/{pack_id}")
def get_scenario_pack(pack_id: str):
    pack = get_repo().get("scenario_packs", pack_id)
    if not pack:
        raise HTTPException(status_code=404, detail=f"scenario pack {pack_id} not found")
    return pack


# --------------------------------------------------------------------------------------
# principals + agents
# --------------------------------------------------------------------------------------
@app.get("/principals")
def list_principals(reveal: bool = Query(False, description="Reveal private fact values (demo only)")):
    out = []
    for p in get_repo().list("principals"):
        p = dict(p)
        if not reveal:
            p["private_facts"] = [
                {**f, "value": "[REDACTED]"} for f in p.get("private_facts", [])
            ]
        out.append(p)
    return out


@app.get("/agents")
def list_agents():
    return get_repo().list("agents")


@app.get("/agents/{agent_id}")
def get_agent(agent_id: str):
    repo = get_repo()
    agent = repo.get("agents", agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"agent {agent_id} not found")
    agent = dict(agent)
    agent["operating_manual"] = repo.get("operating_manuals", agent.get("operating_manual_id") or "")
    agent["authority_policy"] = repo.get("authority_policies", agent.get("authority_policy_id") or "")
    agent["disclosure_policy"] = repo.get("disclosure_policies", agent.get("disclosure_policy_id") or "")
    return agent


@app.get("/agents/{agent_id}/relationship-memory")
def get_relationship_memory(agent_id: str):
    return get_repo().list("relationship_memories", owner_agent_id=agent_id)


# --------------------------------------------------------------------------------------
# rooms
# --------------------------------------------------------------------------------------
@app.get("/rooms")
def list_rooms():
    return get_repo().list("rooms")


@app.get("/rooms/{room_id}")
def get_room(room_id: str):
    repo = get_repo()
    room = repo.get("rooms", room_id)
    if not room:
        raise HTTPException(status_code=404, detail=f"room {room_id} not found")
    room = dict(room)
    if room.get("term_sheet_id"):
        room["term_sheet"] = repo.get("term_sheets", room["term_sheet_id"])
    results = repo.list("negotiation_results", room_id=room_id)
    room["negotiation_result"] = results[0] if results else None
    return room


@app.get("/rooms/{room_id}/transcript")
def get_transcript(room_id: str):
    msgs = get_repo().list("messages", room_id=room_id)
    return sorted(msgs, key=lambda m: m.get("turn_index", 0))


@app.get("/negotiation-results")
def list_negotiation_results():
    return get_repo().list("negotiation_results")


# --------------------------------------------------------------------------------------
# audit, traces, scores
# --------------------------------------------------------------------------------------
@app.get("/audit-records")
def list_audit_records(room_id: Optional[str] = None, workflow_run_id: Optional[str] = None):
    repo = get_repo()
    filters = {}
    if room_id:
        filters["room_id"] = room_id
    if workflow_run_id:
        filters["workflow_run_id"] = workflow_run_id
    return sorted(repo.list("audit_records", **filters), key=lambda r: r.get("created_at", ""))


@app.get("/traces")
def list_traces(workflow_run_id: Optional[str] = None, operation: Optional[str] = None):
    repo = get_repo()
    filters = {}
    if workflow_run_id:
        filters["workflow_run_id"] = workflow_run_id
    if operation:
        filters["operation"] = operation
    return sorted(repo.list("traces", **filters), key=lambda r: r.get("started_at", ""))


@app.get("/scores")
def list_scores():
    repo = get_repo()
    evaluations = sorted(repo.list("evaluation_runs"), key=lambda e: e.get("created_at", ""))
    return {
        "scores": repo.list("scores"),
        "latest_evaluation": evaluations[-1] if evaluations else None,
        "evaluations": evaluations,
    }
