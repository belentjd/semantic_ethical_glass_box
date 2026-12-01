"""The backend must refuse to start with a missing or inconsistent auth configuration (#53).

These tests run the real lifespan, so the check that matters in production is the one exercised: startup stops before
any service is built, and nothing is left half configured.
"""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import health_auth
from core import security
from core.local_auth import generate_keypair
from core.settings import load_settings
from services import runtime

OIDC_OK = {
    "AUTH_MODE": "oidc",
    "OIDC_ISSUER": "https://idp.example/realms/egi",
    "OIDC_AUDIENCE": "segb",
    "OIDC_ROLE_MAP": '{"urn:x:role=auditor": "auditor"}',
}


class TestAuthStartup(unittest.TestCase):
    def setUp(self) -> None:
        self.logger = mock.Mock()
        self.build_services = self.patch(
            mock.patch.object(
                runtime,
                "build_services",
                return_value=SimpleNamespace(virtuoso=mock.Mock(), monitor_task=None, virtuoso_ok=False),
            )
        )
        # Nothing behind the auth check is real: only the order of events and the auth state are under test.
        self.patch(mock.patch.object(runtime, "_retry_connect", new=mock.AsyncMock()))
        self.patch(mock.patch.object(runtime, "monitor_database_connections", new=mock.AsyncMock()))
        self.patch(mock.patch.multiple(security, AUTH_MODE=None, _VERIFIER=None))

    def patch(self, patcher: "mock._patch"):
        """Starts a patch and stops exactly that one afterwards, never anyone else's."""
        started = patcher.start()
        self.addCleanup(patcher.stop)
        return started

    def keys_dir(self) -> str:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        (Path(directory.name) / "lab.pub").write_bytes(generate_keypair()[1])
        return directory.name

    def lifespan(self):
        return runtime.create_lifespan(settings=load_settings(), logger=self.logger)

    def start(self, env: dict[str, str]) -> None:
        async def run() -> None:
            async with self.lifespan()(FastAPI()):
                pass

        with mock.patch.dict(os.environ, env, clear=True):
            asyncio.run(run())

    def assertRefusesToStart(self, env: dict[str, str], message: str) -> None:
        with self.assertRaises(SystemExit) as context:
            self.start(env)

        self.assertEqual(context.exception.code, 1)
        self.build_services.assert_not_called()
        self.assertIsNone(security.AUTH_MODE)
        self.assertIn(message, str(self.logger.error.call_args))

    def test_refuses_to_start_without_auth_mode(self) -> None:
        self.assertRefusesToStart({}, "AUTH_MODE is required")
        self.assertRefusesToStart({"AUTH_MODE": ""}, "AUTH_MODE is required")

    def test_a_secret_key_alone_no_longer_selects_a_mode(self) -> None:
        self.assertRefusesToStart({"SECRET_KEY": "x" * 32}, "AUTH_MODE is required")

    def test_refuses_to_start_with_an_unknown_mode(self) -> None:
        self.assertRefusesToStart({"AUTH_MODE": "basic"}, "not valid")

    def test_refuses_to_start_with_a_leftover_secret_key(self) -> None:
        for mode in ("none", "local", "oidc"):
            with self.subTest(mode=mode):
                self.assertRefusesToStart({"AUTH_MODE": mode, "SECRET_KEY": "x" * 32}, "SECRET_KEY is no longer used")

    def test_refuses_to_start_when_local_mode_has_no_keys(self) -> None:
        self.assertRefusesToStart({"AUTH_MODE": "local"}, "SEGB_LOCAL_PUBLIC_KEYS")
        with tempfile.TemporaryDirectory() as empty:
            self.assertRefusesToStart({"AUTH_MODE": "local", "SEGB_LOCAL_PUBLIC_KEYS": empty}, "No public keys")

    def test_refuses_to_start_when_oidc_mode_is_incomplete_or_insecure(self) -> None:
        for missing in ("OIDC_ISSUER", "OIDC_AUDIENCE", "OIDC_ROLE_MAP"):
            with self.subTest(missing=missing):
                env = {key: value for key, value in OIDC_OK.items() if key != missing}
                self.assertRefusesToStart(env, missing)
        self.assertRefusesToStart({**OIDC_OK, "OIDC_ISSUER": "http://idp.example/realm"}, "https")

    def test_a_failed_start_leaves_requests_failing_closed(self) -> None:
        with self.assertRaises(SystemExit):
            self.start({})

        self.assertEqual(self.http_auth_mode(), {"auth_mode": None, "auth_enabled": True})

    def test_demo_mode_starts_only_when_asked_for_and_says_so_loudly(self) -> None:
        mode = self.serve({"AUTH_MODE": "none"})

        self.assertEqual(mode, {"auth_mode": "none", "auth_enabled": False})
        self.logger.warning.assert_any_call(
            "AUTH_MODE=none: authentication is disabled and every request has every role."
        )

    def test_local_mode_starts_with_keys_and_reports_itself(self) -> None:
        mode = self.serve({"AUTH_MODE": "local", "SEGB_LOCAL_PUBLIC_KEYS": self.keys_dir()})

        self.assertEqual(mode, {"auth_mode": "local", "auth_enabled": True})
        self.logger.warning.assert_not_called()

    def test_oidc_mode_starts_when_configured_and_reports_itself(self) -> None:
        self.assertEqual(self.serve(OIDC_OK), {"auth_mode": "oidc", "auth_enabled": True})

    def serve(self, env: dict[str, str]) -> dict:
        """Starts the app through its lifespan and asks GET /auth/mode over HTTP."""
        app = FastAPI(lifespan=self.lifespan())
        app.include_router(health_auth.router)
        with mock.patch.dict(os.environ, env, clear=True), TestClient(app) as client:
            return client.get("/auth/mode").json()

    def http_auth_mode(self) -> dict:
        app = FastAPI()
        app.include_router(health_auth.router)
        return TestClient(app).get("/auth/mode").json()


if __name__ == "__main__":
    unittest.main()
