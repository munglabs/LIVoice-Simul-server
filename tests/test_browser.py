import json
import unittest
from dataclasses import replace

from aiohttp import ClientSession, CookieJar, WSMsgType, web
from aiohttp.test_utils import TestServer

from livoice_gateway.browser import BROWSER_PATH, COOKIE_NAME
from livoice_gateway.config import load_config
from livoice_gateway.server import create_app


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frames = []

        async def backend(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            config = await ws.receive()
            self.frames.append(config.data)
            await ws.send_bytes(
                b'\x00' + json.dumps({
                    'type': 'ready',
                    'in_sample_rate': 16000,
                    'out_sample_rate': 24000,
                }).encode()
            )
            async for message in ws:
                if message.type != WSMsgType.BINARY:
                    continue
                self.frames.append(message.data)
                if message.data == b'\x03':
                    await ws.send_bytes(b'\x01\x01\x00\x02\x00')
                    await ws.send_bytes(b'\x00' + b'{"type":"done"}')
                    break
            return ws

        backend_app = web.Application()
        backend_app.router.add_get('/ws/live', backend)
        self.backend = TestServer(backend_app)
        await self.backend.start_server()
        self.config = replace(
            load_config({'API_KEY': 'test'}),
            upstream_url=str(self.backend.make_url('/ws/live')).replace('http:', 'ws:'),
        )
        self.gateway = TestServer(create_app(self.config))
        await self.gateway.start_server()
        self.client = ClientSession(cookie_jar=CookieJar(unsafe=True))
        self.origin = str(self.gateway.make_url('/').origin())

    async def asyncTearDown(self):
        await self.client.close()
        await self.gateway.close()
        await self.backend.close()

    def url(self, path):
        return self.gateway.make_url(path)

    async def login(self, key='test', direction='en2zh'):
        return await self.client.post(
            self.url('/browser/session'),
            json={'apiKey': key, 'direction': direction},
            headers={'Origin': self.origin},
        )

    async def test_static_ui_and_health_are_available(self):
        async with self.client.get(self.url('/')) as response:
            self.assertEqual(response.status, 200)
            body = await response.text()
            self.assertIn('id="direction"', body)
            self.assertIn('value="en2zh"', body)
        async with self.client.get(self.url('/healthz')) as response:
            self.assertEqual(response.status, 200)
            payload = await response.json()
            self.assertTrue(payload['ready'])
            self.assertIn('en2zh', payload['directions'])

    async def test_login_rejects_bad_key_direction_and_origin(self):
        async with await self.login(key='wrong') as response:
            self.assertEqual(response.status, 401)
        async with await self.login(direction='unsupported') as response:
            self.assertEqual(response.status, 400)
        async with self.client.post(
            self.url('/browser/session'),
            json={'apiKey': 'test', 'direction': 'en2zh'},
            headers={'Origin': 'https://attacker.invalid'},
        ) as response:
            self.assertEqual(response.status, 403)

    async def test_browser_roundtrip_direction_and_one_time_cookie(self):
        async with await self.login() as response:
            self.assertEqual(response.status, 200)
            cookie = response.cookies[COOKIE_NAME]
            self.assertTrue(cookie['httponly'])
            self.assertEqual(cookie['path'], BROWSER_PATH)

        async with self.client.ws_connect(
            self.url(BROWSER_PATH), headers={'Origin': self.origin}
        ) as ws:
            await ws.send_bytes(b'\x00' + json.dumps({'direction': 'en2zh'}).encode())
            ready = await ws.receive()
            self.assertEqual(ready.type, WSMsgType.BINARY)
            self.assertEqual(json.loads(ready.data[1:])['type'], 'ready')
            await ws.send_bytes(b'\x01\x01\x00')
            await ws.send_bytes(b'\x03')
            while True:
                message = await ws.receive()
                self.assertEqual(message.type, WSMsgType.BINARY)
                if message.data[:1] == b'\x00':
                    event = json.loads(message.data[1:])
                    if event.get('type') == 'done':
                        break

        self.assertEqual(json.loads(self.frames[0][1:]), {'direction': 'en2zh'})
        self.assertEqual(self.frames[1:], [b'\x01\x01\x00', b'\x03'])
        with self.assertRaises(Exception) as raised:
            await self.client.ws_connect(
                self.url(BROWSER_PATH), headers={'Origin': self.origin}
            )
        self.assertEqual(getattr(raised.exception, 'status', None), 401)

    async def test_browser_rejects_direction_mismatch(self):
        async with await self.login(direction='en2zh') as response:
            self.assertEqual(response.status, 200)
        async with self.client.ws_connect(
            self.url(BROWSER_PATH), headers={'Origin': self.origin}
        ) as ws:
            await ws.send_bytes(b'\x00' + json.dumps({'direction': 'zh2en'}).encode())
            message = await ws.receive()
            self.assertEqual(message.type, WSMsgType.BINARY)
            self.assertEqual(json.loads(message.data[1:])['event'], 'error')
        self.assertEqual(self.frames, [])


if __name__ == '__main__':
    unittest.main()
