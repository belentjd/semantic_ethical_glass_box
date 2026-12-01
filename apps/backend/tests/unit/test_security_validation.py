import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import jwt
from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import core.security as security
from core.auth_types import AuthUnavailableError
from core.local_auth import KeyringEntry, LocalVerifier, algorithm_for_key, generate_keypair


class _Signer:
    """A key pair plus the public half as the backend keyring would hold it."""

    def __init__(self, kid: str, kind: str = "ed25519") -> None:
        private_pem, public_pem = generate_keypair(kind)
        self.kid = kid
        self.private_pem = private_pem
        self.public_pem = public_pem
        self.private_key = serialization.load_pem_private_key(private_pem, password=None)
        public_key = serialization.load_pem_public_key(public_pem)
        self.entry = KeyringEntry(key=public_key, algorithm=algorithm_for_key(public_key))

    def token(self, **overrides: object) -> str:
        now = int(time.time())
        claims: dict[str, object] = {
            "username": "robot_logger",
            "roles": ["logger"],
            "iss": "segb",
            "aud": "segb",
            "iat": now,
            "nbf": now,
            "exp": now + 600,
        }
        claims.update(overrides)
        claims = {key: value for key, value in claims.items() if value is not None}
        return jwt.encode(
            claims,
            self.private_key,
            algorithm=self.entry.algorithm,
            headers={"kid": self.kid},
        )


def _credentials(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


def _local_auth(*signers: _Signer, issuer: str = "segb", audience: str = "segb"):
    verifier = LocalVerifier({s.kid: s.entry for s in signers}, issuer=issuer, audience=audience)
    return patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, _VERIFIER=verifier)


def _validate(token: str | None) -> security.User:
    credentials = _credentials(token) if token is not None else None
    return asyncio.run(security.validate_token(credentials))


class TestLocalTokenValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.lab = _Signer("2026-lab")
        cls.demo = _Signer("2026-demo", kind="rsa")

    def assertRejected(self, token: str | None, *, status_code: int = 401, text: str = "") -> None:
        with self.assertRaises(HTTPException) as context:
            _validate(token)
        self.assertEqual(context.exception.status_code, status_code)
        self.assertIn(text, context.exception.detail)

    def test_no_auth_mode_grants_all_roles(self) -> None:
        with patch.multiple(security, AUTH_MODE=security.AuthMode.NONE, _VERIFIER=None):
            user = _validate(None)

        self.assertEqual(user.username, "anonymous_user")
        self.assertCountEqual(user.roles, [role.value for role in security.Role])

    def test_unconfigured_mode_fails_closed(self) -> None:
        with patch.multiple(security, AUTH_MODE=None, _VERIFIER=None):
            self.assertRejected(None, status_code=503)

    def test_requires_authorization_header(self) -> None:
        with _local_auth(self.lab):
            self.assertRejected(None, text="Authorization header is required")

    def test_accepts_valid_token_from_each_key_type(self) -> None:
        with _local_auth(self.lab, self.demo):
            for signer in (self.lab, self.demo):
                with self.subTest(kid=signer.kid):
                    user = _validate(signer.token(name="Robot"))
                    self.assertEqual((user.username, user.roles, user.name), ("robot_logger", ["logger"], "Robot"))

    def test_rejects_missing_required_claims(self) -> None:
        with _local_auth(self.lab):
            for claim in ("exp", "iss", "aud"):
                with self.subTest(claim=claim):
                    self.assertRejected(self.lab.token(**{claim: None}), text=f"Missing claim: {claim}")

    def test_rejects_unknown_role_and_empty_roles(self) -> None:
        with _local_auth(self.lab):
            self.assertRejected(self.lab.token(roles=["superadmin"]), text="role is not allowed")
            self.assertRejected(self.lab.token(roles=[]), text="roles claim is invalid")

    def test_rejects_wrong_issuer_and_audience(self) -> None:
        with _local_auth(self.lab):
            self.assertRejected(self.lab.token(iss="someone-else"), text="Invalid Token")
            self.assertRejected(self.lab.token(aud="another-service"), text="Invalid Token")

    def test_rejects_expired_token(self) -> None:
        with _local_auth(self.lab):
            self.assertRejected(self.lab.token(exp=int(time.time()) - 10), text="Expired Token")

    def test_rejects_unknown_kid(self) -> None:
        with _local_auth(self.lab):
            self.assertRejected(self.demo.token(), text="Unknown signing key")

    def test_rejects_token_signed_by_another_key_under_a_known_kid(self) -> None:
        impostor = _Signer("2026-lab")
        with _local_auth(self.lab):
            self.assertRejected(impostor.token(), text="Invalid Token")

    def test_rejects_hmac_signed_token(self) -> None:
        forged = jwt.encode(
            {"username": "evil", "roles": ["admin"], "iss": "segb", "aud": "segb", "exp": int(time.time()) + 600},
            "x" * 32,
            algorithm="HS256",
            headers={"kid": self.lab.kid},
        )
        with _local_auth(self.lab):
            self.assertRejected(forged, text="Invalid Token")

    def test_rejects_unsigned_and_malformed_tokens(self) -> None:
        unsigned = jwt.encode({"username": "evil", "roles": ["admin"]}, key=None, algorithm="none")
        with _local_auth(self.lab):
            self.assertRejected(unsigned)
            self.assertRejected("not-a-jwt")

    def test_removing_one_kid_leaves_the_others_valid(self) -> None:
        lab_token, demo_token = self.lab.token(), self.demo.token()
        with _local_auth(self.lab, self.demo):
            self.assertEqual(_validate(demo_token).username, "robot_logger")
        with _local_auth(self.lab):
            self.assertEqual(_validate(lab_token).username, "robot_logger")
            self.assertRejected(demo_token, text="Unknown signing key")

    def test_identity_provider_outage_is_503(self) -> None:
        class _Down:
            async def verify(self, token: str):
                raise AuthUnavailableError("down")

        with patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=_Down()):
            self.assertRejected("a.b.c", status_code=503, text="temporarily unavailable")


class TestResolveAuthConfig(unittest.TestCase):
    def _keys_dir(self) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for kid in ("2026-lab", "2026-demo"):
            (Path(directory.name) / f"{kid}.pub").write_bytes(generate_keypair()[1])
        return directory.name

    def test_auth_mode_is_required(self) -> None:
        for env in ({}, {"AUTH_MODE": ""}, {"AUTH_MODE": "  "}):
            with self.subTest(env=env), self.assertRaises(security.AuthConfigError) as context:
                security.resolve_auth_config(env)
            self.assertIn("AUTH_MODE is required", str(context.exception))

    def test_rejects_unknown_mode(self) -> None:
        with self.assertRaises(security.AuthConfigError) as context:
            security.resolve_auth_config({"AUTH_MODE": "basic"})
        self.assertIn("not valid", str(context.exception))

    def test_none_mode_needs_nothing(self) -> None:
        self.assertEqual(security.resolve_auth_config({"AUTH_MODE": "none"}), (security.AuthMode.NONE, None))

    def test_a_leftover_secret_key_is_refused_in_every_mode(self) -> None:
        for mode in ("none", "local", "oidc"):
            with self.subTest(mode=mode), self.assertRaises(security.AuthConfigError) as context:
                security.resolve_auth_config({"AUTH_MODE": mode, "SECRET_KEY": "x" * 32})
            self.assertIn("SECRET_KEY is no longer used", str(context.exception))

    def test_local_mode_requires_a_keyring(self) -> None:
        with self.assertRaises(security.AuthConfigError) as context:
            security.resolve_auth_config({"AUTH_MODE": "local"})
        self.assertIn("SEGB_LOCAL_PUBLIC_KEYS", str(context.exception))

    def test_local_mode_rejects_a_missing_or_empty_keyring(self) -> None:
        with tempfile.TemporaryDirectory() as empty:
            for location in (empty, f"{empty}/missing"):
                with self.subTest(location=location), self.assertRaises(security.AuthConfigError):
                    security.resolve_auth_config({"AUTH_MODE": "local", "SEGB_LOCAL_PUBLIC_KEYS": location})

    def test_local_mode_loads_the_keyring_from_a_directory(self) -> None:
        mode, verifier = security.resolve_auth_config(
            {"AUTH_MODE": " LOCAL ", "SEGB_LOCAL_PUBLIC_KEYS": self._keys_dir()}
        )
        self.assertEqual(mode, security.AuthMode.LOCAL)
        self.assertEqual(verifier.key_ids, ("2026-demo", "2026-lab"))  # type: ignore[union-attr]

    def test_oidc_mode_requires_issuer_audience_and_role_map(self) -> None:
        role_map = '{"urn:x:role=auditor": "auditor"}'
        complete = {"AUTH_MODE": "oidc", "OIDC_ISSUER": "https://idp.example/realm", "OIDC_AUDIENCE": "segb",
                    "OIDC_ROLE_MAP": role_map}
        for missing in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_ROLE_MAP"):
            env = {key: value for key, value in complete.items() if key != missing}
            with self.subTest(missing=missing), self.assertRaises(security.AuthConfigError):
                security.resolve_auth_config(env)
        mode, verifier = security.resolve_auth_config(complete)
        self.assertEqual(mode, security.AuthMode.OIDC)
        self.assertIsNotNone(verifier)

    def test_configure_auth_activates_the_resolved_mode(self) -> None:
        with patch.multiple(security, AUTH_MODE=None, _VERIFIER=None):
            mode = security.configure_auth({"AUTH_MODE": "local", "SEGB_LOCAL_PUBLIC_KEYS": self._keys_dir()})
            self.assertEqual((mode, security.AUTH_MODE), (security.AuthMode.LOCAL, security.AuthMode.LOCAL))
            self.assertIsNotNone(security._VERIFIER)


if __name__ == "__main__":
    unittest.main()
