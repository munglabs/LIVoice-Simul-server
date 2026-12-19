Based on Tencent's [LIVoice-Simul source](https://github.com/Tencent/LIVoice-Simul) and [LIVoice-Simul-4B model](https://huggingface.co/tencent/LIVoice-Simul-4B).

# LIVoice realtime gateway

A Python async WebSocket gateway exposing a **small subset** of the Google Gemini Live and OpenAI Realtime wire formats to an already-running LIVoice server. It is not a drop-in implementation of either service or their SDKs. It provides one translation stream per connection, one backend session globally, and closes after completion. The backend selects the actual model and direction; the configured model is an accepted client-facing identifier, not a model loader. Default direction is `zh2en`.

The upstream [LIVoice-Simul-4B model card](https://huggingface.co/tencent/LIVoice-Simul-4B#license) states that LIVoice-Simul is not intended for use within the European Union. Users must check the upstream and base model licenses and terms before use.

## Setup

Python 3.10+ and an independently running Tencent-compatible backend are required.

```sh
python -m venv .venv
. .venv/bin/activate
pip install -e .
export API_KEY='replace-with-your-own-long-random-secret'
# Optional: export LIVOICE_MODEL='your-model-name'
livoice-gateway
```

Configuration is read from the process environment, not automatically from a `.env` file. See `.env.example` for every setting. Startup fails when `API_KEY` is empty. The default listener is `127.0.0.1:8080` and the backend is `ws://127.0.0.1:18765/ws/live`. `LIVOICE_MAX_MSG_SIZE` bounds each WebSocket message on both sides; audio is forwarded as it arrives without collecting a whole stream. Connect and setup/ready timeouts are configurable and positive. After readiness, `LIVOICE_IDLE_TIMEOUT` (default 120 seconds) limits combined inactivity: a message from either side resets the timer. `LIVOICE_MAX_SESSION_DURATION` (default 3600 seconds) bounds the entire session from admission, including setup and connection, even if it remains active. Both limits must be finite and positive. A timed-out session is closed and releases the single backend slot. Backend contention returns HTTP 503 before upgrade.

Both endpoints require `Authorization: Bearer <API_KEY>` or `x-goog-api-key: <API_KEY>`. Query-string credentials are not accepted. No TLS is built in: keep the listener local or put it behind an authenticated TLS-terminating reverse proxy, restrict network access to the backend, and prevent proxies from logging authentication headers or audio. The gateway disables aiohttp access logs. Do not expose the upstream directly to untrusted clients.

## Supported wire messages

All client messages are JSON text WebSocket frames. Unsupported fields and event types produce an error and close the connection. The backend receives one configuration frame, audio frames, then one EOS. Closing a client early cancels the session and closes the backend connection. Backend errors and timeouts return a generic error without exposing backend details. Backend `limit` events or `done.final.limit_reached` return a terminal error stating that translation is incomplete, without a successful completion event; clients must discard or explicitly handle any partial output. The gateway requires the backend ready event to report 16000 Hz input and 24000 Hz output. Outgoing backend PCM is split on sample boundaries into frames no larger than 65536 bytes including the tag (at most 65534 bytes of PCM).

### Gemini subset

Connect to `/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent`. For the default `zh2en` direction, send `{"setup":{"model":"models/<configured model>","generationConfig":{"responseModalities":["AUDIO"],"translationConfig":{"targetLanguageCode":"en"}},"outputAudioTranscription":{}}}`. The `models/` prefix, `generationConfig`, `translationConfig`, and `outputAudioTranscription` may be omitted. If supplied, `targetLanguageCode` must exactly match the configured direction's target (`en`, `zh`, `ja`, or `ko`); unsupported directions cannot be validated. An empty `translationConfig` leaves the configured direction unchanged. `echoTargetLanguage` is unsupported and rejected even when false. Wait for `{"setupComplete":{}}`. Send audio as `{"realtimeInput":{"audio":{"mimeType":"audio/pcm;rate=16000","data":"<base64>"}}}`: mono signed PCM16 little-endian, complete samples. End with `{"realtimeInput":{"audioStreamEnd":true}}`. The server emits 24 kHz mono PCM16 in `serverContent.modelTurn.parts[].inlineData`, incremental translated text in `serverContent.outputTranscription.text`, and `serverContent.turnComplete` on backend completion. Concatenate transcript increments.

### OpenAI subset

Connect to `/v1/realtime?model=<URL-encoded configured model>`. The server sends `session.created`, then `response.created`. Optional `session.update` accepts only `type: realtime`, `output_modalities: ["audio"]`, and `audio.input`/`audio.output` format `{ "type": "audio/pcm", "rate": 24000 }`; `audio.input.turn_detection` must be null. Send `input_audio_buffer.append` with base64 24 kHz mono PCM16 little-endian; adjacent chunks may split samples. Send `input_audio_buffer.commit` once to finish the entire stream. It forwards EOS and triggers output directly; **do not send `response.create`**. Output is `response.output_audio.delta`, `response.output_audio_transcript.delta`, their `.done` events, and `response.done`. Transcript deltas concatenate to the final transcript. This gateway omits conversation items and other lifecycle events expected by general Realtime SDKs.

Instructions, tools, VAD, input transcription, text/image/video input, arbitrary language/voice settings, multiple turns, cancellation, and all other options are unsupported and rejected. No translation quality, feature, SDK, or service compatibility is implied. Resampling uses linear interpolation with state preserved between chunks; it is not an anti-aliasing audio filter.

## Client examples

The included `aiohttp` example streams files in real time and writes raw 24 kHz mono PCM16 output. Input must already be raw mono PCM16 little-endian: 16 kHz for Gemini, 24 kHz for OpenAI. Both gateway and client must have the same `API_KEY` and `LIVOICE_MODEL` environment values. The example rejects input and output referring to the same file, including through symlinks or hard links.

```sh
python examples/client.py gemini input-16k.pcm output.pcm
python examples/client.py openai input-24k.pcm output.pcm
```

For a remote TLS proxy pass `--url https://host:port`; use a trusted certificate. These examples contact only the configured gateway, which must have a compatible backend.

## Tests

`PYTHONPATH=src python -m unittest discover -s tests -v` runs unit and local mock-backend integration tests; it never contacts the live GPU service. Integration tests require permission to bind local loopback sockets.

For socket-free tests only, run `PYTHONPATH=src:tests python -m unittest test_gateway.UnitTests test_gateway.SocketFreeProtocolTests -v`.

Wire-format references: [Gemini Live API](https://ai.google.dev/api/live), [Gemini Live Translate](https://ai.google.dev/gemini-api/docs/live-api/live-translate), and [OpenAI Realtime API](https://platform.openai.com/docs/api-reference/realtime). These providers may change their APIs; only the subset documented above is implemented.
