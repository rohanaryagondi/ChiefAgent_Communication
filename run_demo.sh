#!/usr/bin/env bash
# Chiefs — two-window live demo launcher.
# Starts two peered Chief nodes, each serving the Social Brain UI for ONE human.
# Open each URL in its own browser window: that human sees the shared stage + only their own earpiece.
#
#   ./run_demo.sh                       # insurance pack: Morgan vs Harbor, localhost
#   CHIEFS_PACK=northstar ./run_demo.sh # northstar pack: Dave vs Maria
#   CHIEFS_PROVIDER=wandb ./run_demo.sh # real LLM-generated negotiation (needs WANDB_API_KEY)
# Two laptops: see the notes printed at the end.
set -euo pipefail
cd "$(dirname "$0")/backend"

PACK="${CHIEFS_PACK:-insurance}"

# Each pack has two nodes (aliases resolved by seed.py / node identity).
case "$PACK" in
  insurance) NODE_A="morgan"; NODE_B="harbor"; LABEL_A="Morgan (Vale Properties)"; LABEL_B="Harbor Shield" ;;
  northstar) NODE_A="dave";   NODE_B="maria";  LABEL_A="Dave (NorthStar eng)";    LABEL_B="Maria (NorthStar ops)" ;;
  *) echo "Unknown CHIEFS_PACK=$PACK (expected: insurance | northstar)"; exit 1 ;;
esac

PORT_A="${PORT_A:-8141}"
PORT_B="${PORT_B:-8142}"
HOST_A="${HOST_A:-127.0.0.1}"
HOST_B="${HOST_B:-127.0.0.1}"
DATA_A="data/${NODE_A}"
DATA_B="data/${NODE_B}"

# Fresh per-node private stores (each Chief's secrets stay on its own node).
rm -rf "$DATA_A" "$DATA_B"

echo "Starting ${LABEL_A}  -> http://localhost:${PORT_A}  (pack=${PACK}, node=${NODE_A})"
CHIEFS_PACK="$PACK" CHIEFS_NODE="$NODE_A" CHIEFS_DATA_DIR="$DATA_A" PEER_URL="http://${HOST_B}:${PORT_B}" \
  .venv/bin/uvicorn node:app --host 0.0.0.0 --port "${PORT_A}" --log-level warning &
PID_A=$!

echo "Starting ${LABEL_B}  -> http://localhost:${PORT_B}  (pack=${PACK}, node=${NODE_B})"
CHIEFS_PACK="$PACK" CHIEFS_NODE="$NODE_B" CHIEFS_DATA_DIR="$DATA_B" PEER_URL="http://${HOST_A}:${PORT_A}" \
  .venv/bin/uvicorn node:app --host 0.0.0.0 --port "${PORT_B}" --log-level warning &
PID_B=$!

trap 'kill $PID_A $PID_B 2>/dev/null || true' INT TERM
sleep 9
cat <<EOF

  Chiefs is live (pack: ${PACK}). Open two browser windows:
    ${LABEL_A}  ->  http://localhost:${PORT_A}
    ${LABEL_B}  ->  http://localhost:${PORT_B}

  Demo path:
    1. Brain tab     — see your Chief's read of the counterpart + what it has learned about you.
    2. Calibrate tab — "New scenario" -> Approve / Revise / Reject until readiness fills.
    3. Negotiate tab — BOTH windows click "I am ready to negotiate". The two Chiefs then
                       negotiate turn-by-turn on their own. Steer yours from the earpiece (right);
                       the privacy probe is refused and nothing private crosses the wire.
    4. Evidence tab  — the 7-scorer scorecard, audit trail, and the live W&B Weave link.

  Provider: \${CHIEFS_PROVIDER:-deterministic} (set CHIEFS_PROVIDER=wandb + WANDB_API_KEY for
  LLM-generated dialogue; default is the offline deterministic script).

  TWO LAPTOPS (same code, config only):
    On each laptop run ONE node and point PEER_URL at the other laptop's IP, e.g.
      CHIEFS_PACK=${PACK} CHIEFS_NODE=${NODE_A} CHIEFS_DATA_DIR=${DATA_A} \\
        PEER_URL=http://<other-ip>:${PORT_B} .venv/bin/uvicorn node:app --host 0.0.0.0 --port ${PORT_A}
    Different networks: put a cloudflared/ngrok tunnel in front and use the tunnel URL as PEER_URL.

  Ctrl-C to stop both.
EOF
wait
