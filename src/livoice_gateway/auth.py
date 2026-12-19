"""Fail-closed authentication for the WebSocket endpoints.

Accepted credentials (in order of preference):

* ``Authorization: Bearer <API_KEY>`` header (both endpoints)
* ``x-goog-api-key: <API_KEY>`` header (both endpoints)
* ``?key=<API_KEY>`` query parameter — **Gemini endpoint only**, and only
  when no header credential was supplied. Query strings leak into access
  logs and proxies, so every use is logged as a warning. The OpenAI
  endpoint never accepts query credentials.

If ``API_KEY`` is unset/empty the gateway refuses to start at all
(see :mod:`livoice_gateway.config`); at request time a missing or wrong
credential always yields HTTP 401 before the WebSocket upgrade.
"""

from __future__ import annotations

import hmac
import logging
from typing import Optional

from aiohttp import web

logger = logging.getLogger("livoice_gateway.auth")


def extract_auth_key(request: web.Request, *, allow_query: bool = False) -> Optional[str]:
    """Return the presented credential, or ``None`` when authentication fails.

    Fail-closed rules:

    * a present but malformed ``Authorization`` header is a hard failure —
      we never fall back to other credential sources;
    * query-parameter credentials are only considered for the Gemini
      endpoint (``allow_query=True``) and are always warned about.
    """
    auth_header = request.headers.get("Authorization")
    if auth_header is not None:
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() == "bearer" and token.strip():
            return token.strip()
        logger.warning(
            "rejecting connection to %s: malformed/unsupported Authorization header",
            request.path,
        )
        return None

    goog_key = request.headers.get("x-goog-api-key")
    if goog_key is not None and goog_key.strip():
        return goog_key.strip()

    if allow_query:
        query_key = request.query.get("key", "")
        if query_key:
            logger.warning(
                "authenticating %s via the 'key' query parameter; query strings can "
                "leak into access logs — prefer the Authorization or x-goog-api-key "
                "headers",
                request.path,
            )
            return query_key

    return None


def key_matches(provided: str, expected: str) -> bool:
    """Constant-time comparison of the presented key against ``API_KEY``."""
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def authenticate(
    request: web.Request, api_key: str, *, allow_query: bool = False
) -> bool:
    """True iff the request presents the configured API key."""
    provided = extract_auth_key(request, allow_query=allow_query)
    if provided is None:
        return False
    return key_matches(provided, api_key)