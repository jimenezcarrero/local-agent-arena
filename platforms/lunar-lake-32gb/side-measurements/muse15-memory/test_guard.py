import json
from pathlib import Path
import unittest

from guard import Guard


class TestGuard(unittest.TestCase):
    def test_pilot_replay(self):
        path = Path(__file__).resolve().parents[1] / "muse15-pilot/evidence.json"
        data = json.loads(path.read_text())
        self.assertEqual(data["page_bytes"], 4096)
        g = Guard()
        rows = [r for r in data["health"] if r["server_swap_kib"] is not None]
        self.assertEqual(len(rows), 20)
        for r in rows:
            self.assertIsNone(g.sample(r["available_kib"], r["server_swap_kib"],
                                       r["pswpin_pages"]))
        self.assertEqual(g.previous_swap, 34192)
        self.assertEqual(g.growth, 1)

    def test_growth_and_reset(self):
        g = Guard()
        for swap in (4096, 4096, 8192, 12287, 16383):
            self.assertIsNone(g.sample(2**21, swap, 0))
        self.assertEqual(g.sample(2**21, 20479, 0), "continued server swap growth")

    def test_absolute_limit(self):
        g = Guard()
        self.assertIsNone(g.sample(2**21, 65535, 0))
        self.assertEqual(g.sample(2**21, 65536, 0), "server swap limit")

    def test_system_in(self):
        g = Guard()
        for count in (50000, 54095):
            self.assertIsNone(g.sample(2**21, 0, count))
        self.assertEqual(g.sample(2**21, 0, 58191), "system swap-in")

    def test_low(self):
        g = Guard()
        for available in (1, 2**20, 2**20 - 1):
            self.assertIsNone(g.sample(available, 0, 0))
        self.assertEqual(g.sample(1, 0, 0), "low memory")

    def test_bad_evidence(self):
        g = Guard()
        g.sample(2**21, 0, 10)
        self.assertEqual(g.sample(2**21, 0, 9), "counter reset")
        self.assertEqual(Guard().sample(1, None, 2), "invalid telemetry")

    def test_teardown(self):
        g = Guard()
        self.assertIsNone(g.sample(1, 99999, 9000, teardown=True))
        g.stop("lost AC")
        self.assertEqual(g.sample(1, 99999, 9000, teardown=True), "lost AC")
        self.assertEqual(g.stop("cleanup error"), "lost AC")
