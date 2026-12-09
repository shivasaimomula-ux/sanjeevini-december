"""
FastAPI surface (handoff §5). JSON everywhere; long work returns 202 + jobId.
Score-bearing payloads carry a `label` and `measurement_class: "estimate"`.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from . import config, registry, runs, stages, store
from .jobs import QUEUE, Job
from .repo_bridge import engine_versions, initialize

HEALTH = initialize()
app = FastAPI(title="Sanjeevini — Anantham discovery pipeline", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

HONESTY_FOOTER = (
    "All binding scores are predicted ranking estimates from AutoDock Vina 1.2.7 / "
    "Vinardo — not measured Kd/IC50 and not clinical efficacy. ADMET values are model "
    "estimates from published equations and rule sets, not trained models. "
    "Reproducibility caveat ±~0.6 kcal/mol vs the NEK2 ADP positive control."
)


# --------------------------------------------------------------------------- #
@app.get("/api/health")
def health():
    ev = engine_versions()
    free_gb = None
    try:
        import shutil
        free_gb = round(shutil.disk_usage(config.WORKSPACE_DIR).free / 1e9, 1)
    except Exception:
        pass
    return {
        "ok": HEALTH.get("repo_commit_ok", False),
        "repo_commit": HEALTH.get("repo_commit"),
        "repo_commit_expected": config.ANANTHAM_COMMIT,
        "repo_readonly": HEALTH.get("repo_readonly"),
        "engine_versions": ev,
        "vina": ev.get("vina"),
        "rdkit": ev.get("rdkit"),
        "openbabel": ev.get("openbabel"),
        "workspace_free_gb": free_gb,
        "queue_depth": sum(1 for j in QUEUE.jobs.values() if j.status in ("queued", "running")),
        "honesty": HONESTY_FOOTER,
    }


# --- Plants & targets ---
@app.get("/api/plants")
def plants():
    return registry.list_plants()


@app.get("/api/plants/{plant_id}")
def plant(plant_id: str):
    man = registry.get_plant(plant_id)
    if not man:
        raise HTTPException(404, f"unknown plant '{plant_id}'")
    return {**{k: v for k, v in man.items() if not k.startswith("_")},
            "seed_index": registry.seed_index(plant_id)}


@app.post("/api/plants/reload")
def plants_reload():
    return {"plants": registry.reload_plants()}


@app.get("/api/targets")
def targets():
    return registry.list_targets()


@app.get("/api/targets/{target_id}")
def target(target_id: str):
    t = registry.get_target(target_id)
    if not t:
        raise HTTPException(404, f"unknown target '{target_id}'")
    return t


# --- Runs & stages ---
@app.post("/api/runs")
async def create_run(req: Request):
    body = await req.json()
    pid, tid = body.get("plantId"), body.get("targetId")
    if not pid or not tid:
        raise HTTPException(400, "plantId and targetId required")
    return runs.create_run(pid, tid, label=body.get("label"), seed_from=body.get("seedFrom"))


@app.get("/api/runs")
def list_runs(plant: str | None = None, target: str | None = None):
    return runs.list_runs(plant, target)


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    idx = runs.run_index(run_id)
    if not idx:
        raise HTTPException(404, f"unknown run '{run_id}'")
    return idx


@app.get("/api/runs/{run_id}/stages/{stage}")
def get_stage(run_id: str, stage: str, paramsHash: str | None = None, artifactId: str | None = None):
    rec = runs.get_stage(run_id, stage, params_hash=paramsHash)
    if not rec:
        raise HTTPException(404, "no artifact for that stage (run it, or seed the run)")
    return rec


@app.get("/api/runs/{run_id}/stages/{stage}/versions")
def stage_versions(run_id: str, stage: str):
    st = store.ArtifactStore(run_id)
    return {"versions": st.versions(store.stage_id(stage))}


@app.post("/api/runs/{run_id}/stages/{stage}/run")
async def run_stage(run_id: str, stage: str, req: Request):
    body = await req.json()
    sid = store.stage_id(stage)
    params = body.get("params", {})
    job = _submit_stage_job(run_id, sid, params, body)
    return JSONResponse(status_code=202, content={"jobId": job.id, "stageId": sid})


@app.get("/api/runs/{run_id}/stages/{stage}/export")
def export_stage(run_id: str, stage: str, format: str = "json"):
    rec = runs.get_stage(run_id, stage)
    if not rec:
        raise HTTPException(404, "no artifact")
    if format == "csv":
        return JSONResponse({"note": "CSV export available in the UI table view",
                             "honesty": HONESTY_FOOTER})
    return {"artifact": rec["artifact"], "honesty": HONESTY_FOOTER}


# --- Molecules ---
@app.get("/api/runs/{run_id}/molecules")
def run_molecules(run_id: str):
    return {"molecules": runs.molecules(run_id)}


@app.get("/api/runs/{run_id}/molecules/{mol_id:path}")
def molecule(run_id: str, mol_id: str):
    m = runs.molecule_inspector(run_id, mol_id)
    if not m:
        raise HTTPException(404, f"molecule '{mol_id}' not found in run")
    return m


# --- Jobs ---
@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    j = QUEUE.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")
    return j.to_dict()


@app.post("/api/jobs/{job_id}/cancel")
def job_cancel(job_id: str):
    return {"cancelled": QUEUE.cancel(job_id)}


@app.get("/api/jobs/{job_id}/events")
def job_events(job_id: str):
    j = QUEUE.get(job_id)
    if not j:
        raise HTTPException(404, "unknown job")

    def gen():
        i = 0
        while True:
            evs = j.events[i:]
            for ev in evs:
                yield f"data: {json.dumps(ev)}\n\n"
            i += len(evs)
            if j.status in ("done", "error", "cancelled"):
                yield f"data: {json.dumps({'phase':'final','status':j.status})}\n\n"
                return
            time.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream")


# --- static single-page UI ---
_WEB = Path(__file__).resolve().parents[1] / "web"


@app.get("/")
def ui():
    idx = _WEB / "index.html"
    if idx.exists():
        return FileResponse(idx)
    raise HTTPException(404, "UI not built")


# --------------------------------------------------------------------------- #
def _submit_stage_job(run_id: str, sid: int, params: dict, body: dict) -> Job:
    st = store.ArtifactStore(run_id)
    idx = st.load_index()
    plant_id, target_id = idx.get("plant_id"), idx.get("target_id")
    ev = engine_versions()

    def work(job: Job) -> dict:
        t0 = time.time()
        lib_rec = st.latest(1)
        if sid in (1, 2):
            man = registry.get_plant(plant_id)
            sci = man.get("scientific_name")
            art = stages.build_library_for_plant(
                sci, min_refs=params.get("min_refs"),
                progress=lambda e: job.emit(e))
            upstream = None
        else:
            if not lib_rec:
                raise RuntimeError("Stage 1 library required first (seed the run or run Stage 1)")
            lib = lib_rec["artifact"]
            actives = (stages.pass_actives(lib) if params.get("dock_scope", "admet_pass") == "admet_pass"
                       else stages.actives_by_decision(lib, {"pass", "needs_excipient"}))
            job.emit({"phase": "dock", "message": f"{len(actives)} actives", "ligand_total": len(actives)})
            exh = int(params.get("exhaustiveness", 8))
            if sid == 4:
                art = stages.stage4_dock(target_id, actives, exhaustiveness=exh)
            elif sid == 5:
                art = stages.stage5_rescore(actives, target_key=target_id, exhaustiveness=exh)
            elif sid == 6:
                art = stages.stage6_safety(actives, target_key=target_id, exhaustiveness=exh,
                                           spike_unsafe=params.get("spike_unsafe", False))
            elif sid == 7:
                art = stages.stage7_hitfind(actives, target_key=target_id, exhaustiveness=exh)
            elif sid == 8:
                art = stages.stage8_leadopt(params.get("active", "quercetin"),
                                            threshold=int(params.get("threshold", 60)),
                                            max_records=int(params.get("max_records", 60)),
                                            top=int(params.get("top", 12)))
            else:
                raise RuntimeError(f"stage {sid} not runnable")
            upstream = lib_rec["meta"].get("params_hash")

        ph = store.params_hash(stage_id=sid, plant_id=plant_id, target_id=target_id,
                               stage_params=params, upstream_hash=upstream,
                               engine_versions=ev, repo_commit=ev.get("repo_commit"))
        meta = {"artifact_id": store.new_artifact_id(), "run_id": run_id, "plant_id": plant_id,
                "target_id": target_id, "stage_id": sid, "stage_name": store.STAGE_NAMES.get(sid),
                "params_hash": ph, "params": params, "input_source": "fresh",
                "upstream_stage_id": 1 if sid not in (1, 2) else None,
                "upstream_params_hash": upstream, "engine_versions": ev,
                "repo_commit": ev.get("repo_commit"), "status": "ready",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "duration_s": round(time.time() - t0, 1)}
        st.write(sid=sid, phash=ph, artifact=art, meta=meta)
        return {"stageId": sid, "paramsHash": ph, "artifactId": meta["artifact_id"]}

    return QUEUE.submit(f"stage{sid}", work, {"runId": run_id, "stageId": sid, "params": params})
