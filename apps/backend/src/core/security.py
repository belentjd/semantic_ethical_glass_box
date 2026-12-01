"""Authentication and authorization helpers.

`AUTH_MODE` selects how bearer tokens are checked:

- `none`: no authentication, every request has every role (open demos only).
- `local`: tokens signed offline with a private key, verified against a keyring of public keys.
- `oidc`: access tokens from an external OIDC provider, verified against its published keys.

See docs/architecture/adr-identity.md.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from enum import Enum
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from core.auth_types import AuthUnavailableError, TokenRejectedError, TokenVerifier
from core.local_auth import DEFAULT_AUDIENCE, DEFAULT_ISSUER, KeyringError, LocalVerifier, load_keyring
from core.oidc import OidcConfigError, OidcSettings, OidcVerifier
from core.roles import Role

__all__ = [
    "AUTH_MODE",
    "AuthConfigError",
    "AuthMode",
    "Role",
    "User",
    "configure_auth",
    "require_roles",
    "resolve_auth_config",
    "validate_token",
]

logger = logging.getLogger("segb.auth")


class User(BaseModel):
    username: str
    name: str | None = None
    roles: list[str]
    exp: int | None = None


class AuthMode(str, Enum):
    NONE = "none"
    LOCAL = "local"
    OIDC = "oidc"


class AuthConfigError(RuntimeError):
    """The authentication configuration is missing or inconsistent. The backend must not start."""


# Both are set by `configure_auth()` at startup. Until then the mode is unknown and requests fail closed.
AUTH_MODE: AuthMode | None = None
_VERIFIER: TokenVerifier | None = None
security = HTTPBearer(auto_error=False)


def resolve_auth_config(env: Mapping[str, str]) -> tuple[AuthMode, TokenVerifier | None]:
    """Reads AUTH_MODE (required) and builds the token verifier it needs. Raises AuthConfigError if unusable."""
    raw_mode = (env.get("AUTH_MODE") or "").strip().lower()
    if not raw_mode:
        raise AuthConfigError("AUTH_MODE is required. Set it to 'local', 'oidc' or, for open demos only, 'none'.")
    try:
        mode = AuthMode(raw_mode)
    except ValueError:
        raise AuthConfigError(f"AUTH_MODE={raw_mode!r} is not valid. Use one of: none, local, oidc.") from None

    if (env.get("SECRET_KEY") or "").strip():
        raise AuthConfigError(
            "SECRET_KEY is no longer used (HS256 tokens were replaced by signed keys). Remove it and, for "
            "AUTH_MODE=local, set SEGB_LOCAL_PUBLIC_KEYS. See docs/operations/authentication-and-jwt.md."
        )

    try:
        if mode is AuthMode.NONE:
            return mode, None
        if mode is AuthMode.LOCAL:
            location = (env.get("SEGB_LOCAL_PUBLIC_KEYS") or "").strip()
            if not location:
                raise AuthConfigError(
                    "AUTH_MODE=local requires SEGB_LOCAL_PUBLIC_KEYS (a directory of <kid>.pub files or a JWKS file)."
                )
            verifier: TokenVerifier = LocalVerifier(
                load_keyring(location),
                issuer=(env.get("SEGB_TOKEN_ISSUER") or "").strip() or DEFAULT_ISSUER,
                audience=(env.get("SEGB_TOKEN_AUDIENCE") or "").strip() or DEFAULT_AUDIENCE,
            )
            return mode, verifier
        return mode, OidcVerifier(OidcSettings.from_env(env))
    except (KeyringError, OidcConfigError) as error:
        raise AuthConfigError(str(error)) from error


def configure_auth(env: Mapping[str, str] | None = None) -> AuthMode:
    """Resolves the auth configuration from the environment and activates it."""
    global AUTH_MODE, _VERIFIER
    mode, verifier = resolve_auth_config(os.environ if env is None else env)
    AUTH_MODE, _VERIFIER = mode, verifier
    return mode


def _raise_invalid_token(message: str) -> None:
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=message,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def validate_token(
    auth_credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(security)],
) -> User:
    """Validates the bearer token for the active auth mode. `none` grants all roles; an unset mode fails closed."""
    if AUTH_MODE is AuthMode.NONE:
        return User(
            username="anonymous_user",
            name="Unknown User - No Security Enabled",
            roles=[role.value for role in Role],
            exp=None,
        )
    verifier = _VERIFIER
    if AUTH_MODE is None or verifier is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        )

    if auth_credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authorization header is required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        verified = await verifier.verify(auth_credentials.credentials)
    except TokenRejectedError as error:
        _raise_invalid_token(str(error))
    except AuthUnavailableError as error:
        logger.error("Authentication unavailable: %s", error)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is temporarily unavailable",
        ) from None
    return User(username=verified.username, name=verified.name, roles=verified.roles, exp=verified.exp)


def require_roles(user: User, *, allowed: tuple[Role, ...]) -> None:
    """Checks that the user contains at least one allowed role."""
    allowed_values = {role.value for role in allowed}
    if not any(role in allowed_values for role in user.roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User does not have permission to perform this action",
        )
