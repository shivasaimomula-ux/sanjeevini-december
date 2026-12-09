#!/usr/bin/env python
"""
Generate the REAL Brahmi (Bacopa monnieri) -> NEK2 seed artifacts on live compute.

These become the seeded benchmark AND the regression fixtures. Numbers here are
produced by actually running the read-only pipeline, not copied from any document.
Run stage-by-stage so a slow docking stage never blocks the fast library stage:

    python scripts/generate_brahmi_seed.py stage1
    python scripts/generate_brahmi_seed.py stage4567     # dock/rescore/safety/hitfind
    python scripts/generate_brahmi_seed.py stage8
    python scripts/generate_brahmi_seed.py all
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from sanjeevini import config, stages  # noqa: E402

SCI = "Bacopa monnieri"
SEED = config.PLANTS_DIR / "bacopa-monnieri" / "seed"
SEED.mkdir(parents=True, exist_ok=True)


def _save(name: str, obj: dict) -> Path:
    p = SEED / name
    p.write_text(json.dumps(obj, indent=2))
    print(f"  saved {p}  ({p.stat().st_size:,} bytes)")
    return p


def _progress(ev: dict) -> None:
    if ev.get("index", 0) % 10 == 0 or ev.get("index") == ev.get("total"):
        print(f"    resolve {ev['index']}/{ev['total']}  {ev['name'][:40]}")


def stage1() -> dict:
    print("STAGE 1+2 — LOTUS library + ADMET (Bacopa monnieri)")
    t0 = time.time()
    lib = stages.build_library_for_plant(SCI, limit=250, min_refs=1, progress=_progress)
    split = lib["resolution_split"]
    bc = lib["branch_counts"]
    print(f"  input={lib['input_count']} resolved={lib['resolved_count']} "
          f"(wikidata={split.get('by_wikidata',0)} + name={split['by_name']} + "
          f"cid_fallback={split['by_cid_fallback']} unresolved={split['unresolved']})  "
          f"in {time.time()-t0:.0f}s")
    print(f"  branches: {bc}")
    _save("stage1_library.json", lib)
    return lib


def _load_stage1() -> dict:
    return json.loads((SEED / "stage1_library.json").read_text())


def stage4567() -> None:
    lib = _load_stage1()
    actives = stages.pass_actives(lib)
    print(f"STAGE 4/5/6/7 — docking the {len(actives)} ADMET-pass actives into NEK2 "
          f"(triage: {lib['branch_counts']}) ")

    print(" Stage 4 — Vina dock"); t = time.time()
    s4 = stages.stage4_dock("nek2", actives, exhaustiveness=8)
    pc = s4.get("positive_control", {})
    print(f"  control ADP {pc.get('best_affinity_kcal_mol')} kcal/mol; "
          f"top={s4['ranked'][0]['name'] if s4.get('ranked') else '-'} "
          f"{s4['ranked'][0].get('best_affinity_kcal_mol') if s4.get('ranked') else ''}  ({time.time()-t:.0f}s)")
    _save("stage4_docking.json", s4)

    print(" Stage 5 — Vinardo rescore/consensus"); t = time.time()
    s5 = stages.stage5_rescore(actives, target_key="nek2", exhaustiveness=8)
    print(f"  control vina={s5.get('positive_control',{}).get('vina_kcal_mol')} "
          f"vinardo={s5.get('positive_control',{}).get('vinardo_kcal_mol')}  ({time.time()-t:.0f}s)")
    _save("stage5_rescore.json", s5)

    print(" Stage 6 — safety gate (before docking)"); t = time.time()
    s6 = stages.stage6_safety(actives, target_key="nek2", exhaustiveness=8, spike_unsafe=True)
    print(f"  gate={s6.get('gate')}  ({time.time()-t:.0f}s)")
    _save("stage6_safety.json", s6)

    print(" Stage 7 — hit-finding"); t = time.time()
    s7 = stages.stage7_hitfind(actives, target_key="nek2", exhaustiveness=8)
    print(f"  hits={len(s7.get('hits', []))}  ({time.time()-t:.0f}s)")
    _save("stage7_hitfind.json", s7)


def stage8() -> None:
    print("STAGE 8 — delivery lead-opt")
    for active, fname in (("quercetin", "stage8_leadopt_quercetin.json"),
                          ("bacoside A", "stage8_leadopt_bacosideA.json")):
        t = time.time()
        r = stages.stage8_leadopt(active, threshold=60, max_records=60, top=12)
        print(f"  {active}: analogs_considered={r.get('analogs_considered')} "
              f"top={(r.get('ranked_analogs') or [{}])[0].get('name','-')}  ({time.time()-t:.0f}s)")
        _save(fname, r)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    if cmd in ("stage1", "all"):
        stage1()
    if cmd in ("stage4567", "all"):
        stage4567()
    if cmd in ("stage8", "all"):
        stage8()
    print("done.")
