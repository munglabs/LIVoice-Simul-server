#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "$0")/.." && pwd -P)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp/repo" "$tmp/bin"
cp -R "$root/scripts" "$tmp/repo/"
export TEST_LOG="$tmp/log" PATH="$tmp/bin:$PATH"
cat > "$tmp/bin/git" <<'FAKE'
#!/usr/bin/env bash
printf 'git %s\n' "$*" >> "$TEST_LOG"
case "$1" in
  clone) mkdir "$3" ;;
  -C) if [[ $3 == rev-parse ]]; then printf '%s\n' 3744e42bc8dee275a18905ac76632b5a3c290d4e; fi ;;
esac
FAKE
cat > "$tmp/bin/python3.11" <<'FAKE'
#!/usr/bin/env bash
printf 'python3.11 %s\n' "$*" >> "$TEST_LOG"
mkdir -p "$3/bin"
cat > "$3/bin/python" <<'PY'
#!/usr/bin/env bash
printf 'python %s\n' "$*" >> "$TEST_LOG"
PY
cat > "$3/bin/hf" <<'HF'
#!/usr/bin/env bash
printf 'hf %s\n' "$*" >> "$TEST_LOG"
if [[ $1 == download && ${FAIL_DOWNLOAD:-0} == 1 ]]; then exit 1; fi
HF
cat > "$3/bin/livoice-gateway" <<'GW'
#!/usr/bin/env bash
printf 'gateway launched\n' >> "$TEST_LOG"
GW
chmod +x "$3/bin/"*
FAKE
chmod +x "$tmp/bin/"*
scripts="$tmp/repo/scripts"
expect_fail() { if "$@" >"$tmp/error" 2>&1; then printf 'Expected failure: %s\n' "$*" >&2; exit 1; fi; }
expect_fail "$scripts/run-server.sh"
expect_fail "$scripts/run-gateway.sh"
"$scripts/setup-server.sh"
expect_fail "$scripts/setup-server.sh"
"$scripts/setup-gateway.sh"
expect_fail "$scripts/setup-gateway.sh"
FAIL_DOWNLOAD=1; export FAIL_DOWNLOAD
expect_fail "$scripts/download-model.sh"
expect_fail "$scripts/run-server.sh"
expect_fail "$scripts/download-model.sh"
# Test cleanup is restricted to this disposable fixture.
rm -rf "$tmp/repo/.local-deploy/model"
unset FAIL_DOWNLOAD
"$scripts/download-model.sh"
expect_fail "$scripts/download-model.sh"
"$scripts/run-server.sh"
expect_fail "$scripts/run-gateway.sh"
API_KEY='test-key' "$scripts/run-gateway.sh"
rg -q 'torch==2.9.1 torchaudio==2.9.1 --index-url https://download.pytorch.org/whl/cu128' "$TEST_LOG"
rg -q 'deploy/requirements-live.txt' "$TEST_LOG"
rg -q 'hf auth login' "$TEST_LOG"
rg -q 'hf download tencent/LIVoice-Simul-4B --local-dir' "$TEST_LOG"
rg -q 'inference.realtime_server --model-dir .* --host 127.0.0.1 --port 18765' "$TEST_LOG"
rg -q 'gateway launched' "$TEST_LOG"
printf '%s\n' 'Offline script checks passed.'
