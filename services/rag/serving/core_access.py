"""Fail-closed service-to-service client for Core's classroom access-check API."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from ..worker.secret_loader import runtime_secret


@dataclass(frozen=True)
class CoreAccessDecision:
    allowed: bool
    class_id: str
    user_id: str
    action: str
    school_id: str | None = None
    class_status: str | None = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        raise PermissionError("redirects are forbidden for internal access checks")


class CoreAccessClient:
    """Calls Core's ``GET /internal/v1/classes/{class_id}/access`` fail-closed."""

    def __init__(
        self,
        *,
        base_url: str,
        service_key: str,
        timeout_seconds: float = 3.0,
    ):
        parsed = urllib.parse.urlsplit(base_url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("CORE_API_URL must be a valid http(s) URL")
        if not service_key or len(service_key) < 32:
            raise ValueError("INTERNAL_SERVICE_SECRET (>= 32 chars) is required")
        self.base_url = base_url.strip().rstrip("/")
        self._service_key = service_key
        self.timeout_seconds = float(timeout_seconds)
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect()
        )

    def check_class_access(
        self,
        *,
        class_id: str,
        user_id: str,
        action: str = "use_ai_tutor",
    ) -> CoreAccessDecision:
        query = urllib.parse.urlencode({"user_id": str(user_id), "action": action})
        url = f"{self.base_url}/internal/v1/classes/{urllib.parse.quote(str(class_id), safe='')}/access?{query}"
        req = urllib.request.Request(
            url,
            headers={
                "X-Service-Key": self._service_key,
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with self._opener.open(req, timeout=self.timeout_seconds) as resp:
                if resp.status != 200:
                    raise PermissionError(f"core access check returned HTTP {resp.status}")
                payload = json.loads(resp.read(65536).decode("utf-8"))
        except PermissionError:
            raise
        except urllib.error.HTTPError as exc:
            raise PermissionError(
                f"core access check denied (HTTP {exc.code})"
            ) from None
        except Exception as exc:
            raise PermissionError(
                f"core access check unavailable ({type(exc).__name__}); failing closed"
            ) from None

        if not isinstance(payload, dict):
            raise PermissionError("invalid core access check response")
        return CoreAccessDecision(
            allowed=bool(payload.get("allowed") is True),
            class_id=str(payload.get("class_id", class_id)),
            user_id=str(payload.get("user_id", user_id)),
            action=str(payload.get("action", action)),
            school_id=(
                str(payload["school_id"])
                if payload.get("school_id") is not None
                else None
            ),
            class_status=payload.get("class_status"),
        )

    def verify_ai_tutor_access(
        self,
        *,
        tenant_id: str,
        user_id: str,
        class_id: str,
    ) -> CoreAccessDecision:
        decision = self.check_class_access(
            class_id=class_id, user_id=user_id, action="use_ai_tutor"
        )
        if not decision.allowed:
            raise PermissionError(
                "user is not authorized to use AI Tutor in this class"
            )
        if decision.school_id is not None and str(decision.school_id) != str(tenant_id):
            raise PermissionError("tenant_id does not match class school scope")
        return decision


def build_core_access_client() -> CoreAccessClient | None:
    """Build CoreAccessClient when CORE_API_URL is configured (fail-closed if key missing)."""
    base_url = os.environ.get("CORE_API_URL", "").strip()
    if not base_url:
        return None
    service_key = runtime_secret("INTERNAL_SERVICE_SECRET")
    if not service_key:
        raise RuntimeError(
            "INTERNAL_SERVICE_SECRET is required when CORE_API_URL is configured"
        )
    timeout = float(os.environ.get("RAG_CORE_ACCESS_TIMEOUT_SECONDS", "3.0"))
    return CoreAccessClient(
        base_url=base_url,
        service_key=service_key,
        timeout_seconds=timeout,
    )
