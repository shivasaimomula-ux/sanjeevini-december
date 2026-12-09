#!/usr/bin/env bash
# Render / cloud entrypoint for Sanjeevini.
#
# Runs as root, does the privileged one-time setup, then drops to the unprivileged
# `app` user to run uvicorn:
#   1. ensure the pinned Anantham pipeline checkout exists on the persistent disk,
#   2. check it out at exactly $ANANTHAM_COMMIT,
#   3. lock it read-only (root-owned, a-w) and hand the writable workspace subdirs
#      to the app user — so the app genuinely cannot write to the pipeline tree,
#   4. exec uvicorn as `app`.
#
# The private Anantham repo is cloned using $ANANTHAM_CLONE_TOKEN (a GitHub token
# with read-only Contents access). The token is only ever read from the environment,
# never written to disk or logged.
set -euo pipefail

REPO_DIR="${ANANTHAM_REPO:-/var/lib/sanjeevini/anantham}"
COMMIT="${ANANTHAM_COMMIT:-6619852}"
WS="${WORKSPACE_DIR:-/var/lib/sanjeevini}"
PORT="${PORT:-8000}"
SLUG="${ANANTHAM_REPO_SLUG:-shivasaimomula-ux/anantham}"
APP_USER="app"

log() { echo "[entrypoint] $*"; }

mkdir -p "$WS/tmp/.pycache" "$WS/runs" "$WS/plants" "$WS/cache" "$WS/structures"

# --- 1. make the repo tree writable for setup (it is locked a-w on later boots) ---
if [ -d "$REPO_DIR" ]; then
  chmod -R u+w "$REPO_DIR" 2>/dev/null || true
fi

# build the authenticated remote (token kept in-memory only)
auth=""
if [ -n "${ANANTHAM_CLONE_TOKEN:-}" ]; then
  auth="x-access-token:${ANANTHAM_CLONE_TOKEN}@"
fi
REMOTE="https://${auth}github.com/${SLUG}.git"

# --- 2. clone if missing ---
if [ ! -d "$REPO_DIR/.git" ]; then
  if [ -z "${ANANTHAM_CLONE_TOKEN:-}" ]; then
    log "ERROR: $REPO_DIR has no checkout and ANANTHAM_CLONE_TOKEN is unset."
    log "       Set it in the Render dashboard to a GitHub token with read-only"
    log "       Contents access to ${SLUG}, then redeploy."
    exit 1
  fi
  log "cloning ${SLUG} onto the persistent disk (first boot only)..."
  rm -rf "$REPO_DIR"
  # blob:none keeps the clone light; the checked-out tree is still fully materialized.
  git clone --filter=blob:none "$REMOTE" "$REPO_DIR" 2>&1 | sed 's/x-access-token:[^@]*@/x-access-token:***@/g'
fi

# git runs again later as the non-root app user against this root-owned tree, so allow it.
git config --system --add safe.directory "$REPO_DIR" || true

# --- 3. check out exactly the pinned commit ---
current="$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo none)"
if [ "$current" != "$COMMIT" ]; then
  log "checking out ${COMMIT} (was ${current})"
  if [ -n "${ANANTHAM_CLONE_TOKEN:-}" ]; then
    git -C "$REPO_DIR" remote set-url origin "$REMOTE"
    git -C "$REPO_DIR" fetch --filter=blob:none --tags --quiet origin || true
  fi
  git -C "$REPO_DIR" checkout --quiet --force "$COMMIT"
  # scrub the token back out of the stored remote URL
  git -C "$REPO_DIR" remote set-url origin "https://github.com/${SLUG}.git" 2>/dev/null || true
fi
log "Anantham pipeline at $(git -C "$REPO_DIR" rev-parse --short HEAD) (expected ${COMMIT})"

# --- 4. lock the repo read-only; hand the writable workspace to the app user ---
chown -R root:root "$REPO_DIR"
chmod -R a-w "$REPO_DIR"                 # genuine read-only for the non-root app process
for d in runs plants cache structures tmp; do
  chown -R "${APP_USER}:${APP_USER}" "$WS/$d"
done

log "launching uvicorn on :${PORT} as ${APP_USER}"
exec gosu "${APP_USER}:${APP_USER}" \
  uvicorn sanjeevini.api:app --host 0.0.0.0 --port "${PORT}" --app-dir /srv/sanjeevini/app
