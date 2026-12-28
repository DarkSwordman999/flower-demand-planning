"""Actual pgvector integration: test vectors only; semantic quality uses public docs benchmark."""

import os
import unittest
from contextlib import closing

from research.retrieval.search import Chunk, initialize, rank


class FixtureEmbedder:
    def embed(self, texts, **kwargs):
        for text in texts:
            yield (
                [1.0, 0.0] + [0.0] * 382
                if "apple" in text
                else [0.0, 1.0] + [0.0] * 382
            )


@unittest.skipUnless(
    os.environ.get("PORTFOLIO_TEST_VECTOR_DATABASE"),
    "separate pgvector fixture DB not configured",
)
class VectorIntegration(unittest.TestCase):
    def test_index_versions_and_rank(self):
        import psycopg2

        chunks = [
            Chunk("a", "fixture.md", "A", "apple fruit"),
            Chunk("b", "fixture.md", "B", "orange fruit"),
        ]
        e = FixtureEmbedder()
        with closing(
            psycopg2.connect(dbname=os.environ["PORTFOLIO_TEST_VECTOR_DATABASE"])
        ) as conn:
            first, _ = initialize(conn, chunks, "a" * 64, e)
            second, _ = initialize(conn, chunks, "b" * 64, e)
            again, _ = initialize(conn, chunks, "b" * 64, e)
            self.assertEqual(second, again)
            self.assertNotEqual(first, second)
            ranks, _ = rank(conn, second, "apple", next(e.embed(["apple"])))
            self.assertEqual(ranks["vector"][0], "a")
            self.assertEqual(ranks["fts"][0], "a")
            self.assertEqual(ranks["hybrid"][0], "a")
            fuzzy, _ = rank(conn, second, "appl", None, strategy="trigram")
            self.assertEqual(list(fuzzy), ["trigram"])
            self.assertEqual(fuzzy["trigram"][0], "a")
            combined, _ = rank(conn, second, "appl", None, strategy="fts_trgm")
            self.assertEqual(combined["fts_trgm"][0], "a")
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT count(*) FROM flora_search.chunks WHERE corpus_id IN (%s,%s)",
                    (first, second),
                )
                self.assertEqual(cur.fetchone()[0], 4)
                cur.execute("SELECT count(*) FROM pg_namespace WHERE nspname='oulad'")
                self.assertEqual(cur.fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
