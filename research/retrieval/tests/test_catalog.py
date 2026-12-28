"""Synthetic rows only to verify parser behavior; measured catalog is public Tokyo data."""

import csv
import tempfile
import unittest
from pathlib import Path

from research.retrieval.search import CATALOG_SOURCE, catalog_corpus


class CatalogTest(unittest.TestCase):
    def test_only_observed_cut_flower_labels(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "fixture.csv"
            fields = ["種別", "単位", "販売方法", "品名", "花き市場ID"]
            with path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(fields)
                writer.writerows(
                    [
                        ["切花", "本", "相対", "バラ(赤)", "A"],
                        ["切花", "本", "相対", "バラ(赤)", "B"],
                        ["鉢物", "鉢", "相対", "別品目", "A"],
                    ]
                )
            chunks, digest = catalog_corpus(path)
            self.assertEqual(len(chunks), 1)
            self.assertEqual(chunks[0].heading, "バラ(赤)")
            self.assertEqual(chunks[0].path, CATALOG_SOURCE)
            self.assertIn("2 observed records; 2 wholesale markets", chunks[0].text)
            self.assertIn("red", chunks[0].text)
            self.assertEqual(len(digest), 64)


if __name__ == "__main__":
    unittest.main()
