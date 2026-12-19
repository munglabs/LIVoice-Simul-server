"""Client for the already-running LIVoice backend.

Upstream binary WebSocket protocol (``ws://127.0.0.1:18765/ws/live``):

* client -> upstream config: ``b"\\x00"`` + JSON ``{"direction": "zh2en"}``
* client -> upstream audio:  ``b"\\x01"`` + raw 16 kHz mono little-endian
  signed PCM16
* client -> upstream end:    ``b"\\x03"`` (EOS, single byte frame)
* upstream -> client audio:  ``b"\\x01"`` + 24 kHz PCM16
* upstream -> client events: ``b"\\x00"`` + JSON with a discriminator for
  ``ready`` / ``text`` (cumulative transcript) / ``done`` / ``error``.

The exact upstream JSON schema is not formally specified, so parsing is
deliberately defensive: the event kind is read from ``type``/``event``/
``status``/``state`` and text/error payloads from a small set of common
key names. Unknown frames are logged and ignored, never guessed at.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Union

import aiohttp

FRAME_CONFIG = b"\x00"
FRAME_AUDIO = b"\x01"
FRAME_EOS = b"\x03"
MAX_AUDIO_PAYLOAD = 65534

logger = logging.getLogger("livoice_gateway.upstream")

_READY_KINDS = frozenset({"ready"})
_TEXT_KINDS = frozenset({"text", "transcript"})
_DONE_KINDS = frozenset({"done", "complete", "completed", "finished", "end"})
_ERROR_KINDS = frozenset({"error", "failed", "failure", "exception"})
_TEXT_KEYS = ("text", "transcript", "content", "delta", "data")
_KIND_KEYS = ("type", "event", "status", "state")


class UpstreamError(Exception):
    """Raised when the upstream connection fails or misbehaves."""


@dataclass(frozen=True)
class UpstreamEvent:
    kind: str  # "ready" | "text" | "done" | "error" | "audio"
    pcm: bytes = b""
    text: str = ""
    error: str = ""
    raw: Any = field(default=None, repr=False)


def _first_string(obj: dict, keys: tuple) -> str:
    for key in keys:
        value = obj.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def event_from_object(obj: Any) -> Optional[UpstreamEvent]:
    """Map a parsed upstream JSON object to an :class:`UpstreamEvent`."""
    if not isinstance(obj, dict):
        logger.warning("ignoring upstream JSON event that is not an object")
        return None

    kind = ""
    for key in _KIND_KEYS:
        value = obj.get(key)
        if isinstance(value, str) and value.strip():
            kind = value.strip().lower()
            break

    if kind in _READY_KINDS:
        return UpstreamEvent(kind="ready", raw=obj)
    if kind in _TEXT_KINDS:
        text = _first_string(obj, _TEXT_KEYS)
        if not text:
            logger.warning("ignoring upstream text event without a text payload")
            return None
        return UpstreamEvent(kind="text", text=text, raw=obj)
    if kind == "limit":
        return UpstreamEvent(kind="limit", raw=obj)
    if kind in _DONE_KINDS:
        return UpstreamEvent(kind="done", raw=obj)
    if kind in _ERROR_KINDS:
        error = obj.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("error")
            error = message if isinstance(message, str) else json.dumps(error)
        if not isinstance(error, str) or not error:
            error = _first_string(obj, ("message", "detail")) or "unknown upstream error"
        return UpstreamEvent(kind="error", error=error, raw=obj)

    logger.warning("ignoring upstream event with unknown kind %r", kind or "<none>")
    return None


def event_from_json(data: Union[bytes, str]) -> Optional[UpstreamEvent]:
    try:
        obj = json.loads(data)
    except (ValueError, TypeError):
        logger.warning("ignoring upstream frame with invalid JSON")
        return None
    return event_from_object(obj)


def parse_upstream_frame(data: bytes) -> Optional[UpstreamEvent]:
    """Parse one binary upstream frame into an event (or ``None``)."""
    if not data:
        logger.warning("ignoring empty upstream frame")
        return None
    tag, payload = data[0], data[1:]
    if tag == 0x01:
        if len(payload) % 2:
            logger.warning("upstream audio frame has odd length; dropping last byte")
            payload = payload[:-1]
        return UpstreamEvent(kind="audio", pcm=payload)
    if tag == 0x00:
        return event_from_json(payload)
    logger.warning("ignoring upstream frame with unknown type byte 0x%02x", tag)
    return None


class LivoiceUpstream:
    """One connection to the LIVoice backend, bound to one client session."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse, direction: str):
        self._ws = ws
        self._direction = direction
        self._eos_sent = False
        self.saw_done = False

    @classmethod
    async def connect(
        cls,
        http_session: aiohttp.ClientSession,
        *,
        url: str,
        direction: str,
        connect_timeout: float,
        idle_timeout: float = 0.0,
        max_msg_size: int = 4 * 1024 * 1024,
    ) -> "LivoiceUpstream":
        ws = await asyncio.wait_for(
            http_session.ws_connect(url, max_msg_size=max_msg_size, autoping=True),
            timeout=connect_timeout,
        )
        upstream = cls(ws, direction)
        upstream._idle_timeout = idle_timeout
        try:
            await upstream.send_config()
        except Exception:
            await upstream.close()
            raise
        return upstream

    @property
    def closed(self) -> bool:
        return self._ws.closed

    @property
    def close_code(self) -> Optional[int]:
        return self._ws.close_code

    async def send_config(self) -> None:
        payload = json.dumps({"direction": self._direction}).encode("utf-8")
        await self._send_bytes(FRAME_CONFIG + payload)

    async def send_audio(self, pcm16: bytes) -> None:
        if self._eos_sent:
            raise UpstreamError("cannot send audio after EOS")
        if not pcm16:
            return
        if len(pcm16) % 2:
            raise UpstreamError("PCM16 input must have complete samples")
        for offset in range(0, len(pcm16), MAX_AUDIO_PAYLOAD):
            await self._send_bytes(FRAME_AUDIO + pcm16[offset:offset + MAX_AUDIO_PAYLOAD])

    async def send_eos(self) -> None:
        if self._eos_sent:
            logger.debug("EOS already sent; ignoring duplicate")
            return
        self._eos_sent = True
        await self._send_bytes(FRAME_EOS)

    async def _send_bytes(self, data: bytes) -> None:
        if self._ws.closed:
            raise UpstreamError("upstream websocket is closed")
        try:
            await self._ws.send_bytes(data)
        except (ConnectionResetError, aiohttp.ClientError) as exc:
            raise UpstreamError(f"failed to send to upstream: {exc}") from exc

    async def wait_ready(self, timeout: float) -> None:
        """Block until the backend announces ``ready`` (after config was sent)."""

        async def _wait() -> None:
            async for event in self.events():
                if event.kind == "ready":
                    if (not isinstance(event.raw, dict)
                            or type(event.raw.get("in_sample_rate")) is not int
                            or event.raw["in_sample_rate"] != 16000
                            or type(event.raw.get("out_sample_rate")) is not int
                            or event.raw["out_sample_rate"] != 24000):
                        raise UpstreamError("Invalid upstream sample rates")
                    return
                raise UpstreamError(
                    f"unexpected upstream event {event.kind!r} before ready"
                )
            raise UpstreamError("upstream closed before ready")

        try:
            await asyncio.wait_for(_wait(), timeout)
        except asyncio.TimeoutError:
            raise UpstreamError(
                f"timed out after {timeout}s waiting for upstream ready"
            ) from None

    async def events(self) -> AsyncIterator[UpstreamEvent]:
        """Yield parsed upstream events; stops after ``done`` or close."""
        while True:
            msg = await self._ws.receive()
            if msg.type == aiohttp.WSMsgType.BINARY:
                event = parse_upstream_frame(msg.data)
            elif msg.type == aiohttp.WSMsgType.TEXT:
                # Defensive: the spec says events arrive as \x00-prefixed
                # binary frames, but tolerate plain-text JSON as well.
                event = event_from_json(msg.data)
            elif msg.type in (
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSING,
            ):
                return
            elif msg.type == aiohttp.WSMsgType.ERROR:
                raise UpstreamError(f"upstream websocket error: {msg.data}")
            else:
                continue

            if event is None:
                continue
            if event.kind == "done":
                self.saw_done = True
            yield event
            if event.kind == "done":
                return

    async def close(self) -> None:
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.close()
            except Exception:  # pragma: no cover - best-effort cleanup
                logger.debug("error while closing upstream websocket", exc_info=True)