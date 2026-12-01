"""HTTP-level authentication and authorization matrix (#54).

Every route is called through the real FastAPI router with the real token verification of each auth mode. Only the
store behind the routes is a fake; no token check is mocked. A route that is not in the matrix fails the inventory test,
so a new endpoint cannot ship without a role decision, and the matrix must agree with docs/reference/api-and-roles.md.
"""

from __future__ import annotations

import re
import time
import unittest
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jwt
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.router import router
from core import security
from core.local_auth import KeyringEntry, LocalVerifier, generate_keypair
from core.oidc import OidcSettings, OidcVerifier
from test_api_endpoints_e2e import FakeVirtuosoStore

DOC = Path(__file__).resolve().parents[4] / "docs" / "reference" / "api-and-roles.md"
TTL = "@prefix ex: <https://example.org/> .\nex:a a ex:B .\n"
QUERY = "SELECT * WHERE { ?s ?p ?o } LIMIT 1"
ROLES = ("logger", "auditor", "admin")

PUBLIC = None
ADMIN = frozenset({"admin"})
LOGGER_ADMIN = frozenset({"logger", "admin"})
AUDITOR_ADMIN = frozenset({"auditor", "admin"})


@dataclass(frozen=True)
class Route:
    method: str
    path: str  # OpenAPI template, for example /shared-context/review/{case_id}/accept
    allowed: frozenset[str] | None  # None means public
    kwargs: dict = field(default_factory=dict, hash=False, compare=False)

    @property
    def url(self) -> str:
        return self.path.replace("{case_id}", "case-1")

    @property
    def key(self) -> tuple[str, str]:
        return self.method, self.path


TURTLE = {"headers": {"content-type": "text/turtle"}, "content": TTL}
MATRIX = (
    Route("GET", "/healthz/live", PUBLIC),
    Route("GET", "/healthz/ready", PUBLIC),
    Route("GET", "/auth/mode", PUBLIC),
    Route("GET", "/health", PUBLIC),
    Route("POST", "/ttl/validate", ADMIN, {"json": {"ttl_content": TTL}}),
    Route("POST", "/ttl", LOGGER_ADMIN, {"json": {"ttl_content": TTL}}),
    Route("GET", "/events", AUDITOR_ADMIN),
    Route("GET", "/query", AUDITOR_ADMIN, {"params": {"query": QUERY}}),
    Route("POST", "/query/validate", AUDITOR_ADMIN, {"json": {"query": QUERY}}),
    Route("POST", "/ttl/delete_all", ADMIN, {"json": {}}),
    Route("POST", "/log", LOGGER_ADMIN, TURTLE),
    Route("GET", "/legacy/usage", ADMIN),
    Route("GET", "/history", AUDITOR_ADMIN),
    Route("GET", "/log", AUDITOR_ADMIN, {"params": {"log_id": "log-1"}}),
    Route("GET", "/logs/server", ADMIN),
    Route(
        "POST",
        "/shared-context/resolve",
        LOGGER_ADMIN,
        {"json": {"event_kind": "human_utterance", "observed_at": "2026-01-01T00:00:00Z"}},
    ),
    Route("POST", "/shared-context/reconcile", ADMIN),
    Route("GET", "/shared-context/stats", AUDITOR_ADMIN),
    Route("GET", "/shared-context/review/pending", ADMIN),
    Route(
        "POST",
        "/shared-context/review/{case_id}/accept",
        ADMIN,
        {"json": {"target_context_uri": "https://example.org/ctx"}},
    ),
    Route("POST", "/shared-context/review/{case_id}/reject", ADMIN),
)
PROTECTED = tuple(route for route in MATRIX if route.allowed is not None)


def _app() -> tuple[TestClient, FakeVirtuosoStore]:
    app = FastAPI()
    app.include_router(router)
    store = FakeVirtuosoStore()
    app.state.services = SimpleNamespace(virtuoso=store, shared_context=mock.Mock(), virtuoso_ok=True)
    # Handlers behind the auth check run against a fake store and may fail; only the auth outcome matters here.
    return TestClient(app, raise_server_exceptions=False), store


def _call(client: TestClient, route: Route, token: str | None = None):
    kwargs = dict(route.kwargs)
    headers = dict(kwargs.pop("headers", {}))
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    return client.request(route.method, route.url, headers=headers, **kwargs)


class TestRouteInventory(unittest.TestCase):
    def test_the_matrix_covers_every_route_of_the_api(self) -> None:
        app = FastAPI()
        app.include_router(router)
        actual = {
            (method.upper(), path)
            for path, operations in app.openapi()["paths"].items()
            for method in operations
        }
        self.assertEqual(actual, {route.key for route in MATRIX})

    def test_the_matrix_agrees_with_the_documented_roles(self) -> None:
        documented: dict[tuple[str, str], frozenset[str] | None] = {}
        for line in DOC.read_text(encoding="utf-8").splitlines():
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if len(cells) < 3 or not re.fullmatch(r"`(GET|POST|PUT|PATCH|DELETE)`", cells[0]):
                continue
            method, path = cells[0].strip("`"), cells[1].strip("`").split("?")[0]
            roles = frozenset(re.findall(r"`(\w+)`", cells[2]))
            documented[(method, path)] = None if cells[2] == "public" else roles

        self.assertEqual(documented, {route.key: route.allowed for route in MATRIX})


class AuthMatrix:
    """Behaviour every authenticated mode must show. Subclasses supply the mode and its tokens."""

    client: TestClient
    store: FakeVirtuosoStore

    def activate(self):  # context manager that turns the mode on
        raise NotImplementedError

    def token(self, role: str, **overrides: object) -> str:
        raise NotImplementedError

    identity = ""  # what the audit trail must record for tokens of this mode

    def setUp(self) -> None:
        self.client, self.store = _app()
        stack = self.activate()
        stack.__enter__()
        self.addCleanup(stack.__exit__, None, None, None)

    def assertAuth(self, response, expected: int, route: Route, who: str) -> None:
        self.assertEqual(response.status_code, expected, f"{who} on {route.method} {route.url}: {response.text[:200]}")

    def test_public_routes_need_no_token(self) -> None:
        for route in MATRIX:
            if route.allowed is None:
                response = _call(self.client, route)
                self.assertNotIn(response.status_code, (401, 403), route.url)

    def test_protected_routes_refuse_a_missing_or_malformed_token_with_401(self) -> None:
        for route in PROTECTED:
            for label, token in (("no token", None), ("garbage", "not-a-token"), ("empty", "")):
                with self.subTest(route=route.key, token=label):
                    response = _call(self.client, route, token)
                    self.assertAuth(response, 401, route, label)
                    self.assertIn("www-authenticate", response.headers)

    def test_each_role_reaches_exactly_the_routes_it_is_allowed(self) -> None:
        for role in ROLES:
            token = self.token(role)
            for route in PROTECTED:
                with self.subTest(role=role, route=route.key):
                    response = _call(self.client, route, token)
                    if role in route.allowed:
                        self.assertNotIn(response.status_code, (401, 403), f"{role} on {route.key}")
                    else:
                        self.assertAuth(response, 403, route, role)

    def test_public_routes_still_work_with_a_valid_token(self) -> None:
        token = self.token("auditor")
        for route in MATRIX:
            if route.allowed is None:
                self.assertNotIn(_call(self.client, route, token).status_code, (401, 403), route.url)

    def test_an_expired_token_is_refused_everywhere(self) -> None:
        token = self.token("admin", exp=int(time.time()) - 3600)
        for route in PROTECTED:
            with self.subTest(route=route.key):
                self.assertAuth(_call(self.client, route, token), 401, route, "expired")

    def test_a_token_for_another_audience_is_refused(self) -> None:
        token = self.token("admin", aud="another-service")
        for route in PROTECTED:
            with self.subTest(route=route.key):
                self.assertAuth(_call(self.client, route, token), 401, route, "wrong audience")

    def test_a_token_from_another_issuer_is_refused(self) -> None:
        token = self.token("admin", iss="https://evil.example")
        for route in PROTECTED:
            with self.subTest(route=route.key):
                self.assertAuth(_call(self.client, route, token), 401, route, "wrong issuer")

    def test_the_audit_trail_records_the_token_identity_not_the_claimed_user(self) -> None:
        response = self.client.post(
            "/ttl",
            json={"ttl_content": TTL, "user": "someone_else"},
            headers={"authorization": f"Bearer {self.token('logger')}"},
        )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.store.audits[-1].username, self.identity)
        self.assertEqual(self.store.audits[-1].roles, ("logger",))


class TestLocalMode(AuthMatrix, unittest.TestCase):
    identity = "robot"

    @classmethod
    def setUpClass(cls) -> None:
        private_pem, public_pem = generate_keypair("ed25519")
        cls.private_key = serialization.load_pem_private_key(private_pem, password=None)
        cls.public_key = serialization.load_pem_public_key(public_pem)

    def activate(self):
        verifier = LocalVerifier({"lab": KeyringEntry(self.public_key, "EdDSA")}, issuer="segb", audience="segb")
        return mock.patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, _VERIFIER=verifier)

    def token(self, role: str, **overrides: object) -> str:
        now = int(time.time())
        claims = {
            "username": self.identity, "roles": [role], "iss": "segb", "aud": "segb", "iat": now, "exp": now + 600,
            **overrides,
        }
        return jwt.encode(claims, self.private_key, algorithm="EdDSA", headers={"kid": "lab"})


class TestOidcMode(AuthMatrix, unittest.TestCase):
    identity = "sub-narratia"
    issuer = "https://idp.example/realms/egi"
    entitlements = {
        "logger": "urn:segb:role=logger",
        "auditor": "urn:segb:role=auditor",
        "admin": "urn:segb:role=admin",
        "none": "urn:other:group",
    }

    @classmethod
    def setUpClass(cls) -> None:
        cls.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def _http(self, url: str, headers=None) -> dict:
        if url.endswith("/.well-known/openid-configuration"):
            return {"issuer": self.issuer, "jwks_uri": f"{self.issuer}/certs", "userinfo_endpoint": f"{self.issuer}/ui"}
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": "k1", "use": "sig", "alg": "RS256"}]}

    def activate(self):
        settings = OidcSettings(
            issuer=self.issuer,
            audience="segb-client",
            role_map={value: (role,) for role, value in self.entitlements.items() if role != "none"},
        )
        verifier = OidcVerifier(settings, http_get_json=self._http)
        return mock.patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=verifier)

    def token(self, role: str, **overrides: object) -> str:
        now = int(time.time())
        claims = {
            "iss": self.issuer, "aud": "segb-client", "sub": self.identity, "iat": now, "exp": now + 600,
            "eduperson_entitlement": [self.entitlements[role]],
            **overrides,
        }
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": "k1"})

    def test_a_valid_token_without_a_mapped_entitlement_is_forbidden_not_unauthorized(self) -> None:
        token = self.token("none")
        for route in PROTECTED:
            with self.subTest(route=route.key):
                self.assertAuth(_call(self.client, route, token), 403, route, "no mapped role")

    def test_the_provider_being_down_with_no_cached_keys_refuses_requests_with_503(self) -> None:
        def unreachable(url: str, headers=None) -> dict:
            raise requests.ConnectionError("idp down")

        settings = OidcSettings(issuer=self.issuer, audience="segb-client", role_map={"x": ("admin",)})
        verifier = OidcVerifier(settings, http_get_json=unreachable)
        with mock.patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=verifier):
            for route in PROTECTED:
                with self.subTest(route=route.key):
                    self.assertAuth(_call(self.client, route, self.token("admin")), 503, route, "idp down")
            for route in MATRIX:
                if route.allowed is None:
                    self.assertNotIn(_call(self.client, route).status_code, (401, 403, 503), route.url)


class TestNoneMode(unittest.TestCase):
    def test_every_route_is_open_and_the_caller_has_every_role(self) -> None:
        client, _ = _app()
        with mock.patch.multiple(security, AUTH_MODE=security.AuthMode.NONE, _VERIFIER=None):
            for route in MATRIX:
                with self.subTest(route=route.key):
                    self.assertNotIn(_call(client, route).status_code, (401, 403), route.url)


class TestUnconfiguredMode(unittest.TestCase):
    def test_protected_routes_fail_closed_and_public_ones_keep_working(self) -> None:
        client, _ = _app()
        with mock.patch.multiple(security, AUTH_MODE=None, _VERIFIER=None):
            for route in MATRIX:
                with self.subTest(route=route.key):
                    status = _call(client, route, "any-token").status_code
                    if route.allowed is None:
                        self.assertNotIn(status, (401, 403, 503))
                    else:
                        self.assertEqual(status, 503)


if __name__ == "__main__":
    unittest.main()
