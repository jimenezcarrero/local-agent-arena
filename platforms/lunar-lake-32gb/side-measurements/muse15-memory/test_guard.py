import json
from pathlib import Path
import unittest

from guard import Guard

S = 1_000_000_000


class TestGuard(unittest.TestCase):
    def test_pilot_replay(self):
        path = Path(__file__).resolve().parents[1] / "muse15-pilot/evidence.json"
        data = json.loads(path.read_text())
        self.assertEqual(data["page_bytes"], 4096)
        g = Guard()
        rows = [r for r in data["health"] if r["server_swap_kib"] is not None]
        self.assertEqual(len(rows), 20)
        for r in rows:
            self.assertIsNone(g.sample(round(r["elapsed_s"] * S),
                                       r["available_kib"], r["server_swap_kib"],
                                       r["pswpin_pages"]))
        self.assertEqual(g.previous_swap, 34192)
        self.assertEqual(g.growth, 1)

    def test_growth_and_reset(self):
        g = Guard()
        for i, swap in enumerate((0, 4096, 8192, 12287, 16383, 20479)):
            self.assertIsNone(g.sample(i*8*S, 2**21, swap, 0))
        self.assertEqual(g.sample(48*S, 2**21, 24575, 0), "continued server swap growth")

    def test_split_burst(self):
        for first in (33_000_000, 8*S):
            g = Guard()
            for t, swap in [(0, 0), (first, 16000), (8*S+33_000_000, 34192),
                            (16*S, 34192), (24*S, 34192)]:
                self.assertIsNone(g.sample(t, 2**21, swap, 0))
            self.assertEqual(g.growth, 0)

    def test_deadline(self):
        g = Guard()
        for t in (0, 10*S, 14*S):
            self.assertIsNone(g.sample(t, 2**21, 0, 0))
        self.assertEqual(g.sample(24*S+1, 2**21, 0, 0), "sample deadline")

    def test_clock_regression(self):
        g = Guard()
        g.sample(0, 1, 0, 0)
        g.sample(2*S, 1, 0, 0)
        self.assertEqual(g.sample(S, 1, 0, 0), "nonmonotonic sample")

    def test_absolute_limit(self):
        g = Guard()
        self.assertIsNone(g.sample(0, 2**21, 65535, 0))
        self.assertEqual(g.sample(1, 2**21, 65536, 0), "server swap limit")

    def test_system_in(self):
        g = Guard()
        for t, count in [(0, 50000), (8*S, 54095), (9*S, 56000)]:
            self.assertIsNone(g.sample(t, 2**21, 0, count))
        self.assertEqual(g.sample(10*S, 2**21, 0, 58191), "system swap-in")

    def test_low(self):
        g = Guard()
        for t, available in [(0, 1), (5*S, 2**20), (10*S, 2**20-1), (15*S-1, 1)]:
            self.assertIsNone(g.sample(t, available, 0, 0))
        self.assertEqual(g.sample(15*S, 1, 0, 0), "low memory")

    def test_bad_evidence(self):
        g = Guard()
        g.sample(0, 2**21, 0, 10)
        self.assertEqual(g.sample(1, 2**21, 0, 9), "counter reset")
        self.assertEqual(Guard().sample(0, 1, None, 2), "invalid telemetry")

    def test_teardown(self):
        g = Guard()
        self.assertIsNone(g.sample(0, 1, 99999, 9000, teardown=True))
        g.stop("lost AC")
        self.assertEqual(g.sample(1, 1, 99999, 9000, teardown=True), "lost AC")
        self.assertEqual(g.stop("cleanup error"), "lost AC")
