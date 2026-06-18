# Frontend — the Social Brain UI

The web UI lives in `backend/static/` as three files: `index.html`, `app.jsx`, and `style.css`. It
is the per-node window into one Chief: its read of each counterpart, what it has learned about you,
the live negotiation, and the evidence.

For the endpoints the UI calls, see [`API_CONTRACT.md`](API_CONTRACT.md); for the two interactive
subsystems behind the Calibrate and Negotiate tabs, see
[`CALIBRATION_AND_LIVE_CHAT.md`](CALIBRATION_AND_LIVE_CHAT.md).

## No build step

There is no bundler and no Node toolchain. `index.html` loads React 18, ReactDOM 18, and
Babel-standalone from a CDN, then loads `app.jsx` as `<script type="text/babel">`, so JSX is
transpiled in the browser. `node.py` mounts `backend/static/` at `GET /` (with `html=True`), so the
node serves its own UI. Editing `app.jsx`/`style.css` and reloading the browser is the entire dev
loop — no rebuild.

## One window = one node = one human

Each browser window is locked to one node's perspective. On boot, `App` calls
`GET /.well-known/agent.json` to learn **which** Chief this node is (`self`); the peer is discovered
live from `GET /chat/state/{room}`. Throughout the UI, "side A" styling is this node's agent and
"side B" is the peer. Point a browser at a node's URL (e.g. <http://localhost:8141>) to open that
Chief; open the second node's URL (e.g. <http://localhost:8142>) in a separate window to act as the
other human. The two windows never share a private earpiece.

## Polling model

The UI is poll-based, not push/SSE. `POLL_MS = 800` (ms). The Negotiate view polls
`GET /chat/state/{room}` on that interval to keep the readiness handshake, the live transcript, and
the earpiece current; Brain, Calibrate, and Evidence fetch on mount (and Calibrate re-fetches after
each feedback action).

## The four tabs

The top nav (`Topbar`) switches between four views; Brain is the default landing tab.

### Brain (`BrainView`)

The Chief's "inner life", in two halves.

- **People** — for each relationship memory the Chief holds, a `PersonCard` showing its read of a
  counterpart. Each entry (`ReadRow`) renders the claim with a `BasisBadge` (observed vs inferred),
  a `ConfChip` (confidence %), and the supporting provenance both inline and in a hover tooltip. An
  entry that the judge *accepted* and that is held at ≥ 66% confidence reads as **observed**;
  everything else stays **inferred** (`basisOf`) — so a thin read never looks like fact ("fidelity
  over flattery"). This is e.g. Dave's read of Maria.
- **What your Chief has learned about you** — the operating manual rendered as mission, negotiation
  style, DO / DON'T / ESCALATE rule lists (`RuleList`), a readiness meter, the calibration examples
  you taught it (situation → preferred reply), and the manual version (`manual v{n}`).
- Endpoints: `GET /agents` (counterpart display names), `GET /agents/{me}/relationship-memory`,
  `GET /agents/{me}` (the embedded `operating_manual`), `GET /calibration/history/{me}`.

### Calibrate (`CalibrateView`)

The steering loop. The Chief is shown an incoming scenario and drafts a reply *through governance*;
the human approves, revises, or rejects to teach it.

- Flow: `POST /calibration/simulate` returns a scenario + the Chief's `draft_response` + a
  `governance` block; the human picks **approve / revise / reject** (revise/reject reveal a
  correction box), `POST /calibration/feedback` persists it, returns an `updated_draft` that already
  reflects the correction, and updates **readiness**. Governance pills (`govPills`) mark each draft:
  refused topic, needs human approval, steered-by-calibration, or "within mandate".
- Readiness rises with consecutive approvals; at the target streak a "ready to represent you"
  message appears with a shortcut to Negotiate.
- Endpoints: `POST /calibration/simulate`, `POST /calibration/feedback`,
  `GET /calibration/readiness/{me}`.

### Negotiate (`NegotiateView`)

The three-column negotiation room.

- **Left — Card** (`CardPanel`): the card this Chief reads from, built (`buildCard`) from this
  node's agent public profile + operating manual + relationship memory (FACTS, INFERENCES with
  basis/confidence, communication style, goals, dos/donts). Collapsible.
- **Center — shared chat** (`col-shared`): the public, disclosure-filtered transcript between the two
  Chiefs (`PublicMsg`), with a typing indicator (`Typing`) for whoever speaks next. Before the
  negotiation starts, a readiness gate shows a two-row indicator and an **"✓ I am ready to
  negotiate"** button (`markReady` → `POST /chat/ready`, falling back to `POST /chat/start` on a
  404). Each public message carries governance badges (`govBadges`): **protected** (refused to
  disclose, when `disclosure_filtered`), **authority** (needs human approval, when
  `authority_decision_id` is set), and **memory** (used relationship memory, when a reference id
  matches `me_`/`mem_`/`rm_`/`prop_`). When the negotiation finishes, an outcome card shows the
  headline status, a rationale, and any open items routed to humans (from the room's
  `negotiation_result`).
- **Right — private earpiece** (`PrivateRail`): this human's private channel to their own Chief.
  Outbound the Chief posts short "thinking" narration after each turn; inbound the human whispers
  guidance (`POST /chat/earpiece`) that is folded into the next message (and marked "↳ folded into a
  public message" once used). It is private to this node and never shown to the peer.
- Endpoints: `GET /chat/state/{room}` (polled), `POST /chat/ready`, `POST /chat/earpiece`,
  `GET /agents`, `GET /rooms/{room}` (for the final `negotiation_result`).

### Evidence (`EvidenceView`)

The proof that privacy held, authority was respected, and the Chief behaved.

- An **aggregate ring** (`Ring`) of the latest evaluation's aggregate score, an **N/7 scorers
  passed** count, and a **scorecard** of all seven scorers (pass/fail icon, score, explanation).
- The **audit trail** (the most recent records) and a link to the live traces + evaluation in W&B
  Weave (`weave_eval_url` if present, else a fallback URL).
- Note: the historical room-1 vs room-2 **before/after panel was removed** — a single live A2A
  negotiation has no room-1→room-2 delta. (The `BeforeAfter` component still exists in `app.jsx` but
  is no longer rendered.)
- Endpoints: `GET /scores`, `GET /audit-records`.

## Palette and design tokens

The look is a warm, paper-like editorial UI (defined in `style.css` as CSS custom properties). The
load-bearing semantic colors:

| Token / role | Meaning |
|---|---|
| Warm cream background | The app canvas |
| Blue | This node — "side A" — your Chief |
| Terracotta | The peer — "side B" — the counterpart Chief |
| Emerald | An **observed** read (accepted + high-confidence relationship memory) |
| Amber | An **inferred** read (a hypothesis not yet grounded) |
| Sky / muted / faint | Confidence tiers on the `ConfChip` — sky ≥ 66%, muted 40–65%, faint < 40% |

Side A/B (blue/terracotta) drive avatar colors, message-bubble sides, and the readiness rows;
emerald/amber drive the basis badges; the confidence tiers drive the confidence chips. Typography is
Hanken Grotesk for text and JetBrains Mono for ids/monospace accents (loaded from Google Fonts in
`index.html`).

## Key components

Defined in `app.jsx`:

| Component | Role |
|---|---|
| `Avatar` | Initials badge, colored by side (A/B) |
| `Fact` | A grounded "fact" chip (with optional source) |
| `Infer` | An inference chip carrying a `BasisBadge` + `ConfChip` + provenance tooltip |
| `BasisBadge` | The emerald/amber "observed N%" / "inferred N%" pill |
| `ConfChip` | Confidence-only chip; color escalates with confidence (sky/muted/faint) |
| `CardPanel` | The collapsible left card (facts, inferences, style, goals, dos/donts) |
| `PublicMsg` | One public stage message with governance badges |
| `PrivateRail` | The private earpiece column (thinking out + guidance in) |
| `BrainView` | The Brain tab (People + what the Chief learned about you) |
| `CalibrateView` | The Calibrate tab (simulate → approve/revise/reject → readiness) |
| `NegotiateView` | The Negotiate tab (3-column room + readiness gate + outcome) |
| `EvidenceView` | The Evidence tab (scorecard + aggregate ring + audit trail + Weave link) |

Supporting pieces: `Typing` (typing indicator), `PrivateMsg` (one earpiece bubble), `Ring`
(aggregate gauge), `PersonCard` / `ReadRow` (Brain People cards), `RuleList` (DO/DON'T/ESCALATE
lists), `Topbar` (identity + nav + provider/Weave badges), and `App` (boot + view routing). The
`govBadges`/`govPills`/`buildCard`/`basisOf`/`confTier`/`provenanceText` helpers shape the data each
view renders.
