"""Cloud Run IAM transport authentication, separate from Lumi application JWTs."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable, Iterable
from urllib.parse import quote
from urllib.request import Request, urlopen

import httpx


class CloudRunIdentityUnavailable(RuntimeError):
    """Cloud Run could not mint an ID token for an IAM-protected upstream."""


def _origin(
    value: str | httpx.URL, *, require_https: bool = True, require_root: bool = True
) -> str:
    url = httpx.URL(value)
    schemes = {"https"} if require_https else {"http", "https"}
    if url.scheme not in schemes or not url.host or url.username or url.password:
        raise ValueError("Cloud Run IAM origins must be credential-free HTTP origins")
    if require_root and (url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("Cloud Run IAM audiences must not contain a path or parameters")
    return str(url.copy_with(path="/", query=None, fragment=None)).rstrip("/")


def _fetch_metadata_token(audience: str) -> str:
    target = (
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/"
        "default/identity?audience=" + quote(audience, safe="")
    )
    request = Request(target, headers={"Metadata-Flavor": "Google"})
    try:
        with urlopen(request, timeout=2) as response:
            token = response.read(16_385).decode("ascii").strip()
    except Exception as exc:
        raise CloudRunIdentityUnavailable("Cloud Run identity token is unavailable") from exc
    if not token or len(token) > 16_384 or token.count(".") != 2:
        raise CloudRunIdentityUnavailable("Cloud Run identity token response is invalid")
    return token


class CloudRunIamAuth(httpx.Auth):
    """Attach a Google ID token only to explicitly allow-listed Cloud Run origins.

    The Google token is sent in ``X-Serverless-Authorization`` so the existing
    User JWT or Service JWT can remain in the application ``Authorization`` header.
    """

    def __init__(
        self,
        audiences: Iterable[str],
        *,
        enabled: bool = False,
        token_fetcher: Callable[[str], str] = _fetch_metadata_token,
        cache_seconds: int = 240,
    ) -> None:
        if type(enabled) is not bool or type(cache_seconds) is not int or cache_seconds < 0:
            raise ValueError("Cloud Run IAM configuration is invalid")
        normalized = tuple(_origin(str(value)) for value in audiences)
        if len(set(normalized)) != len(normalized):
            raise ValueError("Cloud Run IAM audiences must be unique")
        self.enabled = enabled
        self.audiences = frozenset(normalized)
        self.token_fetcher = token_fetcher
        self.cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()

    def _cached_token(self, audience: str) -> str:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(audience)
            if cached and cached[0] > now:
                return cached[1]
        token = self.token_fetcher(audience)
        if not isinstance(token, str) or not token or token.count(".") != 2:
            raise CloudRunIdentityUnavailable("Cloud Run identity token response is invalid")
        if self.cache_seconds:
            with self._lock:
                self._cache[audience] = (now + self.cache_seconds, token)
        return token

    async def _async_token(self, audience: str) -> str:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(audience)
            if cached and cached[0] > now:
                return cached[1]
        token = await asyncio.to_thread(self._cached_token, audience)
        return token

    def auth_flow(self, request: httpx.Request):
        origin = _origin(request.url, require_https=False, require_root=False)
        if self.enabled and origin in self.audiences:
            try:
                token = self._cached_token(origin)
            except CloudRunIdentityUnavailable as exc:
                raise httpx.RequestError(
                    "Cloud Run IAM identity unavailable", request=request
                ) from exc
            request.headers["X-Serverless-Authorization"] = f"Bearer {token}"
        else:
            request.headers.pop("X-Serverless-Authorization", None)
        yield request

    async def async_auth_flow(self, request: httpx.Request):
        origin = _origin(request.url, require_https=False, require_root=False)
        if self.enabled and origin in self.audiences:
            try:
                token = await self._async_token(origin)
            except CloudRunIdentityUnavailable as exc:
                raise httpx.RequestError(
                    "Cloud Run IAM identity unavailable", request=request
                ) from exc
            request.headers["X-Serverless-Authorization"] = f"Bearer {token}"
        else:
            request.headers.pop("X-Serverless-Authorization", None)
        yield request


def cloud_run_iam_auth(enabled: bool, origins: Iterable[str | None]) -> CloudRunIamAuth:
    """Build an allow-listed auth transport from service URL configuration."""
    if not enabled:
        return CloudRunIamAuth((), enabled=False)
    return CloudRunIamAuth((str(origin) for origin in origins if origin), enabled=True)
