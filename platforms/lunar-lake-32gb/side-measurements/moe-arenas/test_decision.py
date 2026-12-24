"""The schedule and every row and boundary of the decision. No host access."""
import json
from pathlib import Path
import tempfile
import unittest

import decision as d


def model(passes=(3, 3, 3, 3), time=1000, missing=0):
    """Four arenas whose medians add up to `time`; the last arena may hold missing runs."""
    rows = {}
    for arena, won in enumerate(passes, 1):
        rows[arena] = ([dict(outcome=d.PASS, task_s=time / 4)] * won
                       + [dict(outcome=d.FAIL, task_s=1)] * (3 - won - (missing if arena == 4 else 0)))
    return rows


def pick(inkling, qwen, swift=None):
    return d.decide(dict(inkling=inkling, qwen=qwen, swift=swift or model((0, 0, 0, 0))))


class Schedule(unittest.TestCase):
    def test_the_published_order(self):
        text = (Path(__file__).parent / "README.md").read_text()
        for session, order in d.ORDER.items():
            row = f"| {session} | " + " | ".join(" ".join(x) for x in order) + " |"
            self.assertIn(row, text)
            self.assertTrue(all(sorted(x) == sorted("IQS") for x in order))
        self.assertEqual(d.order(2, 2), ["swift", "inkling", "qwen"])
        self.assertEqual(d.order(2, 2, ["swift"]), ["inkling", "qwen"])

    def test_arena_4_latest_start_is_2h14(self):
        self.assertEqual((d.CEILING - d.CLEANUP - d.reserve(4)) / 60, 134)
        self.assertEqual(d.reserve(1) / 60, 69)


class Decision(unittest.TestCase):
    def test_faster_boundary(self):
        self.assertEqual(pick(model(), model(time=900)), "qwen")
        self.assertEqual(pick(model(), model(time=901)), "inkling")

    def test_more_reliable_boundary(self):
        inkling = model((2, 2, 3, 3))
        # Medians, so one failure in an arena leaves its time alone.
        self.assertEqual(pick(inkling, model(time=1250)), "qwen")
        self.assertEqual(pick(inkling, model(time=1251)), "inkling")
        self.assertEqual(pick(inkling, model((3, 2, 3, 3), time=1250)), "inkling")

    def test_both_reliability_conditions(self):
        self.assertEqual(pick(model((2, 2, 2, 2)), model((1, 3, 3, 3), 100)), "inkling")
        for loss in ((3, 3, 2, 3), (3, 3, 3, 2)):
            self.assertEqual(pick(model((2, 2, 3, 3)), model(loss, 100)), "inkling")
        self.assertEqual(pick(model((3, 3, 2, 2)), model((3, 3, 2, 2), 900)), "qwen")
        # Fewer passes in the short arenas is still fewer passes overall.
        self.assertEqual(pick(model(), model((2, 3, 3, 3), 100)), "inkling")

    def test_failed_median_costs_the_limit(self):
        time = min(t for _, t in d.profiles(model((3, 3, 3, 1), 1000)))
        self.assertEqual(time, 750 + d.TASK[4])

    def test_both_qualify(self):
        base = model((2, 2, 2, 2), 1000)
        self.assertEqual(pick(base, model((3, 3, 2, 3), 900), model((2, 2, 3, 3), 900)), "swift")
        self.assertEqual(pick(base, model((3, 2, 3, 3), 900), model((2, 2, 3, 3), 100)), "qwen")
        self.assertEqual(pick(base, model(time=810), model(time=900)), "qwen")
        self.assertEqual(pick(base, model(time=900), model(time=810)), "swift")
        self.assertEqual(pick(base, model(time=811), model(time=900)), "tie")

    def test_missing_runs_use_both_extremes(self):
        slow = model(time=950)
        self.assertEqual(pick(model(), slow), "inkling")
        gap = model((3, 3, 3, 2), 900, missing=1)
        self.assertEqual(pick(model(), gap), "open")
        self.assertEqual(pick(model((3, 3, 3, 2)), gap), "qwen")
        # A gap in the reference counts too.
        self.assertEqual(pick(model((3, 3, 3, 2), missing=1), model((3, 3, 3, 2), 900)), "open")
        self.assertEqual(pick(model((3, 3, 3, 2), missing=1), model(time=600)), "qwen")

    def test_void_is_not_passed(self):
        rows = model(time=900)
        rows[4] = [dict(outcome=d.VOID, task_s=1), *rows[4][:2]]
        self.assertEqual(pick(model(), rows), "inkling")

    def test_dropping_needs_an_impossible_candidate(self):
        def after_one(outcome, seconds):
            return {a: [dict(outcome=outcome, task_s=seconds)] for a in d.TASK}

        results = dict(inkling=after_one(d.PASS, 100), qwen=after_one(d.PASS, 890), swift=after_one(d.FAIL, 1))
        self.assertEqual(d.dropped(results), [])
        for arena in d.TASK:
            results["swift"][arena] = [dict(outcome=d.FAIL, task_s=1)] * 2
        self.assertEqual(d.dropped(results), ["swift"])
        self.assertEqual(d.dropped({}), [])

    def test_result_files(self):
        row = dict(session=1, arena=1, model="qwen", outcome=d.PASS, task_s=5)
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertEqual(d.prior(folder, 1), {})
            with self.assertRaises(FileNotFoundError):
                d.prior(folder, 2)
            (folder / "session-1.json").write_text(json.dumps([row]))
            self.assertEqual(d.prior(folder, 2)["qwen"][1], [row])
        for bad in ([row, row], [dict(row, outcome="ok")], [dict(row, task_s=901)],
                    [dict(row, arena=5)], [dict(row, session=4)], [dict(row, outcome=d.FAIL, task_s=float("nan"))]):
            with self.assertRaises(ValueError):
                d.collect(bad)


if __name__ == "__main__":
    unittest.main()
