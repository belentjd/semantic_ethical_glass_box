"""OIDC verification against a fake identity provider. Signatures are real; only the HTTP calls are injected."""

import asyncio
import time
import unittest

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa

from core.auth_types import AuthUnavailableError, TokenRejectedError
from core.oidc import OidcConfigError, OidcSettings, OidcVerifier, map_roles, parse_role_map

ISSUER = "https://idp.example/realms/egi"
AUDIENCE = "segb-client"
ENTITLEMENT_AUDITOR = "urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=auditor#aai.egi.eu"
ENTITLEMENT_LOGGER = "urn:mace:egi.eu:group:vo.chcloud.eu:segb:role=logger#aai.egi.eu"
ROLE_MAP = {
    ENTITLEMENT_AUDITOR: ("auditor",),
    ENTITLEMENT_LOGGER: ("logger",),
    "urn:mace:egi.eu:group:vo.chcloud.eu:admin:*": ("admin", "auditor"),
}


class _Provider:
    """Holds the signing keys and answers the verifier's HTTP calls."""

    def __init__(self) -> None:
        self.keys: dict[str, rsa.RSAPrivateKey] = {}
        self.calls: list[str] = []
        self.down = False
        self.discovery_issuer = ISSUER
        self.userinfo: dict[str, object] = {}
        self.add_key("k1")

    def add_key(self, kid: str) -> None:
        self.keys[kid] = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def token(self, *, kid: str = "k1", signing_kid: str | None = None, **overrides: object) -> str:
        now = int(time.time())
        claims: dict[str, object] = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "sub": "sub-123",
            "preferred_username": "service-account-narratia",
            "iat": now,
            "exp": now + 600,
            "eduperson_entitlement": [ENTITLEMENT_LOGGER],
        }
        claims.update(overrides)
        claims = {key: value for key, value in claims.items() if value is not None}
        return jwt.encode(claims, self.keys[signing_kid or kid], algorithm="RS256", headers={"kid": kid})

    def get_json(self, url: str, headers=None) -> dict:
        self.calls.append(url)
        if self.down:
            raise requests.ConnectionError("idp down")
        if url.endswith("/.well-known/openid-configuration"):
            return {
                "issuer": self.discovery_issuer,
                "jwks_uri": f"{ISSUER}/certs",
                "userinfo_endpoint": f"{ISSUER}/userinfo",
            }
        if url.endswith("/certs"):
            keys = []
            for kid, private in self.keys.items():
                jwk = jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
                keys.append({**jwk, "kid": kid, "use": "sig", "alg": "RS256"})
            return {"keys": keys}
        if url.endswith("/userinfo"):
            return {"sub": "sub-123", **self.userinfo}
        raise AssertionError(f"unexpected URL {url}")

    def count(self, suffix: str) -> int:
        return sum(1 for call in self.calls if call.endswith(suffix))


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _verifier(provider: _Provider, clock: _Clock | None = None, **overrides: object) -> OidcVerifier:
    settings = OidcSettings(issuer=ISSUER, audience=AUDIENCE, role_map=ROLE_MAP, **overrides)  # type: ignore[arg-type]
    return OidcVerifier(settings, http_get_json=provider.get_json, clock=clock or _Clock())


def _verify(verifier: OidcVerifier, token: str):
    return asyncio.run(verifier.verify(token))


class TestTokenChecks(unittest.TestCase):
    def setUp(self) -> None:
        self.idp = _Provider()
        self.verifier = _verifier(self.idp)

    def assertRejected(self, token: str, text: str = "") -> None:
        with self.assertRaises(TokenRejectedError) as context:
            _verify(self.verifier, token)
        self.assertIn(text, str(context.exception))

    def test_accepts_a_valid_token_and_maps_entitlements_to_roles(self) -> None:
        identity = _verify(self.verifier, self.idp.token())

        self.assertEqual(identity.username, "sub-123")
        self.assertEqual(identity.name, "service-account-narratia")
        self.assertEqual(identity.roles, ["logger"])
        self.assertIsNotNone(identity.exp)

    def test_a_token_with_entitlements_but_no_mapping_has_no_roles(self) -> None:
        identity = _verify(self.verifier, self.idp.token(eduperson_entitlement=["urn:something:else"]))
        self.assertEqual(identity.roles, [])

    def test_rejects_wrong_issuer_audience_and_missing_claims(self) -> None:
        self.assertRejected(self.idp.token(iss="https://evil.example"), "Invalid Token")
        self.assertRejected(self.idp.token(aud="another-client"), "Invalid Token")
        for claim in ("exp", "iss", "aud", "sub"):
            self.assertRejected(self.idp.token(**{claim: None}), f"Missing claim: {claim}")

    def test_expiry_honours_a_small_leeway_only(self) -> None:
        self.assertEqual(_verify(self.verifier, self.idp.token(exp=int(time.time()) - 30)).username, "sub-123")
        self.assertRejected(self.idp.token(exp=int(time.time()) - 300), "Expired Token")

    def test_rejects_hmac_and_unsigned_tokens(self) -> None:
        hmac = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "x", "exp": int(time.time()) + 60}, "k" * 32,
                          algorithm="HS256", headers={"kid": "k1"})
        unsigned = jwt.encode({"iss": ISSUER, "aud": AUDIENCE, "sub": "x"}, key=None, algorithm="none")
        self.assertRejected(hmac, "algorithm is not allowed")
        self.assertRejected(unsigned, "algorithm is not allowed")
        self.assertRejected("not-a-jwt", "Invalid Token")

    def test_rejects_a_token_signed_by_a_different_key_under_a_known_kid(self) -> None:
        self.idp.add_key("other")
        self.assertRejected(self.idp.token(kid="k1", signing_kid="other"), "Invalid Token")


class TestKeyCache(unittest.TestCase):
    def test_keys_are_cached_and_refreshed_after_the_refresh_interval(self) -> None:
        idp, clock = _Provider(), _Clock()
        verifier = _verifier(idp, clock)
        _verify(verifier, idp.token())
        _verify(verifier, idp.token())
        self.assertEqual(idp.count("/certs"), 1)

        clock.now += 3601
        _verify(verifier, idp.token())
        self.assertEqual(idp.count("/certs"), 2)

    def test_a_rotated_key_is_picked_up_through_an_unknown_kid(self) -> None:
        idp, clock = _Provider(), _Clock()
        verifier = _verifier(idp, clock)
        _verify(verifier, idp.token())

        idp.add_key("k2")
        clock.now += 60
        self.assertEqual(_verify(verifier, idp.token(kid="k2")).username, "sub-123")
        self.assertEqual(idp.count("/certs"), 2)

    def test_unknown_kids_cannot_make_the_backend_hammer_the_provider(self) -> None:
        idp, clock = _Provider(), _Clock()
        verifier = _verifier(idp, clock)
        _verify(verifier, idp.token())
        idp.add_key("ghost")
        token = idp.token(kid="ghost")
        del idp.keys["ghost"]

        for _ in range(5):
            with self.assertRaises(TokenRejectedError):
                _verify(verifier, token)
        self.assertEqual(idp.count("/certs"), 1)

        clock.now += 31
        with self.assertRaises(TokenRejectedError):
            _verify(verifier, token)
        self.assertEqual(idp.count("/certs"), 2)

    def test_fails_closed_when_the_provider_is_down_and_nothing_is_cached(self) -> None:
        idp = _Provider()
        idp.down = True
        with self.assertRaises(AuthUnavailableError):
            _verify(_verifier(idp), idp.token())

    def test_cached_keys_keep_working_during_an_outage_until_they_are_too_old(self) -> None:
        idp, clock = _Provider(), _Clock()
        verifier = _verifier(idp, clock)
        token = idp.token()
        _verify(verifier, token)
        idp.down = True

        clock.now += 7200  # past the refresh interval, still within the 24 h maximum age
        self.assertEqual(_verify(verifier, token).username, "sub-123")

        clock.now += 86400
        with self.assertRaises(AuthUnavailableError):
            _verify(verifier, token)

    def test_refuses_a_discovery_document_for_another_issuer(self) -> None:
        idp = _Provider()
        idp.discovery_issuer = "https://evil.example"
        with self.assertRaises(AuthUnavailableError):
            _verify(_verifier(idp), idp.token())


class TestUserinfoFallback(unittest.TestCase):
    def test_entitlements_come_from_userinfo_when_the_token_has_none(self) -> None:
        idp = _Provider()
        idp.userinfo = {"eduperson_entitlement": [ENTITLEMENT_AUDITOR]}
        verifier = _verifier(idp)
        token = idp.token(eduperson_entitlement=None)

        self.assertEqual(_verify(verifier, token).roles, ["auditor"])
        self.assertEqual(_verify(verifier, token).roles, ["auditor"])
        self.assertEqual(idp.count("/userinfo"), 1)  # the second call used the cache

    def test_the_userinfo_cache_expires(self) -> None:
        idp, clock = _Provider(), _Clock()
        idp.userinfo = {"eduperson_entitlement": [ENTITLEMENT_AUDITOR]}
        verifier = _verifier(idp, clock)
        token = idp.token(eduperson_entitlement=None)
        _verify(verifier, token)

        clock.now += 61
        idp.userinfo = {"eduperson_entitlement": []}
        self.assertEqual(_verify(verifier, token).roles, [])

    def test_a_userinfo_answer_for_another_subject_is_rejected(self) -> None:
        idp = _Provider()
        idp.userinfo = {"sub": "someone-else", "eduperson_entitlement": [ENTITLEMENT_AUDITOR]}
        with self.assertRaises(TokenRejectedError):
            _verify(_verifier(idp), idp.token(eduperson_entitlement=None))

    def test_userinfo_outage_fails_closed(self) -> None:
        idp = _Provider()
        verifier = _verifier(idp)
        token = idp.token(eduperson_entitlement=None)
        _verify(verifier, idp.token())  # warms the key cache
        idp.down = True
        with self.assertRaises(AuthUnavailableError):
            _verify(verifier, token)

    def test_fallback_can_be_turned_off(self) -> None:
        idp = _Provider()
        idp.userinfo = {"eduperson_entitlement": [ENTITLEMENT_AUDITOR]}
        verifier = _verifier(idp, userinfo_fallback=False)
        self.assertEqual(_verify(verifier, idp.token(eduperson_entitlement=None)).roles, [])
        self.assertEqual(idp.count("/userinfo"), 0)


class TestRoleMapping(unittest.TestCase):
    def test_wildcards_and_multiple_entitlements(self) -> None:
        roles = map_roles(
            [ENTITLEMENT_LOGGER, "urn:mace:egi.eu:group:vo.chcloud.eu:admin:role=admin#aai.egi.eu", "urn:other"],
            ROLE_MAP,
        )
        self.assertEqual(roles, ["logger", "admin", "auditor"])

    def test_parse_role_map_accepts_a_role_or_a_list(self) -> None:
        self.assertEqual(parse_role_map('{"a": "admin", "b": ["logger", "logger", "auditor"]}'),
                         {"a": ("admin",), "b": ("logger", "auditor")})

    def test_parse_role_map_rejects_bad_documents(self) -> None:
        for raw in ("", "not json", "[]", "{}", '{"a": "superuser"}', '{"a": []}', '{"a": 3}'):
            with self.subTest(raw=raw), self.assertRaises(OidcConfigError):
                parse_role_map(raw)


class TestSettingsFromEnv(unittest.TestCase):
    BASE = {"OIDC_ISSUER": ISSUER, "OIDC_AUDIENCE": AUDIENCE, "OIDC_ROLE_MAP": '{"a": "admin"}'}

    def test_defaults(self) -> None:
        settings = OidcSettings.from_env(self.BASE)
        self.assertEqual(
            (settings.issuer, settings.audience, settings.entitlements_claim, settings.leeway_seconds,
             settings.jwks_max_age_seconds, settings.userinfo_fallback),
            (ISSUER, AUDIENCE, "eduperson_entitlement", 60, 86400, True),
        )

    def test_plain_http_issuers_need_an_explicit_opt_in(self) -> None:
        env = {**self.BASE, "OIDC_ISSUER": "http://keycloak:8080/realms/test"}
        with self.assertRaisesRegex(OidcConfigError, "https"):
            OidcSettings.from_env(env)
        allowed = OidcSettings.from_env({**env, "OIDC_ALLOW_INSECURE_ISSUER": "true"})
        self.assertEqual(allowed.issuer, env["OIDC_ISSUER"])

    def test_rejects_bad_values(self) -> None:
        for overrides in ({"OIDC_ISSUER": "idp.example"}, {"OIDC_LEEWAY_SECONDS": "soon"},
                          {"OIDC_LEEWAY_SECONDS": "-1"}, {"OIDC_ROLE_MAP_FILE": "/nonexistent/map.json"}):
            with self.subTest(overrides=overrides), self.assertRaises(OidcConfigError):
                OidcSettings.from_env({**self.BASE, **overrides})


if __name__ == "__main__":
    unittest.main()
