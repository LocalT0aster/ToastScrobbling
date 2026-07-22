from __future__ import annotations

import aiohttp
import pytest

from discord_lastfm_scrobbler.net import build_socks_connector, redact_url


def test_no_proxy_returns_none() -> None:
    assert build_socks_connector(None) is None
    assert build_socks_connector("") is None


async def test_builds_proxy_connector_for_socks_url() -> None:
    connector = build_socks_connector("socks5://127.0.0.1:1080")
    assert isinstance(connector, aiohttp.BaseConnector)
    await connector.close()


@pytest.mark.parametrize("url", ["socks4://127.0.0.1:1080", "socks5h://127.0.0.1:1080"])
async def test_accepts_supported_socks_schemes(url: str) -> None:
    connector = build_socks_connector(url)
    assert isinstance(connector, aiohttp.BaseConnector)
    await connector.close()


def test_rejects_non_socks_scheme() -> None:
    with pytest.raises(ValueError):
        build_socks_connector("http://127.0.0.1:8080")


def test_redact_credentials_when_present() -> None:
    assert redact_url("socks5://user:pass@host:1080") == "socks5://***@host:1080"


def test_redact_leaves_plain_url_untouched() -> None:
    assert redact_url("socks5://127.0.0.1:1080") == "socks5://127.0.0.1:1080"
