#!/usr/bin/env bash
source "$(dirname -- "$0")/common.sh"
[[ -x "$SERVER_VENV/bin/hf" && -f "$DEPLOY/server-setup-complete" ]] || fail 'Server environment missing; run scripts/setup-server.sh first.'
absent "$MODEL"
absent "$DEPLOY/model-download-complete"
printf '%s\n' 'Sign in interactively with an approved Hugging Face account. Do not put your token in a command.'
"$SERVER_VENV/bin/hf" auth login
absent "$MODEL"
mkdir -p "$DEPLOY"
# Reserve the destination before starting; an interrupted download is never reused silently.
mkdir "$MODEL"
"$SERVER_VENV/bin/hf" download tencent/LIVoice-Simul-4B --local-dir "$MODEL"
touch "$DEPLOY/model-download-complete"
printf '%s\n' 'Model download complete.'
