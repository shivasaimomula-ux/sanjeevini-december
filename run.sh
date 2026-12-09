#!/usr/bin/env bash
# Local dev launcher. Requires a checkout of shivasaimomula-ux/anantham @ 6619852
# and its ml-service virtualenv (rdkit + vina 1.2.7 + openbabel + dimorphite-dl).
set -euo pipefail
REPO="${ANANTHAM_REPO:-/home/user/phyto}"
source "$REPO/ml-service/.venv/bin/activate"
export ANANTHAM_REPO="$REPO"
export WORKSPACE_DIR="${WORKSPACE_DIR:-$(cd "$(dirname "$0")" && pwd)/workspace}"
cd "$(dirname "$0")/app"
exec uvicorn sanjeevini.api:app --host 127.0.0.1 --port 8000
