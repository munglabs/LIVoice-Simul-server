import asyncio
import base64
import json
import unittest
from dataclasses import replace

from aiohttp import ClientSession, WSMsgType, web
from aiohttp.test_utils import TestServer

from livoice_gateway.config import ConfigError, load_config
from livoice_gateway.resampler import Pcm16Resampler
from livoice_gateway.server import GEMINI_PATH, create_app


class GatewayTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frames = []
        self.fail = False
        async def backend(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            config = await ws.receive()
            self.frames.append(config.data)
            if self.fail:
                await ws.close()
                return ws
            await ws.send_bytes(b'\x00' + json.dumps({'type': 'ready', 'in_sample_rate': 16000, 'out_sample_rate': 24000}).encode())
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    self.frames.append(msg.data)
                    if msg.data == b'\x03':
                        await ws.send_bytes(b'\x01\x01\x00\x02\x00')
                        for text in ('hello', 'hello world'):
                            await ws.send_bytes(b'\x00' + json.dumps({'type': 'text', 'text': text}).encode())
                        await ws.send_bytes(b'\x00' + b'{"type":"done"}')
                        break
            return ws
        app = web.Application()
        app.router.add_get('/ws/live', backend)
        self.backend = TestServer(app)
        await self.backend.start_server()
        self.config = replace(load_config({'API_KEY': 'test', 'LIVOICE_MODEL': 'custom'}), upstream_url=str(self.backend.make_url('/ws/live')).replace('http:', 'ws:'))
        self.gateway = TestServer(create_app(self.config))
        await self.gateway.start_server()
        self.client = ClientSession()

    async def asyncTearDown(self):
        await self.client.close()
        await self.gateway.close()
        await self.backend.close()

    def url(self, path):
        return self.gateway.make_url(path)

    async def test_auth_and_model(self):
        for headers in ({}, {'Authorization': 'Bearer wrong'}):
            async with self.client.get(self.url('/v1/realtime?model=custom'), headers=headers) as response:
                self.assertEqual(response.status, 401)
        async with self.client.get(self.url('/v1/realtime?model=wrong'), headers={'Authorization': 'Bearer test'}) as response:
            self.assertEqual(response.status, 400)
        self.assertEqual(self.frames, [])

    async def test_gemini_roundtrip_and_eos(self):
        async with self.client.ws_connect(self.url(GEMINI_PATH), headers={'x-goog-api-key': 'test'}) as ws:
            await ws.send_json({'setup': {'model': 'models/custom', 'generationConfig': {'responseModalities': ['AUDIO'], 'translationConfig': {'targetLanguageCode': 'en'}}, 'outputAudioTranscription': {}}})
            self.assertEqual(await ws.receive_json(), {'setupComplete': {}})
            await ws.send_json({'realtimeInput': {'audio': {'mimeType': 'audio/pcm;rate=16000', 'data': base64.b64encode(b'\x01\x00').decode()}}})
            await ws.send_json({'realtimeInput': {'audioStreamEnd': True}})
            events = [await ws.receive_json() for _ in range(4)]
        self.assertEqual(json.loads(self.frames[0][1:]), {'direction': 'zh2en'})
        self.assertEqual(self.frames[1:], [b'\x01\x01\x00', b'\x03'])
        self.assertEqual(base64.b64decode(events[0]['serverContent']['modelTurn']['parts'][0]['inlineData']['data']), b'\x01\x00\x02\x00')
        self.assertEqual(''.join(e['serverContent']['outputTranscription']['text'] for e in events[1:3]), 'hello world')
        self.assertTrue(events[3]['serverContent']['turnComplete'])

    async def test_openai_roundtrip_and_eos(self):
        async with self.client.ws_connect(self.url('/v1/realtime?model=custom'), headers={'Authorization': 'Bearer test'}) as ws:
            self.assertEqual((await ws.receive_json())['type'], 'session.created')
            self.assertEqual((await ws.receive_json())['type'], 'response.created')
            pcm = bytes(range(12))
            for chunk in (pcm[:3], pcm[3:7], pcm[7:]):
                await ws.send_json({'type': 'input_audio_buffer.append', 'audio': base64.b64encode(chunk).decode()})
            await ws.send_json({'type': 'input_audio_buffer.commit'})
            events = []
            while True:
                event = await ws.receive_json()
                events.append(event)
                if event['type'] == 'response.done':
                    break
        converter = Pcm16Resampler()
        expected = converter.push(pcm) + converter.finish()
        self.assertEqual(b''.join(f[1:] for f in self.frames[1:-1]), expected)
        self.assertEqual(self.frames[-1], b'\x03')
        self.assertEqual(base64.b64decode(next(e['delta'] for e in events if e['type'] == 'response.output_audio.delta')), b'\x01\x00\x02\x00')
        self.assertEqual(next(e['transcript'] for e in events if e['type'] == 'response.output_audio_transcript.done'), 'hello world')

    async def test_unsupported_setup_and_events(self):
        async with self.client.ws_connect(self.url(GEMINI_PATH), headers={'x-goog-api-key': 'test'}) as ws:
            await ws.send_json({'setup': {'model': 'custom', 'tools': []}})
            self.assertIn('error', await ws.receive_json())
        async with self.client.ws_connect(self.url('/v1/realtime?model=custom'), headers={'Authorization': 'Bearer test'}) as ws:
            await ws.receive_json()
            await ws.receive_json()
            await ws.send_json({'type': 'session.update', 'session': {'instructions': 'ignore'}})
            self.assertEqual((await ws.receive_json())['type'], 'error')

    async def test_backend_failure(self):
        self.fail = True
        async with self.client.ws_connect(self.url(GEMINI_PATH), headers={'Authorization': 'Bearer test'}) as ws:
            await ws.send_json({'setup': {'model': 'custom'}})
            self.assertIn('error', await ws.receive_json())

    async def test_busy_session_released_on_disconnect(self):
        ws = await self.client.ws_connect(self.url(GEMINI_PATH), headers={'Authorization': 'Bearer test'})
        await ws.send_json({'setup': {'model': 'custom'}})
        await ws.receive_json()
        async with self.client.get(self.url('/v1/realtime?model=custom'), headers={'Authorization': 'Bearer test'}) as response:
            self.assertEqual(response.status, 503)
        await ws.close()
        for _ in range(100):
            if not self.gateway.app['lock'].locked():
                break
            await asyncio.sleep(.01)
        self.assertFalse(self.gateway.app['lock'].locked())


class UnitTests(unittest.TestCase):
    def test_key_required(self):
        with self.assertRaises(ConfigError):
            load_config({})

    def test_resampling_independent_of_chunk_boundaries(self):
        pcm = bytes(range(100))
        one = Pcm16Resampler()
        expected = one.push(pcm) + one.finish()
        split = Pcm16Resampler()
        actual = b''.join(split.push(pcm[i:i+3]) for i in range(0, len(pcm), 3)) + split.finish()
        self.assertEqual(actual, expected)

class SocketFreeProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_openai_stream_frames_and_output(self):
        from livoice_gateway.server import Session
        from livoice_gateway.upstream import UpstreamEvent
        class Socket:
            def __init__(self):
                self.sent = []
            async def send_json(self, event):
                self.sent.append(event)
        class Backend:
            def __init__(self):
                self.frames = []
            async def send_audio(self, data):
                self.frames.append(b'\x01' + data)
            async def send_eos(self):
                self.frames.append(b'\x03')
            async def events(self):
                yield UpstreamEvent(kind='audio', pcm=b'\x01\x00')
                yield UpstreamEvent(kind='text', text='a')
                yield UpstreamEvent(kind='text', text='abc')
                yield UpstreamEvent(kind='done')
        socket, backend = Socket(), Backend()
        session = Session(socket, backend, load_config({'API_KEY': 'test'}), False)
        await session.audio(b'\x02\x00')
        await session.end()
        await session.upstream_loop()
        self.assertEqual(backend.frames, [b'\x01\x02\x00', b'\x03'])
        self.assertEqual(''.join(e['delta'] for e in socket.sent if e['type'] == 'response.output_audio_transcript.delta'), 'abc')
        self.assertEqual(socket.sent[-1]['type'], 'response.done')

    async def test_setup_rejects_unsupported_and_wrong_model(self):
        from livoice_gateway.server import ProtocolError, validate_gemini, validate_session
        validate_gemini({'setup': {'model': 'models/custom'}}, 'custom', 'zh2en')
        with self.assertRaises(ProtocolError):
            validate_gemini({'setup': {'model': 'wrong'}}, 'custom', 'zh2en')
        with self.assertRaises(ProtocolError):
            validate_gemini({'setup': {'model': 'custom', 'tools': []}}, 'custom', 'zh2en')
        with self.assertRaises(ProtocolError):
            validate_session({'instructions': 'unsupported'})
        with self.assertRaises(ProtocolError):
            validate_session({'audio': {'input': {'turn_detection': {'type': 'server_vad'}}}})

    async def test_gemini_translation_config_validates_direction_and_options(self):
        from livoice_gateway.server import ProtocolError, validate_gemini

        def setup(translation):
            return {'setup': {'model': 'custom', 'generationConfig': {'translationConfig': translation}}}

        for direction, target in [('zh2en', 'en'), ('en2zh', 'zh'), ('en2ja', 'ja'), ('zh2ko', 'ko')]:
            with self.subTest(direction=direction):
                validate_gemini(setup({'targetLanguageCode': target}), 'custom', direction)
        validate_gemini(setup({}), 'custom', 'zh2en')
        for direction, translation in [
            ('zh2en', {'targetLanguageCode': 'zh'}),
            ('zh2en', {'targetLanguageCode': 'en-US'}),
            ('zh2en', {'targetLanguageCode': None}),
            ('unknown', {'targetLanguageCode': 'en'}),
            ('zh2en', {'echoTargetLanguage': True}),
            ('zh2en', {'echoTargetLanguage': False}),
            ('zh2en', {'targetLanguageCode': 'en', 'extra': 1}),
            ('zh2en', None),
        ]:
            with self.subTest(direction=direction, translation=translation), self.assertRaises(ProtocolError):
                validate_gemini(setup(translation), 'custom', direction)

    async def test_upstream_ready_failure_is_reported(self):
        from livoice_gateway.upstream import LivoiceUpstream, UpstreamError
        class Closed:
            async def receive(self):
                class Message:
                    type = WSMsgType.CLOSED
                return Message()
        upstream = LivoiceUpstream(Closed(), 'zh2en')
        upstream._idle_timeout = 1
        with self.assertRaises(UpstreamError):
            await upstream.wait_ready(1)

    async def test_gemini_client_messages_forward_audio_and_eos(self):
        from livoice_gateway.server import ProtocolError, Session
        class Socket:
            def __init__(self):
                self.messages = iter([
                    {'realtimeInput': {'audio': {'mimeType': 'audio/pcm;rate=16000', 'data': 'AQA='}}},
                    {'realtimeInput': {'audioStreamEnd': True}},
                    {'realtimeInput': {'audioStreamEnd': True}},
                ])
            async def receive(self):
                class Message:
                    type = WSMsgType.TEXT
                message = Message()
                message.data = json.dumps(next(self.messages))
                return message
        class Backend:
            def __init__(self):
                self.frames = []
            async def send_audio(self, data):
                self.frames.append(b'\x01' + data)
            async def send_eos(self):
                self.frames.append(b'\x03')
        backend = Backend()
        session = Session(Socket(), backend, load_config({'API_KEY': 'test'}), True)
        with self.assertRaises(ProtocolError):
            await session.client_loop()
        self.assertEqual(backend.frames, [b'\x01\x01\x00', b'\x03'])

    async def test_openai_client_odd_chunk_boundaries_and_commit(self):
        from livoice_gateway.server import ProtocolError, Session
        pcm = bytes(range(12))
        class Socket:
            def __init__(self):
                self.events = []
                self.messages = iter([
                    *({'type': 'input_audio_buffer.append', 'audio': base64.b64encode(chunk).decode()} for chunk in (pcm[:3], pcm[3:7], pcm[7:])),
                    {'type': 'input_audio_buffer.commit'},
                    {'type': 'response.create'},
                ])
            async def receive(self):
                class Message:
                    type = WSMsgType.TEXT
                message = Message()
                message.data = json.dumps(next(self.messages))
                return message
            async def send_json(self, event):
                self.events.append(event)
        class Backend:
            def __init__(self):
                self.frames = []
            async def send_audio(self, data):
                if data:
                    self.frames.append(b'\x01' + data)
            async def send_eos(self):
                self.frames.append(b'\x03')
        backend, socket = Backend(), Socket()
        session = Session(socket, backend, load_config({'API_KEY': 'test'}), False)
        with self.assertRaises(ProtocolError):
            await session.client_loop()
        converter = Pcm16Resampler()
        self.assertEqual(b''.join(frame[1:] for frame in backend.frames[:-1]), converter.push(pcm) + converter.finish())
        self.assertEqual(backend.frames[-1], b'\x03')
        self.assertEqual(socket.events[0]['type'], 'input_audio_buffer.committed')

    async def test_upstream_audio_frame_limit_and_alignment(self):
        from livoice_gateway.upstream import LivoiceUpstream, UpstreamError
        class Socket:
            closed = False
            def __init__(self): self.frames = []
            async def send_bytes(self, data): self.frames.append(data)
        socket = Socket()
        upstream = LivoiceUpstream(socket, 'zh2en')
        pcm = bytes(range(256)) * 600
        await upstream.send_audio(pcm)
        self.assertEqual(b''.join(frame[1:] for frame in socket.frames), pcm)
        self.assertTrue(all(frame[0] == 1 and len(frame) <= 65536 and len(frame[1:]) % 2 == 0 for frame in socket.frames))
        with self.assertRaises(UpstreamError):
            await upstream.send_audio(b'x')

    async def test_limit_events_never_complete(self):
        from livoice_gateway.server import Session
        from livoice_gateway.upstream import UpstreamError, event_from_object
        for gemini in (True, False):
            for obj in ({'type': 'limit'}, {'type': 'done', 'final': {'limit_reached': True}}):
                with self.subTest(gemini=gemini, obj=obj):
                    class Socket:
                        def __init__(self): self.sent = []
                        async def send_json(self, event): self.sent.append(event)
                    class Backend:
                        async def events(self): yield event_from_object(obj)
                    socket = Socket()
                    session = Session(socket, Backend(), load_config({'API_KEY': 'test'}), gemini)
                    with self.assertRaisesRegex(UpstreamError, 'translation incomplete'):
                        await session.upstream_loop()
                    self.assertFalse(any(e.get('type') == 'response.done' or e.get('serverContent', {}).get('turnComplete') for e in socket.sent))

    async def test_ready_requires_expected_rates(self):
        from livoice_gateway.upstream import LivoiceUpstream, UpstreamError
        class Socket:
            def __init__(self, obj): self.obj = obj
            async def receive(self):
                return type('Message', (), {'type': WSMsgType.TEXT, 'data': json.dumps(self.obj)})()
        for rates in ({'in_sample_rate': 16000, 'out_sample_rate': 24000}, {}, {'in_sample_rate': 24000, 'out_sample_rate': 24000}, {'in_sample_rate': 16000, 'out_sample_rate': True}):
            upstream = LivoiceUpstream(Socket({'type': 'ready', **rates}), 'zh2en')
            if rates == {'in_sample_rate': 16000, 'out_sample_rate': 24000}:
                await upstream.wait_ready(1)
            else:
                with self.assertRaises(UpstreamError): await upstream.wait_ready(1)

    async def test_shared_activity_prevents_idle_timeout_then_expires(self):
        from livoice_gateway.server import Session
        from livoice_gateway.upstream import UpstreamError
        session = Session(object(), object(), replace(load_config({'API_KEY': 'test'}), idle_timeout=.08), True)
        watchdog = asyncio.create_task(session.idle_watchdog())
        for _ in range(4):
            await asyncio.sleep(.03)
            session.touch()
            self.assertFalse(watchdog.done())
        with self.assertRaisesRegex(UpstreamError, 'idle timeout'):
            await asyncio.wait_for(watchdog, .3)

    async def test_example_rejects_same_file_and_links(self):
        import importlib.util
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        spec = importlib.util.spec_from_file_location('example_client', Path(__file__).resolve().parents[1] / 'examples/client.py')
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'input'
            source.write_bytes(b'original')
            link = Path(directory) / 'link'
            link.symlink_to(source)
            hardlink = Path(directory) / 'hardlink'
            hardlink.hardlink_to(source)
            for output in (source, link, hardlink):
                with self.assertRaisesRegex(ValueError, 'different files'):
                    await client.run(SimpleNamespace(input=source, output=output))
                self.assertEqual(source.read_bytes(), b'original')

    async def test_session_duration_config_is_positive_and_finite(self):
        for value in ('0', '-1', 'inf', 'nan'):
            with self.assertRaises(ConfigError):
                load_config({'API_KEY': 'test', 'LIVOICE_MAX_SESSION_DURATION': value})
        self.assertEqual(load_config({'API_KEY': 'test', 'LIVOICE_MAX_SESSION_DURATION': '2.5'}).max_session_duration, 2.5)

    async def test_either_direction_keeps_session_active(self):
        from livoice_gateway.server import Session
        from livoice_gateway.upstream import UpstreamError, UpstreamEvent
        for direction in ('client', 'backend'):
            with self.subTest(direction=direction):
                class Socket:
                    async def receive(self):
                        if direction == 'client':
                            await asyncio.sleep(.02)
                            return type('Message', (), {'type': WSMsgType.TEXT, 'data': json.dumps({'type': 'session.update', 'session': {}})})()
                        await asyncio.Event().wait()
                    async def send_json(self, event): pass
                class Backend:
                    async def events(self):
                        if direction == 'backend':
                            while True:
                                await asyncio.sleep(.02)
                                yield UpstreamEvent(kind='text', text='hello')
                        await asyncio.Event().wait()
                        yield
                session = Session(Socket(), Backend(), replace(load_config({'API_KEY': 'test'}), idle_timeout=.06), False)
                tasks = [asyncio.create_task(session.client_loop()), asyncio.create_task(session.upstream_loop()), asyncio.create_task(session.idle_watchdog())]
                try:
                    await asyncio.sleep(.17)
                    self.assertTrue(all(not task.done() for task in tasks))
                    tasks[0 if direction == 'client' else 1].cancel()
                    with self.assertRaisesRegex(UpstreamError, 'idle timeout'):
                        await asyncio.wait_for(tasks[2], .2)
                finally:
                    for task in tasks: task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

    async def test_handler_enforces_overall_deadline_despite_activity(self):
        from unittest.mock import patch
        from livoice_gateway.server import handler
        class Socket:
            closed = False
            def __init__(self, **kwargs): self.sent = []
            async def prepare(self, request): pass
            async def send_json(self, event): self.sent.append(event)
            async def receive(self):
                await asyncio.sleep(.01)
                return type('Message', (), {'type': WSMsgType.TEXT, 'data': json.dumps({'type': 'session.update', 'session': {}})})()
            async def close(self): self.closed = True
        class Backend:
            async def wait_ready(self, timeout): pass
            async def close(self): self.closed = True
            async def events(self):
                await asyncio.Event().wait()
                yield
        backend = Backend()
        async def connect(*args, **kwargs): return backend
        config = replace(load_config({'API_KEY': 'test'}), idle_timeout=.1, max_session_duration=.12)
        lock = asyncio.Lock()
        request = type('Request', (), {'app': {'config': config, 'lock': lock, 'http': object()}, 'path': '/v1/realtime', 'query': {'model': config.model}, 'headers': {'Authorization': 'Bearer test'}})()
        with patch('livoice_gateway.server.web.WebSocketResponse', Socket), patch('livoice_gateway.server.LivoiceUpstream.connect', connect):
            socket = await asyncio.wait_for(handler(request), 1)
        self.assertTrue(any(e.get('type') == 'error' for e in socket.sent))
        self.assertTrue(backend.closed)
        self.assertFalse(lock.locked())
