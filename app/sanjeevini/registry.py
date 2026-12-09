"""
Plant & target registries (handoff §2).

Plants are discovered by scanning WORKSPACE/plants/<slug>/manifest.json — adding a
plant is a drop-in, no code change. Targets mirror the repo's dock/targets.py plus
ad-hoc PDB/UniProt entries.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import config
from .repo_bridge import initialize

_PLANTS: dict[str, dict] = {}
_LOADED = False


def reload_plants() -> list[dict]:
    global _LOADED
    _PLANTS.clear()
    for mf in sorted(config.PLANTS_DIR.glob("*/manifest.json")):
        try:
            man = json.loads(mf.read_text())
            man["_dir"] = str(mf.parent)
            pid = man.get("plant_id") or mf.parent.name
            man["plant_id"] = pid
            _PLANTS[pid] = man
        except Exception as e:  # noqa: BLE001
            _PLANTS[mf.parent.name] = {"plant_id": mf.parent.name, "error": str(e)}
    _LOADED = True
    return _list()


def _list() -> list[dict]:
    out = []
    for man in _PLANTS.values():
        seed = man.get("seed_run", {}) or {}
        out.append({
            "plant_id": man["plant_id"],
            "display_name": man.get("display_name", man["plant_id"]),
            "scientific_name": man.get("scientific_name"),
            "seeded": bool(seed.get("enabled")),
            "default_targets": man.get("default_targets", []),
        })
    return out


def list_plants() -> list[dict]:
    if not _LOADED:
        reload_plants()
    return _list()


def get_plant(plant_id: str) -> dict | None:
    if not _LOADED:
        reload_plants()
    return _PLANTS.get(plant_id)


def seed_artifact(plant_id: str, filename: str) -> dict | None:
    man = get_plant(plant_id)
    if not man:
        return None
    p = Path(man["_dir"]) / "seed" / filename
    if p.exists():
        return json.loads(p.read_text())
    return None


def seed_index(plant_id: str) -> dict:
    """Map stage_id -> available seed file(s)."""
    man = get_plant(plant_id)
    if not man:
        return {}
    seed_dir = Path(man["_dir"]) / "seed"
    mapping = {
        1: "stage1_library.json", 2: "stage1_library.json", 4: "stage4_docking.json",
        5: "stage5_rescore.json", 6: "stage6_safety.json", 7: "stage7_hitfind.json",
    }
    out = {}
    for sid, fn in mapping.items():
        if (seed_dir / fn).exists():
            out[sid] = fn
    s8 = sorted(seed_dir.glob("stage8_leadopt_*.json"))
    if s8:
        out[8] = [p.name for p in s8]
    return out


# --------------------------------------------------------------------------- #
# Targets
# --------------------------------------------------------------------------- #
def list_targets() -> list[dict]:
    initialize()
    from pipeline.dock.targets import TARGETS  # type: ignore
    out = []
    for t in TARGETS.values():
        out.append({
            "target_id": t.key, "name": t.name, "uniprot": t.uniprot,
            "pdb_id": t.pdb_id, "chain": t.chain, "box_ligand": t.box_ligand,
            "pocket_method": "co-crystal-ligand",
            "positive_control": {"name": t.box_ligand, "committed_reference_kcal_mol": -8.23
                                 if t.key == "nek2" else None},
            "note": t.note,
        })
    return out


def get_target(target_id: str) -> dict | None:
    for t in list_targets():
        if t["target_id"] == target_id.lower():
            return t
    return None
