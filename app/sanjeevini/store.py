"""
Content-addressed artifact store (handoff §4.1).

Every stage output is persisted as a versioned artifact keyed by
(plant_id, target_id, stage_id, params_hash). Siblings: the artifact itself,
a meta.json with provenance + staleness, and logs. Nothing is ever auto-deleted —
provenance is the product. All paths are under WORKSPACE_DIR; the repo is untouched.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import config

STAGE_NAMES = {
    1: "library", 2: "admet", 3: "prepare", 4: "dock",
    5: "rescore", 6: "safety", 7: "hitfind", 8: "leadopt",
}
STAGE_IDS = {v: k for k, v in STAGE_NAMES.items()}


def stage_id(x) -> int:
    if isinstance(x, int):
        return x
    if str(x).isdigit():
        return int(x)
    return STAGE_IDS[str(x).lower()]


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def hash_obj(obj) -> str:
    return hashlib.sha256(_canonical(obj).encode()).hexdigest()


def params_hash(*, stage_id: int, plant_id: str, target_id: str | None,
                stage_params: dict, upstream_hash: str | None,
                engine_versions: dict, repo_commit: str | None) -> str:
    return hash_obj({
        "stage_id": stage_id, "plant_id": plant_id, "target_id": target_id,
        "stage_params": stage_params, "upstream_artifact_hash": upstream_hash,
        "engine_versions": engine_versions, "repo_commit": repo_commit,
    })[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ArtifactStore:
    def __init__(self, run_id: str):
        self.run_id = run_id
        self.root = config.RUNS_DIR / run_id

    def stage_dir(self, sid: int, phash: str) -> Path:
        return self.root / "stages" / str(sid) / phash

    def write(self, *, sid: int, phash: str, artifact: dict, meta: dict) -> dict:
        d = self.stage_dir(sid, phash)
        d.mkdir(parents=True, exist_ok=True)
        (d / "artifact.json").write_text(json.dumps(artifact, indent=2))
        meta = {**meta, "artifact_hash": hash_obj(artifact), "written_at": _now()}
        (d / "meta.json").write_text(json.dumps(meta, indent=2))
        self._index(sid, phash, meta)
        return meta

    def _index_path(self) -> Path:
        return self.root / "run.json"

    def _index(self, sid: int, phash: str, meta: dict) -> None:
        idx = self.load_index()
        stages = idx.setdefault("stages", {})
        hist = stages.setdefault(str(sid), {"name": STAGE_NAMES.get(sid), "versions": []})
        hist["versions"] = [v for v in hist["versions"] if v["params_hash"] != phash]
        hist["versions"].append({
            "params_hash": phash, "artifact_id": meta.get("artifact_id"),
            "created_at": meta.get("created_at"), "written_at": meta.get("written_at"),
            "input_source": meta.get("input_source"), "duration_s": meta.get("duration_s"),
            "upstream_params_hash": meta.get("upstream_params_hash"),
        })
        hist["latest"] = phash
        idx["updated_at"] = _now()
        self._index_path().write_text(json.dumps(idx, indent=2))

    def load_index(self) -> dict:
        p = self._index_path()
        if p.exists():
            return json.loads(p.read_text())
        return {"run_id": self.run_id, "created_at": _now(), "stages": {}}

    def init_run(self, meta: dict) -> dict:
        self.root.mkdir(parents=True, exist_ok=True)
        idx = self.load_index()
        idx.update(meta)
        idx.setdefault("created_at", _now())
        self._index_path().write_text(json.dumps(idx, indent=2))
        return idx

    def latest(self, sid: int) -> dict | None:
        idx = self.load_index()
        hist = idx.get("stages", {}).get(str(sid))
        if not hist or not hist.get("latest"):
            return None
        return self.read(sid, hist["latest"])

    def read(self, sid: int, phash: str) -> dict | None:
        d = self.stage_dir(sid, phash)
        af, mf = d / "artifact.json", d / "meta.json"
        if not af.exists():
            return None
        meta = json.loads(mf.read_text()) if mf.exists() else {}
        return {"artifact": json.loads(af.read_text()), "meta": meta}

    def versions(self, sid: int) -> list[dict]:
        idx = self.load_index()
        return idx.get("stages", {}).get(str(sid), {}).get("versions", [])

    def compute_staleness(self, sid: int, phash: str, *, engine_versions: dict,
                          repo_commit: str | None) -> dict:
        """An artifact is stale when its upstream is no longer newest, or when the
        engine/repo it was produced with differs from the live environment."""
        rec = self.read(sid, phash)
        if not rec:
            return {"stale": False, "reason": None}
        meta = rec["meta"]
        reasons = []
        up_sid = meta.get("upstream_stage_id")
        up_ph = meta.get("upstream_params_hash")
        if up_sid is not None and up_ph is not None:
            idx = self.load_index()
            cur = idx.get("stages", {}).get(str(up_sid), {}).get("latest")
            if cur and cur != up_ph:
                reasons.append(f"Stage {up_sid} re-ran since this artifact was produced")
        if meta.get("engine_versions") and meta["engine_versions"] != engine_versions:
            reasons.append("engine versions changed")
        if meta.get("repo_commit") and repo_commit and meta["repo_commit"] != repo_commit:
            reasons.append(f"repo commit changed ({meta['repo_commit']} → {repo_commit})")
        return {"stale": bool(reasons), "reason": "; ".join(reasons) or None}


def new_artifact_id() -> str:
    import secrets
    return "a_" + secrets.token_hex(8)
