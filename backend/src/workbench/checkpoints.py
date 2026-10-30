"""Run-scoped, versioned, validated-response checkpoints; never cache test execution."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from typing import Any

CHECKPOINT_VERSION = 1


def checkpoint_key(system: str, user: str, role: str, schema: dict, settings: dict) -> str:
    identity = {"version": CHECKPOINT_VERSION, "system": system, "user": user,
                "role": role, "schema": schema,
                "routing": {key: settings.get(key) for key in ("provider", "model", "fallback_to_ollama", "fallback_model")}}
    return sha256(json.dumps(identity, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_checkpoint(run_dir: Path, key: str) -> dict[str, Any] | None:
    path = run_dir / "checkpoints" / f"{key}.json"
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or value.get("version") != CHECKPOINT_VERSION or value.get("key") != key:
        raise ValueError("Invalid checkpoint identity.")
    return value


def write_checkpoint(run_dir: Path, key: str, response: dict, settings: dict) -> None:
    directory = run_dir / "checkpoints"
    directory.mkdir(exist_ok=True)
    path = directory / f"{key}.json"
    temporary = path.with_suffix(".json.tmp")
    value = {"version": CHECKPOINT_VERSION, "key": key, "response": response,
             "routing": {field: settings.get(field) for field in ("actual_provider", "actual_model", "fallback_used")}}
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)
