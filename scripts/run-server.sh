#!/usr/bin/env bash
source "$(dirname -- "$0")/common.sh"
need git
[[ -f "$DEPLOY/server-setup-complete" && -x "$SERVER_VENV/bin/python" && -d "$UPSTREAM" && -d "$MODEL" && -f "$DEPLOY/model-download-complete" ]] || fail 'Server checkout, environment or model missing; complete setup first.'
[[ $(git -C "$UPSTREAM" rev-parse HEAD) == "$REVISION" ]] || fail 'Upstream checkout is not at the pinned revision.'
cd "$UPSTREAM"
exec "$SERVER_VENV/bin/python" -m inference.realtime_server --model-dir "$MODEL" --host 127.0.0.1 --port 18765
