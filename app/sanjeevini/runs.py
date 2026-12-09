"""
Run orchestration — ties the artifact store, plant registry, stage adapters and job
queue together. Seeding a run from a plant's benchmark makes every stage load
instantly with zero compute (the §8.3 "cold open" and "jump-to" acceptance tests).
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

from . import config, registry, stages, store
from .jobs import QUEUE, Job
from .repo_bridge import engine_versions, initialize

initialize()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_run_id(plant_id: str, target_id: str) -> str:
    return f"run_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{plant_id.split('-')[0]}_{target_id}"


def create_run(plant_id: str, target_id: str, *, label: str | None = None,
               seed_from: str | None = None) -> dict:
    run_id = new_run_id(plant_id, target_id)
    st = store.ArtifactStore(run_id)
    st.init_run({
        "run_id": run_id, "plant_id": plant_id, "target_id": target_id,
        "label": label or f"{plant_id} → {target_id}", "created_at": _now(),
        "repo_commit": engine_versions().get("repo_commit"),
    })
    if seed_from == "benchmark":
        _seed_from_benchmark(st, plant_id, target_id)
    return st.load_index()


_SEED_FILES = {
    1: "stage1_library.json", 2: "stage1_library.json", 4: "stage4_docking.json",
    5: "stage5_rescore.json", 6: "stage6_safety.json", 7: "stage7_hitfind.json",
}


def _seed_from_benchmark(st: store.ArtifactStore, plant_id: str, target_id: str) -> None:
    ev = engine_versions()
    man = registry.get_plant(plant_id) or {}
    commit = (man.get("seed_run") or {}).get("repo_commit") or ev.get("repo_commit")
    for sid, fn in _SEED_FILES.items():
        art = registry.seed_artifact(plant_id, fn)
        if art is None:
            continue
        ph = store.params_hash(stage_id=sid, plant_id=plant_id, target_id=target_id,
                               stage_params={"seed": "benchmark"}, upstream_hash=None,
                               engine_versions=ev, repo_commit=commit)
        st.write(sid=sid, phash=ph, artifact=art, meta={
            "artifact_id": store.new_artifact_id(), "run_id": st.run_id,
            "plant_id": plant_id, "target_id": target_id, "stage_id": sid,
            "stage_name": store.STAGE_NAMES[sid], "params_hash": ph,
            "params": {"seed": "benchmark"}, "input_source": "seed",
            "engine_versions": ev, "repo_commit": commit, "status": "ready",
            "created_at": (art.get("generated_at") or _now()), "duration_s": 0.0,
        })
    # stage 8 — one artifact per seeded active
    man = registry.get_plant(plant_id) or {}
    for p in (config.PLANTS_DIR / plant_id / "seed").glob("stage8_leadopt_*.json"):
        art = registry.seed_artifact(plant_id, p.name)
        if art is None:
            continue
        active = (art.get("active") or {}).get("name", p.stem)
        ph = store.params_hash(stage_id=8, plant_id=plant_id, target_id=target_id,
                               stage_params={"seed": "benchmark", "active": active},
                               upstream_hash=None, engine_versions=ev, repo_commit=commit)
        st.write(sid=8, phash=ph, artifact=art, meta={
            "artifact_id": store.new_artifact_id(), "run_id": st.run_id,
            "plant_id": plant_id, "target_id": target_id, "stage_id": 8,
            "stage_name": "leadopt", "params_hash": ph,
            "params": {"seed": "benchmark", "active": active}, "input_source": "seed",
            "engine_versions": ev, "repo_commit": commit, "status": "ready",
            "created_at": _now(), "duration_s": 0.0, "active": active,
        })


def run_index(run_id: str) -> dict | None:
    st = store.ArtifactStore(run_id)
    p = st._index_path()
    if not p.exists():
        return None
    idx = st.load_index()
    ev = engine_versions()
    # annotate per-stage status + staleness
    for sid_str, hist in idx.get("stages", {}).items():
        sid = int(sid_str)
        latest = hist.get("latest")
        if latest:
            stale = st.compute_staleness(sid, latest, engine_versions=ev,
                                         repo_commit=ev.get("repo_commit"))
            hist["status"] = "stale" if stale["stale"] else "ready"
            hist["stale_reason"] = stale["reason"]
    return idx


def list_runs(plant_id: str | None = None, target_id: str | None = None) -> list[dict]:
    out = []
    for p in sorted(config.RUNS_DIR.glob("*/run.json"), reverse=True):
        try:
            idx = __import__("json").loads(p.read_text())
        except Exception:
            continue
        if plant_id and idx.get("plant_id") != plant_id:
            continue
        if target_id and idx.get("target_id") != target_id:
            continue
        out.append({k: idx.get(k) for k in ("run_id", "plant_id", "target_id", "label",
                                            "created_at", "updated_at")})
    return out


def get_stage(run_id: str, stage: int | str, *, params_hash: str | None = None) -> dict | None:
    st = store.ArtifactStore(run_id)
    sid = store.stage_id(stage)
    rec = st.read(sid, params_hash) if params_hash else st.latest(sid)
    if not rec:
        return None
    ev = engine_versions()
    rec["staleness"] = st.compute_staleness(sid, rec["meta"].get("params_hash", ""),
                                            engine_versions=ev, repo_commit=ev.get("repo_commit"))
    return rec


# --------------------------------------------------------------------------- #
# Molecule derivation & inspector (handoff §4.2)
# --------------------------------------------------------------------------- #
def _mol_id(name: str, inchikey: str | None, cid: int | None) -> str:
    if inchikey:
        return inchikey
    if cid:
        return f"cid:{cid}"
    return "slug:" + name.lower().replace(" ", "-")


def _unwrap_screen(art: dict) -> dict:
    """Stage-6 safescreen embeds the full screen under `screen` — unwrap it."""
    return art.get("screen", art) if "screen" in art else art


def molecules(run_id: str) -> list[dict]:
    """All molecules appearing across the run's stages, with a per-stage summary."""
    idx = run_index(run_id) or {}
    st = store.ArtifactStore(run_id)
    mols: dict[str, dict] = {}

    def touch(name, inchikey=None, cid=None):
        mid = _mol_id(name, inchikey, cid)
        m = mols.setdefault(mid, {"molId": mid, "name": name, "inchikey": inchikey,
                                  "cid": cid, "stages": []})
        if inchikey and not m["inchikey"]:
            m["inchikey"] = inchikey
        if cid and not m["cid"]:
            m["cid"] = cid
        return m

    lib = st.latest(1)
    if lib:
        for c in lib["artifact"].get("compounds", []):
            m = touch(c["name"], c.get("inchikey"), c.get("cid"))
            m["stages"].append({"stage": 1, "decision": c.get("decision"),
                                "status": c.get("status")})
            if c.get("descriptors"):
                m["qed"] = c["descriptors"].get("qed")
                m["mw"] = c["descriptors"].get("mw")
    for sid in (4, 7):
        rec = st.latest(sid)
        if not rec:
            continue
        art = rec["artifact"]
        rows = art.get("ranked") or art.get("hits") or []
        for r in rows:
            m = touch(r["name"])
            m["stages"].append({"stage": sid,
                                "affinity": r.get("best_affinity_kcal_mol") or r.get("affinity_kcal_mol")})
    rec5 = st.latest(5)
    if rec5:
        for r in rec5["artifact"].get("ranked", []):
            m = touch(r["name"])
            m["stages"].append({"stage": 5, "vina": r.get("vina_kcal_mol"),
                                "vinardo": r.get("vinardo_kcal_mol"),
                                "consensus_rank": r.get("consensus_rank")})
    rec6 = st.latest(6)
    if rec6:
        art6 = rec6["artifact"]
        for r in art6.get("excluded", []):
            touch(r["name"])["safety"] = {"decision": "EXCLUDED", "alerts": r.get("alerts"),
                                          "reason": r.get("reason")}
        for r in art6.get("flagged", []):
            touch(r["name"])["safety"] = {"decision": "FLAGGED", "alerts": r.get("alerts"),
                                          "reason": r.get("reason")}
    return sorted(mols.values(), key=lambda m: m["name"].lower())


def _slug(name: str) -> str:
    return "slug:" + name.lower().replace(" ", "-")


def molecule_inspector(run_id: str, mol_id: str) -> dict | None:
    st = store.ArtifactStore(run_id)
    out: dict = {"molId": mol_id, "runId": run_id, "lineage": []}
    found = False

    def _is(c):
        return mol_id in (_mol_id(c["name"], c.get("inchikey"), c.get("cid")),
                          _slug(c["name"]), c.get("inchikey"),
                          (f"cid:{c.get('cid')}" if c.get("cid") else None))

    lib = st.latest(1)
    if lib:
        for c in lib["artifact"].get("compounds", []):
            if _is(c):
                found = True
                out.update({
                    "name": c["name"], "inchikey": c.get("inchikey"), "cid": c.get("cid"),
                    "provenance": c.get("provenance"), "resolution_path": c.get("resolution_path"),
                    "refs": c.get("refs"), "status": c.get("status"),
                    "parent_smiles": c.get("parent_smiles"),
                    "protonated_smiles": c.get("protonated_smiles"),
                    "descriptors": c.get("descriptors"), "admet": c.get("admet"),
                    "decision": c.get("decision"),
                })
                out["lineage"].append({"stage": 1, "name": "library", "decision": c.get("decision")})
                break

    def match(rows, key="name"):
        for r in rows:
            if _slug(r[key]) == mol_id or r.get(key) == out.get("name") or \
               _mol_id(r[key], None, None) == mol_id:
                out.setdefault("name", r[key])
                return r
        return None

    rec4 = st.latest(4)
    if rec4:
        r = match((rec4["artifact"].get("ranked") or []))
        pc = rec4["artifact"].get("positive_control", {})
        if r:
            found = True
            out["docking"] = {"vina_best": r.get("best_affinity_kcal_mol"),
                              "modes": r.get("modes_kcal_mol"), "rank": r.get("rank"),
                              "label": r.get("label"),
                              "control": pc.get("best_affinity_kcal_mol"),
                              "control_committed_ref": -8.23,
                              "delta_vs_control": round((r.get("best_affinity_kcal_mol") or 0)
                                                        - (pc.get("best_affinity_kcal_mol") or 0), 2)}
            out["lineage"].append({"stage": 4, "name": "dock",
                                   "value": r.get("best_affinity_kcal_mol"), "rank": r.get("rank")})
    rec5 = st.latest(5)
    if rec5:
        r = match(rec5["artifact"].get("ranked", []))
        if r:
            found = True
            out.setdefault("docking", {})
            out["docking"].update({"vinardo": r.get("vinardo_kcal_mol"),
                                   "rank_vina": r.get("rank_vina"),
                                   "rank_vinardo": r.get("rank_vinardo"),
                                   "consensus_rank": r.get("consensus_rank")})
            out["lineage"].append({"stage": 5, "name": "rescore",
                                   "consensus_rank": r.get("consensus_rank")})
    rec6 = st.latest(6)
    if rec6:
        art6 = rec6["artifact"]
        for sect, dec in (("excluded", "EXCLUDED"), ("flagged", "FLAGGED")):
            r = match(art6.get(sect, []))
            if r:
                found = True
                out["safety"] = {"decision": dec, "alerts": r.get("alerts"), "reason": r.get("reason")}
                out["lineage"].append({"stage": 6, "name": "safety", "decision": dec})
        out.setdefault("safety", {"decision": "PASS", "alerts": []})
    rec7 = st.latest(7)
    if rec7:
        r = match(rec7["artifact"].get("hits", []))
        if r:
            found = True
            out["hit"] = {"affinity": r.get("affinity_kcal_mol"), "rank": r.get("rank"),
                          "admet_decision": r.get("admet_decision")}
            out["lineage"].append({"stage": 7, "name": "hitfind", "rank": r.get("rank")})
    return out if found else None
