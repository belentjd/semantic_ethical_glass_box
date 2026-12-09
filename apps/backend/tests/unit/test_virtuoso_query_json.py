"""GET /query can return Virtuoso's SPARQL JSON results, which keep the row order of ORDER BY (#59)."""

import json
import time
import unittest
from unittest.mock import Mock, patch

from models.virtuoso_model import VirtuosoModel
from rdflib import RDF, Graph, URIRef

SPARQL_JSON = "application/sparql-results+json"
TURTLE = "text/turtle"
ENV = {
    "VIRTUOSO_USER": "dba",
    "VIRTUOSO_PASSWORD": "admin-pw",
    "VIRTUOSO_READER_USER": "segb_reader",
    "VIRTUOSO_READER_PASSWORD": "reader-pw",
    "VIRTUOSO_GRAPH_URI": "http://segb/events",
    "VIRTUOSO_AUDIT_GRAPH_URI": "http://segb/audit",
}
# Rows as Virtuoso sends them for "... ORDER BY ?n": already sorted.
ORDERED_SELECT = {
    "head": {"vars": ["n"]},
    "results": {
        "distinct": False,
        "ordered": True,
        "bindings": [
            {"n": {"type": "typed-literal", "datatype": "http://www.w3.org/2001/XMLSchema#integer", "value": v}}
            for v in ("14", "15", "20", "28", "28", "28")
        ],
    },
}
ASK_RESULT = {"head": {}, "boolean": True}
CONSTRUCT_TTL = "<urn:a> <urn:b> <urn:c> ."


def _reader_session(body: str, payload: dict | None = None) -> Mock:
    session = Mock()
    session.get.return_value = Mock(
        raise_for_status=Mock(), text=body, content=body.encode("utf-8"), json=Mock(return_value=payload)
    )
    return session


class _ModelState(unittest.TestCase):
    def setUp(self) -> None:
        saved = (VirtuosoModel._instance, VirtuosoModel._session, VirtuosoModel._reader_session)
        self.addCleanup(self._restore, saved)
        VirtuosoModel._instance = None
        VirtuosoModel._session = Mock()
        VirtuosoModel._reader_session = None
        VirtuosoModel._reader_policy_checked_at = time.monotonic()
        self.addCleanup(setattr, VirtuosoModel, "_reader_policy_checked_at", None)
        env = patch.dict("os.environ", ENV)
        env.start()
        self.addCleanup(env.stop)
        # Never write the repository's prefixes.json from a test.
        prefixes = patch.multiple("models.virtuoso_model", save_prefixes=Mock(), load_prefixes=Mock(return_value={}))
        prefixes.start()
        self.addCleanup(prefixes.stop)

    @staticmethod
    def _restore(saved) -> None:
        VirtuosoModel._instance, VirtuosoModel._session, VirtuosoModel._reader_session = saved

    def _use_reader(self, body: str, payload: dict | None = None) -> Mock:
        VirtuosoModel._reader_session = reader = _reader_session(body, payload)
        return reader


class TestReadQueryAsSparqlJson(_ModelState):
    def test_select_returns_virtuoso_json_unchanged_so_the_row_order_is_kept(self) -> None:
        body = json.dumps(ORDERED_SELECT)
        reader = self._use_reader(body, ORDERED_SELECT)

        content, media_type = VirtuosoModel().run_read_query(
            "SELECT ?n WHERE { ?s ?p ?n } ORDER BY ?n", sparql_json=True
        )

        self.assertEqual(media_type, SPARQL_JSON)
        self.assertEqual(content, body)
        values = [row["n"]["value"] for row in json.loads(content)["results"]["bindings"]]
        self.assertEqual(values, ["14", "15", "20", "28", "28", "28"])
        self.assertEqual(reader.get.call_args.kwargs["headers"]["Accept"], SPARQL_JSON)

    def test_non_ascii_values_survive_even_when_requests_would_guess_the_wrong_encoding(self) -> None:
        payload = {"head": {"vars": ["t"]}, "results": {"bindings": [{"t": {"type": "literal", "value": "á ñ"}}]}}
        body = json.dumps(payload, ensure_ascii=False)
        session = _reader_session(body, payload)
        # What requests does for a type without charset: the guess is wrong for short UTF-8 text.
        session.get.return_value.text = body.encode("utf-8").decode("latin-1")
        VirtuosoModel._reader_session = session

        content, _ = VirtuosoModel().run_read_query("SELECT ?t WHERE { ?s ?p ?t }", sparql_json=True)

        self.assertEqual(json.loads(content)["results"]["bindings"][0]["t"]["value"], "á ñ")

    def test_ask_returns_the_boolean_as_sparql_json(self) -> None:
        body = json.dumps(ASK_RESULT)
        self._use_reader(body, ASK_RESULT)

        content, media_type = VirtuosoModel().run_read_query("ASK { ?s ?p ?o }", sparql_json=True)

        self.assertEqual(media_type, SPARQL_JSON)
        self.assertIs(json.loads(content)["boolean"], True)

    def test_construct_ignores_the_json_request_and_stays_turtle(self) -> None:
        reader = self._use_reader(CONSTRUCT_TTL)

        content, media_type = VirtuosoModel().run_read_query(
            "CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }", sparql_json=True
        )

        self.assertEqual(media_type, TURTLE)
        graph = Graph().parse(data=content, format="turtle")
        self.assertIn((URIRef("urn:a"), URIRef("urn:b"), URIRef("urn:c")), graph)
        self.assertEqual(reader.get.call_args.kwargs["headers"]["Accept"], TURTLE)

    def test_without_the_json_request_select_stays_turtle(self) -> None:
        self._use_reader(json.dumps(ORDERED_SELECT), ORDERED_SELECT)

        content, media_type = VirtuosoModel().run_read_query("SELECT ?n WHERE { ?s ?p ?n }", sparql_json=False)

        self.assertEqual(media_type, TURTLE)
        graph = Graph().parse(data=content, format="turtle")
        self.assertEqual(len(list(graph.subjects(RDF.type, URIRef("http://example.org/Result")))), 6)

    def test_json_request_keeps_the_dataset_pin_on_the_events_graph(self) -> None:
        reader = self._use_reader(json.dumps(ORDERED_SELECT), ORDERED_SELECT)

        VirtuosoModel().run_read_query("SELECT ?n WHERE { ?s ?p ?n }", sparql_json=True)

        params = reader.get.call_args.kwargs["params"]
        self.assertEqual(params["default-graph-uri"], "http://segb/events")
        self.assertEqual(params["named-graph-uri"], "http://segb/events")

    def test_updates_are_still_rejected_and_never_sent(self) -> None:
        reader = self._use_reader("")

        with self.assertRaises(PermissionError):
            VirtuosoModel().run_read_query("INSERT DATA { <urn:a> <urn:b> <urn:c> }", sparql_json=True)

        reader.get.assert_not_called()
        VirtuosoModel._session.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
