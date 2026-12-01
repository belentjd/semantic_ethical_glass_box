import asyncio
import time
import unittest
from unittest.mock import patch

import jwt
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

import core.security as security


class TestSecurityValidation(unittest.TestCase):
    @staticmethod
    def _make_credentials(payload: dict[str, object], *, secret: str) -> HTTPAuthorizationCredentials:
        token = jwt.encode(payload, secret, algorithm=security.ALGORITHM)
        return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)

    def test_no_auth_mode_grants_all_roles(self) -> None:
        with patch.multiple(security, AUTH_MODE=security.AuthMode.NONE, SECRET_KEY=None):
            user = asyncio.run(security.validate_token(None))

        self.assertEqual(user.username, "anonymous_user")
        self.assertCountEqual(user.roles, [role.value for role in security.Role])

    def test_requires_authorization_header_when_auth_enabled(self) -> None:
        with patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, SECRET_KEY="x" * 32):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(security.validate_token(None))

        self.assertEqual(context.exception.status_code, 401)
        self.assertEqual(context.exception.detail, "Authorization header is required")

    def test_rejects_missing_required_claim(self) -> None:
        secret = "x" * 32
        payload = {
            "username": "demo_admin",
            "roles": ["admin"],
            "iat": int(time.time()),
        }
        credentials = self._make_credentials(payload, secret=secret)

        with patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, SECRET_KEY=secret):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(security.validate_token(credentials))

        self.assertEqual(context.exception.status_code, 401)
        self.assertIn("Missing claim: exp", context.exception.detail)

    def test_rejects_unknown_role(self) -> None:
        secret = "x" * 32
        now = int(time.time())
        payload = {
            "username": "demo_admin",
            "roles": ["superadmin"],
            "iat": now,
            "nbf": now,
            "exp": now + 600,
        }
        credentials = self._make_credentials(payload, secret=secret)

        with patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, SECRET_KEY=secret):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(security.validate_token(credentials))

        self.assertEqual(context.exception.status_code, 401)
        self.assertIn("role is not allowed", context.exception.detail)

    def test_accepts_valid_role_and_claims(self) -> None:
        secret = "x" * 32
        now = int(time.time())
        payload = {
            "username": "robot_logger",
            "roles": ["logger"],
            "iat": now,
            "nbf": now,
            "exp": now + 600,
        }
        credentials = self._make_credentials(payload, secret=secret)

        with patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, SECRET_KEY=secret):
            user = asyncio.run(security.validate_token(credentials))

        self.assertEqual(user.username, "robot_logger")
        self.assertEqual(user.roles, ["logger"])

    def test_unconfigured_mode_fails_closed(self) -> None:
        with patch.multiple(security, AUTH_MODE=None, SECRET_KEY=None):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(security.validate_token(None))

        self.assertEqual(context.exception.status_code, 503)


class TestResolveAuthConfig(unittest.TestCase):
    def test_auth_mode_is_required(self) -> None:
        for env in ({}, {"AUTH_MODE": ""}, {"AUTH_MODE": "  "}, {"SECRET_KEY": "x" * 32}):
            with self.subTest(env=env), self.assertRaises(security.AuthConfigError) as context:
                security.resolve_auth_config(env)
            self.assertIn("AUTH_MODE is required", str(context.exception))

    def test_rejects_unknown_mode(self) -> None:
        with self.assertRaises(security.AuthConfigError) as context:
            security.resolve_auth_config({"AUTH_MODE": "basic"})
        self.assertIn("not valid", str(context.exception))

    def test_none_mode_needs_no_secret(self) -> None:
        self.assertEqual(security.resolve_auth_config({"AUTH_MODE": "none"}), (security.AuthMode.NONE, None))
        self.assertEqual(security.resolve_auth_config({"AUTH_MODE": "none", "SECRET_KEY": ""}), (security.AuthMode.NONE, None))

    def test_none_mode_with_a_secret_is_refused(self) -> None:
        with self.assertRaises(security.AuthConfigError):
            security.resolve_auth_config({"AUTH_MODE": "none", "SECRET_KEY": "x" * 32})

    def test_local_mode_requires_a_secret(self) -> None:
        with self.assertRaises(security.AuthConfigError):
            security.resolve_auth_config({"AUTH_MODE": "local"})
        mode, secret = security.resolve_auth_config({"AUTH_MODE": " LOCAL ", "SECRET_KEY": "x" * 32})
        self.assertEqual((mode, secret), (security.AuthMode.LOCAL, "x" * 32))

    def test_oidc_mode_is_refused_until_it_exists(self) -> None:
        with self.assertRaises(security.AuthConfigError):
            security.resolve_auth_config({"AUTH_MODE": "oidc"})

    def test_configure_auth_activates_the_resolved_mode(self) -> None:
        with patch.multiple(security, AUTH_MODE=None, SECRET_KEY=None):
            mode = security.configure_auth({"AUTH_MODE": "local", "SECRET_KEY": "x" * 32})
            self.assertEqual((mode, security.AUTH_MODE, security.SECRET_KEY), (security.AuthMode.LOCAL, mode, "x" * 32))


if __name__ == "__main__":
    unittest.main()

