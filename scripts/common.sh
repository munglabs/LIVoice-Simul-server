#!/usr/bin/env bash
set -euo pipefail
ROOT=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
DEPLOY="$ROOT/.local-deploy"
UPSTREAM="$DEPLOY/Tencent-LIVoice-Simul"
SERVER_VENV="$DEPLOY/server-venv"
GATEWAY_VENV="$DEPLOY/gateway-venv"
MODEL="$DEPLOY/model"
REVISION=3744e42bc8dee275a18905ac76632b5a3c290d4e
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
absent() { [[ ! -e "$1" && ! -L "$1" ]] || fail "$1 already exists; inspect it and move it aside before retrying."; }
need() { command -v "$1" >/dev/null || fail "Required command not found: $1"; }
