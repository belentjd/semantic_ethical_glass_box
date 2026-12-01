import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import requests

from semantic_log_generator import (
    ClientCredentialsTokenProvider,
    SEGBPublisher,
    TokenAcquisitionError,
    build_token_provider_from_env,
)
from semantic_log_generator.shared_context import HTTPSharedContextResolver, build_http_shared_context_resolver_from_env
from semantic_log_generator.types import SharedEventRequest

TOKEN_URL = "https://idp.example/realms/egi/protocol/openid-connect/token"
SECRET = "s3cr3t-value-that-must-not-leak"


class FakeResponse:
    def __init__(self, status_code: int = 200, body: object = None, text: str = "") -> None:
        self.status_code = status_code
        self._body = body
        self.text = text or ("" if body is None else str(body))
        self.content = b"x" if (body is not None or text) else b""

    def json(self) -> object:
        if self._body is None:
            raise ValueError("no json")
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    """Answers each POST with the next queued response and records what was sent."""

    def __init__(self, *responses: FakeResponse | Exception) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def post(self, url: str, **kwargs: object) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def _token(value: str = "tok-1", expires_in: object = 600) -> FakeResponse:
    body: dict[str, object] = {"access_token": value, "token_type": "Bearer"}
    if expires_in is not None:
        body["expires_in"] = expires_in
    return FakeResponse(200, body)


def _provider(session: FakeSession, clock: Clock | None = None, **overrides: object) -> ClientCredentialsTokenProvider:
    return ClientCredentialsTokenProvider(
        token_url=TOKEN_URL,
        client_id="narratia-backend",
        client_secret=SECRET,
        session=session,  # type: ignore[arg-type]
        clock=clock or Clock(),
        **overrides,  # type: ignore[arg-type]
    )


class TestClientCredentialsTokenProvider(unittest.TestCase):
    def test_requests_a_token_with_the_client_credentials_grant_and_basic_auth(self) -> None:
        session = FakeSession(_token())
        token = _provider(session, scope="openid")()

        self.assertEqual(token, "tok-1")
        (call,) = session.calls
        self.assertEqual(call["url"], TOKEN_URL)
        self.assertEqual(call["data"], {"grant_type": "client_credentials", "scope": "openid"})
        self.assertEqual(call["auth"], ("narratia-backend", SECRET))

    def test_the_token_is_cached_until_shortly_before_it_expires(self) -> None:
        session, clock = FakeSession(_token("a"), _token("b")), Clock()
        provider = _provider(session, clock, refresh_margin_seconds=60)

        self.assertEqual(provider(), "a")
        clock.now += 500  # 600 s lifetime, 60 s margin: still fresh
        self.assertEqual(provider(), "a")
        self.assertEqual(len(session.calls), 1)

        clock.now += 41  # inside the margin
        self.assertEqual(provider(), "b")
        self.assertEqual(len(session.calls), 2)

    def test_a_short_lived_token_is_not_refreshed_on_every_call(self) -> None:
        session, clock = FakeSession(_token("a", expires_in=30), _token("b", expires_in=30)), Clock()
        provider = _provider(session, clock, refresh_margin_seconds=60)

        provider()
        clock.now += 10
        self.assertEqual(provider(), "a")
        self.assertEqual(len(session.calls), 1)

    def test_a_missing_lifetime_falls_back_to_a_default(self) -> None:
        session, clock = FakeSession(_token("a", expires_in=None), _token("b")), Clock()
        provider = _provider(session, clock)

        provider()
        clock.now += 100
        self.assertEqual(provider(), "a")
        clock.now += 200
        self.assertEqual(provider(), "b")

    def test_invalidate_forces_a_new_token(self) -> None:
        session = FakeSession(_token("a"), _token("b"))
        provider = _provider(session)

        self.assertEqual(provider(), "a")
        provider.invalidate()
        self.assertEqual(provider(), "b")

    def test_concurrent_callers_share_one_request(self) -> None:
        session = FakeSession(_token("a"))
        provider = _provider(session)
        results: list[str] = []

        threads = [threading.Thread(target=lambda: results.append(provider())) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(results, ["a"] * 8)
        self.assertEqual(len(session.calls), 1)

    def test_failures_raise_without_leaking_the_secret(self) -> None:
        cases = {
            "rejected": FakeSession(FakeResponse(401, {"error": "invalid_client", "error_description": SECRET})),
            "unreachable": FakeSession(requests.ConnectionError(f"cannot reach {SECRET}")),
            "not json": FakeSession(FakeResponse(200, None, text=SECRET)),
            "no access_token": FakeSession(FakeResponse(200, {"token_type": "Bearer"})),
            "wrong type": FakeSession(FakeResponse(200, {"access_token": "x", "token_type": "mac"})),
        }
        for name, session in cases.items():
            with self.subTest(name), self.assertRaises(TokenAcquisitionError) as context:
                _provider(session)()
            self.assertNotIn(SECRET, str(context.exception))

    def test_a_rejected_client_reports_the_status_and_error_code(self) -> None:
        session = FakeSession(FakeResponse(401, {"error": "invalid_client"}))
        with self.assertRaisesRegex(TokenAcquisitionError, "HTTP 401: invalid_client"):
            _provider(session)()

    def test_a_failed_fetch_does_not_poison_the_cache(self) -> None:
        session = FakeSession(requests.ConnectionError("down"), _token("a"))
        provider = _provider(session)

        with self.assertRaises(TokenAcquisitionError):
            provider()
        self.assertEqual(provider(), "a")

    def test_the_secret_stays_out_of_repr(self) -> None:
        self.assertNotIn(SECRET, repr(_provider(FakeSession())))

    def test_rejects_unsafe_or_invalid_configuration(self) -> None:
        base = {"client_id": "id", "client_secret": SECRET}
        for overrides, message in (
            ({"token_url": "http://idp.example/token"}, "plain http"),
            ({"token_url": "idp.example/token"}, "absolute http"),
            ({"token_url": ""}, "non-empty"),
            ({"token_url": TOKEN_URL, "client_secret": ""}, "non-empty"),
            ({"token_url": TOKEN_URL, "timeout_seconds": 0}, "timeout_seconds"),
            ({"token_url": TOKEN_URL, "refresh_margin_seconds": -1}, "refresh_margin_seconds"),
        ):
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ValueError, message):
                ClientCredentialsTokenProvider(**{**base, **overrides})  # type: ignore[arg-type]

    def test_plain_http_is_allowed_for_local_hosts_or_when_explicit(self) -> None:
        base = {"client_id": "id", "client_secret": SECRET}
        ClientCredentialsTokenProvider(token_url="http://localhost:8080/token", **base)
        ClientCredentialsTokenProvider(token_url="http://keycloak:8080/token", allow_insecure_http=True, **base)


class TestBuildTokenProviderFromEnv(unittest.TestCase):
    ENV = {
        "SEGB_OIDC_TOKEN_URL": TOKEN_URL,
        "SEGB_OIDC_CLIENT_ID": "narratia-backend",
        "SEGB_OIDC_CLIENT_SECRET": SECRET,
    }

    def test_returns_none_when_nothing_is_configured(self) -> None:
        self.assertIsNone(build_token_provider_from_env(env={}))
        self.assertIsNone(build_token_provider_from_env(env={"SEGB_API_TOKEN": "static"}))

    def test_builds_a_provider_from_the_three_variables(self) -> None:
        provider = build_token_provider_from_env(
            env={
                **self.ENV,
                "SEGB_OIDC_SCOPE": "openid",
                "SEGB_OIDC_TIMEOUT_SECONDS": "3",
                "SEGB_OIDC_VERIFY_TLS": "false",
            }
        )
        assert provider is not None
        self.assertEqual(
            (provider.token_url, provider.client_id, provider.scope),
            (TOKEN_URL, "narratia-backend", "openid"),
        )
        self.assertEqual((provider.timeout_seconds, provider.verify_tls), (3.0, False))

    def test_a_partial_configuration_is_an_error(self) -> None:
        for missing in self.ENV:
            env = {key: value for key, value in self.ENV.items() if key != missing}
            with self.subTest(missing=missing), self.assertRaisesRegex(ValueError, missing):
                build_token_provider_from_env(env=env)

    def test_rejects_bad_optional_values(self) -> None:
        for name, value in (("SEGB_OIDC_TIMEOUT_SECONDS", "soon"), ("SEGB_OIDC_TIMEOUT_SECONDS", "0"),
                            ("SEGB_OIDC_VERIFY_TLS", "maybe")):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                build_token_provider_from_env(env={**self.ENV, name: value})

    def test_the_resolver_builder_prefers_the_oidc_client_over_a_static_token(self) -> None:
        resolver = build_http_shared_context_resolver_from_env(
            env={**self.ENV, "SEGB_API_URL": "https://segb.example.org", "SEGB_API_TOKEN": "static"}
        )
        assert resolver is not None
        self.assertIsNone(resolver.token)
        self.assertIsNotNone(resolver.token_provider)


class TestPublisherWithTokenProvider(unittest.TestCase):
    def _publisher(self, provider: ClientCredentialsTokenProvider, **kwargs: object) -> SEGBPublisher:
        return SEGBPublisher(base_url="https://segb.example.org", token_provider=provider, **kwargs)  # type: ignore[arg-type]

    def test_each_request_carries_the_providers_current_token(self) -> None:
        provider = _provider(FakeSession(_token("tok-1")))
        reply = FakeResponse(201, {"ok": True})
        with patch("semantic_log_generator.publisher.requests.post", return_value=reply) as post:
            self._publisher(provider).publish_turtle("@prefix ex: <https://e/> . ex:a ex:b ex:c .")

        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer tok-1")

    def test_a_401_refreshes_the_token_and_retries_once(self) -> None:
        provider = _provider(FakeSession(_token("old"), _token("new")))
        answers = [FakeResponse(401, {"detail": "expired"}), FakeResponse(201, {"ok": True})]
        with patch("semantic_log_generator.publisher.requests.post", side_effect=answers) as post:
            result = self._publisher(provider).publish_turtle("@prefix ex: <https://e/> . ex:a ex:b ex:c .")

        self.assertEqual(result, {"ok": True})
        sent = [call.kwargs["headers"]["Authorization"] for call in post.call_args_list]
        self.assertEqual(sent, ["Bearer old", "Bearer new"])

    def test_a_second_401_is_an_error_and_is_not_retried_again(self) -> None:
        provider = _provider(FakeSession(_token("old"), _token("new")))
        answers = [FakeResponse(401, {"detail": "no"}), FakeResponse(401, {"detail": "no"})]
        with patch("semantic_log_generator.publisher.requests.post", side_effect=answers) as post:
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                self._publisher(provider).publish_turtle("@prefix ex: <https://e/> . ex:a ex:b ex:c .")
        self.assertEqual(post.call_count, 2)

    def test_a_static_token_is_not_retried_on_401(self) -> None:
        reply = FakeResponse(401, {"detail": "no"})
        with patch("semantic_log_generator.publisher.requests.post", return_value=reply) as post:
            publisher = SEGBPublisher(base_url="https://segb.example.org", token="static")
            with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
                publisher.publish_turtle("@prefix ex: <https://e/> . ex:a ex:b ex:c .")
        self.assertEqual(post.call_count, 1)

    def test_when_no_token_can_be_obtained_the_log_is_queued_for_later(self) -> None:
        provider = _provider(FakeSession(requests.ConnectionError("idp down")))
        with tempfile.TemporaryDirectory() as directory:
            queue = Path(directory) / "queue.jsonl"
            publisher = self._publisher(provider, queue_file=str(queue))
            with patch("semantic_log_generator.publisher.requests.post") as post:
                with self.assertRaises(TokenAcquisitionError):
                    publisher.publish_turtle("@prefix ex: <https://e/> . ex:a ex:b ex:c .")

            post.assert_not_called()
            self.assertEqual(len(queue.read_text(encoding="utf-8").splitlines()), 1)

    def test_a_static_token_and_a_provider_together_are_refused(self) -> None:
        provider = _provider(FakeSession())
        with self.assertRaisesRegex(ValueError, "either"):
            SEGBPublisher(base_url="https://segb.example.org", token="static", token_provider=provider)


class TestResolverWithTokenProvider(unittest.TestCase):
    REQUEST = SharedEventRequest(
        event_kind="human_utterance",
        observed_at=datetime(2026, 2, 10, 12, 0, 0, tzinfo=timezone.utc),
        subject="https://example.org/human/maria",
        text="hello",
    )

    def _resolver(self, api: FakeSession, provider: ClientCredentialsTokenProvider, **kwargs: object):
        return HTTPSharedContextResolver(
            base_url="https://segb.example.org", token_provider=provider, session=api, **kwargs  # type: ignore[arg-type]
        )

    def test_uses_the_token_and_retries_once_after_a_401(self) -> None:
        provider = _provider(FakeSession(_token("old"), _token("new")))
        api = FakeSession(FakeResponse(401, {"detail": "expired"}), FakeResponse(200, {"shared_context_uri": "https://e/ctx_1"}))

        self.assertEqual(self._resolver(api, provider)(self.REQUEST), "https://e/ctx_1")
        sent = [call["headers"]["Authorization"] for call in api.calls]  # type: ignore[index]
        self.assertEqual(sent, ["Bearer old", "Bearer new"])

    def test_falls_back_to_local_resolution_when_no_token_can_be_obtained(self) -> None:
        provider = _provider(FakeSession(requests.ConnectionError("idp down")))
        api = FakeSession()

        self.assertIsNone(self._resolver(api, provider)(self.REQUEST))
        self.assertEqual(api.calls, [])

    def test_raises_when_asked_to(self) -> None:
        provider = _provider(FakeSession(requests.ConnectionError("idp down")))
        with self.assertRaises(TokenAcquisitionError):
            self._resolver(FakeSession(), provider, raise_on_error=True)(self.REQUEST)


if __name__ == "__main__":
    unittest.main()
