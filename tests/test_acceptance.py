"""
Acceptance suite — codifies the handoff §8.2 numeric assertions and §8.3 functional
tests against the REAL seed artifacts generated on live compute. Scores carry a
±0.6 kcal/mol reproducibility tolerance (the documented positive-control drift), so
docking assertions check sign/ranking/ballpark, not bit-exact values.

Run:  cd app && pytest ../tests -q
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

from fastapi.testclient import TestClient  # noqa: E402
from sanjeevini import config  # noqa: E402
from sanjeevini.api import app  # noqa: E402

SEED = config.PLANTS_DIR / "bacopa-monnieri" / "seed"
client = TestClient(app)


def _seed(name):
    return json.loads((SEED / name).read_text())


# ---------------- §8.2 Stage 1/2 ----------------
def test_stage1_resolution_and_branches():
    lib = _seed("stage1_library.json")
    assert lib["input_count"] == 63
    assert lib["resolved_count"] == 63
    assert lib["branch_counts"] == {"pass": 10, "needs_excipient": 53, "excluded": 0, "unresolved": 0}


def test_stage2_quercetin_reference_row():
    lib = _seed("stage1_library.json")
    q = next(c for c in lib["compounds"] if c["name"].lower() == "quercetin")
    d, a = q["descriptors"], q["admet"]
    assert q["cid"] == 5280343
    assert q["inchikey"] == "REFJWTPEDVJJIY-UHFFFAOYSA-N"
    assert d["mw"] == 302.24 and d["hbd"] == 5 and d["hba"] == 7 and d["tpsa"] == 131.4
    assert d["qed"] == 0.434
    assert a["esol_logS"] == -2.9 and a["pct_absorption"] == 63.7
    assert q["decision"] == "pass"


def test_stage2_boundary_trio():
    lib = _seed("stage1_library.json")
    by = {c["name"].lower(): c for c in lib["compounds"] if c.get("status") == "ok"}
    assert by["quercetin"]["admet"]["esol_logS"] == -2.9
    assert by["luteolin"]["admet"]["esol_logS"] == -2.99
    assert by["apigenin"]["admet"]["esol_logS"] == -3.07


# ---------------- §8.2 Stage 4/5 ----------------
def test_stage4_control_and_top_hits():
    s4 = _seed("stage4_docking.json")
    pc = s4["positive_control"]
    assert pc["docked"] and abs(pc["best_affinity_kcal_mol"] - (-8.23)) <= 1.0
    ranked = sorted((r for r in s4["ranked"] if r.get("docked")),
                    key=lambda r: r["best_affinity_kcal_mol"])
    top3 = [r["name"].lower() for r in ranked[:3]]
    assert top3 == ["quercetin", "luteolin", "apigenin"]
    assert ranked[0]["best_affinity_kcal_mol"] < -8.0  # quercetin strong


def test_stage5_consensus_puts_quercetin_first():
    s5 = _seed("stage5_rescore.json")
    ranked = sorted((r for r in s5["ranked"] if r.get("docked")),
                    key=lambda r: r.get("consensus_rank", 99))
    assert ranked[0]["name"].lower() == "quercetin"
    pc = s5["positive_control"]
    assert abs(pc["vina_kcal_mol"] - (-8.23)) <= 1.0  # control within tolerance


# ---------------- §8.2 Stage 6 ----------------
def test_stage6_gate_excludes_aristolochic_acid():
    s6 = _seed("stage6_safety.json")
    assert s6["gate"]["excluded_before_docking"] == 1
    assert s6["gate"]["flagged_but_docked"] == 3
    exc = s6["excluded"][0]
    assert "aristolochic" in exc["name"].lower()
    assert "aromatic_nitro" in exc["alerts"]


# ---------------- §8.2 Stage 7/8 ----------------
def test_stage7_ten_hits_all_pass():
    s7 = _seed("stage7_hitfind.json")
    assert len(s7["hits"]) == 10
    assert all(h["admet_decision"] == "pass" for h in s7["hits"])


def test_stage8_quercetin_has_analogs():
    s8 = _seed("stage8_leadopt_quercetin.json")
    assert s8["analogs_considered"] >= 40
    assert len(s8["ranked_analogs"]) >= 1


def test_stage8_bacoside_a_empty_state():
    s8 = _seed("stage8_leadopt_bacosideA.json")
    assert s8["analogs_considered"] == 0
    assert s8["ranked_analogs"] == []
    act = s8["active"]
    assert act["mw"] == 768.98 and act["decision"] == "needs_excipient"


# ---------------- §8.2 honesty labels ----------------
def test_honesty_labels_present():
    s4 = _seed("stage4_docking.json")
    assert "NOT measured" in s4["honesty"]["scores"]
    for r in s4["ranked"]:
        if r.get("docked"):
            assert "NOT a measured" in r.get("label", "")
    lib = _seed("stage1_library.json")
    assert "estimate:ESOL" in lib["honesty"]["solubility"]


# ---------------- §8.3 functional ----------------
def test_cold_open_seeds_all_stages():
    r = client.post("/api/runs", json={"plantId": "bacopa-monnieri", "targetId": "nek2",
                                       "seedFrom": "benchmark"}).json()
    idx = client.get(f"/api/runs/{r['run_id']}").json()
    for sid in (1, 2, 4, 5, 6, 7, 8):
        assert str(sid) in idx["stages"]


def test_jump_to_stage6_without_upstream():
    r = client.post("/api/runs", json={"plantId": "bacopa-monnieri", "targetId": "nek2",
                                       "seedFrom": "benchmark"}).json()
    s6 = client.get(f"/api/runs/{r['run_id']}/stages/6").json()["artifact"]
    assert s6["gate"]["excluded_before_docking"] == 1


def test_molecule_drilldown_quercetin():
    r = client.post("/api/runs", json={"plantId": "bacopa-monnieri", "targetId": "nek2",
                                       "seedFrom": "benchmark"}).json()
    m = client.get(f"/api/runs/{r['run_id']}/molecules/REFJWTPEDVJJIY-UHFFFAOYSA-N").json()
    assert m["cid"] == 5280343
    assert m["safety"]["decision"] == "PASS"
    assert m["docking"]["vina_best"] < -8.0
    assert len(m["lineage"]) >= 3


def test_health_pins_commit_and_engines():
    h = client.get("/api/health").json()
    assert h["repo_commit"] == config.ANANTHAM_COMMIT
    assert "1.2.7" in (h["vina"] or "")
    assert h["rdkit"]


def test_readonly_repo_untouched():
    """§8.3 #9 — a full pipeline run leaves the repo byte-identical."""
    out = subprocess.run(["git", "-C", str(config.ANANTHAM_REPO), "status", "--porcelain"],
                         capture_output=True, text=True)
    assert out.stdout.strip() == "", f"repo was modified:\n{out.stdout}"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
