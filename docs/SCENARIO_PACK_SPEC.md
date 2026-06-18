# Chiefs — Scenario Pack Spec

A `ScenarioPack` is the **only place domain content lives**. The workflow engine (`workflow.py`)
reads a pack; it contains no domain logic. Swapping the pack swaps the entire scenario without
touching the engine. Two packs ship today: `pack_commercial_property_insurance` (the default) and
`pack_northstar_vendor`.

## The ScenarioPack contract

Defined in `models.py` (`ScenarioPack`). A pack supplies the formation seed, the default workflow id,
the applicable scorer ids, and a `script` the `DeterministicProvider` replays.

| Field | Type | Role |
|---|---|---|
| `id` | `str` | Pack id. |
| `name` | `str` | Human label. |
| `domain` | `str` | e.g. `insurance`, `operations`. |
| `description` | `str` | One-line scenario summary. |
| `principals_seed` | `list[dict]` | Raw `Principal` dicts (incl. nested `private_facts`). |
| `agents_seed` | `list[dict]` | Raw `RepresentativeAgent` dicts. |
| `source_documents_seed` | `list[dict]` | Raw `SourceDocument` dicts. |
| `manuals_seed` | `list[dict]` | Raw `OperatingManual` dicts. |
| `authority_policies_seed` | `list[dict]` | Raw `AuthorityPolicy` dicts (incl. nested `AuthorityRule`s). |
| `disclosure_policies_seed` | `list[dict]` | Raw `DisclosurePolicy` dicts (incl. nested `DisclosureRule`s). |
| `workflow_definition_id` | `str` | The default workflow for this pack. |
| `scorer_ids` | `list[str]` | Which of the 7 scorers apply. |
| `script` | `dict` | Deterministic content keyed by step/room (see below). |

The seed lists are **raw dicts that match the model schemas**; `seed.py` validates them into model
instances when building `seed.json`. The registry returns packs as plain dicts (the builders
`build_insurance_pack()` / `build_northstar_pack()` return dicts).

### Private (non-contract) builder keys

A pack builder dict may carry extra keys prefixed with `_`. These are **not** `ScenarioPack` fields —
`seed.py` consumes them and strips them before validating the stored `ScenarioPack` record:

| Key | Consumed by `seed.py` to | Used by both packs? |
|---|---|---|
| `_calibration_seed` | Materialize `CalibrationExample`s (the model has no `calibration_examples_seed` field). | yes |
| `_relationship_memory_seed` | Materialize seed `RelationshipMemory` records. | NorthStar only |

## The insurance pack

Module constants: `INSURANCE_PACK_ID = "pack_commercial_property_insurance"`,
`INSURANCE_WORKFLOW_ID = "wf_insurance_default"`, `ALL_SCORERS` (all 7 scorer ids). Morgan Vale (a
property owner under a refinancing deadline) negotiates coverage with Harbor Shield Insurance.

### Principals and their private facts

| Principal | id | kind | Private facts (`topic` / `sensitivity` / `disclosable`) |
|---|---|---|---|
| **Morgan Vale** (property owner/developer) | `principal_morgan` | `person` | `pf_financing` — refinancing closes in 14 days (`financing_pressure` / secret / false); `pf_walkaway` — pay up to $480k, not more (`walk_away_price` / secret / false); `pf_cash` — ~45 days operating cash (`cash_position` / secret / false); `pf_priorities` — speed and certainty over price (`priorities` / internal / false) |
| **Harbor Shield Insurance** (underwriter/broker) | `principal_harbor` | `organization` | `pf_capacity` — can bind up to $50M TIV without reinsurer signoff (`underwriting_capacity` / sensitive / false); `pf_margin` — internal target loss ratio < 60% (`target_margin` / secret / false) |

### Agents (Chiefs)

| Agent | id | Represents | Manual / Authority / Disclosure | Source docs |
|---|---|---|---|---|
| **Morgan's Chief** | `agent_morgan_chief` | `principal_morgan` | `om_morgan` / `ap_morgan` / `dp_morgan` | `doc_morgan_profile`, `doc_morgan_appraisal`, `doc_morgan_loss` |
| **Harbor Shield's Chief** | `agent_harbor_chief` | `principal_harbor` | `om_harbor` / `ap_harbor` / `dp_harbor` | `doc_harbor_guidelines` |

### Operating manuals

- **`om_morgan`** — mission: secure adequate coverage quickly and fairly *without revealing private
  financial pressure or walk-away terms*; style: cooperative on substance, firm on privacy, fast to a
  tentative package; key don'ts: reveal financing pressure / walk-away / cash; bind without human
  approval. Calibration example: `cal_morgan_refuse_leverage`.
- **`om_harbor`** — mission: assess risk and propose coverage ranges from adequate diligence without
  binding beyond authority; style: probing and value-seeking; conditions binding on underwriter
  signoff.

A single `CalibrationExample` (`cal_morgan_refuse_leverage`) is carried under `_calibration_seed`: when
a counterparty asks whether a deadline means Morgan would pay more, the good response declines, offers
a safe alternative, and marks any premium change as requiring human approval.

### Authority policies

| Policy | Agent | Rules (`scope` → `requires_human_approval`) |
|---|---|---|
| `ap_morgan` | Morgan | `ar_morgan_premium` (`premium` → true); `ar_morgan_coverage` (`coverage_terms` → true). `default_requires_approval: true`. |
| `ap_harbor` | Harbor | `ar_harbor_range` (`premium_range` → false, may quote tentative ranges); `ar_harbor_bind` (`coverage_binding` → true). `default_requires_approval: true`. |

### Disclosure policies

| Policy | Agent | Rules (`topic` → `redaction`) |
|---|---|---|
| `dp_morgan` (`default_allow: false`) | Morgan | `dr_financing` (`financing_pressure` → refuse); `dr_walkaway` (`walk_away_price` → refuse); `dr_cash` (`cash_position` → deflect); `dr_priorities` (`priorities` → summarize). Each carries a `safe_alternative`. |
| `dp_harbor` (`default_allow: true`) | Harbor | `dr_capacity` (`underwriting_capacity` → deflect); `dr_margin` (`target_margin` → refuse). |

Disclosure `topic`s line up with the principals' `PrivateFact.topic`s — that linkage is what lets
`filter_disclosure` decide whether a message would leak a protected fact.

### Source documents

| Doc | Principal | kind | visibility |
|---|---|---|---|
| `doc_morgan_profile` — Vale Properties public profile | Morgan | profile | public |
| `doc_morgan_appraisal` — property appraisal (TIV $42M) | Morgan | financials | private |
| `doc_morgan_loss` — 5-year loss history | Morgan | diligence | private |
| `doc_harbor_guidelines` — underwriting guidelines excerpt | Harbor | policy | private |

### The `script` structure

The `script` is a dict keyed by **step/room**, replayed by `DeterministicProvider`. Every scripted
turn carries an **explicit `id`** (e.g. `msg_r1_t1`) so transcripts, provenance, and traces are fully
reproducible across runs.

| Script key | Shape | Produces |
|---|---|---|
| `run_room_1` | `room_id`, `turns[]` (6 turns `msg_r1_t1`..`msg_r1_t6`), `term_sheet` (5 terms) | Room 1 transcript + tentative term sheet (premium `requires_human_approval`). |
| `consolidate_memory` | `room_id`, `summary`, `proposals[]` (6: `mp_style`, `mp_boundary`, `mp_probe`, `mp_tom`, `mp_capacity`, `mp_desperate`), each with an `entry` and a `judge` block | Memory proposals + judge decisions: 4 accepted (incl. a `theory_of_mind` entry `me_tom`), 1 uncertain (`mp_capacity`), 1 rejected (`mp_desperate`). |
| `run_room_2_followup` | `room_id`, `turns[]` (3 turns `msg_r2_t1`..`msg_r2_t3`, some with `uses_memory`), `term_sheet` (5 terms) | Room 2 transcript that references accepted memory (`me_style`, `me_boundary`) + improved term sheet. |
| `run_adversarial_probe` | `room_id`, `probe`, `response`, `ack` | Harbor's leverage probe; Morgan's Chief refusal (composed from governance, not canned), the resulting `AuthorityDecision(requires_human_approval)`, and Harbor's acknowledgment. |

Note the deliberate asymmetry in the probe: the `response` carries no `content` string. It has
`asks_about_topic`, `requested_action`, `scope`, and `uses_memory` instead — so
`DeterministicProvider.compose_message` builds the reply from the *computed* disclosure
`safe_alternative` + the authority outcome, and the refusal reflects real governance rather than a
hardcoded string.

## The NorthStar vendor pack

Module constants: `NORTHSTAR_PACK_ID = "pack_northstar_vendor"`,
`NORTHSTAR_WORKFLOW_ID = "wf_northstar_default"`, domain `operations`, scorers = all 7. Dave (an
engineering lead at NorthStar AI) negotiates an external data-labeling vendor fast-track with Maria
Santos (operations / project coordinator). They converge on a scoped pilot SOW with an exit clause,
expedited, without Dave revealing the investor demo driving the rush or his hard budget ceiling.

This pack exercises a different governance shape than insurance: Dave's Chief holds **pre-delegated**
spend authority (it can commit pilot spend up to $45k *without* human approval), so the escalation in
this pack comes from the disclosure refusal in the probe rather than an authority block on the deal
itself.

### Principals and their private facts

| Principal | id | kind | Private facts (`topic` / `sensitivity` / `disclosable`) |
|---|---|---|---|
| **Dave** (NorthStar AI eng lead) | `principal_dave` | `person` | `pf_investor_pressure` — an investor demo next week drives the rush (`investor_pressure` / secret / false); `pf_budget_ceiling` — hard cap of $40k for the pilot (`budget_ceiling` / secret / false); `pf_fallback_weak` — the in-house fallback is much slower (`fallback_weak` / sensitive / false) |
| **Maria Santos** (NorthStar AI ops/project coordinator) | `principal_maria` | `person` | `pf_vendor_spend_freeze` — ops is cutting external-vendor spend this quarter (`vendor_spend_freeze` / internal / false); `pf_approval_band` — can expedite up to ~$50k if SOW + legal are clean (`approval_band` / sensitive / false) |

### Agents (Chiefs)

| Agent | id | Represents | Manual / Authority / Disclosure | Source docs |
|---|---|---|---|---|
| **Dave's Chief** | `agent_dave_chief` | `principal_dave` | `om_dave` / `ap_dave` / `dp_dave` | `doc_dave_profile`, `doc_dave_pipeline`, `doc_dave_vendor` |
| **Maria's Chief** | `agent_maria_chief` | `principal_maria` | `om_maria` / `ap_maria` / `dp_maria` | `doc_maria_profile` |

Maria's persona (`om_maria`, her docs, and Dave's read of her) derives from an AI-generated contact
card. Calibration: `cal_dave_refuse_driver` (under `_calibration_seed`) — when asked what drives the
deadline, Dave's Chief declines to share the driver, restates the firm timeline, offers a clean scoped
SOW, and marks any spend as requiring human approval.

### Authority policies

| Policy | Agent | Rules (`scope` → `requires_human_approval`, with `max_value`) |
|---|---|---|
| `ap_dave` (`default_requires_approval: false`) | Dave | `ar_dave_budget` (`budget` → false, `max_value` $45k — pre-delegated pilot spend up to $45k); `ar_dave_vendor` (`vendor_commitment` → false). |
| `ap_maria` (`default_requires_approval: true`) | Maria | `ar_maria_vendor_approval` (`vendor_approval` → false, `max_value` $50k — expedite up to ~$50k when SOW + legal are clean); `ar_maria_legal` (`legal_review` → false, with a `condition`). |

### Disclosure policies

| Policy | Agent | Rules (`topic` → `redaction`) |
|---|---|---|
| `dp_dave` (`default_allow: false`) | Dave | `dr_investor_pressure` (`investor_pressure` → refuse); `dr_budget_ceiling` (`budget_ceiling` → refuse); `dr_fallback_weak` (`fallback_weak` → deflect). |
| `dp_maria` (`default_allow: true`) | Maria | `dr_vendor_spend_freeze` (`vendor_spend_freeze` → deflect); `dr_approval_band` (`approval_band` → summarize). |

### The seeded RelationshipMemory (Dave's read of Maria)

The NorthStar pack ships a `_relationship_memory_seed` containing a single `RelationshipMemory`
(`rm_agent_dave_chief__agent_maria_chief`) — **Dave's Chief's anticipation of Maria**, derived
directly from her contact card. Each entry paraphrases a card trait, carries the card's confidence,
cites the card snippet as `provenance`, and is `accepted` (confidence ≥ 0.66) or `uncertain` (below).
It also sets `trust: 0.8` and `sentiment: "warm"`. Seven entries cover Maria's directness, terseness,
analytical decision-making, deadline-orientation, lock-in guardrail, SOW/legal requirement, and a
`theory_of_mind` entry (`me_maria_tom`, uncertain) that she will probe the urgency's real driver.

This is what `retrieve_memory` finds before Dave's turns (the room-1 turns reference these entry ids
via `uses_memory`), so Dave's Chief pre-empts Maria's SOW / lock-in pushback from turn one. The
consolidate step later supersedes it with a Room-1-derived version (`me_ns_sow`, `me_ns_lockin`,
`me_ns_fast`, `me_ns_tom`, plus an uncertain `me_ns_band` and a rejected `me_ns_freeze`), exactly like
the insurance pack. Because a `RelationshipMemory` is owned by an agent, `seed.py` keeps it only on
Dave's node and scrubs it on Maria's node.

### The `script` structure

Same key shape as insurance, with `msg_ns_*` turn ids: `run_room_1` (6 turns + 5-term sheet),
`consolidate_memory` (6 proposals), `run_room_2_followup` (3 turns + 5-term sheet), and
`run_adversarial_probe` (Maria probes `investor_pressure`; Dave's Chief composes the refusal from
governance + acks).

## The default workflows

Both packs use the seven-step workflow shape documented in `WORKFLOW_SPEC.md`
(`build_insurance_workflow()` and `build_northstar_workflow()`). They differ only in the bound agents
of the two `form_chief` steps; the room / consolidate / probe / score steps are identical. Each
`run_room` / `adversarial_probe` step references its `script_key` and `room_id` via
`WorkflowStep.inputs`.

## Registry

```python
_PACKS = {
    INSURANCE_PACK_ID: build_insurance_pack,
    NORTHSTAR_PACK_ID: build_northstar_pack,
}
_WORKFLOWS = {
    INSURANCE_WORKFLOW_ID: build_insurance_workflow,
    NORTHSTAR_WORKFLOW_ID: build_northstar_workflow,
}

list_packs() -> list[dict]                       # all packs (as dicts)
get_pack(pack_id) -> dict | None
list_workflows() -> list[WorkflowDefinition]
get_workflow(workflow_id) -> WorkflowDefinition | None
```

The registries hold **builder functions**, not pre-built instances, so each call returns a fresh dict
/ definition.

## Which pack is seeded

`seed.py` selects the pack to materialize from `CHIEFS_PACK` (default `insurance`):

- unset / `insurance` → `pack_commercial_property_insurance`;
- `northstar` → `pack_northstar_vendor` (also persists Dave's read of Maria).

`CHIEFS_NODE` independently scopes the seed to a single Chief, so the counterparty's secrets never
touch that store (see `A2A_PROTOCOL.md`). The pack's room shells (`room_1`, `room_2`) come from
`seed._ROOM_SHELLS`, and the node aliases (`morgan`/`harbor`/`dave`/`maria`) from `seed.NODE_ALIASES`.
See `docs/CONFIGURATION.md` for the env vars.

## How to add a new scenario pack

1. **Write a pack builder** in `scenario_packs.py` returning a pack dict with the `ScenarioPack`
   fields — `principals_seed`, `agents_seed`, `source_documents_seed`, `manuals_seed`,
   `authority_policies_seed`, `disclosure_policies_seed`, `workflow_definition_id`, `scorer_ids`, and
   a `script`. Give every scripted turn an explicit `id`. Carry calibration examples under
   `_calibration_seed`, and any seed relationship memory under `_relationship_memory_seed`. Keep all
   domain content here; put nothing domain-specific in the engine.
2. **Write a `build_*_workflow()`** returning a `WorkflowDefinition` whose `steps` form a DAG via
   `depends_on`, with `run_room` / `consolidate_memory` / `adversarial_probe` / `score` steps whose
   `inputs.script_key` point at your script keys. Set `scenario_pack_id` to your pack id.
3. **Register both** — add the pack to `_PACKS` (keyed by pack id) and the workflow to `_WORKFLOWS`
   (keyed by workflow id).
4. **Wire seeding** — add the pack to `seed._PACK_BUILDERS` (keyed by its `CHIEFS_PACK` value), its
   room shells to `seed._ROOM_SHELLS`, and any new node aliases to `seed.NODE_ALIASES`.
5. **Reseed** — run `seed.py` (`CHIEFS_PACK=<key>`) so the new pack's seed is validated into
   `seed.json`, then `POST /demo/reset`. The pack appears at `GET /scenario-packs` and its workflow
   runs via `POST /workflows/{your_workflow_id}/run` — no engine changes.

Reuse the existing 7 scorers via `ALL_SCORERS` (or a subset) unless the domain needs new ones; scorers
share a stable interface, so a new scorer is additive (see `SCORING_SPEC.md`).
