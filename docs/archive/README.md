# Archive — historical build artifacts

These documents are kept for provenance only. They describe **how Chiefs was originally
built** (a parallel, multi-session effort), not how the system works today. They are **not
maintained** and may not match the current code.

For current documentation, start at [`../INDEX.md`](../INDEX.md).

| File | What it was |
|---|---|
| `build-session-prompts/` | The kickoff prompts for the six parallel build sessions (chief formation, negotiation runtime, memory, tracing/scoring, frontend, QA). Useful as a record of how the work was decomposed. |
| `PARALLEL_SESSIONS.md` | The contract that let those sessions build in parallel without colliding — which files each session owned and which interfaces were frozen. |
| `DEMO_ACCEPTANCE.md` | The original acceptance walkthrough ("wow path") for the first demo scenario. The live equivalent today is the regression check and manual walkthrough in [`../DEVELOPMENT.md`](../DEVELOPMENT.md). |

If you are looking for:
- **What the system is and how to run it** → [`../../README.md`](../../README.md)
- **Configuration** → [`../CONFIGURATION.md`](../CONFIGURATION.md)
- **Setup / running / testing / extending** → [`../DEVELOPMENT.md`](../DEVELOPMENT.md)
- **The data model, API, workflow, scoring, tracing, packs** → the contract docs in `../`
