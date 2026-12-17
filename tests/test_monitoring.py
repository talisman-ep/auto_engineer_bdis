import random
import tempfile
import unittest
from pathlib import Path

from backend.infrastructure.log_reader import read_logs
from backend.monitor import written_per_second
from backend.reader import QueryPicker


class ShadowReadTest(unittest.TestCase):
    def test_repeats_stay_below_twenty_percent(self):
        picker = QueryPicker(random.Random(1))
        queries = [picker.next() for _ in range(5000)]
        self.assertGreater(len(set(queries)) / len(queries), 0.8)


class WriteSpeedTest(unittest.TestCase):
    def test_disabled_shard_does_not_give_negative_speed(self):
        before = {"shard1": 100, "shard2": 100}
        after = {"shard1": 150, "shard2": None}
        self.assertEqual(written_per_second(before, after, 1), 50)


class LogReaderTest(unittest.TestCase):
    def test_filters_by_level_and_text(self):
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "a.log").write_text(
                "2026-01-01 10:00:00,000 | INFO | writer | shard1 ok\n"
                "2026-01-01 10:00:01,000 | WARNING | monitor | shard2 down\n", encoding="utf-8")
            rows = read_logs(Path(folder), level="WARNING", text="SHARD2")
            self.assertEqual([r["message"] for r in rows], ["shard2 down"])
            self.assertEqual(len(read_logs(Path(folder), level="DEBUG")), 2)


if __name__ == "__main__":
    unittest.main()
