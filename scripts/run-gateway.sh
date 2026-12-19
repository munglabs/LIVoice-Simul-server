#!/usr/bin/env bash
source "$(dirname -- "$0")/common.sh"
[[ -f "$DEPLOY/gateway-setup-complete" && -x "$GATEWAY_VENV/bin/livoice-gateway" ]] || fail 'Gateway environment missing; run scripts/setup-gateway.sh first.'
key=${API_KEY-}
[[ -n ${key//[[:space:]]/} ]] || fail 'Export a nonempty API_KEY before starting the gateway.'
exec "$GATEWAY_VENV/bin/livoice-gateway"
