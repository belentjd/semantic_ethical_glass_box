"""Verification of locally issued tokens against a keyring of public keys.

Tokens are signed offline with a private key (see `tools/generate_jwt.py`). The backend only holds public keys, so a
leaked server configuration cannot mint tokens, and a leaked private key is contained to its `kid`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

from core.auth_types import TokenRejectedError, VerifiedToken
from core.roles import ROLE_VALUES

DEFAULT_ISSUER = "segb"
DEFAULT_AUDIENCE = "segb"
PUBLIC_KEY_SUFFIXES = (".pub", ".pem")
REQUIRED_CLAIMS = ("username", "roles", "exp", "iss", "aud")


class KeyringError(ValueError):
    """The public key configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class KeyringEntry:
    key: object
    algorithm: str


def algorithm_for_key(key: object) -> str:
    """Maps a key to the single JWT algorithm it may be used with."""
    if isinstance(key, ed25519.Ed25519PublicKey | ed25519.Ed25519PrivateKey):
        return "EdDSA"
    if isinstance(key, rsa.RSAPublicKey | rsa.RSAPrivateKey):
        return "RS256"
    if isinstance(key, ec.EllipticCurvePublicKey | ec.EllipticCurvePrivateKey) and key.curve.name == "secp256r1":
        return "ES256"
    raise KeyringError("Unsupported key type. Use Ed25519, RSA or EC P-256 keys.")


def generate_keypair(kind: str = "ed25519") -> tuple[bytes, bytes]:
    """Creates a key pair and returns (private_pem, public_pem). The private key is not encrypted."""
    if kind == "ed25519":
        private: object = ed25519.Ed25519PrivateKey.generate()
    elif kind == "rsa":
        private = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    else:
        raise KeyringError(f"Unsupported key kind {kind!r}. Use 'ed25519' or 'rsa'.")
    private_pem = private.private_bytes(  # type: ignore[attr-defined]
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    public_pem = private.public_key().public_bytes(  # type: ignore[attr-defined]
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def _load_public_pem(data: bytes, *, source: str) -> KeyringEntry:
    try:
        key = serialization.load_pem_public_key(data)
    except ValueError as error:
        raise KeyringError(f"{source} is not a PEM public key.") from error
    return KeyringEntry(key=key, algorithm=algorithm_for_key(key))


def load_keyring(location: str) -> dict[str, KeyringEntry]:
    """Loads public keys from a directory of `<kid>.pub` / `<kid>.pem` files or from a JWKS file."""
    path = Path(location)
    keys: dict[str, KeyringEntry] = {}
    if path.is_dir():
        for file in sorted(path.iterdir()):
            if file.is_file() and file.suffix in PUBLIC_KEY_SUFFIXES:
                keys[file.stem] = _load_public_pem(file.read_bytes(), source=str(file))
    elif path.is_file():
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            entries = document["keys"]
        except (ValueError, KeyError, TypeError) as error:
            raise KeyringError(f"{path} is not a JWKS document.") from error
        for entry in entries:
            kid = entry.get("kid") if isinstance(entry, dict) else None
            if not isinstance(kid, str) or not kid:
                raise KeyringError(f"Every key in {path} needs a 'kid'.")
            try:
                key = jwt.PyJWK(entry).key
            except jwt.PyJWTError as error:
                raise KeyringError(f"Key {kid!r} in {path} cannot be loaded.") from error
            keys[kid] = KeyringEntry(key=key, algorithm=algorithm_for_key(key))
    else:
        raise KeyringError(f"SEGB_LOCAL_PUBLIC_KEYS points to {location!r}, which does not exist.")

    if not keys:
        raise KeyringError(f"No public keys found in {location!r}. Create one with `generate_jwt keygen`.")
    return keys


class LocalVerifier:
    """Verifies tokens signed by one of the keys in the keyring."""

    def __init__(self, keys: Mapping[str, KeyringEntry], *, issuer: str, audience: str) -> None:
        self._keys = dict(keys)
        self._issuer = issuer
        self._audience = audience

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._keys))

    async def verify(self, token: str) -> VerifiedToken:
        try:
            kid = jwt.get_unverified_header(token).get("kid")
        except jwt.PyJWTError:
            raise TokenRejectedError("Could not validate credentials. Invalid Token") from None
        entry = self._keys.get(kid) if isinstance(kid, str) else None
        if entry is None:
            raise TokenRejectedError("Could not validate credentials. Unknown signing key")

        try:
            claims = jwt.decode(
                token,
                entry.key,  # type: ignore[arg-type]
                algorithms=[entry.algorithm],
                audience=self._audience,
                issuer=self._issuer,
                options={"require": list(REQUIRED_CLAIMS)},
            )
        except jwt.MissingRequiredClaimError as error:
            raise TokenRejectedError(f"Could not validate credentials. Missing claim: {error.claim}") from None
        except jwt.ExpiredSignatureError:
            raise TokenRejectedError("Could not validate credentials. Expired Token") from None
        except jwt.InvalidTokenError:
            raise TokenRejectedError("Could not validate credentials. Invalid Token") from None
        return identity_from_claims(claims)


def identity_from_claims(claims: Mapping[str, object]) -> VerifiedToken:
    """Checks the SEGB claims (`username`, `roles`) of a verified local token."""
    username = claims.get("username")
    if not isinstance(username, str) or not username.strip():
        raise TokenRejectedError("Could not validate credentials. Invalid Token: username claim is invalid")
    roles = claims.get("roles")
    if not isinstance(roles, list) or not roles:
        raise TokenRejectedError("Could not validate credentials. Invalid Token: roles claim is invalid")
    for role in roles:
        if not isinstance(role, str) or role not in ROLE_VALUES:
            raise TokenRejectedError("Could not validate credentials. Invalid Token: role is not allowed")
    name = claims.get("name")
    exp = claims.get("exp")
    return VerifiedToken(
        username=username,
        roles=list(roles),
        name=name if isinstance(name, str) else None,
        exp=exp if isinstance(exp, int) else None,
    )
