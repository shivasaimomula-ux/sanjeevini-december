# Sanjeevini — Anantham discovery-pipeline web application

A plant-library-driven, stage-addressable web application that wraps the Anantham
cheminformatics pipeline (`ml-service/pipeline` in `shivasaimomula-ux/anantham`
@ **6619852**) as a **read-only dependency**, and ships with **Brahmi (*Bacopa
monnieri*) → NEK2** pre-seeded from a real, live-compute benchmark run.

Every binding score is labelled a **ranking estimate** — a predicted AutoDock Vina /
Vinardo score, never a measured Kd/IC50 and never a clinical-efficacy claim.

---

## What this is

- **Read-only repo contract (Hurdle 6).** On boot the app puts `$ANANTHAM_REPO/ml-service`
  on `sys.path`, asserts `git -C $ANANTHAM_REPO rev-parse --short HEAD == 6619852`,
  write-probes the mount, and redirects `PYTHONPYCACHEPREFIX` out of the repo tree.
  All output goes to `$WORKSPACE_DIR`. A full pipeline run leaves the repo
  byte-identical (`git status --porcelain` stays empty — asserted in the test suite).
- **Eight pipeline stages**, each a thin in-process wrapper over the repo module, with
  the `honesty` block propagated verbatim: 1 library · 2 ADMET · 3 prepare · 4 dock ·
  5 rescore · 6 safety · 7 hitfind · 8 lead-opt.
- **Direct stage access (Jump-To)** and **per-molecule drill-down** with a lineage
  across every stage a molecule appears in — the two headline capabilities.
- **Content-addressed artifact store** (`params_hash`, provenance chain, staleness),
  a bounded background **job queue** with SSE progress, and a plant registry where
  adding a plant is a drop-in `manifest.json` (no code change).

## The seeded benchmark is REAL (generated here, not transcribed)

`scripts/generate_brahmi_seed.py` ran the actual read-only pipeline on live compute.
Verified against the Dec-2026 reference run:

| Stage | Result | Reference | Match |
|---|---|---|---|
| 1 Library | 63 / 63 resolved | 63 / 63 | ✅ |
| 2 ADMET | pass 10 · needs-excipient 53 · excluded 0 | same | ✅ |
| 2 Quercetin | MW 302.24, logP 1.99, TPSA 131.4, QED 0.434, ESOL −2.9, %ABS 63.7 | identical | ✅ |
| 4 Dock | quercetin **−8.69**, control ADP **−8.23** | −8.7 / −8.23 | ✅ |
| 5 Rescore | control Vina **−7.88** / Vinardo **−4.63** | −7.66 / −4.38 | ✅ (within ±0.6) |
| 6 Safety | input 11 · **excluded 1** (aristolochic acid, aromatic_nitro) · flagged 3 | same | ✅ |
| 7 Hits | 10 hits, all pass | same | ✅ |
| 8 Lead-opt | quercetin → 53 analogs, top **GALANGIN**; bacoside A → **0 analogs** | same | ✅ |

**Two honest deltas from the reference, by design:**
1. **Resolution path.** The reference resolved 41 by PubChem name + 22 by CID fallback.
   This run resolves all 63 directly from **Wikidata-carried SMILES (P2017/P233)** —
   the same LOTUS ecosystem, faster and gentler on PubChem. The per-compound
   `resolution_path` is recorded truthfully (`wikidata` / `cid_fallback` / `name`).
2. **Positive-control drift.** The fresh ADP re-dock lands ~0.3–0.6 kcal/mol off the
   committed −8.23 — the expected reproducibility caveat. All scores are ranking
   estimates, usable for triage/ranking only.

## Run it

### Local (dev), against a checkout of the repo @ 6619852
```bash
cd app
ANANTHAM_REPO=/path/to/phyto \
WORKSPACE_DIR=$PWD/../workspace \
uvicorn sanjeevini.api:app --host 127.0.0.1 --port 8000
# open http://127.0.0.1:8000
```
The pipeline's heavy deps (rdkit, vina 1.2.7, openbabel, dimorphite-dl) come from the
Anantham `ml-service` environment; reuse its virtualenv, or build the Docker image.

### Docker (full docking stack)
```bash
ANANTHAM_REPO_HOST=/path/to/phyto docker compose up --build
```
Mounts the repo `:ro`, the workspace `:rw`, and serves on `:8000`.

### Regenerate the seed benchmark
```bash
cd /path/to/sanjeevini
python scripts/generate_brahmi_seed.py stage1       # LOTUS library + ADMET (~30s)
python scripts/generate_brahmi_seed.py stage4567    # dock / rescore / safety / hitfind
python scripts/generate_brahmi_seed.py stage8       # delivery lead-opt
```

### Tests (acceptance suite — §8 of the handoff)
```bash
cd app && pytest ../tests -q
```

## Honest boundaries

- **Single-molecule ops** (dock @ exh 16, rescore, safety-check from the inspector) and
  fresh full-stage runs need the **full docking image**; the lite path serves the
  seeded + cached artifacts and the ADMET/library stages.
- **GPU-gated rescoring** (GNINA / DiffDock CNN) and **MD** are not computed and not
  faked — they are labelled upgrades.
- **Frontend.** This ships a self-contained single-page UI served by the API (the spec
  permits a non-SvelteKit substitute). A SvelteKit 2 / Svelte 5 reimplementation for
  repo-style continuity is the recommended production path; the API contract is
  unchanged.
- **Job queue** is a bounded `ThreadPoolExecutor` with SSE; swap for Dramatiq/RQ +
  Redis in production (Hurdle 2).
- **PubChem** rate-limits aggressively through shared egress; the Stage-1 Wikidata-first
  resolver and ChEMBL-based analog search keep the pipeline working when PubChem 503s.

## Honesty footer (shown in-app and on every export)

> All binding scores are predicted ranking estimates from AutoDock Vina 1.2.7 and
> Vinardo — not measured Kd/IC50, not clinical efficacy. ADMET values are model
> estimates from published equations and rule sets, not trained models.
> Reproducibility caveat ±~0.6 kcal/mol vs the NEK2 ADP positive control. Research
> signals for internal R&D use.
