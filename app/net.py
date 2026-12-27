"""Requests to other sites, through the proxy from the settings when there is one."""

from __future__ import annotations

import os
import urllib.parse
from typing import Any

import requests

# These sites are not available in every country, so they are used only through a proxy
PROXY_ONLY_HOSTS = ("aebn.com", "aebn.net", "adultempire.com", "adultdvdempire.com")
DEFAULT_PROXY: dict[str, Any] = {
    "enabled": False, "type": "http", "host": "", "port": 0, "username": "", "password": "", "scope": "restricted",
}

_proxy: dict[str, Any] = dict(DEFAULT_PROXY)


class ProxyRequired(RuntimeError):
    def __init__(self) -> None:
        super().__init__("This site needs a proxy. Set one up in Settings, under Covers & Proxy")


def configure(proxy: dict[str, Any]) -> None:
    _proxy.update({**DEFAULT_PROXY, **proxy})


def proxy_enabled() -> bool:
    return bool(_proxy["enabled"] and _proxy["host"] and _proxy["port"])


def is_proxy_only(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith(f".{h}") for h in PROXY_ONLY_HOSTS)


def _proxy_url() -> str:
    # With socks5h the proxy also looks up the host names
    scheme = "socks5h" if _proxy["type"] == "socks5" else "http"
    login = ""
    if _proxy["username"]:
        login = urllib.parse.quote(_proxy["username"], safe="")
        if _proxy["password"]:
            login += ":" + urllib.parse.quote(_proxy["password"], safe="")
        login += "@"
    host = f"[{_proxy['host']}]" if ":" in _proxy["host"] else _proxy["host"]
    return f"{scheme}://{login}{host}:{_proxy['port']}"


def proxies_for(url: str) -> dict[str, str] | None:
    """The proxies argument for a request, or None for a direct connection."""
    restricted = is_proxy_only(url)
    if not proxy_enabled():
        if restricted:
            raise ProxyRequired()
        return None
    if restricted or _proxy["scope"] == "all":
        return {"http": _proxy_url(), "https": _proxy_url()}
    return None


def request(method: str, url: str, **kwargs: Any) -> requests.Response:
    try:
        return requests.request(method, url, proxies=proxies_for(url), **kwargs)
    except requests.RequestException as exc:
        raise type(exc)(hide_password(str(exc)), request=exc.request, response=exc.response) from None


def get(url: str, **kwargs: Any) -> requests.Response:
    return request("GET", url, **kwargs)


def script_env(url: str = "") -> dict[str, str]:
    """Environment for scraper scripts. Python and most tools read the proxy from these variables.

    url is a page of the script's site, if that site is used only through the proxy.
    """
    env = dict(os.environ)
    if (url and proxies_for(url)) or (proxy_enabled() and _proxy["scope"] == "all"):
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
            env[name] = env[name.lower()] = _proxy_url()
    return env


def hide_password(text: str) -> str:
    for secret in {_proxy["password"], urllib.parse.quote(_proxy["password"], safe="")} - {""}:
        text = text.replace(secret, "***")
    return text
