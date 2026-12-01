"""Types shared by the token verifiers (local keyring and OIDC)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class TokenRejectedError(Exception):
    """The token is missing a requirement or fails verification. Maps to 401."""


class AuthUnavailableError(Exception):
    """Authentication cannot be decided right now (for example the identity provider is down). Maps to 503."""


@dataclass(frozen=True, slots=True)
class VerifiedToken:
    """Identity extracted from a token whose signature and claims have been verified."""

    username: str
    roles: list[str]
    name: str | None = None
    exp: int | None = None


class TokenVerifier(Protocol):
    async def verify(self, token: str) -> VerifiedToken:
        """Returns the verified identity or raises TokenRejectedError / AuthUnavailableError."""
        ...
