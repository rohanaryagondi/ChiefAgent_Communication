"""JSON-backed repository.

Whole-state lives in ``data/state.json`` as ``{collection: {id: record}}`` — small enough for a
demo and trivially inspectable. ``data/seed.json`` is the committed canonical seed; ``/demo/reset``
copies it over the live state. Swap this class for a SQLite-backed one later without touching
callers — everyone goes through the same ``get/list/upsert/model`` surface.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

from models import COLLECTIONS, ChiefsBase

# Data dir is env-driven so each Chief can run as an isolated *node* with its own store
# (``CHIEFS_DATA_DIR=data/morgan``). When the env var is unset this resolves to exactly the
# historical default (``backend/data``), so single-process behavior is unchanged.
_DEFAULT_DATA_DIR = Path(__file__).resolve().parent / "data"
DATA_DIR = Path(os.getenv("CHIEFS_DATA_DIR") or _DEFAULT_DATA_DIR).resolve()
STATE_PATH = DATA_DIR / "state.json"
SEED_PATH = DATA_DIR / "seed.json"


def _empty_state() -> dict[str, dict[str, Any]]:
    return {key: {} for key in COLLECTIONS}


def _to_record(obj: Any) -> dict[str, Any]:
    if isinstance(obj, ChiefsBase):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return obj
    raise TypeError(f"Cannot store object of type {type(obj)!r}")


class Repository:
    def __init__(self, state_path: Path = STATE_PATH, seed_path: Path = SEED_PATH) -> None:
        self.state_path = state_path
        self.seed_path = seed_path
        self._lock = threading.RLock()
        self._state = self._load()

    # -- load / save ------------------------------------------------------------------
    def _load(self) -> dict[str, dict[str, Any]]:
        # Use the instance's own dir (derived from state_path) so a Repository pointed at a
        # node-specific store is fully self-consistent. Defaults to DATA_DIR.
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        source = self.state_path if self.state_path.exists() else self.seed_path
        if source.exists():
            raw = json.loads(source.read_text())
            state = _empty_state()
            for key, records in raw.items():
                state.setdefault(key, {})
                state[key].update(records or {})
            return state
        return _empty_state()

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self._state, indent=2, ensure_ascii=False))

    def reset_from_seed(self) -> None:
        """Reload the canonical seed into live state. Backs the POST /demo/reset endpoint."""
        with self._lock:
            if not self.seed_path.exists():
                raise FileNotFoundError(
                    f"No seed at {self.seed_path}. Run `python seed.py` to build it."
                )
            shutil.copyfile(self.seed_path, self.state_path)
            self._state = self._load()

    def reload(self) -> None:
        with self._lock:
            self._state = self._load()

    # -- reads ------------------------------------------------------------------------
    def _coll(self, collection: str) -> dict[str, Any]:
        if collection not in COLLECTIONS:
            raise KeyError(f"Unknown collection {collection!r}")
        return self._state.setdefault(collection, {})

    def get(self, collection: str, record_id: str) -> Optional[dict[str, Any]]:
        return self._coll(collection).get(record_id)

    def list(self, collection: str, **filters: Any) -> list[dict[str, Any]]:
        records = list(self._coll(collection).values())
        if filters:
            records = [
                r for r in records if all(r.get(k) == v for k, v in filters.items())
            ]
        return records

    def model(self, collection: str, record_id: str) -> Optional[ChiefsBase]:
        raw = self.get(collection, record_id)
        return COLLECTIONS[collection](**raw) if raw is not None else None

    def models(self, collection: str, **filters: Any) -> list[ChiefsBase]:
        model_cls = COLLECTIONS[collection]
        return [model_cls(**r) for r in self.list(collection, **filters)]

    # -- writes -----------------------------------------------------------------------
    def upsert(self, collection: str, obj: Any) -> dict[str, Any]:
        record = _to_record(obj)
        record_id = record.get("id") or record.get("step_id")
        if not record_id:
            raise ValueError(f"Record for {collection!r} has no 'id'")
        with self._lock:
            self._coll(collection)[record_id] = record
            self._save()
        return record

    def upsert_many(self, collection: str, objs: Iterable[Any]) -> None:
        with self._lock:
            coll = self._coll(collection)
            for obj in objs:
                record = _to_record(obj)
                coll[record["id"]] = record
            self._save()

    def delete(self, collection: str, record_id: str) -> None:
        with self._lock:
            self._coll(collection).pop(record_id, None)
            self._save()

    # -- introspection ----------------------------------------------------------------
    def counts(self) -> dict[str, int]:
        return {key: len(self._coll(key)) for key in COLLECTIONS}

    def snapshot(self) -> dict[str, list[str]]:
        """ids per collection — backs GET /demo/state."""
        return {key: list(self._coll(key).keys()) for key in COLLECTIONS}

    def raw_state(self) -> dict[str, dict[str, Any]]:
        return self._state


_repo: Optional[Repository] = None


def get_repo() -> Repository:
    global _repo
    if _repo is None:
        _repo = Repository()
    return _repo
