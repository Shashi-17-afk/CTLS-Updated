"""Strictly offline, thread-safe local alias memory learned from user UI corrections."""

import json
import os
from pathlib import Path
import re
import threading
from typing import Optional

_LOCK = threading.Lock()
_DEFAULT_MEMORY_PATH = Path(__file__).resolve().parents[3] / "data" / "correction_memory.json"
_IGNORED_KEYS = {"CUSTOMER", "UNKNOWN", "UNKNOWNPARTY", "NONE", "NA", "NIL", "UNSPECIFIED"}


def _resolve_memory_path(memory_path: Optional[Path | str] = None) -> Path:
    if memory_path is not None:
        return Path(memory_path)
    env_override = os.environ.get("CTLS_CORRECTION_MEMORY_PATH")
    if env_override:
        return Path(env_override)
    return _DEFAULT_MEMORY_PATH


def _canon_key(raw_text: Optional[str]) -> str:
    if not raw_text:
        return ""
    return re.sub(r"[^A-Z0-9]+", "", str(raw_text).upper())


def _load_unlocked(path: Path) -> dict:
    if not path.exists():
        return {"party_aliases": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("party_aliases"), dict):
            return data
    except Exception:
        pass
    return {"party_aliases": {}}


def lookup_party_alias(
    raw_name: Optional[str],
    memory_path: Optional[Path | str] = None,
) -> Optional[str]:
    """Looks up a locally learned verified party/consignor name for an OCR string."""
    key = _canon_key(raw_name)
    if len(key) < 4 or key in _IGNORED_KEYS:
        return None
    path = _resolve_memory_path(memory_path)
    with _LOCK:
        data = _load_unlocked(path)
        val = data["party_aliases"].get(key)
        return str(val).strip() if val else None


def learn_party_alias(
    raw_name: Optional[str],
    verified_name: Optional[str],
    memory_path: Optional[Path | str] = None,
) -> bool:
    """Stores a verified user correction for future offline OCR runs. Returns True if saved."""
    key = _canon_key(raw_name)
    clean_val = re.sub(r"\s+", " ", str(verified_name or "")).strip()
    if len(key) < 4 or key in _IGNORED_KEYS or len(clean_val) < 3:
        return False
    if _canon_key(clean_val) == key:
        return False
    path = _resolve_memory_path(memory_path)
    with _LOCK:
        data = _load_unlocked(path)
        data["party_aliases"][key] = clean_val
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return True
