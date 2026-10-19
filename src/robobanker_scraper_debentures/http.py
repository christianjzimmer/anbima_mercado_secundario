"""Small HTTP layer on urllib: retries with backoff for downloads and JSON APIs."""

from __future__ import annotations

import http.client
import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any

from . import __version__

log = logging.getLogger(__name__)

USER_AGENT = (
    f"robobanker-scraper-debentures/{__version__} "
    "(+https://gitlab.com/robobanker/robobanker-marketdata/robobanker-scraper-debentures)"
)
# Statuses worth another attempt: rate limiting and gateway/overload errors.
RETRY_STATUSES = {429, 502, 503, 504}
# Raised while the body is still being read, so urlopen() does not wrap them in URLError.
TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)


class HttpError(RuntimeError):
    """A request that failed for good: an HTTP error status, or retries ran out."""

    def __init__(self, method: str, url: str, status: int | None, message: str):
        super().__init__(f"{method} {url}: {status or ''} {message}".strip())
        self.status = status
        self.body = message


def request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float = 60.0,
    retries: int = 3,
    backoff: float = 2.0,
    log_url: str | None = None,
) -> tuple[int, bytes]:
    """Send a request and return ``(status, body)`` for any 2xx answer.

    Transport errors and the statuses in ``RETRY_STATUSES`` are retried ``retries`` times,
    waiting ``backoff * 2**attempt`` seconds; any other error status raises ``HttpError``
    at once. ``log_url`` replaces ``url`` in messages when the URL carries a secret.
    """
    shown = log_url or url
    all_headers = {"User-Agent": USER_AGENT, "Accept": "*/*", **(headers or {})}
    req = urllib.request.Request(url, data=body, headers=all_headers, method=method)
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:  # the error holds the open response
                detail = exc.read().decode("utf-8", "replace")[:500]
            if exc.code not in RETRY_STATUSES or attempt == retries:
                raise HttpError(method, shown, exc.code, detail or str(exc.reason)) from None
            log.warning("%s %s: HTTP %s, retrying", method, shown, exc.code)
        except TRANSPORT_ERRORS as exc:
            if attempt == retries:
                raise HttpError(method, shown, None, str(exc)) from None
            log.warning("%s %s: %s, retrying", method, shown, exc)
        time.sleep(backoff * 2**attempt)
    raise AssertionError("unreachable")


def get_bytes(url: str, **kwargs: Any) -> bytes | None:
    """GET ``url``; ``None`` when it answers 404 (file not published)."""
    try:
        return request("GET", url, **kwargs)[1]
    except HttpError as exc:
        if exc.status == 404:
            return None
        raise


def json_body(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False).encode("utf-8")
