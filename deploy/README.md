# Deploying Sanjeevini to Render

`render.yaml` (at the repo root) is a Render Blueprint that stands the app up as a
hosted web service with the full docking stack (AutoDock Vina + OpenBabel + RDKit).

## What you need
- A Render account (the service needs a **persistent disk**, so it runs on a paid
  plan — `standard` by default; disks aren't available on the free plan).
- A **GitHub token** with **read-only "Contents"** access to the private
  `shivasaimomula-ux/anantham` repo. A fine-grained token scoped to just that repo is
  ideal. This is the only secret, and it is **never** committed — you paste it into the
  Render dashboard.

## Steps
1. Push this repo (it already contains `render.yaml`, `Dockerfile.render`, and
   `deploy/render-entrypoint.sh`).
2. In Render: **New → Blueprint** → select `shivasaimomula-ux/sanjeevini-december`.
3. Render reads `render.yaml` and shows one secret to fill in:
   **`ANANTHAM_CLONE_TOKEN`** → paste the GitHub token.
4. **Apply**. The first deploy clones the pinned Anantham pipeline (`6619852`) onto the
   persistent disk and builds the image — this takes a few minutes. Later deploys reuse
   the cached clone and boot quickly.
5. When the service is live, open `https://<your-service>.onrender.com/api/health` — it
   should return `{"ok": true, "repo_commit": "6619852", ...}`. The root URL serves the
   app UI.

## How the read-only pipeline works here
Render has no host bind mounts, so the `:ro` trick from `docker-compose.yml` isn't
available. Instead, `render-entrypoint.sh` (running as root at start-up) clones the repo
at the pinned commit, locks the tree read-only (`chmod -R a-w`, root-owned), then drops
to a non-root `app` user to run uvicorn. The app process genuinely cannot write to the
pipeline tree, so the boot-time write-probe reports it read-only — the same guarantee
`:ro` gives locally. The `anantham` repo is never modified.

## Notes / honest caveats
- **First deploy is slow** (clone + image build). If Render's health check times out on
  that very first deploy, just trigger a redeploy — the clone is now cached on the disk
  and boot is fast.
- **Docking is CPU-heavy.** The seeded Brahmi→NEK2 benchmark is pre-computed and loads
  instantly, but *new* live docking jobs on a 1-CPU `standard` instance are slow; bump
  the `plan` in `render.yaml` if you run many.
- To move the pinned commit later, change `ANANTHAM_COMMIT` in `render.yaml` (and the
  matching assertion in the app) and redeploy; the entrypoint re-checks-out the new
  commit on the existing disk.
