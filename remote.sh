#!/usr/bin/env bash
# Deploy the pymediafix wheel to a remote server and run `pmf` there.
#
# Reads DEPLOY_* variables from .env (see .env.sample).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

: "${DEPLOY_HOST:?set DEPLOY_HOST in .env (see .env.sample)}"
: "${DEPLOY_USER:?set DEPLOY_USER in .env}"
: "${DEPLOY_REMOTE_DIR:=/tmp/pymediafix}"
: "${DEPLOY_VENV_DIR:=/tmp/pymediafix/venv}"
: "${DEPLOY_PYTHON:=python3}"

TARGET="${DEPLOY_USER}@${DEPLOY_HOST}"

usage() {
  echo "Usage: $0 [--build] -- <pmf args...>"
  echo
  echo "  --build   rebuild the wheel before uploading"
  echo "  --        everything after is passed to 'pmf' on the server"
  echo
  echo "Example: $0 --build -- scan shows"
  exit 1
}

BUILD=0
while (( $# )); do
  case "$1" in
    --build) BUILD=1; shift ;;
    --) shift; break ;;
    -h|--help) usage ;;
    *) break ;;
  esac
done

if (( $# == 0 )); then
  usage
fi

if [[ ! -d dist ]] || (( BUILD )); then
  echo "==> Building wheel"
  make build
fi

WHEEL="$(ls -1 dist/*.whl | head -n1)"

echo "==> Uploading $WHEEL to $TARGET:$DEPLOY_REMOTE_DIR/"
ssh "$TARGET" "mkdir -p '$DEPLOY_REMOTE_DIR'"
scp "$WHEEL" "$TARGET:$DEPLOY_REMOTE_DIR/"

echo "==> Installing on $TARGET"
ssh "$TARGET" bash -s -- "$DEPLOY_REMOTE_DIR" "$DEPLOY_VENV_DIR" "$DEPLOY_PYTHON" <<'REMOTE'
set -euo pipefail
REMOTE_DIR="$1"
VENV_DIR="$2"
PYTHON="$3"
if [[ ! -x "$VENV_DIR/bin/pip" ]]; then
  rm -rf "$VENV_DIR"
  "$PYTHON" -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/pip" install --upgrade --force-reinstall "$REMOTE_DIR"/*.whl
REMOTE

echo "==> Running: pmf $*"
ssh "$TARGET" "$DEPLOY_VENV_DIR/bin/pmf" "$@"
