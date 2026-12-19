#!/usr/bin/env bash
source "$(dirname -- "$0")/common.sh"
need python3.11
absent "$GATEWAY_VENV"
absent "$DEPLOY/gateway-setup-complete"
mkdir -p "$DEPLOY"
python3.11 -m venv "$GATEWAY_VENV"
"$GATEWAY_VENV/bin/python" -m pip install -e "$ROOT"
touch "$DEPLOY/gateway-setup-complete"
printf '%s\n' 'Gateway environment ready.'
