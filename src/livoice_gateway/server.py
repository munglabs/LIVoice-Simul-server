"""Narrow WebSocket adapters for one LIVoice stream per connection."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import uuid
from contextlib import suppress

import aiohttp
from aiohttp import web

from .auth import authenticate
from .browser import (
    BROWSER_LOGIN_PATH,
    BROWSER_PATH,
    STATIC_FILES,
    browser_login,
    browser_websocket,
    health,
    static,
)
from .config import GatewayConfig
from .directions import TARGET_BY_DIRECTION
from .resampler import Pcm16Resampler
from .upstream import LivoiceUpstream, UpstreamError

GEMINI_PATH = '/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent'


class ProtocolError(ValueError):
    """A client sent a message outside the supported subset."""


def fields(value: object, allowed: set[str]) -> dict:
    if not isinstance(value, dict) or value.keys() - allowed:
        raise ProtocolError('Unsupported or invalid fields')
    return value


def audio_data(value: object) -> bytes:
    if not isinstance(value, str):
        raise ProtocolError('Audio must be a base64 string')
    try:
        return base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raise ProtocolError('Invalid base64 audio') from None


def validate_gemini(message: dict, model: str, direction: str) -> None:
    fields(message, {'setup'})
    setup = fields(message.get('setup'), {'model', 'generationConfig', 'outputAudioTranscription'})
    if setup.get('model') not in (model, 'models/' + model):
        raise ProtocolError('Invalid model')
    generation = fields(setup.get('generationConfig', {}), {'responseModalities', 'translationConfig'})
    if generation.get('responseModalities', ['AUDIO']) != ['AUDIO']:
        raise ProtocolError('Only AUDIO output is supported')
    translation = fields(generation.get('translationConfig', {}), {'targetLanguageCode'})
    if 'targetLanguageCode' in translation:
        target = TARGET_BY_DIRECTION.get(direction)
        if target is None or translation['targetLanguageCode'] != target:
            raise ProtocolError('targetLanguageCode must match the configured backend direction')
    fields(setup.get('outputAudioTranscription', {}), set())


async def receive_json(ws: web.WebSocketResponse, timeout: float) -> dict:
    msg = await asyncio.wait_for(ws.receive(), timeout)
    if msg.type != aiohttp.WSMsgType.TEXT:
        raise ProtocolError('Expected a JSON text message')
    try:
        obj = json.loads(msg.data)
    except (ValueError, TypeError):
        raise ProtocolError('Invalid JSON') from None
    if not isinstance(obj, dict):
        raise ProtocolError('Expected a JSON object')
    return obj


def validate_session(session: object) -> None:
    session = fields(session, {'type', 'audio', 'output_modalities'})
    if session.get('type', 'realtime') != 'realtime':
        raise ProtocolError('Unsupported session type')
    if session.get('output_modalities', ['audio']) != ['audio']:
        raise ProtocolError('Only audio output is supported')
    audio = fields(session.get('audio', {}), {'input', 'output'})
    inp = fields(audio.get('input', {}), {'format', 'turn_detection'})
    out = fields(audio.get('output', {}), {'format'})
    for part in (inp, out):
        if 'format' in part and part['format'] != {'type': 'audio/pcm', 'rate': 24000}:
            raise ProtocolError('Only 24 kHz PCM16 audio is supported')
    if 'turn_detection' in inp and inp['turn_detection'] is not None:
        raise ProtocolError('Automatic turn detection is unsupported')


class Session:
    def __init__(self, ws: web.WebSocketResponse, upstream: LivoiceUpstream,
                 config: GatewayConfig, gemini: bool):
        self.ws, self.upstream, self.config, self.gemini = ws, upstream, config, gemini
        self.resampler = Pcm16Resampler()
        self.ended = False
        self.transcript = ''
        self.response_id = 'resp_' + uuid.uuid4().hex
        self.last_activity = asyncio.get_running_loop().time()
        self.item_id = 'item_' + uuid.uuid4().hex

    async def send_event(self, kind: str, **data: object) -> None:
        await self.ws.send_json({'type': kind, 'event_id': 'event_' + uuid.uuid4().hex, **data})

    async def client_loop(self) -> None:
        while True:
            msg = await receive_json(self.ws, None)
            self.touch()
            if self.gemini:
                fields(msg, {'realtimeInput'})
                realtime = fields(msg.get('realtimeInput'), {'audio', 'audioStreamEnd'})
                if len(realtime) != 1:
                    raise ProtocolError('Send audio or audioStreamEnd')
                if 'audioStreamEnd' in realtime:
                    if realtime['audioStreamEnd'] is not True:
                        raise ProtocolError('audioStreamEnd must be true')
                    await self.end()
                else:
                    audio = fields(realtime['audio'], {'mimeType', 'data'})
                    if audio.get('mimeType') != 'audio/pcm;rate=16000':
                        raise ProtocolError('Expected audio/pcm;rate=16000')
                    data = audio_data(audio.get('data'))
                    if len(data) % 2:
                        raise ProtocolError('PCM16 input must have complete samples')
                    await self.audio(data)
            else:
                kind = msg.get('type')
                if kind == 'session.update':
                    fields(msg, {'type', 'event_id', 'session'})
                    validate_session(msg.get('session'))
                    await self.send_event('session.updated', session=self.session_info())
                elif kind == 'input_audio_buffer.append':
                    fields(msg, {'type', 'event_id', 'audio'})
                    if self.ended:
                        raise ProtocolError('Stream already ended')
                    await self.audio(self.resampler.push(audio_data(msg.get('audio'))))
                elif kind == 'input_audio_buffer.commit':
                    fields(msg, {'type', 'event_id'})
                    if self.resampler.has_partial_sample:
                        raise ProtocolError('PCM16 input ends with an incomplete sample')
                    await self.audio(self.resampler.finish())
                    await self.end()
                    await self.send_event('input_audio_buffer.committed', item_id=self.item_id, previous_item_id=None)
                else:
                    raise ProtocolError('Unsupported event type')

    def touch(self) -> None:
        self.last_activity = asyncio.get_running_loop().time()

    async def idle_watchdog(self) -> None:
        while True:
            remaining = self.config.idle_timeout - (asyncio.get_running_loop().time() - self.last_activity)
            if remaining <= 0:
                raise UpstreamError('Session idle timeout')
            await asyncio.sleep(remaining)

    def session_info(self) -> dict:
        return {'id': 'sess_' + self.response_id[5:], 'object': 'realtime.session',
                'type': 'realtime', 'model': self.config.model,
                'output_modalities': ['audio'], 'audio': {'input': {'format': {'type': 'audio/pcm', 'rate': 24000}, 'turn_detection': None},
                'output': {'format': {'type': 'audio/pcm', 'rate': 24000}}}}

    async def audio(self, data: bytes) -> None:
        if self.ended:
            raise ProtocolError('Stream already ended')
        await self.upstream.send_audio(data)

    async def end(self) -> None:
        if self.ended:
            raise ProtocolError('Stream already ended')
        self.ended = True
        await self.upstream.send_eos()

    async def upstream_loop(self) -> None:
        if not self.gemini:
            await self.send_event('response.created', response={'id': self.response_id, 'object': 'realtime.response', 'status': 'in_progress', 'output': []})
        async for event in self.upstream.events():
            self.touch()
            if event.kind == 'audio':
                data = base64.b64encode(event.pcm).decode('ascii')
                if self.gemini:
                    await self.ws.send_json({'serverContent': {'modelTurn': {'parts': [{'inlineData': {'mimeType': 'audio/pcm;rate=24000', 'data': data}}]}}})
                else:
                    await self.send_event('response.output_audio.delta', response_id=self.response_id, item_id=self.item_id, output_index=0, content_index=0, delta=data)
            elif event.kind == 'text':
                if not event.text.startswith(self.transcript):
                    raise UpstreamError('Upstream transcript is not cumulative')
                delta = event.text[len(self.transcript):]
                self.transcript = event.text
                if delta and self.gemini:
                    await self.ws.send_json({'serverContent': {'outputTranscription': {'text': delta}}})
                elif delta:
                    await self.send_event('response.output_audio_transcript.delta', response_id=self.response_id, item_id=self.item_id, output_index=0, content_index=0, delta=delta)
            elif event.kind == 'limit' or (event.kind == 'done' and isinstance(event.raw, dict) and isinstance(event.raw.get('final'), dict) and event.raw['final'].get('limit_reached')):
                raise UpstreamError('Backend limit reached; translation incomplete')
            elif event.kind == 'error':
                raise UpstreamError('Backend reported an error')
            elif event.kind == 'done':
                if self.gemini:
                    await self.ws.send_json({'serverContent': {'turnComplete': True}})
                else:
                    common = dict(response_id=self.response_id, item_id=self.item_id, output_index=0, content_index=0)
                    await self.send_event('response.output_audio.done', **common)
                    await self.send_event('response.output_audio_transcript.done', transcript=self.transcript, **common)
                    await self.send_event('response.done', response={'id': self.response_id, 'object': 'realtime.response', 'status': 'completed', 'output': []})
                return
        raise UpstreamError('Backend disconnected before done')


async def handler(request: web.Request) -> web.StreamResponse:
    config = request.app['config']
    gemini = request.path == GEMINI_PATH
    if not authenticate(request, config.api_key):
        raise web.HTTPUnauthorized()
    if not gemini and request.query.get('model') != config.model:
        raise web.HTTPBadRequest(text='Invalid model')
    lock = request.app['lock']
    if lock.locked():
        raise web.HTTPServiceUnavailable(text='Backend busy')
    await lock.acquire()
    ws = web.WebSocketResponse(max_msg_size=config.max_msg_size)
    upstream = None
    tasks = []
    async def run_session():
        nonlocal upstream
        await ws.prepare(request)
        if gemini:
            validate_gemini(await receive_json(ws, config.handshake_timeout), config.model, config.direction)
        upstream = await LivoiceUpstream.connect(request.app['http'], url=config.upstream_url,
            direction=config.direction, connect_timeout=config.upstream_connect_timeout,
            idle_timeout=config.idle_timeout, max_msg_size=config.max_msg_size)
        await upstream.wait_ready(config.handshake_timeout)
        session = Session(ws, upstream, config, gemini)
        if gemini:
            await ws.send_json({'setupComplete': {}})
        else:
            await session.send_event('session.created', session=session.session_info())
        tasks.extend([asyncio.create_task(session.client_loop()), asyncio.create_task(session.upstream_loop()), asyncio.create_task(session.idle_watchdog())])
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()

    try:
        await asyncio.wait_for(run_session(), timeout=config.max_session_duration)
    except (ProtocolError, UpstreamError, asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
        if not ws.closed:
            message = str(exc) if isinstance(exc, ProtocolError) or (isinstance(exc, UpstreamError) and str(exc) == 'Backend limit reached; translation incomplete') else 'Backend unavailable or timed out'
            with suppress(ConnectionError, RuntimeError):
                await ws.send_json({'error': {'message': message}} if gemini else {'type': 'error', 'error': {'type': 'invalid_request_error' if isinstance(exc, ProtocolError) else 'server_error', 'message': message}})
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if upstream:
            await upstream.close()
        await ws.close()
        lock.release()
    return ws


def create_app(config: GatewayConfig) -> web.Application:
    """Build an application; the caller owns its lifecycle."""
    app = web.Application()
    app['config'] = config
    app['lock'] = asyncio.Lock()
    app['browser_tickets'] = {}
    app['browser_ticket_lock'] = asyncio.Lock()

    async def client_context(app: web.Application):
        async with aiohttp.ClientSession() as session:
            app['http'] = session
            yield

    app.cleanup_ctx.append(client_context)
    app.router.add_get(GEMINI_PATH, handler)
    app.router.add_get('/v1/realtime', handler)
    app.router.add_get(BROWSER_PATH, browser_websocket)
    app.router.add_post(BROWSER_LOGIN_PATH, browser_login)
    app.router.add_get('/healthz', health)
    for path in STATIC_FILES:
        app.router.add_get(path, static)
    return app
