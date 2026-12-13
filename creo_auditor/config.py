"""Audit configuration: defaults + optional rules_config.json next to the app/exe."""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

CONFIG_FILENAME = "rules_config.json"

DEFAULT_CONFIG: dict = {
    "pass_score": 70,
    "fail_on_high": True,
    "severity_weights": {"High": 10, "Medium": 5, "Low": 2},
    "thresholds": {
        "max_dims_per_feature": 6,
        "max_parents_per_feature": 4,
        "required_units": "mmKs",
    },
    "blind_check_categories": ["EXTRUDE", "HOLE"],   # CUT features of these types must not be Blind
    "blind_check_protrusions": False,                # also flag Blind protrusions
    "learned_features": [
        "DATUM PLANE", "DATUM AXIS", "DATUM POINT", "COORDINATE SYSTEM", "DATUM CURVE",
        "SKETCH", "EXTRUDE", "REVOLVE", "ROUND", "CHAMFER", "HOLE", "SHELL", "RIB",
        "DRAFT", "PATTERN", "MIRROR", "BLEND", "SWEEP", "BOOLEAN", "USE QUILT",
        "INDEPENDENT GEOMETRY",
    ],
    "default_material_names": ["", "PTC_SYSTEM_MTRL_PROPS", "UNASSIGNED", "NONE"],
    "allowed_datum_names": ["RIGHT", "TOP", "FRONT", "PRT_CSYS_DEF", "ASM_CSYS_DEF",
                            "ASM_RIGHT", "ASM_TOP", "ASM_FRONT"],
    "rules": {},   # rule_id -> {"enabled": bool, "severity": "High|Medium|Low"}
    "creo": {
        "enabled": True,          # convert .prt -> .inf with Creo batch mode when Creo is installed
        "exe_path": "",           # empty = auto-detect parametric.exe
        "chunk_size": 40,         # parts per Creo session
        "timeout_base_s": 120,
        "timeout_per_part_s": 15,
        "stall_timeout_s": 60,    # restart a session whose log stops growing
        "trail_version": 2530,
    },
}


def app_dir() -> Path:
    """Folder of the running exe (frozen) or of the project (source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def config_path() -> Path:
    return app_dir() / CONFIG_FILENAME


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path | None = None) -> tuple[dict, str | None]:
    """Return (config, warning). Missing or broken file -> defaults."""
    path = path or config_path()
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG), None
    try:
        user = json.loads(path.read_text(encoding="utf-8"))
        return _merge(DEFAULT_CONFIG, user), None
    except (OSError, ValueError) as e:
        return copy.deepcopy(DEFAULT_CONFIG), f"Could not read {path.name}: {e}. Using defaults."


def save_config(cfg: dict, path: Path | None = None) -> Path:
    path = path or config_path()
    path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return path


def default_config() -> dict:
    return copy.deepcopy(DEFAULT_CONFIG)
