"""Pure search safety and evaluation fixtures; no model download."""

import json
import math
import unittest
from pathlib import Path

from research.retrieval.search import (
    corpus,
    fuse,
    lexical_terms,
    validate_query,
    vector_text,
)


class SearchDocsTest(unittest.TestCase):
    def test_corpus_and_query_annotations(self):
        rows, digest = corpus()
        self.assertEqual(len(digest), 64)
        self.assertEqual(len({r.id for r in rows}), len(rows))
        self.assertTrue(all(r.path.endswith(".md") for r in rows))
        queries = json.loads(
            (Path(__file__).parents[1] / "queries.json").read_text(encoding="utf-8")
        )
        known = {(r.path, r.heading) for r in rows}
        self.assertEqual(len(queries), 20)
        self.assertEqual({q["language"] for q in queries}, {"ru", "en"})
        self.assertTrue(
            all({tuple(x) for x in q["relevant"]} <= known for q in queries)
        )
        self.assertEqual(corpus(), (rows, digest))

    def test_metrics_and_parameter_conversion(self):
        self.assertEqual(fuse([["a", "b"], ["b", "c"]], 3)[0], "b")
        self.assertEqual(lexical_terms('word "x" ; word!'), "word | x")
        for query in ("", "x" * 1001, "abc\0def"):
            with self.assertRaises(ValueError):
                validate_query(query)
        self.assertTrue(vector_text([1.0] + [0.0] * 383).startswith("["))
        for vector in ([0.0] * 383, [0.0] * 384, [math.nan] * 384):
            with self.assertRaises(ValueError):
                vector_text(vector)


if __name__ == "__main__":
    unittest.main()
