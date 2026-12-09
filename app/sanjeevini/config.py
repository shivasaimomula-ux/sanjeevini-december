"""
Runtime configuration for the Sanjeevini application.

Everything the app needs to locate the READ-ONLY Anantham repo checkout and its
own isolated read-write workspace. No value here ever points writes into the repo.
"""
from __future__ import annotations

import os
from pathlib import Path

# --- The read-only Anantham repo (pipeline code + committed reference structures) ---
ANANTHAM_REPO = Path(os.environ.get("ANANTHAM_REPO", "/home/user/phyto")).resolve()
# The pinned commit this app is validated against. The pipeline's artifact schemas,
# the NEK2 structure, and the Dec-9 benchmark were all produced at this commit.
ANANTHAM_COMMIT = os.environ.get("ANANTHAM_COMMIT", "6619852")
ML_SERVICE = ANANTHAM_REPO / "ml-service"

# --- The app's own isolated, read-write workspace (ALL runtime output lands here) ---
WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", "/home/user/sanjeevini/workspace")).resolve()
PLANTS_DIR = WORKSPACE_DIR / "plants"
RUNS_DIR = WORKSPACE_DIR / "runs"
CACHE_DIR = WORKSPACE_DIR / "cache"
STRUCT_DIR = WORKSPACE_DIR / "structures"
TMP_DIR = WORKSPACE_DIR / "tmp"

# --- Docking / compute budget (Hurdle 2 + 3) ---
VINA_BIN = os.environ.get("VINA_BIN", "")  # python bindings used; CLI path optional
MAX_DOCK_WORKERS = int(os.environ.get("MAX_DOCK_WORKERS", "2"))
CPU_PER_LIGAND = int(os.environ.get("CPU_PER_LIGAND", "2"))
PER_LIGAND_TIMEOUT_S = int(os.environ.get("PER_LIGAND_TIMEOUT_S", "900"))
ROTATABLE_BOND_LANE = int(os.environ.get("ROTATABLE_BOND_LANE", "10"))

# --- LOTUS / PubChem (Hurdle 1 + 5) ---
LOTUS_SPARQL_ENDPOINT = os.environ.get("LOTUS_SPARQL_ENDPOINT", "https://query.wikidata.org/sparql")
PUBCHEM_UA = os.environ.get("PUBCHEM_UA", "Anantham/1.0 (open medicinal-plant informatics)")
MIN_OCCURRENCE_REFS = int(os.environ.get("MIN_OCCURRENCE_REFS", "1"))

# HTTPS proxy CA bundle (agent sandbox). requests picks up HTTPS_PROXY from env; we
# only need to point TLS verification at the bundle when it exists.
_CA = Path("/root/.ccr/ca-bundle.crt")
REQUESTS_VERIFY = str(_CA) if _CA.exists() else True

# Default solubility cutoff (tunable per-target knob, Stage 2).
DEFAULT_LOGS_CUTOFF = float(os.environ.get("DEFAULT_LOGS_CUTOFF", "-3.5"))


def ensure_workspace() -> None:
    """Create the workspace tree. Never touches the repo."""
    for d in (PLANTS_DIR, RUNS_DIR, CACHE_DIR / "pubchem", CACHE_DIR / "lotus", STRUCT_DIR, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)
