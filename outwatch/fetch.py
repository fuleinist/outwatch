"""HTTP JSON fetcher using Python standard library urllib with retry."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any, Callable

DEFAULT_TIMEOUT_SECONDS = 20.0
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class FetchError(RuntimeError):
    """Raised when an upstream HTTP fetch or JSON decode fails."""


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return True
    if isinstance(exc, urllib.error.URLError):
        return isinstance(exc.reason, (TimeoutError, socket.timeout))
    return False


def fetch_json(
    url: str,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    retries: int = 1,
    opener: Callable[..., Any] | None = None,
) -> tuple[bytes, Any]:
    """Fetch JSON from url with a browser User-Agent and one retry on 5xx/timeout."""
    open_fn = opener or urllib.request.urlopen
    headers = {
        "User-Agent": BROWSER_USER_AGENT,
        "Accept": "application/json, text/plain, */*",
    }
    last_error: str = "Unknown fetch error"

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with open_fn(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status >= 500:
                    last_error = f"HTTP {status}"
                    if attempt < retries:
                        continue
                    raise FetchError(last_error)
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}: {exc.reason}"
            if 500 <= exc.code < 600 and attempt < retries:
                continue
            raise FetchError(last_error) from exc
        except (TimeoutError, socket.timeout, urllib.error.URLError) as exc:
            last_error = f"Network error: {exc}"
            if _is_timeout_error(exc) and attempt < retries:
                continue
            raise FetchError(last_error) from exc

        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise FetchError(f"Invalid JSON payload: {exc}") from exc
        return raw, payload

    raise FetchError(last_error)
