import contextlib
import json
import os
from pathlib import Path
from typing import Final

import httpx

from eksi.clearance import get_clearance_from_browser

CACHE_FILE: Final = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "eksi" / "clearance.json"

# HTTP Headers (mimic Firefox to avoid being blocked)
HEADERS: Final = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64; rv:147.0) Gecko/20100101 Firefox/147.0",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",  # Accept types
    "Accept-Language": "tr-TR,tr;q=0.9",  # Turkish locale
    "Accept-Encoding": "gzip",  # Enable compression
    "Alt-Used": "eksisozluk.com",  # Firefox HTTP/2 coalescing header
    "Connection": "keep-alive",  # Reuse TCP connection
    "Upgrade-Insecure-Requests": "1",  # Prefer HTTPS
    # Sec-Fetch headers: tell the server this is a trusted user-initiated request
    "Sec-Fetch-Dest": "document",  # Fetching a web page
    "Sec-Fetch-Mode": "navigate",  # Top-level navigation (not fetch/XHR)
    "Sec-Fetch-Site": "none",  # Direct URL entry (not from another site)
    "Sec-Fetch-User": "?1",  # Triggered by user action (click/keypress)
}


class _SessionHolder:
    client: httpx.AsyncClient | None = None


_holder = _SessionHolder()


def get_client() -> httpx.AsyncClient:
    assert _holder.client is not None, "session accessed before open_session()"
    return _holder.client


def set_clearance(user_agent: str, cookie: str) -> None:
    # Cloudflare accepts cf_clearance only with the User-Agent of the browser that got it.
    client = get_client()
    client.headers["User-Agent"] = user_agent
    client.cookies.set("cf_clearance", cookie)


def open_session() -> None:
    """
    One long-lived client for the whole app: its connection pool keeps the TCP+TLS connection to eksisozluk.com alive
    between requests: so we pay the handshake once instead of per request.
    """
    _holder.client = httpx.AsyncClient(headers=HEADERS, timeout=10.0, follow_redirects=True)
    # A missing or broken cache is not an error: the first challenge gets a new clearance.
    with contextlib.suppress(OSError, KeyError):
        data = json.loads(CACHE_FILE.read_text())
        set_clearance(data["user_agent"], data["cf_clearance"])


async def refresh_clearance() -> None:
    user_agent, cookie = await get_clearance_from_browser()
    set_clearance(user_agent, cookie)
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.touch(mode=0o600)
    CACHE_FILE.write_text(json.dumps({"user_agent": user_agent, "cf_clearance": cookie}))


async def close_session() -> None:
    assert _holder.client is not None, "close_session() called before open_session()"
    await _holder.client.aclose()
