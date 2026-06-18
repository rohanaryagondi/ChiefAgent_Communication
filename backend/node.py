"""Chiefs node entrypoint — one Chief running as an isolated A2A node.

A *node* is the existing FastAPI app (``main.app`` — all of its endpoints, lifespan, tracing, and
auto-seeding) **plus** the A2A protocol router from ``a2a.py`` **plus** the real-time earpiece/chat
router from ``chat.py``. We compose rather than edit: ``main.py`` is owned by another session and
stays untouched.

Run two isolated nodes on one machine (simulate), or two laptops (deploy) — the ONLY difference is
``PEER_URL`` + ``--host 0.0.0.0``. See ``docs/A2A_PROTOCOL.md``.

    CHIEFS_NODE=morgan CHIEFS_DATA_DIR=data/morgan PEER_URL=http://localhost:8002 \
        .venv/bin/uvicorn node:app --port 8001
    CHIEFS_NODE=harbor CHIEFS_DATA_DIR=data/harbor PEER_URL=http://localhost:8001 \
        .venv/bin/uvicorn node:app --port 8002

``main.app``'s lifespan auto-seeds on startup; because ``seed.py``/``storage.py`` now honor
``CHIEFS_NODE`` + ``CHIEFS_DATA_DIR``, each node seeds ONLY its own principal into ONLY its own
store. With both unset, ``node:app`` is just ``main.app`` with extra A2A + chat routes — fully
backward compatible.

The earpiece is the two-window "chat" layer: each node serves its OWN UI and its earpiece is local
to that node. A static frontend may be dropped into ``backend/static`` later; if present it is
served at ``GET /`` (it does not exist yet, which is fine — the mount is conditional).
"""

from __future__ import annotations

from pathlib import Path

from main import app  # the existing Chiefs app (lifespan + all endpoints) — not modified
from a2a import router as a2a_router
from chat import router as chat_router

# Mount the A2A protocol surface (/.well-known/agent.json, /a2a/connect, /a2a/message,
# /a2a/negotiate, /a2a/transcript/{room_id}) onto the existing app.
app.include_router(a2a_router)

# Mount the real-time earpiece/chat surface (/chat/start, /chat/earpiece, /chat/state/{room_id}).
app.include_router(chat_router)

# Serve a static frontend from backend/static at GET / so a UI can be dropped in later. We register
# the API routers FIRST (above) and the catch-all StaticFiles mount LAST, so explicit API routes
# always win over the static catch-all. The mount is conditional: if backend/static is absent we
# skip it entirely (the directory does not have to exist yet).
_STATIC_DIR = Path(__file__).resolve().parent / "static"
if _STATIC_DIR.is_dir():
    from fastapi.staticfiles import StaticFiles

    # html=True serves index.html at "/" and supports SPA-style asset paths.
    app.mount("/", StaticFiles(directory=str(_STATIC_DIR), html=True), name="static")

# ``app`` is the ASGI application uvicorn serves: ``uvicorn node:app``.
__all__ = ["app"]
