"""Verification of access tokens issued by an external OIDC provider (for example EGI Check-in).

SEGB does not store credentials. It discovers the provider's keys, verifies signature, issuer, audience and lifetime,
and maps the provider's entitlements to SEGB roles. Anything it cannot verify is refused (fail closed).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlparse

import jwt
import requests

from core.auth_types import AuthUnavailableError, TokenRejectedError, VerifiedToken
from core.roles import ROLE_VALUES

logger = logging.getLogger("segb.auth")

# Asymmetric algorithms only. HMAC algorithms are never accepted, whatever the token header says.
ALLOWED_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "EdDSA")
REQUIRED_CLAIMS = ("exp", "iss", "aud", "sub")
MIN_FORCED_REFRESH_SECONDS = 30.0
USERINFO_CACHE_MAX_ENTRIES = 1024

HttpGetJson = Callable[[str, Mapping[str, str] | None], dict]


class OidcConfigError(ValueError):
    """The OIDC configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class OidcSettings:
    issuer: str
    audience: str
    role_map: dict[str, tuple[str, ...]]
    entitlements_claim: str = "eduperson_entitlement"
    leeway_seconds: int = 60
    jwks_max_age_seconds: int = 86400
    jwks_refresh_seconds: int = 3600
    userinfo_fallback: bool = True
    userinfo_cache_seconds: int = 60
    http_timeout_seconds: float = 5.0

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> OidcSettings:
        issuer = (env.get("OIDC_ISSUER") or "").strip()
        audience = (env.get("OIDC_AUDIENCE") or "").strip()
        if not issuer:
            raise OidcConfigError("AUTH_MODE=oidc requires OIDC_ISSUER.")
        if not audience:
            raise OidcConfigError("AUTH_MODE=oidc requires OIDC_AUDIENCE (the client id registered for SEGB).")
        _check_issuer_url(issuer, allow_insecure=_flag(env.get("OIDC_ALLOW_INSECURE_ISSUER")))

        return cls(
            issuer=issuer,
            audience=audience,
            role_map=_load_role_map(env),
            entitlements_claim=(env.get("OIDC_ENTITLEMENTS_CLAIM") or "eduperson_entitlement").strip(),
            leeway_seconds=_int(env, "OIDC_LEEWAY_SECONDS", 60),
            jwks_max_age_seconds=_int(env, "OIDC_JWKS_TTL_SECONDS", 86400),
            userinfo_fallback=_flag(env.get("OIDC_USERINFO_FALLBACK"), default=True),
        )


def _flag(value: str | None, *, default: bool = False) -> bool:
    if value is None or not value.strip():
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise OidcConfigError(f"{name} must be an integer.") from None
    if value < 0:
        raise OidcConfigError(f"{name} must be >= 0.")
    return value


def _check_issuer_url(issuer: str, *, allow_insecure: bool) -> None:
    parsed = urlparse(issuer)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise OidcConfigError("OIDC_ISSUER must be an absolute http(s) URL.")
    if parsed.scheme == "http" and not allow_insecure:
        raise OidcConfigError(
            "OIDC_ISSUER must use https. Set OIDC_ALLOW_INSECURE_ISSUER=true only for a local test provider."
        )


def _load_role_map(env: Mapping[str, str]) -> dict[str, tuple[str, ...]]:
    raw = (env.get("OIDC_ROLE_MAP") or "").strip()
    file_path = (env.get("OIDC_ROLE_MAP_FILE") or "").strip()
    if raw and file_path:
        raise OidcConfigError("Set only one of OIDC_ROLE_MAP and OIDC_ROLE_MAP_FILE.")
    if file_path:
        try:
            raw = Path(file_path).read_text(encoding="utf-8")
        except OSError as error:
            raise OidcConfigError(f"OIDC_ROLE_MAP_FILE cannot be read: {error}") from error
    if not raw:
        raise OidcConfigError(
            "AUTH_MODE=oidc requires OIDC_ROLE_MAP (or OIDC_ROLE_MAP_FILE): a JSON object that maps entitlement "
            "patterns to SEGB roles."
        )
    return parse_role_map(raw)


def parse_role_map(raw: str) -> dict[str, tuple[str, ...]]:
    """Parses `{"<entitlement pattern>": "role" | ["role", ...]}`. Patterns accept `*` and `?` wildcards."""
    try:
        document = json.loads(raw)
    except ValueError as error:
        raise OidcConfigError("The OIDC role map is not valid JSON.") from error
    if not isinstance(document, dict) or not document:
        raise OidcConfigError("The OIDC role map must be a non-empty JSON object.")

    role_map: dict[str, tuple[str, ...]] = {}
    for pattern, value in document.items():
        roles = [value] if isinstance(value, str) else value
        if not pattern or not isinstance(roles, list) or not roles:
            raise OidcConfigError(f"The OIDC role map entry {pattern!r} needs one or more roles.")
        for role in roles:
            if role not in ROLE_VALUES:
                raise OidcConfigError(f"The OIDC role map entry {pattern!r} has unknown role {role!r}.")
        role_map[pattern] = tuple(dict.fromkeys(roles))
    return role_map


def map_roles(entitlements: list[str], role_map: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Returns the SEGB roles granted by the entitlements, without duplicates."""
    roles: dict[str, None] = {}
    for entitlement in entitlements:
        for pattern, granted in role_map.items():
            if fnmatchcase(entitlement, pattern):
                roles.update(dict.fromkeys(granted))
    return list(roles)


def _entitlement_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


def default_http_get_json(timeout: float) -> HttpGetJson:
    def get(url: str, headers: Mapping[str, str] | None = None) -> dict:
        response = requests.get(url, headers=dict(headers or {}), timeout=timeout)
        response.raise_for_status()
        document = response.json()
        if not isinstance(document, dict):
            raise ValueError(f"{url} did not return a JSON object")
        return document

    return get


@dataclass(slots=True)
class _KeyState:
    keys: jwt.PyJWKSet | None = None
    userinfo_endpoint: str | None = None
    fetched_at: float = 0.0
    last_attempt_at: float = float("-inf")


@dataclass(slots=True)
class OidcVerifier:
    settings: OidcSettings
    http_get_json: HttpGetJson | None = None
    clock: Callable[[], float] = time.monotonic
    _state: _KeyState = field(default_factory=_KeyState, init=False)
    _refresh_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    _userinfo_cache: dict[str, tuple[float, list[str]]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        if self.http_get_json is None:
            self.http_get_json = default_http_get_json(self.settings.http_timeout_seconds)

    async def verify(self, token: str) -> VerifiedToken:
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise TokenRejectedError("Could not validate credentials. Invalid Token") from None
        algorithm = header.get("alg")
        if algorithm not in ALLOWED_ALGORITHMS:
            raise TokenRejectedError("Could not validate credentials. Invalid Token: algorithm is not allowed")

        signing_key = await self._signing_key(header.get("kid"))
        try:
            claims = jwt.decode(
                token,
                signing_key,
                algorithms=[algorithm],
                audience=self.settings.audience,
                issuer=self.settings.issuer,
                leeway=self.settings.leeway_seconds,
                options={"require": list(REQUIRED_CLAIMS)},
            )
        except jwt.MissingRequiredClaimError as error:
            raise TokenRejectedError(f"Could not validate credentials. Missing claim: {error.claim}") from None
        except jwt.ExpiredSignatureError:
            raise TokenRejectedError("Could not validate credentials. Expired Token") from None
        except jwt.InvalidTokenError:
            raise TokenRejectedError("Could not validate credentials. Invalid Token") from None

        subject = claims["sub"]
        if not isinstance(subject, str) or not subject.strip():
            raise TokenRejectedError("Could not validate credentials. Invalid Token: sub claim is invalid")

        entitlements = await self._entitlements(token, claims)
        name = claims.get("preferred_username") or claims.get("client_id") or claims.get("azp")
        exp = claims.get("exp")
        return VerifiedToken(
            username=subject,
            roles=map_roles(entitlements, self.settings.role_map),
            name=name if isinstance(name, str) else None,
            exp=exp if isinstance(exp, int) else None,
        )

    async def _entitlements(self, token: str, claims: Mapping[str, object]) -> list[str]:
        name = self.settings.entitlements_claim
        if name in claims:
            return _entitlement_list(claims[name])
        if not self.settings.userinfo_fallback:
            return []

        key = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = self.clock()
        cached = self._userinfo_cache.get(key)
        if cached and cached[0] > now:
            return cached[1]

        endpoint = self._state.userinfo_endpoint
        if not endpoint:
            raise AuthUnavailableError("The identity provider does not publish a userinfo endpoint")
        try:
            userinfo = await asyncio.to_thread(self.http_get_json, endpoint, {"Authorization": f"Bearer {token}"})
        except (requests.RequestException, ValueError, OSError) as error:
            logger.warning("OIDC userinfo request failed: %s", type(error).__name__)
            raise AuthUnavailableError("The identity provider could not be reached") from None
        if userinfo.get("sub") != claims.get("sub"):
            raise TokenRejectedError("Could not validate credentials. Invalid Token: userinfo subject mismatch")

        entitlements = _entitlement_list(userinfo.get(name))
        if len(self._userinfo_cache) >= USERINFO_CACHE_MAX_ENTRIES:
            self._userinfo_cache = {k: v for k, v in self._userinfo_cache.items() if v[0] > now}
        if len(self._userinfo_cache) < USERINFO_CACHE_MAX_ENTRIES:
            self._userinfo_cache[key] = (now + self.settings.userinfo_cache_seconds, entitlements)
        return entitlements

    async def _signing_key(self, kid: object) -> object:
        state = self._state
        now = self.clock()
        age = now - state.fetched_at
        if state.keys is None or age > self.settings.jwks_refresh_seconds:
            await self._refresh(force=False)

        key = self._find_key(kid)
        if key is None:
            # A key we do not know may be a rotation the provider just did. The refresh is rate limited.
            await self._refresh(force=True)
            key = self._find_key(kid)
        if key is None:
            raise TokenRejectedError("Could not validate credentials. Unknown signing key")
        return key

    def _find_key(self, kid: object) -> object | None:
        keys = self._state.keys
        if keys is None:
            return None
        if isinstance(kid, str):
            for key in keys.keys:
                if key.key_id == kid:
                    return key.key
            return None
        # No kid in the header: only safe when the provider publishes exactly one key.
        return keys.keys[0].key if len(keys.keys) == 1 else None

    async def _refresh(self, *, force: bool) -> None:
        async with self._refresh_lock:
            state = self._state
            now = self.clock()
            if force:
                if now - state.last_attempt_at < MIN_FORCED_REFRESH_SECONDS:
                    return  # the keys were fetched moments ago, so an unknown kid really is unknown
            elif state.keys is not None and now - state.fetched_at <= self.settings.jwks_refresh_seconds:
                return  # another request refreshed while this one waited for the lock
            state.last_attempt_at = now

            try:
                discovery = await asyncio.to_thread(
                    self.http_get_json, f"{self.settings.issuer.rstrip('/')}/.well-known/openid-configuration", None
                )
                if discovery.get("issuer") != self.settings.issuer:
                    raise ValueError("discovery issuer does not match OIDC_ISSUER")
                jwks_uri = discovery["jwks_uri"]
                jwks = await asyncio.to_thread(self.http_get_json, jwks_uri, None)
                keys = jwt.PyJWKSet.from_dict(jwks)
            except (requests.RequestException, ValueError, KeyError, OSError, jwt.PyJWTError) as error:
                logger.warning("OIDC key refresh failed: %s", type(error).__name__)
                stale = state.keys is None or now - state.fetched_at > self.settings.jwks_max_age_seconds
                if stale:
                    raise AuthUnavailableError("The identity provider keys are unavailable") from None
                return  # keep serving the cached keys until they are too old

            state.keys = keys
            state.userinfo_endpoint = discovery.get("userinfo_endpoint")
            state.fetched_at = now
