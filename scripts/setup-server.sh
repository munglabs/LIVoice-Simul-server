#!/usr/bin/env bash
source "$(dirname -- "$0")/common.sh"
need git
need python3.11
absent "$UPSTREAM"
absent "$SERVER_VENV"
absent "$DEPLOY/server-setup-complete"
mkdir -p "$DEPLOY"
git clone https://github.com/Tencent/LIVoice-Simul.git "$UPSTREAM"
git -C "$UPSTREAM" checkout --detach "$REVISION"
[[ $(git -C "$UPSTREAM" rev-parse HEAD) == "$REVISION" ]] || fail 'Upstream revision mismatch.'
python3.11 -m venv "$SERVER_VENV"
"$SERVER_VENV/bin/python" -m pip install --upgrade pip
"$SERVER_VENV/bin/python" -m pip install torch==2.9.1 torchaudio==2.9.1 --index-url https://download.pytorch.org/whl/cu128
"$SERVER_VENV/bin/python" -m pip install 'torch==2.9.1+cu128' 'torchaudio==2.9.1+cu128' -r "$UPSTREAM/requirements.txt"
"$SERVER_VENV/bin/python" -m pip install -r "$UPSTREAM/deploy/requirements-live.txt" huggingface_hub
touch "$DEPLOY/server-setup-complete"
printf '%s\n' 'Server environment ready. Authenticate and download the model next.'
