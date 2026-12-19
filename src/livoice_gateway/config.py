"""Environment-driven configuration.

The gateway fails closed: if the required ``API_KEY`` is missing or any
setting is invalid, :func:`load_config` raises :class:`ConfigError` and the
server refuses to start.
"""

from __future__ import annotations

import os
import math
from dataclasses import dataclass
from typing import Mapping, Optional
from urllib.parse import urlparse

DEFAULT_UPSTREAM_URL = "ws://127.0.0.1:18765/ws/live"
DEFAULT_MODEL = "tencent/LIVoice-Simul-4B"
DEFAULT_DIRECTION = "zh2en"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
DEFAULT_MAX_MSG_SIZE = 4 * 1024 * 1024
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_HANDSHAKE_TIMEOUT = 10.0
DEFAULT_IDLE_TIMEOUT = 120.0
DEFAULT_MAX_SESSION_DURATION = 3600.0
DEFAULT_LOG_LEVEL = "INFO"

_VALID_LOG_LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG", "NOTSET")


class ConfigError(ValueError):
    """Raised when the gateway is misconfigured; startup is refused."""


@dataclass(frozen=True)
class GatewayConfig:
    api_key: str
    upstream_url: str
    model: str
    direction: str
    host: str
    port: int
    max_msg_size: int
    upstream_connect_timeout: float
    handshake_timeout: float
    idle_timeout: float
    log_level: str
    max_session_duration: float = DEFAULT_MAX_SESSION_DURATION


def _required_str(env: Mapping[str, str], name: str) -> str:
    value = (env.get(name) or "").strip()
    if not value:
        raise ConfigError(
            f"{name} is required but missing/empty; refusing to start (fail closed)."
        )
    return value


def _optional_str(env: Mapping[str, str], name: str, default: str) -> str:
    value = (env.get(name) or "").strip()
    return value if value else default


def _positive_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None
    if value <= 0:
        raise ConfigError(f"{name} must be a positive integer, got {value}")
    return value


def _non_negative_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None
    if value < 0:
        raise ConfigError(f"{name} must be non-negative, got {value}")
    return value


def _non_negative_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a finite positive number")
    return value


def _validate_upstream_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("ws", "wss"):
        raise ConfigError(
            "LIVOICE_UPSTREAM_URL must be a ws:// or wss:// URL"
        )
    if not parsed.netloc:
        raise ConfigError("LIVOICE_UPSTREAM_URL must include a host")


def load_config(env: Optional[Mapping[str, str]] = None) -> GatewayConfig:
    """Build a :class:`GatewayConfig` from ``env`` (defaults to ``os.environ``).

    Raises :class:`ConfigError` on any missing/invalid value.
    """
    env = os.environ if env is None else env

    api_key = _required_str(env, "API_KEY")
    upstream_url = _optional_str(env, "LIVOICE_UPSTREAM_URL", DEFAULT_UPSTREAM_URL)
    _validate_upstream_url(upstream_url)

    model = _optional_str(env, "LIVOICE_MODEL", DEFAULT_MODEL)
    direction = _optional_str(env, "LIVOICE_DIRECTION", DEFAULT_DIRECTION)

    host = _optional_str(env, "LIVOICE_HOST", DEFAULT_HOST)
    port = _positive_int(env, "LIVOICE_PORT", DEFAULT_PORT)
    if not 1 <= port <= 65535:
        raise ConfigError(f"LIVOICE_PORT must be between 1 and 65535, got {port}")

    max_msg_size = _positive_int(env, "LIVOICE_MAX_MSG_SIZE", DEFAULT_MAX_MSG_SIZE)
    if max_msg_size < 1024:
        raise ConfigError(
            f"LIVOICE_MAX_MSG_SIZE must be at least 1024 bytes, got {max_msg_size}"
        )

    connect_timeout = _non_negative_float(
        env, "LIVOICE_UPSTREAM_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT
    )
    handshake_timeout = _non_negative_float(
        env, "LIVOICE_HANDSHAKE_TIMEOUT", DEFAULT_HANDSHAKE_TIMEOUT
    )
    idle_timeout = _non_negative_float(env, "LIVOICE_IDLE_TIMEOUT", DEFAULT_IDLE_TIMEOUT)

    max_session_duration = _non_negative_float(env, "LIVOICE_MAX_SESSION_DURATION", DEFAULT_MAX_SESSION_DURATION)

    log_level = _optional_str(env, "LIVOICE_LOG_LEVEL", DEFAULT_LOG_LEVEL).upper()
    if log_level not in _VALID_LOG_LEVELS:
        raise ConfigError(
            f"LIVOICE_LOG_LEVEL must be one of {_VALID_LOG_LEVELS}, got {log_level!r}"
        )

    return GatewayConfig(
        api_key=api_key,
        upstream_url=upstream_url,
        model=model,
        direction=direction,
        host=host,
        port=port,
        max_msg_size=max_msg_size,
        upstream_connect_timeout=connect_timeout,
        handshake_timeout=handshake_timeout,
        idle_timeout=idle_timeout,
        log_level=log_level,
        max_session_duration=max_session_duration,
    )