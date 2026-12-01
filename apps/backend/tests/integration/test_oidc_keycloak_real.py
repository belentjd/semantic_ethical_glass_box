"""Opt-in: SEGB in AUTH_MODE=oidc against a real Keycloak. Run with SEGB_INTEGRATION=1.

Tokens come from the Keycloak token endpoint through the package's own ClientCredentialsTokenProvider, and are
checked by the backend's real OIDC verifier (discovery, JWKS, issuer, audience, entitlement mapping, UserInfo) with
no mocks in the verification path. This is what the EGI Check-in integration relies on.
"""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import jwt
import requests
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import keycloak_harness as kc
import virtuoso_harness as harness
from api.router import router
from core import security
from core.oidc import OidcSettings, OidcVerifier
from semantic_log_generator import ClientCredentialsTokenProvider, SEGBPublisher, TokenAcquisitionError
from test_api_endpoints_e2e import FakeVirtuosoStore

TTL = "@prefix ex: <https://example.org/> .\nex:a a ex:B .\n"
DEV_REALM_FILE = Path(__file__).resolve().parents[2] / "keycloak" / "segb-dev-realm.json"
ROLE_MAP = {kc.LOGGER: "logger", kc.AUDITOR: "auditor", kc.ADMIN: "admin"}


class Clock:
    """The clock SEGB's caches use (key refresh, UserInfo). Token expiry is not affected: it uses real time."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@unittest.skipUnless(harness.integration_enabled(), "set SEGB_INTEGRATION=1 to run against a real Keycloak")
class TestSegbWithKeycloak(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.idp = kc.KeycloakTestInstance().start()
        cls.addClassCleanup(cls.idp.stop)

    def setUp(self) -> None:
        self.store = FakeVirtuosoStore()
        app = FastAPI()
        app.include_router(router)
        app.state.services = SimpleNamespace(virtuoso=self.store, shared_context=mock.Mock(), virtuoso_ok=True)
        self.client = TestClient(app, raise_server_exceptions=False)
        self.verifier = self._configure()

    def _env(self, **overrides: str) -> dict[str, str]:
        return {
            "AUTH_MODE": "oidc",
            "OIDC_ISSUER": self.idp.issuer,
            "OIDC_AUDIENCE": kc.SEGB_CLIENT,
            "OIDC_ROLE_MAP": json.dumps(ROLE_MAP),
            "OIDC_ALLOW_INSECURE_ISSUER": "true",
            **overrides,
        }

    def _configure(self, **overrides: str) -> OidcVerifier:
        """Builds the verifier the way the backend does at startup, from environment settings."""
        mode, verifier = security.resolve_auth_config(self._env(**overrides))
        patcher = mock.patch.multiple(security, AUTH_MODE=mode, _VERIFIER=verifier)
        patcher.start()
        self.addCleanup(patcher.stop)
        return verifier  # type: ignore[return-value]

    def provider(self, client_id: str, **kwargs: object) -> ClientCredentialsTokenProvider:
        return ClientCredentialsTokenProvider(
            token_url=self.idp.token_url,
            client_id=client_id,
            client_secret=self.idp.client_secret,
            **kwargs,  # type: ignore[arg-type]
        )

    def token(self, client_id: str, **kwargs: object) -> str:
        return self.provider(client_id, **kwargs).get_token()

    def get(self, path: str, client_id: str, **kwargs: object):
        return self.client.get(path, headers={"authorization": f"Bearer {self.token(client_id)}"}, **kwargs)

    def post_ttl(self, client_id: str):
        return self.client.post(
            "/ttl", json={"ttl_content": TTL}, headers={"authorization": f"Bearer {self.token(client_id)}"}
        )

    def test_the_package_gets_a_token_that_segb_accepts(self) -> None:
        response = self.post_ttl("narratia-backend")

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.store.inserted_payloads, [TTL])

    def test_the_audit_trail_records_the_authenticated_service_account_not_the_payload(self) -> None:
        token = self.token("narratia-backend")
        sub = jwt.decode(token, options={"verify_signature": False})["sub"]

        response = self.client.post(
            "/ttl",
            json={"ttl_content": TTL, "user": "someone_else"},
            headers={"authorization": f"Bearer {token}"},
        )

        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.store.audits[-1].username, sub)
        self.assertEqual(self.store.audits[-1].roles, ("logger",))

    def test_entitlements_decide_the_routes_a_client_can_reach(self) -> None:
        for client_id, path, expected in (
            ("narratia-backend", "/events", 403),  # logger cannot read
            ("auditor-svc", "/events", 200),
            ("auditor-svc", "/legacy/usage", 403),  # auditor is not admin
            ("admin-svc", "/legacy/usage", 200),
            ("admin-svc", "/events", 200),
        ):
            with self.subTest(client=client_id, path=path):
                self.assertEqual(self.get(path, client_id).status_code, expected)
        self.assertEqual(self.post_ttl("auditor-svc").status_code, 403)

    def test_a_valid_token_without_a_mapped_entitlement_is_forbidden(self) -> None:
        self.assertEqual(self.post_ttl("no-role-svc").status_code, 403)
        self.assertEqual(self.get("/events", "no-role-svc").status_code, 403)
        self.assertEqual(self.store.inserted_payloads, [])

    def test_a_token_without_the_segb_audience_is_refused_like_egi_tokens_today(self) -> None:
        response = self.post_ttl("no-audience-svc")

        self.assertEqual(response.status_code, 401)
        self.assertIn("Missing claim: aud", response.text)
        self.assertEqual(self.store.inserted_payloads, [])

    def test_entitlements_that_only_exist_at_userinfo_are_found_through_the_fallback(self) -> None:
        # `openid` is what makes Keycloak serve UserInfo for a service account.
        token = self.token("userinfo-svc", scope="openid")
        self.assertNotIn("eduperson_entitlement", jwt.decode(token, options={"verify_signature": False}))

        response = self.client.post("/ttl", json={"ttl_content": TTL}, headers={"authorization": f"Bearer {token}"})

        self.assertEqual(response.status_code, 201, response.text)

    def test_without_the_fallback_those_entitlements_give_no_role(self) -> None:
        self._configure(OIDC_USERINFO_FALLBACK="false")
        token = self.token("userinfo-svc", scope="openid")

        response = self.client.post("/ttl", json={"ttl_content": TTL}, headers={"authorization": f"Bearer {token}"})

        self.assertEqual(response.status_code, 403)

    def test_a_different_required_audience_refuses_every_token(self) -> None:
        self._configure(OIDC_AUDIENCE="another-service")

        self.assertEqual(self.post_ttl("narratia-backend").status_code, 401)

    def test_a_different_issuer_refuses_every_token(self) -> None:
        self._configure(OIDC_ISSUER=f"{self.idp.base_url}/realms/not-this-one")

        response = self.post_ttl("narratia-backend")

        self.assertEqual(response.status_code, 503)  # the discovery document for that realm does not exist

    def test_a_wrong_client_secret_gets_no_token(self) -> None:
        provider = ClientCredentialsTokenProvider(
            token_url=self.idp.token_url, client_id="narratia-backend", client_secret="wrong-secret"
        )
        with self.assertRaisesRegex(TokenAcquisitionError, "HTTP 401"):
            provider.get_token()

    def test_the_publisher_keeps_working_across_a_token_refresh(self) -> None:
        provider = self.provider("narratia-backend")
        first = provider.get_token()
        provider.invalidate()
        second = provider.get_token()

        self.assertNotEqual(first, second)
        for token in (first, second):
            response = self.client.post(
                "/ttl", json={"ttl_content": TTL}, headers={"authorization": f"Bearer {token}"}
            )
            self.assertEqual(response.status_code, 201, response.text)

    def test_publisher_end_to_end_through_a_real_http_call_to_the_api_app(self) -> None:
        # SEGBPublisher posts with `requests`; route that call into the in-process app so the whole client path runs.
        provider = self.provider("narratia-backend")
        publisher = SEGBPublisher(base_url="https://segb.example.org", token_provider=provider)

        def post(url: str, json: dict, headers: dict, timeout: float, verify: bool) -> requests.Response:
            reply = self.client.post(url.replace("https://segb.example.org", ""), json=json, headers=headers)
            response = requests.Response()
            response.status_code = reply.status_code
            response._content = reply.content
            return response

        with mock.patch("semantic_log_generator.publisher.requests.post", side_effect=post):
            publisher.publish_turtle(TTL, user="narratia")

        self.assertEqual(self.store.inserted_payloads, [TTL])

    def test_cached_keys_keep_working_when_the_provider_goes_away_but_a_fresh_start_refuses(self) -> None:
        token = self.token("narratia-backend")
        self.assertEqual(self.publish(token).status_code, 201)

        def unreachable(url: str, headers: object = None) -> dict:
            raise requests.ConnectionError("provider down")

        # Same verifier, warm cache, provider gone.
        self.verifier.http_get_json = unreachable
        self.assertEqual(self.publish(token).status_code, 201)

        # A backend that starts while the provider is down has nothing cached, so it refuses (fail closed).
        settings = OidcSettings(issuer=self.idp.issuer, audience=kc.SEGB_CLIENT, role_map={kc.LOGGER: ("logger",)})
        cold = OidcVerifier(settings, http_get_json=unreachable)
        with mock.patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=cold):
            response = self.client.post("/ttl", json={"ttl_content": TTL}, headers=self._auth(token))
        self.assertEqual(response.status_code, 503)

    # --- docs/architecture/adr-identity.md, section 5: how changes at the provider reach SEGB ---

    def _configure_with_clock(self, clock: Clock, **overrides: str) -> OidcVerifier:
        """Like `_configure`, but SEGB's key and UserInfo caches follow a clock the test controls."""
        env = self._env(**overrides)
        security.resolve_auth_config(env)  # the same validation the backend runs at startup
        verifier = OidcVerifier(OidcSettings.from_env(env), clock=clock)
        patcher = mock.patch.multiple(security, AUTH_MODE=security.AuthMode.OIDC, _VERIFIER=verifier)
        patcher.start()
        self.addCleanup(patcher.stop)
        return verifier

    def test_a_disabled_client_gets_no_new_token_but_its_token_works_until_it_expires(self) -> None:
        self._configure(OIDC_LEEWAY_SECONDS="0")
        client_id = "lifecycle-disable-svc"
        token = self.token(client_id)
        self.assertEqual(self.publish(token).status_code, 201)

        self.idp.set_client_enabled(client_id, False)
        self.addCleanup(self.idp.set_client_enabled, client_id, True)
        with self.assertRaises(TokenAcquisitionError):
            self.token(client_id)
        # SEGB does not introspect, so the token that was already issued still works...
        self.assertEqual(self.publish(token).status_code, 201)

        # ...but only until it expires, which bounds how long a disabled identity keeps access.
        expires_at = jwt.decode(token, options={"verify_signature": False})["exp"]
        time.sleep(max(0.0, expires_at - time.time()) + 1)
        response = self.publish(token)
        self.assertEqual(response.status_code, 401)
        self.assertIn("Expired Token", response.text)

    def test_a_role_changed_at_the_provider_reaches_new_tokens_and_the_old_token_keeps_its_claims(self) -> None:
        client_id = "lifecycle-role-svc"
        old = self.token(client_id)
        self.assertEqual(self.publish(old).status_code, 201)
        self.assertEqual(self.client.get("/events", headers=self._auth(old)).status_code, 403)

        self.idp.set_entitlement(client_id, kc.AUDITOR)
        self.addCleanup(self.idp.set_entitlement, client_id, kc.LOGGER)

        self.assertEqual(self.publish(old).status_code, 201)  # the claims inside it have not changed
        new = self.token(client_id)
        self.assertEqual(self.publish(new).status_code, 403)
        self.assertEqual(self.client.get("/events", headers=self._auth(new)).status_code, 200)

    def test_roles_read_from_userinfo_follow_the_provider_once_the_short_cache_lapses(self) -> None:
        clock = Clock()
        self._configure_with_clock(clock)
        client_id = "lifecycle-userinfo-svc"
        token = self.token(client_id, scope="openid")
        self.assertEqual(self.publish(token).status_code, 201)

        self.idp.set_entitlement(client_id, kc.AUDITOR, in_access_token=False)
        self.addCleanup(self.idp.set_entitlement, client_id, kc.LOGGER, in_access_token=False)

        clock.now += 30  # inside the 60 s UserInfo cache: the old answer is still used
        self.assertEqual(self.publish(token).status_code, 201)
        clock.now += 31  # cache lapsed: the same token now gets the new roles
        self.assertEqual(self.publish(token).status_code, 403)
        self.assertEqual(self.client.get("/events", headers=self._auth(token)).status_code, 200)

    def test_a_rotated_signing_key_is_followed_and_the_withdrawn_one_stops_being_trusted(self) -> None:
        clock = Clock()
        self._configure_with_clock(clock)
        old = self.token("narratia-backend")
        self.assertEqual(self.publish(old).status_code, 201)  # warms SEGB's key cache

        self.idp.rotate_signing_key()
        new = self.token("narratia-backend")
        self.assertNotEqual(
            jwt.get_unverified_header(old)["kid"], jwt.get_unverified_header(new)["kid"], "the key did not rotate"
        )

        # SEGB has not looked at the provider's keys again, so the withdrawn key still verifies.
        self.assertEqual(self.publish(old).status_code, 201)
        # A token with a key SEGB does not know triggers a refresh, once at least 30 s have passed since the last one.
        self.assertEqual(self.publish(new).status_code, 401)
        clock.now += 31
        self.assertEqual(self.publish(new).status_code, 201)
        # The refresh replaced the key set, so the withdrawn key is gone.
        response = self.publish(old)
        self.assertEqual(response.status_code, 401)
        self.assertIn("Unknown signing key", response.text)

    @staticmethod
    def _auth(token: str) -> dict[str, str]:
        return {"authorization": f"Bearer {token}"}

    def publish(self, token: str):
        return self.client.post("/ttl", json={"ttl_content": TTL}, headers=self._auth(token))


class TestRealmDocument(unittest.TestCase):
    """Cheap checks that run without Docker, so a broken realm definition is caught early."""

    def test_every_service_client_has_a_secret_and_service_accounts(self) -> None:
        realm = kc.realm_document("s3cret")
        service = [client for client in realm["clients"] if client.get("serviceAccountsEnabled")]

        self.assertGreaterEqual(len(service), 6)
        self.assertTrue(all(client["secret"] == "s3cret" for client in service))
        self.assertEqual(realm["realm"], kc.REALM)

    def test_only_the_no_audience_client_lacks_the_audience_mapper(self) -> None:
        realm = kc.realm_document("s3cret")
        without = [
            client["clientId"]
            for client in realm["clients"]
            if client.get("serviceAccountsEnabled")
            and not any(m["protocolMapper"] == "oidc-audience-mapper" for m in client["protocolMappers"])
        ]
        self.assertEqual(without, ["no-audience-svc"])

    def test_the_committed_dev_realm_matches_what_the_harness_generates(self) -> None:
        committed = json.loads(DEV_REALM_FILE.read_text(encoding="utf-8"))

        self.assertEqual(committed, kc.dev_realm_document(), "regenerate apps/backend/keycloak/segb-dev-realm.json")

    def test_the_dev_realm_holds_a_placeholder_never_a_secret(self) -> None:
        realm = json.loads(DEV_REALM_FILE.read_text(encoding="utf-8"))
        secrets = {client["secret"] for client in realm["clients"] if "secret" in client}

        self.assertEqual(secrets, {"${SEGB_DEV_CLIENT_SECRET}"})

    def test_the_compose_profile_uses_the_same_image_as_the_tests(self) -> None:
        compose = (DEV_REALM_FILE.parents[3] / "docker-compose.dev.yml").read_text(encoding="utf-8")

        self.assertIn(kc.KEYCLOAK_IMAGE, compose)

    def test_the_compose_profile_is_optional_local_only_and_refuses_to_start_without_its_secrets(self) -> None:
        compose = yaml.safe_load((DEV_REALM_FILE.parents[3] / "docker-compose.dev.yml").read_text(encoding="utf-8"))
        service = compose["services"]["segb-keycloak"]
        script = " ".join(service["entrypoint"])

        self.assertEqual(service["profiles"], ["keycloak"])  # never part of the default stack
        self.assertTrue(all(port.startswith("127.0.0.1:") for port in service["ports"]), "must listen on loopback only")
        # Without this, an unset secret leaves the realm's public placeholder text as the clients' secret.
        for name in ("SEGB_DEV_CLIENT_SECRET", "KC_BOOTSTRAP_ADMIN_PASSWORD"):
            self.assertIn(name, script)
        self.assertIn("exit 1", script)
        self.assertNotIn("SEGB_DEV_CLIENT_SECRET=", " ".join(service["environment"]), "no default for the secret")

    def test_the_image_is_pinned_by_digest(self) -> None:
        self.assertRegex(kc.KEYCLOAK_IMAGE, r"@sha256:[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
