"""Read-only Canvas REST client.

Audit note: `get` is the only request method this class has. It never sends
POST/PUT/DELETE, and it refuses to follow pagination links to another host
(so your token is only ever sent to CANVAS_BASE_URL).
"""

from __future__ import annotations

import os
import time
from typing import Any
from urllib.parse import urlparse

import httpx

MAX_PAGES = 20
NOT_CONFIGURED = "Canvas isn't set up. Add CANVAS_BASE_URL and CANVAS_TOKEN to .env."


class CanvasError(RuntimeError):
    """A Canvas request failed, with a message fit to show the student."""

    def __init__(self, message: str, offline: bool = False) -> None:
        super().__init__(message)
        self.offline = offline  # True when Canvas couldn't be reached at all


class CanvasClient:
    """Minimal GET-only Canvas API client with pagination and a short in-memory cache."""

    def __init__(self, base_url: str, token: str, transport: httpx.BaseTransport | None = None,
                 timeout: float = 20.0, cache_ttl: float = 300.0) -> None:
        if not base_url or not token:
            raise CanvasError(NOT_CONFIGURED)
        base = base_url.rstrip("/")
        self.host = urlparse(base).netloc
        self.cache_ttl = cache_ttl
        self._cache: dict[str, tuple[float, Any]] = {}
        self._http = httpx.Client(
            base_url=f"{base}/api/v1/",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=timeout, transport=transport, follow_redirects=False,
        )

    @classmethod
    def from_env(cls, transport: httpx.BaseTransport | None = None) -> CanvasClient:
        """Build a client from CANVAS_BASE_URL / CANVAS_TOKEN."""
        return cls(os.environ.get("CANVAS_BASE_URL", ""), os.environ.get("CANVAS_TOKEN", ""), transport=transport)

    def get(self, path: str, params: dict[str, Any] | None = None, paginate: bool = True) -> Any:
        """GET a Canvas endpoint (relative to /api/v1/). Lists are fetched across all pages."""
        key = f"{path}?{sorted((params or {}).items())!r}"
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.cache_ttl:
            return hit[1]

        query = {"per_page": 100, **(params or {})} if paginate else (params or {})
        url: str | None = path
        items: list[Any] = []
        for _ in range(MAX_PAGES):
            data, next_url = self._get_page(url, query)
            if not paginate or not isinstance(data, list):
                self._cache[key] = (time.monotonic(), data)
                return data
            items.extend(data)
            if not next_url:
                break
            if urlparse(next_url).netloc != self.host:
                raise CanvasError("Canvas sent a pagination link to another host; refusing to follow it.")
            url, query = next_url, None  # next link already carries the query
        self._cache[key] = (time.monotonic(), items)
        return items

    def _get_page(self, url: str, params: dict[str, Any] | None) -> tuple[Any, str | None]:
        try:
            r = self._http.get(url, params=params)
        except httpx.TimeoutException:
            raise CanvasError("Canvas didn't respond in time. Try again.", offline=True) from None
        except httpx.HTTPError as e:
            raise CanvasError(f"Couldn't reach Canvas ({type(e).__name__}).", offline=True) from None
        if r.status_code == 401:
            raise CanvasError("Canvas rejected the token (401). It may have expired; make a new one in "
                              "Canvas → Account → Settings and update CANVAS_TOKEN in .env.")
        if r.status_code == 403:
            raise CanvasError("Canvas says you don't have access to that (403).")
        if r.status_code == 404:
            raise CanvasError("Canvas couldn't find that (404). Check the course or assignment id.")
        if r.status_code >= 400:
            raise CanvasError(f"Canvas returned an error ({r.status_code}).")
        return r.json(), r.links.get("next", {}).get("url")
