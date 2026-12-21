Based on Tencent's [LIVoice-Simul source](https://github.com/Tencent/LIVoice-Simul) and [LIVoice-Simul-4B model](https://huggingface.co/tencent/LIVoice-Simul-4B).

# LIVoice realtime gateway

Run Tencent's original LIVoice server and this gateway on a Linux GPU machine. The gateway implements a small subset of Gemini Live and OpenAI Realtime, with one translation stream and one backend session at a time. It is not a drop-in implementation of either service or their SDKs. It also serves a dependency-free browser UI at `/` with API-key login and translation-direction selection.

## Prerequisites

Use Linux, an NVIDIA GPU supporting BF16 with sufficient memory, and a driver compatible with PyTorch CUDA 12.8. The model card describes about 14 GB of weights; allow substantial extra disk for dependencies, caches and temporary files. Check `nvidia-smi` and `df -h`. Install Git, Python 3.11 with venv and pip support, curl, FFmpeg and ffplay using your distribution's instructions. The scripts do not use sudo, install system packages, modify system services, or enable autostart.

Review the [model card and license](https://huggingface.co/tencent/LIVoice-Simul-4B#license), upstream source and base-model terms. The model card states that LIVoice-Simul is not intended for use within the European Union. Obtain appropriate consent for voice-conditioned output; translations can be wrong. Request access to the gated model on its Hugging Face page and wait for approval. An interactive login is still required; Hugging Face stores credentials in its normal user authentication store and may use its normal cache. Do not put tokens in commands or this repository. See [Hugging Face authentication](https://huggingface.co/docs/huggingface_hub/guides/cli#hf-auth-login).

## Quick start

Run the following commands from the root of **this checkout**. All scripts locate the root themselves, so the same paths work when invoked from elsewhere. They create `.local-deploy/` here, ignored by Git: a checkout pinned to `3744e42bc8dee275a18905ac76632b5a3c290d4e`, separate server and gateway virtual environments, and the model. Source is pinned, but dependencies and downloaded model contents are not fully pinned. Network access and disk space are required.

```bash
./scripts/setup-server.sh
./scripts/download-model.sh
./scripts/setup-gateway.sh
```

The server setup installs Python 3.11 environments with torch and torchaudio 2.9.1 CUDA 12.8, upstream `requirements.txt`, `deploy/requirements-live.txt` and the Hugging Face CLI. The download script prompts for `hf auth login` (Git credential integration is unnecessary) and then downloads `tencent/LIVoice-Simul-4B`. Never paste a token into a command line. The scripts refuse existing destinations, including symlinks. If a step fails, inspect the partial checkout, environment or model and its corresponding `*-complete` marker, if present, and move them aside yourself before retrying; no script removes it. The server refuses to start a download that did not complete. Setup and dependency tools can use normal external caches; inspect their documentation on shared systems.

Start the original server in a terminal and leave it running:

```bash
./scripts/run-server.sh
```

In another terminal, wait until the following returns JSON with `"ready": true` (loading may take time):

```bash
curl --fail --silent --show-error http://127.0.0.1:18765/healthz
```

In that terminal, set a long random gateway key without echo, then start the gateway. Use a key you can enter again in the client terminal; this is separate from your Hugging Face token.

```bash
read -r -s -p 'Gateway API key: ' API_KEY; printf '\n'
export API_KEY
export LIVOICE_MODEL='local-translation'
export LIVOICE_DIRECTION='zh2en'
./scripts/run-gateway.sh
```

The configured model is an **alias accepted from clients**, not a model loader or selector. The original server loads the downloaded weights; the direction sent to it defaults to Chinese-to-English (`zh2en`). Choose a direction supported by the upstream model when needed. The gateway reads process environment variables only; it does **not** read `.env` automatically. [`.env.example`](.env.example) lists the available variables. Defaults bind the gateway to `127.0.0.1:8080` and use `ws://127.0.0.1:18765/ws/live` for the backend.

## Browser UI

Open `/` in a browser, enter the gateway API key, choose a translation direction, and start a session. The UI supports Chinese, English, Japanese, and Korean in the ten direction pairs documented by the upstream model. `POST /browser/session` validates the key and direction and sets a short-lived, one-time `HttpOnly`, `SameSite=Strict` cookie. The browser then connects to `/ws/browser` with that cookie; the API key is not stored or placed in the WebSocket URL. Browser requests must have a same-origin `Origin` header.

The browser relay uses the upstream binary LIVoice audio protocol. Gemini and OpenAI clients continue to use their JSON WebSocket subsets below. Browser, Gemini, and OpenAI sessions share the same single backend-session lock. The static UI is public, but audio capture requires a successful browser login.

Neither the gateway nor the upstream server provides TLS. Use HTTPS (or localhost for capture) for real browser sessions; plain HTTP on a non-local network exposes the API key and audio. The UI explicitly warns about this limitation.

## Try audio

In a third terminal at this checkout, enter the same gateway key and alias. Put a Chinese speech recording named `chinese.wav` in the current directory. These commands refuse to overwrite converted input; the example client **overwrites its output**, so choose fresh output names. Partial output can remain on failure.

```bash
read -r -s -p 'Gateway API key: ' API_KEY; printf '\n'
export API_KEY
export LIVOICE_MODEL='local-translation'
ffmpeg -n -i chinese.wav -ac 1 -ar 16000 -f s16le chinese-16k.pcm
.local-deploy/gateway-venv/bin/python examples/client.py gemini chinese-16k.pcm english-gemini.pcm
ffplay -f s16le -ar 24000 -ac 1 english-gemini.pcm
```

After that session finishes, test the OpenAI subset (the backend has only one slot):

```bash
ffmpeg -n -i chinese.wav -ac 1 -ar 24000 -f s16le chinese-24k.pcm
.local-deploy/gateway-venv/bin/python examples/client.py openai chinese-24k.pcm english-openai.pcm
ffplay -f s16le -ar 24000 -ac 1 english-openai.pcm
```

The client streams approximately in real time, prints translated text and writes 24 kHz mono signed little-endian PCM16. For a remote TLS proxy pass `--url https://host:port` and use a trusted certificate. The input and output must be different files.

## Stop, restart and troubleshoot

Press Ctrl-C in each server terminal; run `unset API_KEY` in shells where it was exported. Restart by running `./scripts/run-server.sh`, waiting for readiness, then exporting the gateway settings and running `./scripts/run-gateway.sh`. Nothing starts automatically. Remove deployment files only after identifying what you want to discard; Hugging Face caches and credentials may be shared with other projects.

If installation fails, check Python 3.11, venv, disk space, driver compatibility and the error output. If download fails, check model approval and token permissions, and inspect the partial model before moving it aside. If readiness never becomes true, inspect the server terminal and GPU memory. For client failures, check both processes, readiness, matching key and alias, source language and sample rate, and whether another session occupies the backend. A ready response alone does not verify translation quality.

The Gemini and OpenAI endpoints require `Authorization: Bearer <API_KEY>` or `x-goog-api-key: <API_KEY>`; query-string credentials are rejected. Browser audio requires the separate one-time cookie flow described above. Neither server provides TLS. Keep both listeners local or put the gateway behind an authenticated TLS-terminating reverse proxy with network controls; prevent proxy logs from recording credentials or audio. Do not expose the unprotected upstream to untrusted clients. Environment variables can be visible to privileged local users.

## Supported wire messages

Gemini and OpenAI client messages are JSON text WebSocket frames. The browser relay uses the upstream binary frame protocol instead. Unsupported fields and event types produce an error and close the connection. The backend receives one configuration frame, audio frames, then one EOS. Closing a client early cancels the session and closes the backend connection. Backend errors and timeouts return a generic error without exposing backend details. Backend `limit` events or `done.final.limit_reached` return a terminal error stating that translation is incomplete, without a successful completion event; clients must discard or explicitly handle any partial output. The gateway requires the backend ready event to report 16000 Hz input and 24000 Hz output. Outgoing backend PCM is split on sample boundaries into frames no larger than 65536 bytes including the tag (at most 65534 bytes of PCM).

### Gemini subset

Connect to `/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent`. For the default `zh2en` direction, send `{"setup":{"model":"models/<configured model>","generationConfig":{"responseModalities":["AUDIO"],"translationConfig":{"targetLanguageCode":"en"}},"outputAudioTranscription":{}}}`. The `models/` prefix, `generationConfig`, `translationConfig`, and `outputAudioTranscription` may be omitted. If supplied, `targetLanguageCode` must exactly match the configured direction's target (`en`, `zh`, `ja`, or `ko`); unsupported directions cannot be validated. An empty `translationConfig` leaves the configured direction unchanged. `echoTargetLanguage` is unsupported and rejected even when false. Wait for `{"setupComplete":{}}`. Send audio as `{"realtimeInput":{"audio":{"mimeType":"audio/pcm;rate=16000","data":"<base64>"}}}`: mono signed PCM16 little-endian, complete samples. End with `{"realtimeInput":{"audioStreamEnd":true}}`. The server emits 24 kHz mono PCM16 in `serverContent.modelTurn.parts[].inlineData`, incremental translated text in `serverContent.outputTranscription.text`, and `serverContent.turnComplete` on backend completion. Concatenate transcript increments.

### OpenAI subset

Connect to `/v1/realtime?model=<URL-encoded configured model>`. The server sends `session.created`, then `response.created`. Optional `session.update` accepts only `type: realtime`, `output_modalities: ["audio"]`, and `audio.input`/`audio.output` format `{ "type": "audio/pcm", "rate": 24000 }`; `audio.input.turn_detection` must be null. Send `input_audio_buffer.append` with base64 24 kHz mono PCM16 little-endian; adjacent chunks may split samples. Send `input_audio_buffer.commit` once to finish the entire stream. It forwards EOS and triggers output directly; **do not send `response.create`**. Output is `response.output_audio.delta`, `response.output_audio_transcript.delta`, their `.done` events, and `response.done`. Transcript deltas concatenate to the final transcript. This gateway omits conversation items and other lifecycle events expected by general Realtime SDKs.

Instructions, tools, VAD, input transcription, text/image/video input, arbitrary language/voice settings, multiple turns, cancellation, and all other options are unsupported and rejected. No translation quality, feature, SDK, or service compatibility is implied. Resampling uses linear interpolation with state preserved between chunks; it is not an anti-aliasing audio filter.

## Tests and verification

`bash tests/test_scripts.sh` exercises setup and launch control flow with fake executables and temporary directories, without network or GPU access. `for f in scripts/*.sh tests/test_scripts.sh; do bash -n "$f"; done` checks shell syntax. `PYTHONPATH=src python -m unittest discover -s tests -v` runs unit and local mock-backend tests; integration tests require loopback socket permission. Socket-free only: `PYTHONPATH=src:tests python -m unittest test_gateway.UnitTests test_gateway.SocketFreeProtocolTests -v`.

These checks do not install dependencies, download weights, authenticate, run the actual upstream server, use a GPU, or establish end-to-end translation. The pinned upstream installation instructions and server flags were checked against upstream, but an actual installation has not been verified here.

Wire-format references: [Gemini Live API](https://ai.google.dev/api/live), [Gemini Live Translate](https://ai.google.dev/gemini-api/docs/live-api/live-translate), and [OpenAI Realtime API](https://platform.openai.com/docs/api-reference/realtime). Providers may change their APIs; only the subset above is implemented.
