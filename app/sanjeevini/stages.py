"""
Stage adapters — thin wrappers over the READ-ONLY `ml-service/pipeline` modules.

Each adapter imports the pipeline in-process, runs it, and returns the canonical
artifact with its `honesty` block preserved verbatim. The two pieces of real
orchestration that live here (not in the repo) are:
  * Stage 1 LOTUS pull + PubChem CID fallback (Hurdle 1), and
  * the gate-before-dock sequencing / ADMET triage (Hurdle 3),
exactly as the handoff specifies. Nothing here writes into the repo.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests

from . import config, lotus
from .repo_bridge import initialize

initialize()  # wire sys.path + safety rails before importing pipeline.*

from pipeline.library import build_library            # type: ignore  noqa: E402
from pipeline.resolve import _pubchem_smiles           # type: ignore  noqa: E402

_PUBCHEM = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
_UA = {"User-Agent": config.PUBCHEM_UA}


# --------------------------------------------------------------------------- #
# Stage 1 — compound library + CID fallback
# --------------------------------------------------------------------------- #
def _pubchem_smiles_by_cid(cid: int) -> str | None:
    """Hurdle 1 fix: back-fill SMILES from a LOTUS-carried PubChem CID."""
    cache = config.CACHE_DIR / "pubchem" / f"cid_{cid}.json"
    if cache.exists():
        try:
            return json.loads(cache.read_text()).get("smiles")
        except Exception:
            pass
    for prop in ("IsomericSMILES", "CanonicalSMILES", "SMILES"):
        url = f"{_PUBCHEM}/compound/cid/{cid}/property/{prop}/JSON"
        for attempt in range(4):
            try:
                r = requests.get(url, headers=_UA, timeout=25, verify=config.REQUESTS_VERIFY)
                if r.status_code == 200:
                    props = r.json().get("PropertyTable", {}).get("Properties", [])
                    if props and props[0].get(prop):
                        s = props[0][prop]
                        cache.write_text(json.dumps({"smiles": s, "prop": prop}))
                        return s
                    break
                if r.status_code == 503:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                break
            except Exception:
                time.sleep(0.5 * (attempt + 1))
        time.sleep(0.2)
    return None


def build_library_for_plant(scientific: str, *, limit: int = 250,
                            min_refs: int | None = None,
                            progress=None) -> dict:
    """Stage 1 + 2: LOTUS occurrences -> name resolution -> CID fallback ->
    build_library (RDKit descriptors + ADMET branch). Returns the §3.1 artifact
    enriched with per-compound `resolution_path` and `refs`, and honest unresolved
    records (never silently dropped)."""
    occ = lotus.occurrences(scientific, limit=limit, min_refs=min_refs)
    total = len(occ)
    resolved_actives: list[dict] = []
    track: dict[str, dict] = {}          # name -> {resolution_path, refs, cid, inchikey}
    unresolved: list[dict] = []

    for i, c in enumerate(occ):
        if progress:
            progress({"phase": "resolve", "index": i + 1, "total": total, "name": c.name})
        path = None
        cid = c.cid
        smiles = None
        if c.smiles:
            # structure carried by Wikidata/LOTUS itself — no external call needed
            smiles, path = c.smiles, "wikidata"
        elif c.cid:
            smiles = _pubchem_smiles_by_cid(c.cid)
            if smiles:
                path = "cid_fallback"
        if not smiles:
            s2, cid_by_name = _pubchem_smiles(c.name)
            if s2:
                smiles, path, cid = s2, "name", (cid_by_name or c.cid)
        if smiles:
            resolved_actives.append({"name": c.name, "smiles": smiles})
            track[c.name] = {"resolution_path": path, "refs": c.refs,
                             "cid": cid, "inchikey": c.inchikey}
        else:
            unresolved.append({"name": c.name, "provenance": "unresolved", "status": "unresolved",
                               "reason": "no structure found (name lookup + CID fallback failed)",
                               "resolution_path": "unresolved", "refs": c.refs,
                               "cid": c.cid, "inchikey": c.inchikey})
        if path in ("cid_fallback", "name"):
            time.sleep(0.2)  # gentle only when we actually hit PubChem

    lib = build_library(resolved_actives)

    # annotate provenance truthfully (we resolved via PubChem, by name or CID)
    for comp in lib["compounds"]:
        meta = track.get(comp["name"], {})
        comp["resolution_path"] = meta.get("resolution_path")
        comp["refs"] = meta.get("refs")
        comp["provenance"] = "pubchem"
        if comp.get("cid") is None:
            comp["cid"] = meta.get("cid")
        if not comp.get("inchikey") and meta.get("inchikey"):
            comp["inchikey"] = meta["inchikey"]

    # fold the unresolved records back in — visible, never dropped (Hurdle 1.6)
    lib["compounds"].extend(unresolved)
    lib["input_count"] = total
    lib["branch_counts"]["unresolved"] = len(unresolved)
    def _count(p):
        return sum(1 for m in track.values() if m["resolution_path"] == p)
    lib["resolution_split"] = {"by_wikidata": _count("wikidata"), "by_name": _count("name"),
                               "by_cid_fallback": _count("cid_fallback"),
                               "unresolved": len(unresolved), "total": total}
    lib["source"] = {"db": "LOTUS via Wikidata", "taxon": scientific,
                     "ranked_by": "distinct reference count"}
    return lib


# --------------------------------------------------------------------------- #
# Downstream stages — direct in-process pipeline calls (triage-aware)
# --------------------------------------------------------------------------- #
def pass_actives(library: dict) -> list[dict]:
    """The ADMET-pass subset — the triage that keeps docking to ~10, not 63 (Hurdle 3)."""
    return [{"name": c["name"], "smiles": c["protonated_smiles"]}
            for c in library["compounds"]
            if c.get("status") == "ok" and c.get("decision") == "pass"]


def actives_by_decision(library: dict, decisions: set[str]) -> list[dict]:
    return [{"name": c["name"], "smiles": c["protonated_smiles"]}
            for c in library["compounds"]
            if c.get("status") == "ok" and c.get("decision") in decisions]


def stage4_dock(target_key: str, actives: list[dict], exhaustiveness: int = 8) -> dict:
    from pipeline.dock.screen import run_screen  # type: ignore
    return run_screen(target_key, actives, exhaustiveness=exhaustiveness)


def stage5_rescore(actives: list[dict], *, target_key: str = "nek2", exhaustiveness: int = 8) -> dict:
    from pipeline.dock.rescore_screen import run_rescore  # type: ignore
    return run_rescore(actives, exhaustiveness=exhaustiveness, target_key=target_key)


# aristolochic acid I (PubChem CID 2236) with an explicit structure, so the gate
# self-test never depends on a live PubChem name lookup. Carries the aromatic_nitro alert.
UNSAFE_SPIKE_SMILES = "COC1=CC=CC2=C3C(=C(C=C21)[N+](=O)[O-])C(=CC4=C3OCO4)C(=O)O"


def stage6_safety(actives: list[dict], *, target_key: str = "nek2", exhaustiveness: int = 8,
                  spike_unsafe: bool = False) -> dict:
    from pipeline.dock.safescreen import run_safe_screen  # type: ignore
    acts = list(actives)
    if spike_unsafe:
        # gate self-test: inject a known genotoxin and assert it is excluded (Hurdle 5)
        acts = acts + [{"name": "aristolochic acid", "smiles": UNSAFE_SPIKE_SMILES}]
    return run_safe_screen(acts, target_key=target_key, exhaustiveness=exhaustiveness)


def stage7_hitfind(actives: list[dict], *, target_key: str = "nek2", exhaustiveness: int = 8) -> dict:
    from pipeline.dock.hitfind import run_hitfind  # type: ignore
    return run_hitfind(actives, exhaustiveness=exhaustiveness, target_key=target_key)


def stage8_leadopt(active: str, *, smiles: str | None = None, threshold: int = 60,
                   max_records: int = 60, top: int = 12) -> dict:
    """Delivery lead-opt. If `smiles` is given (e.g. carried from the Stage-1 library),
    the active is resolved from structure and analog search runs via ChEMBL — so the
    stage works even when PubChem name resolution is unavailable. Analog provenance is
    reported truthfully in the artifact."""
    from pipeline.leadopt import optimize_delivery  # type: ignore
    if smiles:
        res = optimize_delivery(smiles, threshold=threshold, max_records=max_records, top=top)
        if isinstance(res, dict) and res.get("active"):
            res["active"]["name"] = active            # restore the human name
            res["active"]["seeded_from"] = "stage1-library-smiles"
        res.setdefault("honesty", {})["analog_source"] = "ChEMBL similarity (PubChem merge skipped)"
        return res
    return optimize_delivery(active, threshold=threshold, max_records=max_records, top=top)
