import asyncio
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException

from api.request_context import RequestActor
from api.routers import graph_ops, health_auth, shared_context_ops, system_ops
from api.schemas import TTLContent
from core import security
from core.security import User
from services.system_log_service import InvalidLogLevelError
from utils.shared_context import SharedContextResolveRequest


class TestApiRouters(unittest.TestCase):
    def setUp(self) -> None:
        self.request = SimpleNamespace(state=SimpleNamespace())
        self.request_actor = RequestActor(actor="admin", origin_ip="127.0.0.1")
        self.admin_user = User(username="admin", roles=["admin"])
        self.logger_user = User(username="logger", roles=["logger"])

    def test_execute_query_returns_http_422_when_service_rejects_query(self) -> None:
        service = Mock()
        service.execute_query.side_effect = PermissionError("Update queries are not allowed.")

        with (
            patch("api.routers.graph_ops.require_roles"),
            patch("api.routers.graph_ops.get_log_service", return_value=service),
            patch("api.routers.graph_ops.build_request_actor", return_value=self.request_actor),
            patch(
                "api.routers.graph_ops.request_actor_context",
                side_effect=lambda request, request_actor: nullcontext(request_actor),
            ),
        ):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(
                    graph_ops.execute_query(
                        request=self.request,  # type: ignore[arg-type]
                        query="INSERT DATA { <a> <b> <c> . }",
                        _=None,
                        user=self.admin_user,
                        accept=None,
                    )
                )

        self.assertEqual(context.exception.status_code, 422)
        self.assertIn("Update queries are not allowed", context.exception.detail)
        service.execute_query.assert_called_once_with(
            query="INSERT DATA { <a> <b> <c> . }",
            actor="admin",
            origin_ip="127.0.0.1",
            sparql_json=False,
        )

    def test_execute_query_asks_for_sparql_json_only_when_the_accept_header_names_it(self) -> None:
        cases = (
            (None, False),
            ("text/turtle", False),
            ("application/json, text/plain, */*", False),
            ("application/sparql-results+json", True),
            ("text/turtle;q=0.5, application/sparql-results+json", True),
            ("Application/SPARQL-Results+JSON; charset=utf-8", True),
        )
        for accept, expected in cases:
            with self.subTest(accept=accept):
                service = Mock()
                media_type = "application/sparql-results+json" if expected else "text/turtle"
                service.execute_query.return_value = ("body", media_type)
                with (
                    patch("api.routers.graph_ops.require_roles"),
                    patch("api.routers.graph_ops.get_log_service", return_value=service),
                    patch("api.routers.graph_ops.build_request_actor", return_value=self.request_actor),
                    patch(
                        "api.routers.graph_ops.request_actor_context",
                        side_effect=lambda request, request_actor: nullcontext(request_actor),
                    ),
                ):
                    response = asyncio.run(
                        graph_ops.execute_query(
                            request=self.request,  # type: ignore[arg-type]
                            query="SELECT ?s WHERE { ?s ?p ?o }",
                            _=None,
                            user=self.admin_user,
                            accept=accept,
                        )
                    )

                self.assertEqual(service.execute_query.call_args.kwargs["sparql_json"], expected)
                self.assertTrue(response.headers["content-type"].startswith(media_type))
                self.assertEqual(response.body, b"body")
                self.assertEqual(response.headers["vary"], "Accept")

    def test_insert_ttl_rejects_when_transaction_lock_is_already_taken(self) -> None:
        busy_lock = Mock()
        busy_lock.locked.return_value = True
        payload = TTLContent(ttl_content="@prefix ex: <https://example.org/> .")

        with (
            patch.object(graph_ops, "transaction_lock", busy_lock),
            patch("api.routers.graph_ops.require_roles"),
        ):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(
                    graph_ops.insert_ttl(
                        request=self.request,  # type: ignore[arg-type]
                        data=payload,
                        _=None,
                        user=self.logger_user,
                    )
                )

        self.assertEqual(context.exception.status_code, 429)
        self.assertIn("Another transaction is in progress", context.exception.detail)

    def test_delete_all_rejects_when_transaction_lock_is_already_taken(self) -> None:
        busy_lock = Mock()
        busy_lock.locked.return_value = True

        with (
            patch.object(graph_ops, "transaction_lock", busy_lock),
            patch("api.routers.graph_ops.require_roles"),
        ):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(
                    graph_ops.delete_all_ttls(
                        request=self.request,  # type: ignore[arg-type]
                        data=graph_ops.DeleteRequest(),
                        _=None,
                        user=self.admin_user,
                    )
                )

        self.assertEqual(context.exception.status_code, 429)

    def test_shared_context_resolve_maps_value_error_to_http_422(self) -> None:
        service = Mock()
        service.resolve.side_effect = ValueError("event_kind must be provided")
        data = SharedContextResolveRequest(
            event_kind="",
            observed_at=datetime(2026, 2, 10, 12, 0, 0, tzinfo=timezone.utc),
        )

        with (
            patch("api.routers.shared_context_ops.require_roles"),
            patch("api.routers.shared_context_ops.get_shared_context_service", return_value=service),
            patch("api.routers.shared_context_ops.build_request_actor", return_value=self.request_actor),
            patch(
                "api.routers.shared_context_ops.request_actor_context",
                side_effect=lambda request, request_actor: nullcontext(request_actor),
            ),
        ):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(
                    shared_context_ops.resolve_shared_context(
                        request=self.request,  # type: ignore[arg-type]
                        data=data,
                        user=self.admin_user,
                    )
                )

        self.assertEqual(context.exception.status_code, 422)
        self.assertIn("event_kind must be provided", context.exception.detail)
        service.resolve.assert_called_once_with(data)

    def test_system_logs_maps_invalid_level_to_http_422(self) -> None:
        system_service = Mock()
        system_service.read_server_logs.side_effect = InvalidLogLevelError("Invalid level 'TRACE'.")

        with (
            patch("api.routers.system_ops.require_roles"),
            patch("api.routers.system_ops.resolve_log_file_path", return_value=Path("/tmp/segb.log")),
            patch("api.routers.system_ops.SystemLogService", return_value=system_service),
            patch("api.routers.system_ops.build_request_actor", return_value=self.request_actor),
            patch(
                "api.routers.system_ops.request_actor_context",
                side_effect=lambda request, request_actor: nullcontext(request_actor),
            ),
        ):
            with self.assertRaises(HTTPException) as context:
                asyncio.run(
                    system_ops.get_server_logs(
                        request=self.request,  # type: ignore[arg-type]
                        user=self.admin_user,
                        limit=100,
                        level="TRACE",
                        contains=None,
                    )
                )

        self.assertEqual(context.exception.status_code, 422)
        self.assertIn("Invalid level", context.exception.detail)
        system_service.read_server_logs.assert_called_once_with(limit=100, level="TRACE", contains=None)

    def test_health_ready_reflects_runtime_virtuoso_flag(self) -> None:
        with patch("api.routers.health_auth.get_services", return_value=SimpleNamespace(virtuoso_ok=False)):
            result = health_auth.ready(self.request)  # type: ignore[arg-type]

        self.assertEqual(result, {"ready": False, "virtuoso": False})

    def test_auth_mode_reports_the_active_mode(self) -> None:
        with patch("api.routers.health_auth.security.AUTH_MODE", security.AuthMode.LOCAL):
            local = health_auth.auth_mode()
        with patch("api.routers.health_auth.security.AUTH_MODE", security.AuthMode.NONE):
            disabled = health_auth.auth_mode()
        with patch("api.routers.health_auth.security.AUTH_MODE", None):
            unconfigured = health_auth.auth_mode()

        self.assertEqual(local, {"auth_mode": "local", "auth_enabled": True})
        self.assertEqual(disabled, {"auth_mode": "none", "auth_enabled": False})
        self.assertEqual(unconfigured, {"auth_mode": None, "auth_enabled": True})


if __name__ == "__main__":
    unittest.main()
