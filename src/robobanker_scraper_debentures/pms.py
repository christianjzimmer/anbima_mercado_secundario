"""RoboBanker PMS REST client: a system JWT, then JSON requests with a Bearer token."""

from __future__ import annotations

import json
import logging
import threading
import urllib.parse
from collections.abc import Mapping
from typing import Any

from . import http

log = logging.getLogger(__name__)


class PmsError(RuntimeError):
    def __init__(self, method: str, path: str, status: int | None, body: str):
        super().__init__(f"PMS {method} {path}: {status or 'no answer'} {body}".strip())
        self.status = status
        self.body = body


class PmsClient:
    """Thread-safe: a token renewal blocks the other workers until it is done.

    Credentials, in order of preference:
      jwt                    an already issued system JWT
      client_uuid + api_key  a system API key (POST /system/api_key/auth)
      system_key             the PMS SYSTEM_KEY (POST /system/jwt/system), as robobanker-jobs uses
    """

    def __init__(
        self,
        base_url: str,
        *,
        jwt: str | None = None,
        client_uuid: str | None = None,
        api_key: str | None = None,
        system_key: str | None = None,
        timeout: float = 120.0,
        retries: int = 3,
    ):
        if not (jwt or (client_uuid and api_key) or system_key):
            raise ValueError("PMS credentials missing: set a JWT, client uuid + API key, or the system key")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self._client_uuid = client_uuid
        self._api_key = api_key
        self._system_key = system_key
        self._jwt = jwt
        self._can_renew = bool((client_uuid and api_key) or system_key)
        self._lock = threading.Lock()
        self.requests = 0

    # -- authentication -------------------------------------------------------------------
    def _login(self) -> str:
        if self._client_uuid and self._api_key:
            answer = self._send(
                "POST",
                "/system/api_key/auth",
                data={"client_uuid": self._client_uuid, "api_key": self._api_key},
                auth=False,
            )
        else:
            # The key travels in the query string (the endpoint's contract); never log that URL.
            answer = self._send(
                "POST", "/system/jwt/system", data={}, query={"systemKey": self._system_key}, auth=False
            )
        token = answer.get("jwt") if isinstance(answer, dict) else None
        if not token:
            raise PmsError("POST", "token", None, "no jwt in the answer")
        return token

    def _token(self, stale: str | None = None) -> str:
        with self._lock:
            if self._jwt is None or self._jwt == stale:
                self._jwt = self._login()
                log.info("PMS: new system token")
            return self._jwt

    # -- requests -------------------------------------------------------------------------
    def _send(
        self,
        method: str,
        path: str,
        *,
        data: Any = None,
        query: Mapping[str, Any] | None = None,
        auth: bool = True,
        retry: bool = True,
        token: str | None = None,
    ) -> Any:
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        headers = {"Accept": "application/json"}
        body = None
        if data is not None:
            body = http.json_body(data)
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {token}"
        self.requests += 1
        try:
            _, raw = http.request(
                method,
                url,
                body=body,
                headers=headers,
                timeout=self.timeout,
                retries=self.retries if retry else 0,
                log_url=self.base_url + path,  # without the query: it may hold the system key
            )
        except http.HttpError as exc:
            raise PmsError(method, path, exc.status, exc.body[:300]) from None
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except ValueError:
            raise PmsError(method, path, None, f"answer is not JSON: {raw[:200]!r}") from None

    def call(
        self,
        method: str,
        path: str,
        data: Any = None,
        query: Mapping[str, Any] | None = None,
        *,
        retry: bool = True,
    ) -> Any:
        """Authenticated request. ``retry=False`` for calls that are not safe to repeat."""
        token = self._token()
        try:
            return self._send(method, path, data=data, query=query, retry=retry, token=token)
        except PmsError as exc:
            if exc.status != 401 or not self._can_renew:
                raise
        return self._send(method, path, data=data, query=query, retry=retry, token=self._token(stale=token))

    def get(self, path: str, query: Mapping[str, Any] | None = None) -> Any:
        return self.call("GET", path, query=query)

    def post(self, path: str, data: Any, *, retry: bool = True) -> Any:
        return self.call("POST", path, data, retry=retry)

    def put(self, path: str, data: Any) -> Any:
        return self.call("PUT", path, data)
