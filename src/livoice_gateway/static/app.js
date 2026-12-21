'use strict';
const $ = id => document.getElementById(id);
const ui = {
  start: $('start'), stop: $('stop'), source: $('source'), consent: $('consent'),
  apiKey: $('apiKey'), direction: $('direction'), title: $('title'), target: $('target'),
  status: $('status'), error: $('error'), text: $('transcript'),
};
let current = null;

function status(message) { ui.status.textContent = message; }
function controls(active) {
  ui.start.disabled = active;
  ui.stop.disabled = !active;
  ui.source.disabled = active;
  ui.consent.disabled = active;
  ui.apiKey.disabled = active;
  ui.direction.disabled = active;
}
function updateDirection() {
  const label = ui.direction.selectedOptions[0].textContent;
  ui.title.textContent = label;
  ui.target.textContent = label.split('→')[1]?.trim() || '';
}
function captureOff(session) {
  if (session.node) {
    session.node.port.onmessage = null;
    session.node.disconnect();
    session.node = null;
  }
  if (session.input) { session.input.disconnect(); session.input = null; }
  if (session.stream) {
    session.stream.getTracks().forEach(track => { track.onended = null; track.stop(); });
    session.stream = null;
  }
}
function dispose(session, message, error = '') {
  if (current !== session) return;
  current = null;
  clearTimeout(session.timer);
  captureOff(session);
  if (session.ws) {
    session.ws.onclose = session.ws.onerror = session.ws.onmessage = null;
    session.ws.close();
  }
  if (session.ctx && session.ctx.state !== 'closed') session.ctx.close().catch(() => {});
  ui.apiKey.value = '';
  controls(false);
  status(message);
  ui.error.textContent = error;
}
function fail(session, message) { dispose(session, 'Session ended.', message); }
function sendEnd(session) {
  if (current !== session || session.ending) return;
  session.ending = true;
  captureOff(session);
  ui.stop.disabled = true;
  if (!session.ready || !session.ws || session.ws.readyState !== WebSocket.OPEN) {
    dispose(session, 'Stopped.');
    return;
  }
  session.ws.send(new Uint8Array([3]));
  status('Finishing translation…');
  clearTimeout(session.timer);
  session.timer = setTimeout(() => fail(session, 'Timed out waiting for the server to finish.'), 60000);
}
function play(session, bytes) {
  if (bytes.byteLength === 0 || bytes.byteLength % 2) throw Error('Invalid output PCM frame.');
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const audio = session.ctx.createBuffer(1, bytes.byteLength / 2, 24000);
  const out = audio.getChannelData(0);
  for (let i = 0; i < out.length; i++) out[i] = view.getInt16(i * 2, true) / 32768;
  const node = session.ctx.createBufferSource();
  node.buffer = audio;
  node.connect(session.ctx.destination);
  const when = Math.max(session.ctx.currentTime, session.playUntil);
  node.start(when);
  session.playUntil = when + audio.duration;
}
function handle(session, data) {
  if (!(data instanceof ArrayBuffer) || !data.byteLength) throw Error('Invalid WebSocket frame.');
  const bytes = new Uint8Array(data);
  if (bytes[0] === 1) {
    if (!session.ready) throw Error('Audio received before ready.');
    play(session, bytes.subarray(1));
    return;
  }
  if (bytes[0] !== 0) throw Error('Unknown WebSocket frame type.');
  const message = JSON.parse(new TextDecoder('utf-8', {fatal: true}).decode(bytes.subarray(1)));
  if (message.event === 'error' || message.ok === false) throw Error(message.error || 'Server reported an error.');
  if (message.event === 'ready') {
    if (session.ready || message.in_sample_rate !== 16000 || message.out_sample_rate !== 24000) {
      throw Error('Incompatible server ready event.');
    }
    session.ready = true;
    clearTimeout(session.timer);
    session.input = session.ctx.createMediaStreamSource(session.stream);
    session.node = new AudioWorkletNode(session.ctx, 'capture-processor');
    session.node.port.onmessage = event => {
      if (current !== session || session.ending || session.ws.readyState !== WebSocket.OPEN) return;
      if (session.ws.bufferedAmount > 32000 * 5) {
        fail(session, 'Network is too slow; audio backlog exceeded five seconds.');
        return;
      }
      session.ws.send(event.data);
    };
    session.node.onprocessorerror = () => fail(session, 'Audio capture processor failed.');
    session.input.connect(session.node);
    session.node.connect(session.silent);
    status('Listening and translating…');
  } else if (message.event === 'text') {
    if (typeof message.text === 'string') ui.text.textContent = message.text || 'Translation will appear here.';
  } else if (message.event === 'limit') {
    session.ending = true;
    captureOff(session);
    ui.stop.disabled = true;
    status('Time limit reached; finishing translation…');
    clearTimeout(session.timer);
    session.timer = setTimeout(() => fail(session, 'Timed out waiting for the server to finish.'), 60000);
  } else if (message.event === 'done') {
    session.done = true;
    session.ending = true;
    captureOff(session);
    ui.stop.disabled = true;
    clearTimeout(session.timer);
    if (typeof message.final?.text === 'string') ui.text.textContent = message.final.text || 'No translated text.';
    status(message.final?.stop === 'no_speech' ? 'No speech detected. Finishing playback…' : 'Translation complete. Finishing playback…');
    const delay = Math.max(0, (session.playUntil - session.ctx.currentTime) * 1000);
    session.timer = setTimeout(() => dispose(session, message.final?.stop === 'no_speech' ? 'No speech detected.' : 'Translation complete.'), delay + 100);
  }
}

ui.direction.addEventListener('change', updateDirection);
updateDirection();
ui.start.addEventListener('click', async () => {
  if (current) return;
  ui.error.textContent = '';
  if (!ui.consent.checked) { ui.error.textContent = 'Confirm you have permission before capturing audio.'; return; }
  if (!window.isSecureContext || !navigator.mediaDevices || !window.AudioWorkletNode) {
    ui.error.textContent = 'Audio capture requires a secure context (HTTPS or localhost) and a browser with AudioWorklet support.';
    return;
  }
  const session = {ready: false, ending: false, done: false, playUntil: 0, direction: ui.direction.value};
  current = session;
  controls(true);
  ui.text.textContent = 'Translation will appear here.';
  try {
    // Create/resume in the click handler so browsers permit translated audio playback.
    session.ctx = new AudioContext();
    const resumed = session.ctx.resume();
    status('Authenticating…');
    const login = await fetch('/browser/session', {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({apiKey: ui.apiKey.value, direction: session.direction}),
    });
    if (!login.ok) throw Error(login.status === 401 ? 'Invalid API key.' : 'Could not create a browser session.');
    await login.json();
    ui.apiKey.value = '';
    status('Choose an audio source…');
    const stream = ui.source.value === 'display'
      ? await navigator.mediaDevices.getDisplayMedia({video: true, audio: true})
      : await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}, video: false});
    if (current !== session) { stream.getTracks().forEach(track => track.stop()); return; }
    session.stream = stream;
    if (!stream.getAudioTracks().length) throw Error('No audio track was shared. Choose a source and enable sharing audio.');
    stream.getTracks().forEach(track => { track.onended = () => { if (current === session) sendEnd(session); }; });
    await resumed;
    await session.ctx.audioWorklet.addModule('capture-worklet.js');
    if (current !== session) return;
    session.silent = session.ctx.createGain();
    session.silent.gain.value = 0;
    session.silent.connect(session.ctx.destination);
    status('Connecting to LIVoice…');
    const url = new URL('/ws/browser', location.href);
    url.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
    session.ws = new WebSocket(url);
    session.ws.binaryType = 'arraybuffer';
    session.ws.onopen = () => {
      if (current !== session) return;
      const json = new TextEncoder().encode(JSON.stringify({direction: session.direction}));
      const frame = new Uint8Array(json.length + 1);
      frame.set(json, 1);
      session.ws.send(frame);
      status('Waiting for server readiness…');
    };
    session.ws.onmessage = event => {
      if (current !== session) return;
      try { handle(session, event.data); } catch (error) { fail(session, 'Protocol error: ' + error.message); }
    };
    session.ws.onerror = () => fail(session, 'WebSocket connection failed. Check the server and browser session.');
    session.ws.onclose = () => { if (current === session && !session.done) fail(session, 'Server disconnected before completing the session.'); };
    session.timer = setTimeout(() => fail(session, 'Timed out waiting for the server to become ready.'), 60000);
  } catch (error) {
    if (current === session) fail(session, error.message || String(error));
  }
});
ui.stop.addEventListener('click', () => { if (current) sendEnd(current); });
window.addEventListener('pagehide', () => { if (current) dispose(current, 'Stopped.'); });
