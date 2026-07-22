from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse, urlunparse

import aiohttp
from aiohttp_socks import ProxyConnector

logger = logging.getLogger(__name__)

_SUPPORTED_SCHEMES = {"socks4", "socks5", "socks5h"}


def build_socks_connector(proxy_url: str | None) -> aiohttp.BaseConnector | None:
    """Return a SOCKS aiohttp connector for ``proxy_url``, or None when unset.

    Each caller should build its own instance so connection-pool ownership stays
    with a single :class:`aiohttp.ClientSession`. ``socks5h`` is translated to
    SOCKS5 with remote DNS resolution (``rdns=True``).
    """
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    scheme = parsed.scheme.lower()
    if scheme not in _SUPPORTED_SCHEMES:
        raise ValueError(
            f"Unsupported SOCKS_PROXY_URL scheme {scheme!r}; "
            f"use one of: {', '.join(sorted(_SUPPORTED_SCHEMES))}."
        )

    effective_url = proxy_url
    kwargs: dict[str, Any] = {}
    if scheme == "socks5h":
        effective_url = urlunparse(parsed._replace(scheme="socks5"))
        kwargs["rdns"] = True

    logger.info("Routing outbound through SOCKS proxy %s", redact_url(proxy_url))
    return ProxyConnector.from_url(effective_url, **kwargs)


def redact_url(url: str) -> str:
    """Return ``url`` with any ``user:pass@`` credentials replaced by ``***``."""
    parsed = urlparse(url)
    if parsed.username or parsed.password:
        host = parsed.hostname or ""
        netloc = "***@" + (f"{host}:{parsed.port}" if parsed.port is not None else host)
        return urlunparse(parsed._replace(netloc=netloc))
    return url
