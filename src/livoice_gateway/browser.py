"""Authenticated browser UI and binary WebSocket relay for LIVoice.

The browser exchanges its API key for a short-lived, one-time cookie at
``POST /browser/session``. The WebSocket then uses that cookie, so the API key
is never placed in a WebSocket URL. The relay uses the same upstream binary
protocol and the same application lock as the Gemini/OpenAI adapters.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import WSMsgType, web

from .auth import key_matches
from .directions import TARGET_BY_DIRECTION
from .upstream import FRAME_CONFIG

BROWSER_PATH = '/ws/browser'
BROWSER_LOGIN_PATH = '/browser/session'
COOKIE_NAME = 'livoice_browser_session'
TICKET_TTL_SECONDS = 300
STATIC_ROOT = Path(__file__).with_name('static')
STATIC_FILES = {
    '/': 'index.html',
    '/index.html': 'index.html',
    '/style.css': 'style.css',
    '/app.js': 'app.js',
    '/capture-worklet.js': 'capture-worklet.js',
}


def same_origin(request: web.Request) -> bool:
    """Allow browser-session requests only from the serving origin."""
    origin = request.headers.get('Origin')
    if not origin:
        return False
    try:
        parsed = urlsplit(origin)
        return (
            parsed.scheme in ('http', 'https')
            and parsed.netloc == request.host
            and not parsed.path
            and not parsed.query
            and not parsed.fragment
            and parsed.username is None
        )
    except ValueError:
        return False


async def static(request: web.Request) -> web.FileResponse:
    """Serve the dependency-free browser application."""
    return web.FileResponse(
        STATIC_ROOT / STATIC_FILES[request.path],
        headers={'Cache-Control': 'no-store'},
    )


async def health(request: web.Request) -> web.Response:
    """Report gateway configuration without exposing credentials."""
    config = request.app['config']
    return web.json_response({
        'ready': True,
        'model': config.model,
        'default_direction': config.direction,
        'directions': list(TARGET_BY_DIRECTION),
    })


def _purge_expired(tickets: dict, now: float) -> None:
    for token, entry in list(tickets.items()):
        if entry['expires'] <= now:
            del tickets[token]


async def _issue_ticket(request: web.Request, direction: str) -> str:
    token = secrets.token_urlsafe(32)
    async with request.app['browser_ticket_lock']:
        tickets = request.app['browser_tickets']
        _purge_expired(tickets, time.monotonic())
        tickets[token] = {
            'direction': direction,
            'expires': time.monotonic() + TICKET_TTL_SECONDS,
        }
    return token


async def _consume_ticket(request: web.Request) -> str | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return None
    async with request.app['browser_ticket_lock']:
        tickets = request.app['browser_tickets']
        _purge_expired(tickets, time.monotonic())
        entry = tickets.pop(token, None)
    return entry['direction'] if entry else None


def _error_frame(message: str) -> bytes:
    payload = json.dumps({'event': 'error', 'ok': False, 'error': message}).encode()
    return b'\x00' + payload


async def browser_login(request: web.Request) -> web.Response:
    """Exchange an API key and direction for a one-time browser cookie."""
    if not same_origin(request):
        raise web.HTTPForbidden(text='Invalid origin')
    try:
        body = await request.text()
        if len(body) > 4096:
            raise ValueError('Request too large')
        payload = json.loads(body)
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text='Invalid JSON') from None
    if not isinstance(payload, dict) or set(payload) != {'apiKey', 'direction'}:
        raise web.HTTPBadRequest(text='Expected apiKey and direction')
    api_key = payload['apiKey']
    direction = payload['direction']
    if not isinstance(api_key, str) or not isinstance(direction, str):
        raise web.HTTPBadRequest(text='Invalid credentials')
    if direction not in TARGET_BY_DIRECTION:
        raise web.HTTPBadRequest(text='Unsupported translation direction')
    if not key_matches(api_key, request.app['config'].api_key):
        raise web.HTTPUnauthorized(text='Invalid API key')
    ticket = await _issue_ticket(request, direction)
    response = web.json_response({'ok': True, 'direction': direction})
    response.headers['Cache-Control'] = 'no-store'
    response.set_cookie(
        COOKIE_NAME,
        ticket,
        max_age=TICKET_TTL_SECONDS,
        httponly=True,
        secure=request.secure,
        samesite='Strict',
        path=BROWSER_PATH,
    )
    return response


async def _relay(source, target) -> None:
    async for message in source:
        if message.type == WSMsgType.BINARY:
            await target.send_bytes(message.data)
        elif message.type == WSMsgType.TEXT:
            await target.send_str(message.data)
        elif message.type in (
            WSMsgType.CLOSE,
            WSMsgType.CLOSING,
            WSMsgType.CLOSED,
            WSMsgType.ERROR,
        ):
            return


async def browser_websocket(request: web.Request) -> web.WebSocketResponse:
    """Relay one authenticated browser session to the LIVoice backend."""
    if not same_origin(request):
        raise web.HTTPForbidden(text='Invalid origin')
    direction = await _consume_ticket(request)
    if direction is None:
        raise web.HTTPUnauthorized(text='Invalid or expired browser session')
    config = request.app['config']
    lock = request.app['lock']
    if lock.locked():
        raise web.HTTPServiceUnavailable(text='Backend busy')
    await lock.acquire()
    ws = web.WebSocketResponse(max_msg_size=config.max_msg_size)
    backend = None
    tasks = []
    try:
        await ws.prepare(request)
        opening = await asyncio.wait_for(ws.receive(), timeout=config.handshake_timeout)
        if opening.type != WSMsgType.BINARY or not opening.data.startswith(FRAME_CONFIG):
            raise ValueError('Expected a binary browser configuration')
        try:
            payload = json.loads(opening.data[len(FRAME_CONFIG):])
        except (ValueError, TypeError):
            raise ValueError('Invalid browser configuration') from None
        if (
            not isinstance(payload, dict)
            or set(payload) != {'direction'}
            or payload['direction'] != direction
        ):
            raise ValueError('Direction does not match the browser session')
        backend = await asyncio.wait_for(
            request.app['http'].ws_connect(
                config.upstream_url,
                max_msg_size=config.max_msg_size,
                autoping=True,
            ),
            timeout=config.upstream_connect_timeout,
        )
        await backend.send_bytes(opening.data)
        tasks = [
            asyncio.create_task(_relay(ws, backend)),
            asyncio.create_task(_relay(backend, ws)),
        ]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    except ValueError:
        if not ws.closed:
            with suppress(ConnectionError, RuntimeError):
                await ws.send_bytes(_error_frame('Invalid browser session configuration'))
    except (asyncio.TimeoutError, aiohttp.ClientError, OSError):
        if not ws.closed:
            with suppress(ConnectionError, RuntimeError):
                await ws.send_bytes(_error_frame('Backend unavailable or timed out'))
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if backend is not None:
            with suppress(ConnectionError, RuntimeError):
                await backend.close()
        with suppress(ConnectionError, RuntimeError):
            await ws.close()
        lock.release()
    return ws
