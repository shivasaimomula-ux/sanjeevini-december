"""
Read-only bridge to the Anantham pipeline (Hurdle 6 — structural enforcement).

Importing this module:
  1. redirects Python's bytecode cache out of the repo tree (PYTHONPYCACHEPREFIX),
  2. puts `$ANANTHAM_REPO/ml-service` on sys.path so `pipeline.*` imports resolve,
  3. refuses to proceed unless the repo is at the pinned commit,
  4. proves the repo really is read-only with a write-probe,

all BEFORE a single pipeline symbol is imported. Nothing here writes into the repo.
"""
from __future__ import annotations

import os
import subprocess
import sys
import warnings
from pathlib import Path

from . import config

_READY = False
_HEALTH: dict = {}


class RepoSafetyError(RuntimeError):
    pass


def _git_short_head(repo: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        return out.stdout.strip() or None
    except Exception:
        return None


def _write_probe_fails_closed(repo: Path) -> bool:
    """Return True when the repo rejects writes (good). We attempt to create a probe
    file and, if it *succeeds*, we delete it and report the mount is writable (bad)."""
    probe = repo / ".anantham_write_probe"
    try:
        probe.write_text("probe")
    except Exception:
        return True  # write refused — the desired state
    # Write succeeded: this checkout is NOT read-only. Clean up our own probe.
    try:
        probe.unlink()
    except Exception:
        pass
    return False


def initialize(*, require_readonly_mount: bool = False) -> dict:
    """Idempotently wire up and verify the read-only repo bridge.

    `require_readonly_mount=True` (production, repo mounted :ro) makes a writable repo
    a hard boot failure. In a dev checkout the repo is writable, so we default to a
    loud warning instead and rely on the never-write discipline in the stage adapters.
    """
    global _READY, _HEALTH
    if _READY:
        return _HEALTH

    config.ensure_workspace()

    # (1) keep __pycache__ out of the read-only tree
    os.environ.setdefault("PYTHONPYCACHEPREFIX", str(config.TMP_DIR / ".pycache"))
    sys.pycache_prefix = os.environ["PYTHONPYCACHEPREFIX"]

    # (2) make pipeline importable
    ml = str(config.ML_SERVICE)
    if ml not in sys.path:
        sys.path.insert(0, ml)

    # (3) commit assertion
    head = _git_short_head(config.ANANTHAM_REPO)
    commit_ok = head is not None and head.startswith(config.ANANTHAM_COMMIT[: len(head)]) or head == config.ANANTHAM_COMMIT
    commit_ok = (head == config.ANANTHAM_COMMIT) if head else False
    if not commit_ok:
        raise RepoSafetyError(
            f"Anantham repo at {config.ANANTHAM_REPO} is at commit {head!r}, "
            f"expected {config.ANANTHAM_COMMIT!r}. Refusing to boot — the pipeline "
            f"code and reference data must match the pinned benchmark commit."
        )

    # (4) write-probe
    readonly = _write_probe_fails_closed(config.ANANTHAM_REPO)
    if not readonly:
        msg = (
            f"Repo mount at {config.ANANTHAM_REPO} is WRITABLE. In production it must be "
            f"mounted read-only (-v ...:ro). "
        )
        if require_readonly_mount:
            raise RepoSafetyError(msg + "Refusing to boot.")
        warnings.warn(msg + "Dev mode: continuing; stage adapters never write to the repo.")

    # (7) silence the repo's cosmetic RDKit MorganGenerator deprecation noise
    warnings.filterwarnings("ignore", message=".*MorganGenerator.*")
    warnings.filterwarnings("ignore", message=".*already registered; second conversion.*")

    _HEALTH = {
        "repo_path": str(config.ANANTHAM_REPO),
        "repo_commit": head,
        "repo_commit_expected": config.ANANTHAM_COMMIT,
        "repo_commit_ok": commit_ok,
        "repo_readonly": readonly,
        "pycache_prefix": os.environ["PYTHONPYCACHEPREFIX"],
        "workspace_dir": str(config.WORKSPACE_DIR),
    }
    _READY = True
    return _HEALTH


def engine_versions() -> dict:
    """Versions pinned into every artifact's provenance (staleness depends on these)."""
    initialize()
    v = {"repo_commit": _HEALTH.get("repo_commit")}
    try:
        from pipeline.dock.vina_dock import VINA_VERSION  # type: ignore
        v["vina"] = VINA_VERSION
    except Exception:
        v["vina"] = None
    try:
        import rdkit  # type: ignore
        v["rdkit"] = rdkit.__version__
    except Exception:
        v["rdkit"] = None
    try:
        from openbabel import openbabel as ob  # type: ignore
        v["openbabel"] = ob.OBReleaseVersion()
    except Exception:
        v["openbabel"] = None
    return v
