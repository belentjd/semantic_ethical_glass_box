"""OAuth2 Client Credentials token acquisition for SEGB clients.

Use this instead of a static `SEGB_API_TOKEN` when SEGB runs with `AUTH_MODE=oidc`. The provider fetches an access
token with the Client Credentials grant, caches it, and fetches a new one shortly before it expires.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Callable, Mapping
from urllib.parse import urlparse

import requests
from requests import RequestException

logger = logging.getLogger(__name__)

DEFAULT_LIFETIME_SECONDS = 300.0
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_TRUE_VALUES = {"1", "true", "yes", "y", "on"}
_FALSE_VALUES = {"0", "false", "no", "n", "off"}


class TokenAcquisitionError(RuntimeError):
    """The identity provider did not give a usable access token."""


class ClientCredentialsTokenProvider:
    """Callable that returns a valid bearer token, fetching and refreshing it as needed.

    The client secret is sent only to `token_url`, with HTTP Basic authentication, and never appears in logs, error
    messages or `repr()`. A plain `http` token endpoint is refused unless it is local or `allow_insecure_http=True`.
    """

    def __init__(
        self,
        *,
        token_url: str,
        client_id: str,
        client_secret: str,
        scope: str | None = None,
        timeout_seconds: float = 10.0,
        verify_tls: bool = True,
        refresh_margin_seconds: float = 60.0,
        allow_insecure_http: bool = False,
        session: requests.Session | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not token_url or not client_id or not client_secret:
            raise ValueError("Parameters 'token_url', 'client_id' and 'client_secret' must be non-empty strings.")
        if timeout_seconds <= 0:
            raise ValueError("Parameter 'timeout_seconds' must be > 0.")
        if refresh_margin_seconds < 0:
            raise ValueError("Parameter 'refresh_margin_seconds' must be >= 0.")
        parsed = urlparse(token_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Parameter 'token_url' must be an absolute http(s) URL.")
        if parsed.scheme == "http" and parsed.hostname not in _LOCAL_HOSTS and not allow_insecure_http:
            raise ValueError(
                "Refusing to send the client secret over plain http. Use an https token_url, or set "
                "allow_insecure_http=True only for a local test provider."
            )

        self.token_url = token_url
        self.client_id = client_id
        self.scope = scope
        self.timeout_seconds = timeout_seconds
        self.verify_tls = verify_tls
        self.refresh_margin_seconds = refresh_margin_seconds
        self._client_secret = client_secret
        self._session = session if session is not None else requests.Session()
        self._clock = clock
        self._lock = threading.Lock()
        self._token: str | None = None
        self._refresh_at = 0.0

    def __repr__(self) -> str:
        return f"ClientCredentialsTokenProvider(token_url={self.token_url!r}, client_id={self.client_id!r})"

    def __call__(self) -> str:
        return self.get_token()

    def get_token(self) -> str:
        """Returns a cached token, or fetches a new one if there is none or it is about to expire."""
        with self._lock:
            if self._token is not None and self._clock() < self._refresh_at:
                return self._token
            return self._fetch()

    def invalidate(self) -> None:
        """Forgets the cached token, for example after the SEGB API refused it."""
        with self._lock:
            self._token = None

    def _fetch(self) -> str:
        data = {"grant_type": "client_credentials"}
        if self.scope:
            data["scope"] = self.scope
        try:
            response = self._session.post(
                self.token_url,
                data=data,
                auth=(self.client_id, self._client_secret),
                timeout=self.timeout_seconds,
                verify=self.verify_tls,
            )
        except RequestException as error:
            raise TokenAcquisitionError(f"Could not reach the token endpoint: {type(error).__name__}") from None

        try:
            body = response.json()
        except ValueError:
            body = None
        if response.status_code >= 400:
            detail = ""
            if isinstance(body, dict) and isinstance(body.get("error"), str):
                detail = f": {body['error']}"
            raise TokenAcquisitionError(f"The token endpoint answered HTTP {response.status_code}{detail}")

        if not isinstance(body, dict) or not isinstance(body.get("access_token"), str) or not body["access_token"]:
            raise TokenAcquisitionError("The token endpoint response does not include an access_token.")
        token_type = body.get("token_type")
        if isinstance(token_type, str) and token_type.lower() != "bearer":
            raise TokenAcquisitionError(f"The token endpoint issued a {token_type!r} token, not a bearer token.")

        lifetime = body.get("expires_in")
        if isinstance(lifetime, bool) or not isinstance(lifetime, (int, float)) or lifetime <= 0:
            lifetime = DEFAULT_LIFETIME_SECONDS
        # A short-lived token must not be refreshed on every call, so the margin never exceeds half its lifetime.
        margin = min(self.refresh_margin_seconds, lifetime / 2)
        self._token = body["access_token"]
        self._refresh_at = self._clock() + lifetime - margin
        return self._token


def _env_flag(value: str | None, *, default: bool) -> bool:
    if value is None or not value.strip():
        return default
    normalized = value.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"Invalid boolean value {value!r}.")


def build_token_provider_from_env(*, env: Mapping[str, str] | None = None) -> ClientCredentialsTokenProvider | None:
    """Builds a provider from robot runtime env vars, or returns None when none of them is set.

    - `SEGB_OIDC_TOKEN_URL`, `SEGB_OIDC_CLIENT_ID`, `SEGB_OIDC_CLIENT_SECRET`: all three or none.
    - Optional: `SEGB_OIDC_SCOPE`, `SEGB_OIDC_TIMEOUT_SECONDS` (> 0), `SEGB_OIDC_VERIFY_TLS` (default `true`),
      `SEGB_OIDC_ALLOW_INSECURE_HTTP` (default `false`).
    """
    source: Mapping[str, str] = os.environ if env is None else env
    required = ("SEGB_OIDC_TOKEN_URL", "SEGB_OIDC_CLIENT_ID", "SEGB_OIDC_CLIENT_SECRET")
    values = {name: (source.get(name) or "").strip() for name in required}
    if not any(values.values()):
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise ValueError(f"Incomplete OIDC client configuration. Missing: {', '.join(missing)}.")

    timeout_seconds = 10.0
    raw_timeout = (source.get("SEGB_OIDC_TIMEOUT_SECONDS") or "").strip()
    if raw_timeout:
        try:
            timeout_seconds = float(raw_timeout)
        except ValueError:
            raise ValueError("SEGB_OIDC_TIMEOUT_SECONDS must be a number.") from None
        if timeout_seconds <= 0:
            raise ValueError("SEGB_OIDC_TIMEOUT_SECONDS must be > 0.")

    return ClientCredentialsTokenProvider(
        token_url=values["SEGB_OIDC_TOKEN_URL"],
        client_id=values["SEGB_OIDC_CLIENT_ID"],
        client_secret=values["SEGB_OIDC_CLIENT_SECRET"],
        scope=(source.get("SEGB_OIDC_SCOPE") or "").strip() or None,
        timeout_seconds=timeout_seconds,
        verify_tls=_env_flag(source.get("SEGB_OIDC_VERIFY_TLS"), default=True),
        allow_insecure_http=_env_flag(source.get("SEGB_OIDC_ALLOW_INSECURE_HTTP"), default=False),
    )
