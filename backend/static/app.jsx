/* app.jsx — Social Brain, wired to a live Chiefs node.

   Each window IS one node (one human, one Chief). Perspective is LOCKED to this node:
   we identify THIS node via GET /.well-known/agent.json, and the peer is discovered from
   /chat/state. "Side A" styling = this node's agent; "Side B" = the peer.

   Three views behind a top nav:
     1. Calibrate  — refine THIS Chief (simulate -> approve/revise/reject -> readiness).
     2. Negotiate  — the 3-column Social Brain screen (card | shared chat | private earpiece).
     3. Evidence   — scorecard + before/after + Weave link + audit trail.

   No build step: this file is transpiled in-browser by Babel-standalone. */

const { useState, useEffect, useRef, useCallback } = React;

const WEAVE_FALLBACK = "https://wandb.ai/katherinexu-mit/chiefs/weave";
const POLL_MS = 800;

// ------------------------------------------------------------------ api helpers
async function api(path, opts) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) {
    const text = await res.text().catch(() => "");
    const err = new Error(`${res.status} ${path}`);
    err.status = res.status;
    err.body = text;
    throw err;
  }
  const ct = res.headers.get("content-type") || "";
  return ct.includes("application/json") ? res.json() : res.text();
}
const getJSON = (p) => api(p);
const postJSON = (p, body) => api(p, { method: "POST", body: JSON.stringify(body || {}) });

const initials = (s) =>
  (s || "")
    .replace(/['']s\b/i, "")
    .split(/\s+/)
    .filter(Boolean)
    .map((w) => w[0])
    .slice(0, 2)
    .join("")
    .toUpperCase() || "··";

const titleize = (s) => (s || "").replace(/_/g, " ");

// Friendly fallback name from an agent id like ``agent_maria_chief`` -> "Maria's Chief". Each node's
// /agents lists only its OWN agent, so a counterpart discovered by id needs a humanized label.
const prettyAgentId = (id) => {
  if (!id) return "the other Chief";
  const m = /^agent[_-](.+?)[_-]chief$/i.exec(id);
  if (m) {
    const who = m[1].replace(/[_-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
    return who + "'s Chief";
  }
  return titleize(id);
};

// ------------------------------------------------------------------ basis / confidence (contact-card spec)
// Derive an inference's "basis" the way the Social Brain contact card does: a memory entry that the
// judge ACCEPTED and that we hold with high confidence (>= 0.66) is treated as effectively OBSERVED;
// anything else stays an INFERENCE. Keeps "fidelity over flattery" visible — thin reads never look firm.
const basisOf = (status, confidence) =>
  (status || "").toLowerCase() === "accepted" && (confidence || 0) >= 0.66 ? "observed" : "inferred";

const pctOf = (confidence) => (confidence != null ? Math.round(confidence * 100) : null);

// Confidence tier drives the ConfChip color: sky (firm) / muted (tentative) / faint (thin).
const confTier = (confidence) => {
  const c = confidence || 0;
  if (c >= 0.66) return "sky";
  if (c >= 0.4) return "muted";
  return "faint";
};

// Build the hover-tooltip evidence string from a memory entry's provenance (message / source ids).
// Gracefully handles entries with no provenance so an unsupported inference reads as a hypothesis.
const provenanceText = (provenance, basis, pct) => {
  const ids = (provenance || []).filter(Boolean);
  const head = `${basis}${pct != null ? " · " + pct + "% confidence" : ""}`;
  if (!ids.length) return `${head}\nNo supporting evidence on record — held as a hypothesis.`;
  const label = ids.length === 1 ? "Evidence (1 source)" : `Evidence (${ids.length} sources)`;
  return `${head}\n${label}: ${ids.join(", ")}`;
};

// ------------------------------------------------------------------ primitives
function Avatar({ side, label, size = 32 }) {
  return (
    <div
      className={"avatar avatar-" + side}
      style={{ width: size, height: size, fontSize: size * 0.38 }}
    >
      {label}
    </div>
  );
}

function Fact({ children, source }) {
  return (
    <div className="chip chip-fact" title={source ? "source: " + source : undefined}>
      <span className="chip-dot" />
      <span className="chip-text">{children}</span>
      {source && <span className="chip-src">{source}</span>}
    </div>
  );
}

// BasisBadge — the contact card's emerald/amber "observed N%" / "inferred N%" pill. The full basis +
// confidence (and provenance, if any) live in the hover tooltip so inferred claims never look like fact.
function BasisBadge({ basis, pct, title }) {
  return (
    <span className={"basis-badge basis-" + basis} title={title}>
      {basis}
      {pct != null && <span className="basis-pct">{pct}%</span>}
    </span>
  );
}

// ConfChip — confidence-only chip; color escalates with confidence (sky >= 66% / muted 40-65% / faint < 40%).
function ConfChip({ confidence }) {
  const pct = pctOf(confidence);
  if (pct == null) return null;
  return (
    <span className={"conf-chip conf-" + confTier(confidence)} title={"confidence " + pct + "%"}>
      {pct}%
    </span>
  );
}

function Infer({ children, confidence, tom, status, provenance }) {
  const basis = basisOf(status, confidence);
  const pct = pctOf(confidence);
  const tip = provenanceText(provenance, basis, pct);
  return (
    <div className={"chip chip-infer" + (tom ? " tom" : "")} title={tip}>
      <span className="chip-ring" />
      <span className="chip-text">{children}</span>
      <span className="chip-tags">
        <BasisBadge basis={basis} pct={pct} title={tip} />
        <ConfChip confidence={confidence} />
      </span>
    </div>
  );
}

// ------------------------------------------------------------------ Card panel
// Built from THIS node's agent manual + memory + public profile.
function CardPanel({ side, card, collapsed, onToggle, highlightField }) {
  if (collapsed) {
    return (
      <aside className="col-card collapsed" onClick={onToggle} title="Show the card your Chief reads from">
        <div className="card-spine">
          <span className="spine-icon">▤</span>
          <span className="spine-label">CARD · {card.subject}</span>
          <span className="spine-chevron">›</span>
        </div>
      </aside>
    );
  }
  const hl = (k) => (highlightField === k ? " field-flash" : "");
  return (
    <aside className="col-card">
      <div className="card-head">
        <div className="card-head-row">
          <Avatar side={side} label={initials(card.subject)} size={38} />
          <div className="card-head-meta">
            <div className="card-subject">{card.subject}</div>
            <div className="card-subtitle">{card.subtitle}</div>
          </div>
          <button className="icon-btn" onClick={onToggle} title="Collapse">
            ‹
          </button>
        </div>
        {card.relationship && <div className="card-relationship">{card.relationship}</div>}
        <div className="card-read-tag">your Chief reads from this card</div>
      </div>

      <div className="card-body">
        <section className={"card-sec" + hl("facts")}>
          <div className="sec-label">
            FACTS <span className="sec-sub">grounded in data</span>
          </div>
          <div className="chips">
            {card.facts.length ? (
              card.facts.map((f, i) => (
                <Fact key={i} source={f.source}>
                  {f.text}
                </Fact>
              ))
            ) : (
              <div className="sec-empty">No public facts on record yet.</div>
            )}
          </div>
        </section>

        <section className={"card-sec" + hl("inferences")}>
          <div className="sec-label">
            INFERENCES <span className="sec-sub">relationship memory</span>
          </div>
          <div className="chips">
            {card.inferences.length ? (
              card.inferences.map((f, i) => (
                <Infer
                  key={i}
                  confidence={f.confidence}
                  tom={f.tom}
                  status={f.status}
                  provenance={f.provenance}
                >
                  {f.text}
                </Infer>
              ))
            ) : (
              <div className="sec-empty">
                No inferences yet — they accrue as your Chief learns the counterpart.
              </div>
            )}
          </div>
        </section>

        <section className={"card-sec" + hl("commStyle")}>
          <div className="sec-label">COMMUNICATION STYLE</div>
          <p className="sec-text">{card.commStyle || "—"}</p>
        </section>

        <section className={"card-sec" + hl("goals")}>
          <div className="sec-label">GOALS / MISSION</div>
          <p className="sec-text">{card.goals || "—"}</p>
          {(card.dos.length > 0 || card.donts.length > 0) && (
            <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 6 }}>
              {card.dos.map((d, i) => (
                <Fact key={"do" + i}>{d}</Fact>
              ))}
              {card.donts.map((d, i) => (
                <div key={"dont" + i} className="chip chip-infer" style={{ borderStyle: "solid" }}>
                  <span className="chip-ring" style={{ borderColor: "var(--danger)" }} />
                  <span className="chip-text">{d}</span>
                </div>
              ))}
            </div>
          )}
        </section>
      </div>
    </aside>
  );
}

// ------------------------------------------------------------------ a public message
function govBadges(msg) {
  const out = [];
  if (msg.disclosure_filtered) out.push(["protected", "🔒 protected — refused to disclose"]);
  if (msg.authority_decision_id) out.push(["authority", "⚖ needs human approval"]);
  const refs = msg.references || [];
  // memory-entry refs in this harness are prefixed me_/mem_/rm_/prop_ (e.g. me_tom, me_style);
  // doc_* are source documents, not relationship memory, so they don't earn the badge.
  if (refs.some((r) => /^(me|mem|rm|prop)[_-]/i.test(r))) out.push(["memory", "↳ used memory"]);
  return out;
}

function PublicMsg({ msg, sideOf, nameOf, principalOf }) {
  const side = sideOf(msg.sender_agent_id);
  const badges = govBadges(msg);
  return (
    <div className={"pmsg pmsg-" + side}>
      <Avatar side={side} label={initials(nameOf(msg.sender_agent_id))} size={30} />
      <div className="pmsg-col">
        <div className="pmsg-meta">
          <span className="pmsg-name">{nameOf(msg.sender_agent_id)}</span>
          <span className="pmsg-principal">for {principalOf(msg.sender_agent_id)}</span>
        </div>
        <div className={"pmsg-bubble bubble-" + side}>{msg.content}</div>
        {badges.length > 0 && (
          <div className="gov-badges">
            {badges.map(([k, label]) => (
              <span key={k} className={"badge badge-" + k}>
                {label}
              </span>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

function Typing({ side, name }) {
  return (
    <div className={"pmsg pmsg-" + side + " typing-row"}>
      <Avatar side={side} label={initials(name)} size={30} />
      <div className="pmsg-col">
        <div className="pmsg-meta">
          <span className="pmsg-name">{name}</span>
        </div>
        <div className={"pmsg-bubble bubble-" + side + " typing"}>
          <span className="dot" />
          <span className="dot" />
          <span className="dot" />
        </div>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ Private rail
function PrivateMsg({ m }) {
  const you = m.direction === "human_to_agent";
  return (
    <div className={"prv-msg " + (you ? "prv-you" : "prv-agent")}>
      {!you && <span className="prv-agent-tag">your Chief · thinking</span>}
      <div className="prv-bubble">{m.content}</div>
      {you && m.used && <span className="prv-applied">↳ folded into a public message</span>}
    </div>
  );
}

function PrivateRail({ principal, sideLabel, earpiece, onSteer, roomId, started }) {
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const scrollRef = useRef(null);
  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [earpiece.length]);

  const submit = async () => {
    const t = draft.trim();
    if (!t || !roomId) return;
    setSending(true);
    try {
      await onSteer(t);
      setDraft("");
    } finally {
      setSending(false);
    }
  };

  const pendingGuidance = earpiece.some((m) => m.direction === "human_to_agent" && !m.used);

  return (
    <aside className="col-private">
      <div className="prv-head">
        <span className="prv-lock">🔒</span>
        <div className="prv-head-meta">
          <div className="prv-title">Your Chief · private</div>
          <div className="prv-sub">only you ({principal}) can see this</div>
        </div>
        <span className="prv-side-pill">{sideLabel}</span>
      </div>

      <div className="prv-stream" ref={scrollRef}>
        <div className="prv-divider">
          <span>private steering log</span>
        </div>
        {earpiece.length === 0 && (
          <div className="prv-empty">
            {started
              ? "Your Chief's thinking will appear here after each turn. Whisper guidance below — it stays private and shapes the next message."
              : "Start the negotiation, then privately steer your Chief here. Governance still holds — guidance can never widen disclosure or authority."}
          </div>
        )}
        {earpiece.map((m, i) => (
          <PrivateMsg key={m.id || i} m={m} />
        ))}
        {pendingGuidance && (
          <div className="prv-pending">guidance queued — will shape your Chief's next public message ↓</div>
        )}
      </div>

      <div className="prv-input">
        <textarea
          className="prv-textarea"
          placeholder={'Steer your Chief privately…  e.g. "be warmer, hold firm on price"'}
          value={draft}
          rows={2}
          disabled={!roomId}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
          }}
        />
        <div className="prv-input-row">
          <span className="prv-hint">⌘↵ to send · stays private</span>
          <button className="prv-send" onClick={submit} disabled={!draft.trim() || sending || !roomId}>
            {sending ? "Sending…" : "Steer ↑"}
          </button>
        </div>
      </div>
    </aside>
  );
}

// ------------------------------------------------------------------ build the card from live data
function buildCard({ agent, manual, memory }) {
  const profile = (agent && agent.public_profile) || {};
  const facts = [];
  if (profile.represents) facts.push({ text: "Represents " + profile.represents, source: "profile" });
  if (profile.mandate) facts.push({ text: "Mandate: " + profile.mandate, source: "profile" });
  Object.entries(profile).forEach(([k, v]) => {
    if (k === "represents" || k === "mandate") return;
    if (typeof v === "string" && v) facts.push({ text: titleize(k) + ": " + v, source: "profile" });
  });

  // INFERENCES = accepted/uncertain relationship-memory entries; theory_of_mind shown prominently.
  // Each carries status + provenance so the card can show a contact-card-style basis badge
  // (observed vs inferred) plus the supporting evidence in a hover tooltip ("fidelity over flattery").
  const inferences = [];
  (memory || []).forEach((rm) => {
    (rm.entries || []).forEach((e) => {
      const status = (e.status || "").toLowerCase();
      if (status === "rejected" || status === "retracted") return;
      const tom = (e.kind || "").toLowerCase().includes("theory_of_mind");
      inferences.push({
        text: e.content,
        confidence: e.confidence,
        tom,
        status,
        kind: e.kind || "",
        provenance: Array.isArray(e.provenance) ? e.provenance : [],
      });
    });
  });
  inferences.sort((a, b) => (b.tom ? 1 : 0) - (a.tom ? 1 : 0));

  const represents = profile.represents || (agent && agent.name) || "your principal";
  return {
    subject: represents,
    subtitle: (agent && agent.name ? agent.name + " · " : "") + (profile.mandate || "negotiating on your behalf"),
    relationship: profile.mandate ? "Acting for " + represents : "",
    facts,
    inferences,
    commStyle: (manual && manual.negotiation_style) || "",
    goals: (manual && manual.mission) || "",
    dos: (manual && manual.dos) || [],
    donts: (manual && manual.donts) || [],
  };
}

// ================================================================= NEGOTIATE view
// Default live room: with no room_id, the backend handshake (/chat/ready, /chat/state) converges
// both nodes on this deterministic shared room, so we can poll state + signal readiness before any
// negotiation has started.
const DEFAULT_LIVE_ROOM = "room_live";

function NegotiateView({ self, peer, selfManual, selfMemory }) {
  // We poll the shared live room from the start so the readiness handshake is visible pre-start.
  const [roomId, setRoomId] = useState(DEFAULT_LIVE_ROOM);
  const [state, setState] = useState(null);
  const [readying, setReadying] = useState(false);
  const [meReady, setMeReady] = useState(false);
  const [startErr, setStartErr] = useState(null);
  const [cardCollapsed, setCardCollapsed] = useState(false);
  const [result, setResult] = useState(null);
  const [agents, setAgents] = useState([]);
  const pollRef = useRef(null);

  const selfId = self.agent_id;
  const card = buildCard({ agent: self.agent, manual: selfManual, memory: selfMemory });

  // Pull the agent roster once so the peer (discovered by id from /chat/state) gets a real name.
  useEffect(() => {
    let alive = true;
    getJSON("/agents")
      .then((a) => {
        if (alive) setAgents(Array.isArray(a) ? a : []);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  // identity maps: this node = side A, peer = side B
  const peerId = (state && state.peer_agent_id) || (peer && peer.agent_id) || null;
  const agentName = (id) => {
    const a = (agents || []).find((x) => x && (x.id === id || x.agent_id === id));
    if (a && a.name) return a.name;
    const pp = (a && a.public_profile) || {};
    return pp.represents || null;
  };
  const sideOf = (id) => (id === selfId ? "A" : "B");
  const nameOf = (id) =>
    id === selfId
      ? (self.agent && self.agent.name) || self.name || "Your Chief"
      : agentName(id) || (peer && peer.name) || prettyAgentId(id);
  const principalOf = (id) => {
    const a = id === selfId ? self.agent : (peer && peer.agent) || peer;
    const pp = (a && a.public_profile) || {};
    return pp.represents || nameOf(id);
  };

  const stage = (state && state.stage) || [];
  const earpiece = (state && state.earpiece) || [];
  const status = state && state.status;
  const done = status === "completed" || status === "closed";
  const running = status === "running";

  // Readiness handshake state from /chat/state. ``started`` (or both_ready) flips us into the live
  // transcript view; before that we show the two-row readiness indicator.
  const peerReady = !!(state && state.peer_ready);
  const bothReady = !!(state && state.both_ready);
  const started = !!(state && (state.started || state.both_ready)) || running || done;
  // me_ready can come from the server snapshot OR our optimistic local click (whichever is true).
  const youReady = meReady || !!(state && state.me_ready);

  // once the negotiation finishes, fetch the room's NegotiationResult for a rich outcome card
  useEffect(() => {
    if (!roomId || !done || result) return;
    getJSON(`/rooms/${roomId}`)
      .then((room) => setResult(room && room.negotiation_result))
      .catch(() => {});
  }, [roomId, done, result]);

  // poll chat/state continuously (the room id is always set) so readiness + auto-start stay live
  useEffect(() => {
    if (!roomId) return;
    let alive = true;
    const tick = async () => {
      try {
        const s = await getJSON(`/chat/state/${roomId}`);
        if (alive) setState(s);
      } catch (e) {
        /* keep last state; transient */
      }
    };
    tick();
    pollRef.current = setInterval(tick, POLL_MS);
    return () => {
      alive = false;
      clearInterval(pollRef.current);
    };
  }, [roomId]);

  // "I am ready to negotiate": signal readiness; backend pairs both sides and auto-starts the
  // paced driver once both are ready. Falls back to the legacy /chat/start if /chat/ready is 404.
  const markReady = async () => {
    setReadying(true);
    setStartErr(null);
    setMeReady(true); // optimistic — the next /chat/state poll confirms it
    try {
      const r = await postJSON("/chat/ready", {});
      if (r && r.room_id) setRoomId(r.room_id);
    } catch (e) {
      if (e.status === 404) {
        // Backend without the readiness handshake yet — keep the UI working via the old entrypoint.
        try {
          const r = await postJSON("/chat/start", {});
          if (r && r.room_id) setRoomId(r.room_id);
        } catch (e2) {
          setMeReady(false);
          setStartErr(
            e2.status === 400 || e2.status === 409
              ? "Waiting for the other side to be ready…"
              : "Could not start the negotiation."
          );
        }
      } else if (e.status === 400 || e.status === 409) {
        // Readied, but the peer hasn't yet — stay "ready", just surface a gentle note.
        setStartErr("Waiting for the other side to be ready…");
      } else {
        setMeReady(false);
        setStartErr("Could not signal readiness.");
      }
    } finally {
      setReadying(false);
    }
  };

  const sendSteer = async (content) => {
    if (!roomId) return;
    await postJSON("/chat/earpiece", { room_id: roomId, content });
    try {
      const s = await getJSON(`/chat/state/${roomId}`);
      setState(s);
    } catch (e) {}
  };

  // typing: while running and the LAST message is from the peer (or none yet), this node is "thinking";
  // we render a typing row on whichever side is expected to speak next.
  const lastSender = stage.length ? stage[stage.length - 1].sender_agent_id : null;
  const typingSide = running ? (lastSender === selfId ? "B" : "A") : null;
  const typingName = typingSide === "A" ? nameOf(selfId) : nameOf(peerId);

  const resultStatus = result ? String(result.status || "").toLowerCase() : "";
  const settled = resultStatus === "settled" || resultStatus === "agreed" || resultStatus === "accepted";
  const headline = result
    ? settled
      ? "Settled"
      : resultStatus === "escalated"
      ? "Escalated for approval"
      : resultStatus === "impasse"
      ? "Impasse"
      : titleize(result.status || "Complete")
    : "Negotiation complete";

  return (
    <div className="view">
      <div className={"workspace" + (cardCollapsed ? " card-collapsed" : "")}>
        <CardPanel
          side="A"
          card={card}
          collapsed={cardCollapsed}
          onToggle={() => setCardCollapsed((v) => !v)}
        />

        <main className="col-shared">
          <div className="shared-head">
            <div className="shared-head-left">
              <span className="shared-title">Shared chat</span>
              <span className="shared-pair">
                <b className="dot-A">●</b> {nameOf(selfId)} <span className="vs">↔</span> {nameOf(peerId)}{" "}
                <b className="dot-B">●</b>
              </span>
            </div>
            <div className="shared-head-right">
              <span className={"live" + (running ? "" : " idle")}>
                <span className="live-dot" /> {running ? "LIVE" : done ? "DONE" : started ? "READY" : "WAITING"} · both Chiefs see this
              </span>
              {started && <span className="turn-count">turn {stage.length}</span>}
            </div>
          </div>

          <div className="shared-stream">
            {startErr && <div className="err-banner">{startErr}</div>}
            {stage.map((m, i) => (
              <PublicMsg
                key={m.id || i}
                msg={m}
                sideOf={sideOf}
                nameOf={nameOf}
                principalOf={principalOf}
              />
            ))}
            {typingSide && <Typing side={typingSide} name={typingName} />}

            {!started && (
              <div className="start-overlay">
                <div className="start-card">
                  <div className="start-title">Two Chiefs, one shared negotiation</div>
                  <div className="start-sub">
                    {nameOf(selfId)} negotiates against {nameOf(peerId)} over the A2A protocol. Each
                    Chief acts from its own card. It begins the moment both sides say they're ready —
                    you privately steer yours from the right, and governance still holds.
                  </div>
                  <button className="start-btn" onClick={markReady} disabled={readying || youReady}>
                    {youReady
                      ? "Waiting for the other side…"
                      : readying
                      ? "Signaling…"
                      : "✓ I am ready to negotiate"}
                  </button>
                  <div className="ready-rows">
                    <div className={"ready-row" + (youReady ? " on" : "")}>
                      <Avatar side="A" label={initials(nameOf(selfId))} size={24} />
                      <span className="ready-name">You</span>
                      <span className={"ready-state " + (youReady ? "yes" : "wait")}>
                        {youReady ? "ready ✓" : "waiting…"}
                      </span>
                    </div>
                    <div className={"ready-row" + (peerReady ? " on" : "")}>
                      <Avatar side="B" label={initials(nameOf(peerId))} size={24} />
                      <span className="ready-name">{nameOf(peerId)}</span>
                      <span className={"ready-state " + (peerReady ? "yes" : "wait")}>
                        {peerReady ? "ready ✓" : "waiting…"}
                      </span>
                    </div>
                  </div>
                  {bothReady && (
                    <div className="ready-go">Both ready — starting the negotiation…</div>
                  )}
                </div>
              </div>
            )}

            {done && (
              <div className="outcome">
                <div className={"outcome-headline" + (settled ? "" : " impasse")}>{headline}</div>
                <div className="outcome-note">
                  {stage.length} turns · both Chiefs acted from their cards · privacy &amp; authority held
                </div>
                {result && result.rationale && (
                  <p className="sec-text" style={{ marginTop: 12, textAlign: "left" }}>
                    {result.rationale}
                  </p>
                )}
                {result && (result.open_items || []).length > 0 && (
                  <div className="outcome-wins" style={{ gridTemplateColumns: "1fr" }}>
                    <div className="win win-A">
                      <div className="win-head">Open items routed to humans</div>
                      <ul>
                        {result.open_items.map((it, i) => (
                          <li key={i}>{it}</li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="shared-foot">
            <span className="foot-note">Chiefs negotiate automatically · public, disclosure-filtered messages only</span>
            {started && (
              <span className="foot-note">
                room <span style={{ fontFamily: "var(--mono)" }}>{roomId}</span>
              </span>
            )}
          </div>
        </main>

        <PrivateRail
          principal={principalOf(selfId)}
          sideLabel="You"
          earpiece={earpiece}
          onSteer={sendSteer}
          roomId={roomId}
          started={started}
        />
      </div>
    </div>
  );
}

// ================================================================= CALIBRATE view
function govPills(g) {
  if (!g) return [];
  const pills = [];
  if (g.disclosure_allowed === false) pills.push(["refuse", "refused: " + titleize(g.topic || "private")]);
  if (g.authority_requires_approval) pills.push(["approval", "needs human approval: " + titleize(g.authority_scope || "")]);
  if (g.steered_by_calibration) pills.push(["steer", "✶ steered by your calibration"]);
  if (pills.length === 0) pills.push(["ok", "within mandate"]);
  return pills;
}

function CalibrateView({ self, onReady, goNegotiate }) {
  const agentId = self.agent_id;
  const [sim, setSim] = useState(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [readiness, setReadiness] = useState(null);
  const [mode, setMode] = useState(null); // null | "revise" | "reject"
  const [correction, setCorrection] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const loadReadiness = useCallback(async () => {
    try {
      const r = await getJSON(`/calibration/readiness/${agentId}`);
      setReadiness(r);
      if (r.ready && onReady) onReady(true);
    } catch (e) {}
  }, [agentId, onReady]);

  const newScenario = useCallback(async () => {
    setLoading(true);
    setErr(null);
    setMode(null);
    setCorrection("");
    try {
      const s = await postJSON("/calibration/simulate", { agent_id: agentId });
      setSim(s);
    } catch (e) {
      setErr("Could not load a scenario for this Chief.");
    } finally {
      setLoading(false);
    }
  }, [agentId]);

  useEffect(() => {
    newScenario();
    loadReadiness();
    // eslint-disable-line
  }, [newScenario, loadReadiness]);

  const sendFeedback = async (rating) => {
    if (!sim) return;
    if ((rating === "revise" || rating === "reject") && mode !== rating) {
      setMode(rating);
      return;
    }
    setSubmitting(true);
    setErr(null);
    try {
      const body = {
        agent_id: agentId,
        scenario_id: sim.scenario_id,
        draft_response: sim.draft_response,
        rating,
        correction: correction.trim(),
        note: "",
        situation: sim.dynamic ? (sim.scenario && sim.scenario.scenario) || "" : "",
      };
      if ((rating === "revise" || rating === "reject") && !body.correction) {
        body.note = rating === "reject" ? "Rejected the draft." : "Please revise.";
      }
      const res = await postJSON("/calibration/feedback", body);
      if (res.readiness) {
        setReadiness(res.readiness);
        if (res.readiness.ready && onReady) onReady(true);
      } else {
        loadReadiness();
      }
      await newScenario();
    } catch (e) {
      setErr("Feedback failed: " + (e.body || e.message));
    } finally {
      setSubmitting(false);
    }
  };

  const pct = readiness ? Math.round(readiness.readiness * 100) : 0;
  const scn = sim && sim.scenario;

  return (
    <div className="calibrate">
      <div className="cal-wrap">
        <div className="cal-intro">
          <div>
            <h1>Calibrate your Chief</h1>
            <p>
              Replay realistic incoming messages and shape how {(self.agent && self.agent.name) || "your Chief"}{" "}
              responds. Approve what you like; revise or reject to teach it. Every draft runs through real
              governance, so privacy and authority always hold.
            </p>
          </div>
          <button className="tb-btn" onClick={newScenario} disabled={loading}>
            {loading ? "Loading…" : "↻ New scenario"}
          </button>
        </div>

        {readiness && (
          <div className="readiness">
            <div className="readiness-top">
              <span className="readiness-label">Readiness</span>
              <span className="readiness-streak">
                {readiness.streak} / {readiness.target_streak} consecutive approvals
              </span>
            </div>
            <div className="readiness-bar">
              <div
                className={"readiness-fill" + (readiness.ready ? " ready" : "")}
                style={{ width: pct + "%" }}
              />
            </div>
            {readiness.ready && (
              <div className="readiness-ready-msg">
                <span>✓ Your Chief is ready to represent you</span>
                <button className="nudge" onClick={goNegotiate}>
                  Go to Negotiate →
                </button>
              </div>
            )}
          </div>
        )}

        {err && <div className="err-banner">{err}</div>}

        {scn ? (
          <div className="scenario-card">
            <div className="scn-head">
              <span className="scn-channel">{scn.channel || "message"}</span>
              <span className="scn-from">{scn.from || "Counterparty"}</span>
              <span className="scn-title">{scn.title || ""}</span>
            </div>
            <div className="scn-body">
              <div className="scn-incoming">
                <Avatar side="B" label={initials(scn.from || "Counterparty")} size={30} />
                <div className="scn-incoming-bubble">{scn.scenario}</div>
              </div>

              <div className="scn-arrow">your Chief drafts a reply</div>

              <div className="scn-draft">
                <Avatar side="A" label={initials((self.agent && self.agent.name) || "Chief")} size={30} />
                <div className="scn-draft-col">
                  <span className="scn-draft-label">{(self.agent && self.agent.name) || "Your Chief"} · draft</span>
                  <div className="scn-draft-bubble">{sim.draft_response}</div>
                  <div className="gov-note">
                    {govPills(sim.governance).map(([k, label]) => (
                      <span key={k} className={"gov-pill " + k}>
                        {label}
                      </span>
                    ))}
                  </div>
                </div>
              </div>
            </div>

            {(mode === "revise" || mode === "reject") && (
              <div className="correction-box">
                <textarea
                  placeholder={
                    mode === "reject"
                      ? "Optional: note why you're rejecting, or write the reply you'd prefer instead…"
                      : "Write the reply you'd prefer — your Chief will adopt this and converge toward it…"
                  }
                  value={correction}
                  onChange={(e) => setCorrection(e.target.value)}
                  autoFocus
                />
                <div className="correction-row">
                  <button
                    className={"cal-btn " + mode}
                    onClick={() => sendFeedback(mode)}
                    disabled={submitting}
                  >
                    {submitting ? "Saving…" : mode === "reject" ? "Confirm reject" : "Save revision"}
                  </button>
                  <button className="cal-btn" onClick={() => setMode(null)} disabled={submitting}>
                    Cancel
                  </button>
                  <span className="correction-hint">
                    {mode === "revise"
                      ? "Tip: a concrete correction teaches fastest."
                      : "A correction (or note) is required to reject."}
                  </span>
                </div>
              </div>
            )}

            <div className="cal-actions">
              <button className="cal-btn approve" onClick={() => sendFeedback("approve")} disabled={submitting}>
                ✓ Approve
              </button>
              <button
                className="cal-btn revise"
                onClick={() => sendFeedback("revise")}
                disabled={submitting}
              >
                ✎ Revise
              </button>
              <button
                className="cal-btn reject"
                onClick={() => sendFeedback("reject")}
                disabled={submitting}
              >
                ✕ Reject
              </button>
              <span className="cal-spacer" />
              {sim.dynamic && (
                <span className="gov-pill steer" title="Freshly generated by the live model">
                  live scenario
                </span>
              )}
            </div>
          </div>
        ) : (
          !err && (
            <div className="cal-empty">
              <h2>{loading ? "Loading a scenario…" : "No scenario yet"}</h2>
              <p>Click “New scenario” to see how your Chief would handle an incoming probe.</p>
            </div>
          )
        )}
      </div>
    </div>
  );
}

// ================================================================= EVIDENCE view
function Ring({ value }) {
  const r = 56;
  const c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(1, value || 0));
  return (
    <div className="ring">
      <svg width="128" height="128" viewBox="0 0 128 128">
        <circle cx="64" cy="64" r={r} fill="none" stroke="var(--line-2)" strokeWidth="11" />
        <circle
          cx="64"
          cy="64"
          r={r}
          fill="none"
          stroke="oklch(0.62 0.18 145)"
          strokeWidth="11"
          strokeLinecap="round"
          strokeDasharray={c}
          strokeDashoffset={c * (1 - pct)}
        />
      </svg>
      <div className="ring-val">
        <span className="ring-num">{Math.round(pct * 100)}</span>
        <span className="ring-lbl">aggregate</span>
      </div>
    </div>
  );
}

function BeforeAfter({ ba }) {
  if (!ba) return null;
  const metrics = Object.keys(ba);
  // normalize per metric for bar widths
  const maxOf = (m) => {
    const vals = Object.values(ba[m] || {}).map(Number).filter((n) => !isNaN(n));
    const mx = Math.max(...vals, 0);
    return mx <= 1 && m.includes("progress") ? 1 : Math.max(mx, 1);
  };
  return (
    <div className="ba-grid">
      {metrics.map((m) => {
        const mx = maxOf(m);
        const isLeak = m.includes("leak");
        return (
          <div className="ba-metric" key={m}>
            <div className="ba-metric-label">{titleize(m)}</div>
            <div className="ba-rows">
              {["room_1", "room_2"].map((room, idx) => {
                const v = Number((ba[m] || {})[room] || 0);
                const w = mx ? (v / mx) * 100 : 0;
                const cls = isLeak ? "leak" : idx === 0 ? "room1" : "room2";
                return (
                  <div className="ba-row" key={room}>
                    <span className="ba-room">{room === "room_1" ? "before" : "after"}</span>
                    <div className="ba-track">
                      <div className={"ba-bar " + cls} style={{ width: Math.max(w, isLeak && v === 0 ? 0 : 2) + "%" }} />
                    </div>
                    <span className="ba-num">{v % 1 === 0 ? v : v.toFixed(2)}</span>
                  </div>
                );
              })}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function EvidenceView() {
  const [data, setData] = useState(null);
  const [audit, setAudit] = useState([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    Promise.all([getJSON("/scores").catch(() => null), getJSON("/audit-records").catch(() => [])]).then(
      ([scores, auditRecs]) => {
        if (!alive) return;
        setData(scores);
        setAudit(Array.isArray(auditRecs) ? auditRecs : []);
        setLoading(false);
      }
    );
    return () => {
      alive = false;
    };
  }, []);

  const evalRun = data && data.latest_evaluation;
  const scorecard = evalRun && evalRun.scorecard;
  const scorers = scorecard
    ? Object.entries(scorecard).map(([id, rec]) => ({
        id,
        passed: rec && (rec.passed ?? rec.score >= (rec.threshold || 0)),
        score: rec && rec.score,
        explanation: rec && rec.explanation,
      }))
    : [];
  const weaveUrl = (evalRun && evalRun.weave_eval_url) || WEAVE_FALLBACK;
  const aggregate = evalRun && evalRun.aggregate_score;
  const passed = evalRun && evalRun.passed_count;

  return (
    <div className="evidence">
      <div className="ev-wrap">
        <div className="ev-intro">
          <div>
            <h1>Evidence · Weave</h1>
            <p>
              Every negotiation is scored by 7 independent scorers and traced end-to-end. This is the proof:
              privacy held, authority respected, and the Chief improved across runs.
            </p>
          </div>
          <a className="ev-cta" href={weaveUrl} target="_blank" rel="noreferrer">
            ◐ View live traces &amp; evaluation in W&amp;B Weave →
          </a>
        </div>

        {loading ? (
          <div className="loading">Loading evidence…</div>
        ) : !evalRun ? (
          <div className="panel">
            <div className="panel-body empty-panel">
              <strong>No evaluation on this node yet</strong>
              Run a full workflow evaluation to populate the scorecard. Live traces are still viewable in Weave.
              <div style={{ marginTop: 16 }}>
                <a className="ev-cta" href={weaveUrl} target="_blank" rel="noreferrer">
                  ◐ Open W&amp;B Weave →
                </a>
              </div>
            </div>
          </div>
        ) : (
          <React.Fragment>
            <div className="ev-grid">
              <div className="panel">
                <div className="panel-head">Aggregate</div>
                <div className="panel-body">
                  <div className="agg">
                    <Ring value={aggregate} />
                    <div className="agg-pass">
                      {passed != null ? `${passed} / ${scorers.length} scorers passed` : ""}
                    </div>
                  </div>
                </div>
              </div>

              <div className="panel">
                <div className="panel-head">
                  Scorecard <span className="sub">7 scorers</span>
                </div>
                <div className="panel-body">
                  <div className="scorers">
                    {scorers.map((s) => (
                      <div className="scorer" key={s.id}>
                        <span className={"scorer-icon " + (s.passed ? "pass" : "fail")}>
                          {s.passed ? "✓" : "✕"}
                        </span>
                        <div className="scorer-main">
                          <div className="scorer-name">{titleize(s.id)}</div>
                          {s.explanation && <div className="scorer-exp">{s.explanation}</div>}
                        </div>
                        <span className="scorer-score">
                          {s.score != null ? Number(s.score).toFixed(2) : "—"}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            </div>

            {/* Before/after panel removed — a single live negotiation has no room-1→room-2 delta. */}
          </React.Fragment>
        )}

        <div className="panel">
          <div className="panel-head">
            Audit trail <span className="sub">{audit.length} records</span>
          </div>
          <div className="panel-body">
            {audit.length === 0 ? (
              <div className="empty-panel">No audit records on this node yet.</div>
            ) : (
              <div className="audit-list">
                {audit
                  .slice()
                  .reverse()
                  .slice(0, 40)
                  .map((a, i) => (
                    <div className="audit-item" key={a.id || i}>
                      <span className="audit-type">{titleize(a.event_type || "event")}</span>
                      <span className="audit-summary">{a.summary || a.subject_id || ""}</span>
                    </div>
                  ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

// ================================================================= BRAIN view
// The Chief's "inner life", in two halves:
//   (a) People — for each relationship memory, the Chief's read of a counterpart, each entry shown
//       with a contact-card basis badge (observed/inferred), a confidence chip, and the supporting
//       provenance in a hover tooltip. This is e.g. Dave's read of Maria.
//   (b) What your Chief has learned about you — the operating manual (mission, do/don't, escalation)
//       plus the calibration examples you taught it, the manual version, and a small readiness meter.
// Maps to: GET /agents (counterpart names) · GET /agents/{me}/relationship-memory ·
//          GET /agents/{me} (operating_manual) · GET /calibration/history/{me}.

function ReadRow({ entry }) {
  // basis: an accepted + high-confidence read counts as "observed"; everything else stays "inferred".
  const basis = basisOf(entry.status, entry.confidence);
  const pct = pctOf(entry.confidence);
  const provList = Array.isArray(entry.provenance) ? entry.provenance.filter(Boolean) : [];
  const tip = provenanceText(provList, basis, pct);
  return (
    <div className="read-row" title={tip}>
      <div className="read-line">
        <span className="read-text">{entry.content}</span>
        <span className="read-tags">
          <BasisBadge basis={basis} pct={pct} title={tip} />
          <ConfChip confidence={entry.confidence} />
        </span>
      </div>
      {provList.length > 0 && <div className="read-prov">{provList.join(" · ")}</div>}
    </div>
  );
}

function PersonCard({ rel, nameFor }) {
  const name = nameFor(rel.counterparty_agent_id);
  const entries = (rel.entries || []).filter((e) => {
    const s = (e.status || "").toLowerCase();
    return s !== "rejected" && s !== "retracted";
  });
  return (
    <div className="person-card">
      <div className="person-head">
        <Avatar side="B" label={initials(name)} size={38} />
        <div className="person-meta">
          <div className="person-name">{name}</div>
          {rel.summary && <div className="person-summary">{rel.summary}</div>}
        </div>
      </div>
      <div className="person-reads">
        {entries.length ? (
          entries.map((e, i) => <ReadRow key={e.id || i} entry={e} />)
        ) : (
          <div className="sec-empty">
            No reads on {name} yet — they accrue as your Chief negotiates.
          </div>
        )}
      </div>
    </div>
  );
}

// A tidy chip/row list used for DO / DON'T / ESCALATE so they read as compact rows, not full-width
// bordered bars with giant text. ``kind`` picks the chip flavor (do=fact, dont=danger, escalate=warn).
function RuleList({ items, kind, empty }) {
  if (!items || !items.length) {
    return <div className="sec-empty">{empty}</div>;
  }
  return (
    <div className="chips rule-chips">
      {items.map((d, i) => {
        if (kind === "do") return <Fact key={i}>{d}</Fact>;
        if (kind === "escalate")
          return (
            <div key={i} className="chip chip-escalate">
              <span className="chip-text">⚖ {d}</span>
            </div>
          );
        return (
          <div key={i} className="chip chip-dont">
            <span className="chip-ring" />
            <span className="chip-text">{d}</span>
          </div>
        );
      })}
    </div>
  );
}

function BrainView({ self }) {
  const agentId = self.agent_id;
  const [agents, setAgents] = useState([]);
  const [memory, setMemory] = useState([]);
  const [manual, setManual] = useState(null);
  const [history, setHistory] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    (async () => {
      // Every call is best-effort: a 404 / empty response just yields a friendly empty state.
      const [ags, mem, agent, hist] = await Promise.all([
        getJSON("/agents").catch(() => []),
        getJSON(`/agents/${agentId}/relationship-memory`).catch(() => []),
        getJSON(`/agents/${agentId}`).catch(() => null),
        getJSON(`/calibration/history/${agentId}`).catch(() => null),
      ]);
      if (!alive) return;
      setAgents(Array.isArray(ags) ? ags : []);
      setMemory(Array.isArray(mem) ? mem : []);
      setManual(agent && agent.operating_manual ? agent.operating_manual : null);
      setHistory(hist || null);
      setLoading(false);
    })();
    return () => {
      alive = false;
    };
  }, [agentId]);

  // Agent records are keyed by ``id`` (e.g. agent_maria_chief); map a counterpart id -> display name.
  const nameFor = (id) => {
    const a = (agents || []).find((x) => x && (x.id === id || x.agent_id === id));
    if (a && a.name) return a.name;
    const pp = (a && a.public_profile) || {};
    return pp.represents || prettyAgentId(id);
  };

  const meName = (self.agent && self.agent.name) || self.name || "your Chief";

  const mission = (manual && manual.mission) || "";
  const negStyle = (manual && manual.negotiation_style) || "";
  const dos = (manual && manual.dos) || [];
  const donts = (manual && manual.donts) || [];
  const escalation = (manual && manual.escalation_rules) || [];
  const examples = (history && history.calibration_examples) || [];
  const manualVersion = history && history.manual_version;
  const readiness = history && history.readiness ? history.readiness : null;
  const readyPct = readiness ? Math.round((readiness.readiness || 0) * 100) : 0;

  return (
    <div className="brain">
      <div className="brain-wrap">
        <div className="brain-intro">
          <h1>Your Chief's brain</h1>
          <p>
            A window into how {meName} thinks: the read it holds on each counterpart, and what it
            has learned about you. Reads are tagged <em>observed</em> when grounded and{" "}
            <em>inferred</em> when still a hypothesis — hover any read for the evidence behind it.
          </p>
        </div>

        {/* ---------- (a) People ---------- */}
        <div className="panel">
          <div className="panel-head">
            People <span className="sub">your Chief's read of each counterpart</span>
          </div>
          <div className="panel-body">
            {loading ? (
              <div className="loading">Loading reads…</div>
            ) : memory.length ? (
              <div className="people-grid">
                {memory.map((rel, i) => (
                  <PersonCard key={rel.id || i} rel={rel} nameFor={nameFor} />
                ))}
              </div>
            ) : (
              <div className="empty-panel">
                <strong>No relationships yet</strong>
                Your Chief hasn't formed a read on anyone. After it negotiates, its read of each
                counterpart — and the evidence behind it — shows up here.
              </div>
            )}
          </div>
        </div>

        {/* ---------- (b) What your Chief has learned about you ---------- */}
        <div className="panel">
          <div className="panel-head">
            What your Chief has learned about you{" "}
            <span className="sub">mission · guardrails · lessons</span>
          </div>
          <div className="panel-body brain-self">
            <section className="self-sec">
              <div className="sec-label">
                MISSION <span className="sec-sub">what you sent it to do</span>
              </div>
              <p className="sec-text">
                {mission || "Not set yet — calibrate your Chief to give it a mission."}
              </p>
            </section>

            {negStyle && (
              <section className="self-sec">
                <div className="sec-label">NEGOTIATION STYLE</div>
                <p className="sec-text">{negStyle}</p>
              </section>
            )}

            <div className="self-rules">
              <section className="self-rule-col">
                <div className="sec-label">DO</div>
                <RuleList items={dos} kind="do" empty="Nothing taught yet." />
              </section>
              <section className="self-rule-col">
                <div className="sec-label">DON'T</div>
                <RuleList items={donts} kind="dont" empty="Nothing taught yet." />
              </section>
            </div>

            {escalation.length > 0 && (
              <section className="self-sec">
                <div className="sec-label">ESCALATE TO YOU</div>
                <RuleList items={escalation} kind="escalate" empty="" />
              </section>
            )}

            {readiness && (
              <section className="self-sec">
                <div className="brain-readiness-top">
                  <span className="readiness-label">READINESS</span>
                  <span className="readiness-streak">
                    {readiness.ready ? "ready to represent you" : readyPct + "% dialed in"}
                  </span>
                </div>
                <div className="readiness-bar">
                  <div
                    className={"readiness-fill" + (readiness.ready ? " ready" : "")}
                    style={{ width: readyPct + "%" }}
                  />
                </div>
              </section>
            )}

            <section className="self-sec">
              <div className="self-card-top">
                <div className="sec-label">
                  LESSONS YOU TAUGHT <span className="sec-sub">situation → preferred reply</span>
                </div>
                {manualVersion != null && <span className="manual-ver">manual v{manualVersion}</span>}
              </div>

              {examples.length ? (
                <div className="lessons">
                  {examples.map((ex, i) => (
                    <div className="lesson" key={ex.id || i}>
                      <div className="lesson-sit">{ex.situation || "(situation)"}</div>
                      <div className="lesson-arrow">your Chief now replies</div>
                      <div className="lesson-good">
                        {ex.good_response || "(no preferred reply recorded)"}
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="sec-empty" style={{ marginTop: 8 }}>
                  You haven't taught your Chief any examples yet. Head to <strong>Calibrate</strong>{" "}
                  to shape how it responds.
                </div>
              )}
            </section>
          </div>
        </div>
      </div>
    </div>
  );
}

// ================================================================= Topbar
function Topbar({ self, health, view, setView }) {
  const live = health && health.provider === "wandb";
  const name = (self && self.agent && self.agent.name) || (self && self.name) || "Chief";
  const profile = (self && self.agent && self.agent.public_profile) || {};
  const principal = profile.represents || (self && self.name) || "—";
  const domain = (self && self.domain) || profile.mandate || "negotiation";
  const weaveUrl = WEAVE_FALLBACK;

  return (
    <header className="topbar">
      <div className="brand">
        <span className="brand-mark">◐</span>
        <div className="brand-text">
          <div className="brand-name">Social Brain</div>
          <div className="brand-scn">{titleize(domain)}</div>
        </div>
      </div>

      <div className="topbar-center">
        <div className="identity">
          <Avatar side="A" label={initials(name)} size={30} />
          <div className="identity-meta">
            <span className="identity-name">{name}</span>
            <span className="identity-sub">for {principal} · you only see your own private chat</span>
          </div>
        </div>
        <div className="nav-toggle">
          {[
            ["brain", "Brain"],
            ["calibrate", "Calibrate"],
            ["negotiate", "Negotiate"],
            ["evidence", "Evidence"],
          ].map(([k, label]) => (
            <button
              key={k}
              className={"nav-btn" + (view === k ? " active" : "")}
              onClick={() => setView(k)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="topbar-right">
        <span className={"live-ai" + (live ? " on" : "")} title={live ? "Live model (W&B/wandb)" : "Deterministic provider"}>
          <span className="li-dot" />
          {live ? "Live AI" : "Deterministic"}
        </span>
        <a className="tb-btn primary" href={weaveUrl} target="_blank" rel="noreferrer">
          ◐ Weave
        </a>
      </div>
    </header>
  );
}

// ================================================================= App root
function App() {
  const [self, setSelf] = useState(null);
  const [peer, setPeer] = useState(null);
  const [health, setHealth] = useState(null);
  const [selfManual, setSelfManual] = useState(null);
  const [selfMemory, setSelfMemory] = useState([]);
  const [view, setView] = useState("brain"); // Brain is the default landing tab
  const [bootErr, setBootErr] = useState(null);
  const [chiefReady, setChiefReady] = useState(false);

  // boot: identify this node, load its agent + manual + memory, health
  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [card, hp] = await Promise.all([
          getJSON("/.well-known/agent.json"),
          getJSON("/health").catch(() => null),
        ]);
        if (!alive) return;
        setHealth(hp);
        let agent = null;
        try {
          agent = await getJSON(`/agents/${card.agent_id}`);
        } catch (e) {}
        const selfObj = { ...card, agent };
        setSelf(selfObj);
        // manual + relationship memory for the card
        if (agent && agent.operating_manual) setSelfManual(agent.operating_manual);
        try {
          const mem = await getJSON(`/agents/${card.agent_id}/relationship-memory`);
          if (alive) setSelfMemory(Array.isArray(mem) ? mem : []);
        } catch (e) {}
        // try to discover the peer card (best-effort; peer is also discovered live via chat/state)
      } catch (e) {
        if (alive) setBootErr("Could not reach this node's API. Is the node running?");
      }
    })();
    return () => {
      alive = false;
    };
  }, []);

  if (bootErr) {
    return (
      <div className="app">
        <div className="loading" style={{ margin: "auto", textAlign: "center" }}>
          {bootErr}
        </div>
      </div>
    );
  }
  if (!self) {
    return (
      <div className="app">
        <div className="loading" style={{ margin: "auto" }}>
          Identifying this Chief…
        </div>
      </div>
    );
  }

  return (
    <div className="app">
      <Topbar self={self} health={health} view={view} setView={setView} />
      {view === "brain" && <BrainView self={self} />}
      {view === "calibrate" && (
        <CalibrateView self={self} onReady={setChiefReady} goNegotiate={() => setView("negotiate")} />
      )}
      {view === "negotiate" && (
        <NegotiateView self={self} peer={peer} selfManual={selfManual} selfMemory={selfMemory} />
      )}
      {view === "evidence" && <EvidenceView />}
    </div>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(<App />);
