# Synthetic principals

Each `*.json` file in this directory is one complete **`UserInputProfile`** — the single
fill-in form a new user submits to get a Chief (see `backend/formation.py`). Loading a file
with `UserInputProfile(**json.load(...))` validates it; `derive_authority_rules(profile)` and
`derive_disclosure_rules(profile)` turn it into the frozen `AuthorityRule` / `DisclosureRule`
output types from `models.py`.

## Fixture format

A profile carries public identity (`id`, `name`, `kind`, `role`, `organization`, `domain`,
`public_profile`), the user's `goals`, their `hard_constraints` / `soft_constraints`, their
`private_facts`, optional `source_documents`, a `style` block (negotiation style, dos/donts,
escalation rules, calibration examples), and optional `authority_overrides` /
`disclosure_overrides` for power users who want to bypass derivation.

Key derivation behavior the fixtures rely on:

- **Authority** — one rule per constraint. `scope = scope or slug(label)`,
  `max_value = max_value or first money/number parsed from description`,
  `requires_human_approval = hard`. An override with the same `scope` replaces the derived rule.
- **Disclosure** — one rule per private fact. `redaction` is mapped from `sensitivity`
  (`secret -> refuse`, `sensitive -> deflect`, `internal -> summarize`),
  `allowed = disclosable`, `safe_alternative` falls back to a generated phrase if omitted. An
  override with the same `topic` wins.

## Current fixtures

- **`synthetic_morgan.json`** — regression fixture (`id: morgan`, domain `insurance`).
  Reproduces the seeded Morgan Vale principal from `scenario_packs.py`. Uses a
  `disclosure_overrides` entry so `cash_position` deflects (matching the seed) rather than
  refusing.
- **`synthetic_startup_founder.json`** — `id: alex_chen`, domain `startup`. Seed-stage AI-infra
  CTO negotiating a term sheet with a VC. Yields 3 disclosure rules and 2 authority rules.
- **`synthetic_landlord.json`** — `id: jordan_park`, domain `real_estate`. Commercial landlord
  negotiating a lease renewal.

## Adding a new domain

1. Copy an existing fixture (the founder one is a good general template).
2. Change `id` (it becomes `principal_{id}`, `agent_{id}_chief`, `om_{id}`, ...), `name`,
   `kind`, `role`, `organization`, `domain`, and `public_profile`.
3. Rewrite `goals`, `hard_constraints` / `soft_constraints`, `private_facts`,
   `source_documents`, and `style` for the new scenario. Give each private fact a `topic` and a
   `safe_alternative`; give each constraint a `scope` (or rely on the slug of its `label`).
4. Validate: add the filename to the list in `formation.py`'s `__main__`, then run
   `.venv/bin/python formation.py` from `backend/` to confirm it validates and to see the
   derived authority/disclosure rule counts.
