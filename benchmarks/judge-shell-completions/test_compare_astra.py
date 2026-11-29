import csv
import json
import tempfile
import unittest
from pathlib import Path

from compare_astra import digest, dump, score


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        key = []
        for pid, rank, case, side, auto, status in (
            ("p1", 0, "1.1", "B", None, "ok"),
            ("p1", 1, None, None, 0, "ok"),
            ("p1", 2, "1.2", "A", None, "nonzero_exit"),
            ("p2", 0, None, None, 3, "missing"),
        ):
            key.append(dict(run="m", prompt=pid, rank=rank, category="test", case=case,
                            candidate_side=side, auto=auto, status=status))
        dump(self.folder / "key.json", key)
        (self.folder / "cases.jsonl").write_text("")
        dump(self.folder / "manifest.json", dict(key_sha256=digest(self.folder / "key.json"),
             cases_sha256=digest(self.folder / "cases.jsonl")))
        self.ratings = self.folder / "ratings.jsonl"
        self.rows = [["1.1", 2, "B", "a", "Different scope"], ["1.2", 0, "=", "-", "Same task"]]

    def run_report(self, rows):
        self.ratings.write_text("".join(json.dumps(r)+"\n" for r in rows))
        score(self.folder, [self.ratings], self.folder / "out", "test judge")

    def test_unblinds_counts_missing_and_breaks_ties_by_rank(self):
        self.run_report(self.rows)
        with (self.folder / "out" / "prompt-scores.csv").open() as stream:
            first, missing = csv.DictReader(stream)
        self.assertEqual((first["first_fit"], first["best5_rank"]), ("candidate", "2"))
        self.assertEqual((missing["best5_grade"], missing["best5_rank"]), ("3", ""))
        with (self.folder / "out" / "summary.csv").open() as stream:
            stats = next(csv.DictReader(stream))
        self.assertEqual((stats["prompts"], stats["first_ambiguous"], stats["best5_close_pct"]),
                         ("2", "1", "50.0"))

    def test_rejects_incomplete_duplicate_and_invalid_verdicts(self):
        for rows in (self.rows[:1], self.rows+self.rows, [self.rows[0], ["1.2", True, "A", "-", "x"]]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.run_report(rows)


if __name__ == "__main__":
    unittest.main()
