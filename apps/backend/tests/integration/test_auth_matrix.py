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
    """Behaviour every authenticated mode must show. Subclasses supply the mode and how its tokens are made."""

    client: TestClient
    store: FakeVirtuosoStore
    identity = ""  # what the audit trail must record for tokens of this mode
    mode_name = ""  # what GET /auth/mode must report
    kid = ""  # key id carried by this mode's tokens
    required_claims: tuple[str, ...] = ()

    def activate(self):  # context manager that turns the mode on
        raise NotImplementedError

    def claims(self, granted: tuple[str, ...], **overrides: object) -> dict:
        """Valid claims for a caller with the `granted` roles. A None override removes the claim."""
        raise NotImplementedError

    def sign(self, claims: dict, key: object = None) -> str:
        """Signs claims with the mode's trusted key, or with `key`."""
        raise NotImplementedError

    foreign_key: object  # a key the backend does not trust, of the same type as the trusted one

    def token(self, *roles: str, **overrides: object) -> str:
        return self.sign(self.claims(roles, **overrides))

    def setUp(self) -> None:
        self.client, self.store = _app()
        stack = self.activate()
        stack.__enter__()
        self.addCleanup(stack.__exit__, None, None, None)

    def assertAuth(self, response, expected: int, route: Route, who: str) -> None:
        self.assertEqual(response.status_code, expected, f"{who} on {route.method} {route.url}: {response.text[:200]}")

    def assertAllProtectedRoutesRefuse(self, token: str, status: int, who: str) -> None:
        for route in PROTECTED:
            with self.subTest(route=route.key, token=who):
                self.assertAuth(_call(self.client, route, token), status, route, who)

    def test_public_routes_need_no_token(self) -> None:
        for route in MATRIX:
            if route.allowed is None:
                response = _call(self.client, route)
                self.assertNotIn(response.status_code, (401, 403), route.url)

    def test_the_auth_mode_endpoint_reports_the_active_mode(self) -> None:
        response = self.client.get("/auth/mode")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"auth_mode": self.mode_name, "auth_enabled": True})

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

    def test_a_token_with_several_roles_reaches_the_routes_of_any_of_them(self) -> None:
        for roles in (("logger", "auditor"), ("logger", "admin"), ("auditor", "logger", "admin")):
            token = self.token(*roles)
            for route in PROTECTED:
                with self.subTest(roles=roles, route=route.key):
                    response = _call(self.client, route, token)
                    if set(roles) & route.allowed:
                        self.assertNotIn(response.status_code, (401, 403), f"{roles} on {route.key}")
                    else:
                        self.assertAuth(response, 403, route, str(roles))

    def test_public_routes_still_work_with_a_valid_token(self) -> None:
        token = self.token("auditor")
        for route in MATRIX:
            if route.allowed is None:
                self.assertNotIn(_call(self.client, route, token).status_code, (401, 403), route.url)

    def test_an_expired_token_is_refused_everywhere(self) -> None:
        self.assertAllProtectedRoutesRefuse(self.token("admin", exp=int(time.time()) - 3600), 401, "expired")

    def test_a_token_for_another_audience_is_refused(self) -> None:
        self.assertAllProtectedRoutesRefuse(self.token("admin", aud="another-service"), 401, "wrong audience")

    def test_a_token_from_another_issuer_is_refused(self) -> None:
        self.assertAllProtectedRoutesRefuse(self.token("admin", iss="https://evil.example"), 401, "wrong issuer")

    def test_a_token_missing_a_required_claim_is_refused_everywhere(self) -> None:
        for claim in self.required_claims:
            self.assertAllProtectedRoutesRefuse(self.token("admin", **{claim: None}), 401, f"no {claim}")

    def test_a_token_signed_with_an_untrusted_key_is_refused_even_under_a_known_kid(self) -> None:
        forged = self.sign(self.claims(("admin",)), key=self.foreign_key)
        self.assertAllProtectedRoutesRefuse(forged, 401, "invalid signature")

    def test_a_token_whose_payload_was_edited_after_signing_is_refused(self) -> None:
        header, _, signature = self.token("logger").split(".")
        escalated = self.token("admin").split(".")[1]  # the admin payload, with the logger's signature
        self.assertAllProtectedRoutesRefuse(f"{header}.{escalated}.{signature}", 401, "tampered payload")

    def test_a_token_signed_with_a_shared_secret_is_refused(self) -> None:
        hmac_token = jwt.encode(self.claims(("admin",)), "k" * 32, algorithm="HS256", headers={"kid": self.kid})
        self.assertAllProtectedRoutesRefuse(hmac_token, 401, "HS256")

    def test_an_unsigned_token_is_refused(self) -> None:
        unsigned = jwt.encode(self.claims(("admin",)), key=None, algorithm="none", headers={"kid": self.kid})
        self.assertAllProtectedRoutesRefuse(unsigned, 401, "unsigned")

    def test_the_audit_trail_records_the_token_identity_not_the_claimed_user(self) -> None:
        response = self.client.post(
            "/ttl",
            json={"ttl_content": TTL, "user": "someone_else"},
            headers={"authorization": f"Bearer {self.token('logger')}"},
        )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.store.audits[-1].username, self.identity)
        self.assertEqual(self.store.audits[-1].roles, ("logger",))

    def test_the_legacy_log_route_audits_the_token_identity_too(self) -> None:
        response = self.client.post(
            "/log",
            content=TTL,
            headers={"authorization": f"Bearer {self.token('logger')}", "content-type": "text/turtle"},
        )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual((self.store.audits[-1].username, self.store.audits[-1].route), (self.identity, "POST /log"))


class TestLocalMode(AuthMatrix, unittest.TestCase):
    identity = "robot"
    mode_name = "local"
    kid = "lab"
    required_claims = ("username", "roles", "exp", "iss", "aud")

    @classmethod
    def setUpClass(cls) -> None:
        private_pem, public_pem = generate_keypair("ed25519")
        cls.private_key = serialization.load_pem_private_key(private_pem, password=None)
        cls.public_key = serialization.load_pem_public_key(public_pem)
        cls.foreign_key = serialization.load_pem_private_key(generate_keypair("ed25519")[0], password=None)

    def activate(self):
        verifier = LocalVerifier({self.kid: KeyringEntry(self.public_key, "EdDSA")}, issuer="segb", audience="segb")
        return mock.patch.multiple(security, AUTH_MODE=security.AuthMode.LOCAL, _VERIFIER=verifier)

    def claims(self, granted: tuple[str, ...], **overrides: object) -> dict:
        now = int(time.time())
        claims = {
            "username": self.identity, "roles": list(granted), "iss": "segb", "aud": "segb", "iat": now,
            "exp": now + 600, **overrides,
        }
        return {key: value for key, value in claims.items() if value is not None}

    def sign(self, claims: dict, key: object = None) -> str:
        return jwt.encode(claims, key or self.private_key, algorithm="EdDSA", headers={"kid": self.kid})

    def test_a_token_with_a_role_that_does_not_exist_or_no_roles_is_refused(self) -> None:
        self.assertAllProtectedRoutesRefuse(self.token("superadmin"), 401, "unknown role")
        self.assertAllProtectedRoutesRefuse(self.token(), 401, "no roles")

    def test_a_token_signed_by_a_key_that_is_not_in_the_keyring_is_refused(self) -> None:
        token = jwt.encode(self.claims(("admin",)), self.private_key, algorithm="EdDSA", headers={"kid": "unlisted"})
        self.assertAllProtectedRoutesRefuse(token, 401, "unknown kid")


class TestOidcMode(AuthMatrix, unittest.TestCase):
    identity = "sub-narratia"
    mode_name = "oidc"
    kid = "k1"
    required_claims = ("exp", "iss", "aud", "sub")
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
        cls.foreign_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    userinfo_entitlements: list[str] = []

    def _http(self, url: str, headers=None) -> dict:
        if url.endswith("/.well-known/openid-configuration"):
            return {"issuer": self.issuer, "jwks_uri": f"{self.issuer}/certs", "userinfo_endpoint": f"{self.issuer}/ui"}
        if url.endswith("/ui"):
            answer: dict = {"sub": self.identity}
            if self.userinfo_entitlements:
                answer["eduperson_entitlement"] = self.userinfo_entitlements
            return answer
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.private_key.public_key(), as_dict=True)
        return {"keys": [{**jwk, "kid": self.kid, "use": "sig", "alg": "RS256"}]}

    def activate(self):
        settings = OidcSettings(
            issuer=self.issuer,
            audience="segb-client",
            role_map={value: (role,) for role, value in self.entitlements.items() if role != "none"},
        )
        verifier = OidcVerifier(settings, http_get_json=self._http)
        return mock.patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=verifier)

    def claims(self, granted: tuple[str, ...], **overrides: object) -> dict:
        now = int(time.time())
        claims = {
            "iss": self.issuer, "aud": "segb-client", "sub": self.identity, "iat": now, "exp": now + 600,
            "eduperson_entitlement": [self.entitlements[role] for role in granted], **overrides,
        }
        return {key: value for key, value in claims.items() if value is not None}

    def sign(self, claims: dict, key: object = None) -> str:
        return jwt.encode(claims, key or self.private_key, algorithm="RS256", headers={"kid": self.kid})

    def test_a_valid_token_without_a_mapped_entitlement_is_forbidden_not_unauthorized(self) -> None:
        self.assertAllProtectedRoutesRefuse(self.token("none"), 403, "no mapped role")

    def test_a_valid_token_with_no_entitlements_anywhere_is_forbidden(self) -> None:
        # Nothing in the token and nothing at UserInfo: the caller is known but has no role.
        self.assertAllProtectedRoutesRefuse(self.token(eduperson_entitlement=None), 403, "no entitlements")

    def test_entitlements_found_only_at_userinfo_grant_their_roles(self) -> None:
        self.userinfo_entitlements = [self.entitlements["auditor"]]
        token = self.token(eduperson_entitlement=None)
        for route in PROTECTED:
            with self.subTest(route=route.key):
                response = _call(self.client, route, token)
                if "auditor" in route.allowed:
                    self.assertNotIn(response.status_code, (401, 403), route.key)
                else:
                    self.assertAuth(response, 403, route, "auditor via userinfo")

    def test_the_provider_being_down_with_no_cached_keys_refuses_requests_with_503(self) -> None:
        def unreachable(url: str, headers=None) -> dict:
            raise requests.ConnectionError("idp down")

        settings = OidcSettings(issuer=self.issuer, audience="segb-client", role_map={"x": ("admin",)})
        verifier = OidcVerifier(settings, http_get_json=unreachable)
        with mock.patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=verifier):
            self.assertAllProtectedRoutesRefuse(self.token("admin"), 503, "idp down")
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

    def test_the_auth_mode_endpoint_says_authentication_is_disabled(self) -> None:
        client, _ = _app()
        with mock.patch.multiple(security, AUTH_MODE=security.AuthMode.NONE, _VERIFIER=None):
            self.assertEqual(client.get("/auth/mode").json(), {"auth_mode": "none", "auth_enabled": False})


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

    def test_the_auth_mode_endpoint_never_claims_authentication_is_off(self) -> None:
        client, _ = _app()
        with mock.patch.multiple(security, AUTH_MODE=None, _VERIFIER=None):
            self.assertEqual(client.get("/auth/mode").json(), {"auth_mode": None, "auth_enabled": True})


if __name__ == "__main__":
    unittest.main()
