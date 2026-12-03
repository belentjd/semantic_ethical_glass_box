from unittest.mock import Mock
import unittest

from services.log_service import LogService


class TestLogServiceQueryMode(unittest.TestCase):
    def test_execute_query_enforces_read_only_mode(self) -> None:
        virtuoso = Mock()
        virtuoso.run_read_query.return_value = ("@prefix ex: <https://example.org/> .", "text/turtle")
        service = LogService(virtuoso=virtuoso)

        content, media_type = service.execute_query(
            query="SELECT ?s WHERE { ?s ?p ?o } LIMIT 1",
            actor="admin",
            origin_ip="127.0.0.1",
        )

        self.assertIsInstance(content, str)
        self.assertEqual(media_type, "text/turtle")
        virtuoso.run_read_query.assert_called_once_with(
            "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1",
            sparql_json=False,
        )
        virtuoso.run_custom_query.assert_not_called()

    def test_execute_query_passes_the_sparql_json_request_to_the_store(self) -> None:
        virtuoso = Mock()
        virtuoso.run_read_query.return_value = ('{"head": {}, "boolean": true}', "application/sparql-results+json")
        service = LogService(virtuoso=virtuoso)

        content, media_type = service.execute_query(
            query="ASK { ?s ?p ?o }",
            actor="auditor",
            origin_ip="127.0.0.1",
            sparql_json=True,
        )

        self.assertEqual(media_type, "application/sparql-results+json")
        self.assertIn("boolean", content)
        virtuoso.run_read_query.assert_called_once_with("ASK { ?s ?p ?o }", sparql_json=True)

    def test_validate_query_enforces_read_only_mode(self) -> None:
        virtuoso = Mock()
        virtuoso.validate_query.return_value = {
            "valid": True,
            "query_kind": "select",
            "allows_update_execution": False,
            "message": "Valid SPARQL query.",
        }
        service = LogService(virtuoso=virtuoso)

        result = service.validate_query(
            query="SELECT ?s WHERE { ?s ?p ?o } LIMIT 1",
            actor="admin",
            origin_ip="127.0.0.1",
        )

        self.assertTrue(result["valid"])
        virtuoso.validate_query.assert_called_once_with(
            "SELECT ?s WHERE { ?s ?p ?o } LIMIT 1",
            allow_updates=False,
        )


if __name__ == "__main__":
    unittest.main()
