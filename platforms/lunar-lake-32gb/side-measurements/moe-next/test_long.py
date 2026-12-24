import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import models
import check
import long
from test_check import valid

sys.path.insert(0, str(models.HERE.parent / "moe-arenas"))
import test_session as arenas_test  # noqa: E402
session, decision, rules = long.session, long.decision, models.rules


class Quick(long.Long):
    rest = arenas_test.Quick.rest
    reset_table = arenas_test.Quick.reset_table


class Rehearsal(arenas_test.Rehearsal):
    """Real Pi against the scripted server, for the windows and models that are new here."""

    def attempt(self, arena, model, context):
        self.script(arena)
        self.requests.unlink(missing_ok=True)
        drafts = dict.fromkeys(("none", "draft-dflash2"), [{}])
        self.health.inputs["table"] = None
        run = Quick(self.root, dict(totals=dict.fromkeys(models.ARCH, drafts), paths=dict(table="table")), self.health,
                    time.monotonic() + 10**6, 0, port=self.port, relay_port=self.relay)
        row = (arena, model, 102, context)
        run.results[long.name(row)] = result = dict(task_s=0, turns=[])
        run.arena_runs([row])
        lines = self.requests.read_text().splitlines() if self.requests.exists() else []
        bodies = [json.loads(line) for line in lines]
        return result, {body["model"] for body in bodies}

    def test_32k_and_131k_windows_reach_pi_the_relay_and_the_server(self):
        for context, expected in ((32768, "local32k"), (131072, "local")):
            with self.subTest(context):
                result, seen = self.attempt(1, "swift", context)
                self.assertEqual((result["reason"], seen), ("all checks passed", {expected}))

    def test_model_without_effort_levels(self):
        for reasoning, expected in (("thinking-on", "pass"), ("unavailable", "missing")):
            with self.subTest(reasoning), patch.object(session.screen, "signature", lambda *_: dict(reasoning=reasoning)):
                self.assertEqual(self.attempt(1, "ornith" if expected == "pass" else "swift-ornith", 65536)[0]["outcome"],
                                 expected)

    def test_swift_inkling_effort_is_proved(self):
        self.assertEqual(self.attempt(1, "swift-inkling", 65536)[0]["outcome"], "pass")


for inherited in [n for n in dir(arenas_test.Rehearsal) if n.startswith("test_")]:
    setattr(Rehearsal, inherited, None)  # They run in their own suite.


class Plan(unittest.TestCase):
    def play(self, results=None, budget=long.CEILING, cost=600, faulty=(), late=0):
        """The whole schedule with a clock that only advances when something runs."""
        clock, seen = [0.], []

        def arm(run, chosen, reset):
            clock[0] += 300
            seen.append(chosen.name)
            pairs = [50] if chosen.tools else [50] * 3
            return dict((results or {}).get(chosen.name) or valid(pairs=pairs))

        def one(run, arena, chosen, seed, reset):
            seen.append((chosen.name, run.context, run.pi_model, chosen.draft))
            clock[0] += cost
            run.results[chosen.name].update(outcome="pass", reason="all checks passed", task_s=cost)
            return dict(harness=len(seen) in faulty)

        def rest(run, arm=None):
            clock[0] += rules.REST + late

        with tempfile.TemporaryDirectory() as root, patch.object(time, "monotonic", lambda: clock[0]), \
                patch.object(long.Long, "arm", arm), patch.object(long.Long, "one", one), \
                patch.object(long.Long, "rest", rest), patch.object(long.Long, "reset_table", return_value=True), \
                patch.object(long.Long, "prepare_corpus"):
            run = long.Long(Path(root), {}, None, budget - rules.CLEANUP, 0, cgroup=Path("/nonexistent"))
            run.run()
        return run, seen, clock[0]

    def test_only_good_models_join_and_the_order_is_fixed(self):
        run, seen, _ = self.play({"ornith": valid(pairs=[67.6]), "swift-ornith": valid(tabs=["pass"] * 3 + ["x"] * 2),
                                  "q3k": valid(probes=[True] * 12 + [False])})
        self.assertEqual(run.results["admitted"], dict(models=["swift-inkling"]))
        names = [x if isinstance(x, str) else x[0] for x in seen]
        self.assertEqual(names[:4], ["q3k", "swift-inkling", "ornith", "swift-ornith"])
        self.assertEqual(names[4:7], [f"s{s}-a4-128k-swift" for s in (101, 102, 103)])
        self.assertEqual(names[7:11], [f"s101-a{a}-64k-swift-inkling" for a in (1, 2, 3, 4)])
        self.assertEqual(names[11:17], ["s101-a4-32k-swift", "s101-a4-32k-inkling", "s102-a4-32k-inkling",
                                        "s102-a4-32k-swift", "s103-a4-32k-swift", "s103-a4-32k-inkling"])
        self.assertEqual(names[17:23], [f"mtp-{m}-{d}" for m in ("swift", "qwen", "ornith") for d in ("off", "on")])
        self.assertEqual(len(names), 23 + 8)
        self.assertEqual(seen[4][1:], (131072, "local", "none"))
        self.assertEqual(seen[7][1:], (65536, "local65k", "draft-dflash2"))
        self.assertEqual(seen[12][1:], (32768, "local32k", "draft-dflash2"))

    def test_nothing_new_is_good_enough(self):
        run, seen, _ = self.play({arm.name: dict(status="attempted", setup="failed") for arm in models.ARMS})
        self.assertEqual(run.results["admitted"], dict(models=[]))
        self.assertEqual(len(seen), 4 + 3 + 6 + 4)  # Ornith did not load, so it has no MTP runs either.

    def test_no_run_passes_the_cutoff_at_any_speed(self):
        for cost in (60, 900, 2700):
            run, seen, end = self.play(cost=cost)
            self.assertLessEqual(end, long.CEILING - rules.CLEANUP)
            rows = long.summary(run.results)["arenas"]
            self.assertEqual(len(rows), 3 + 6 + 4 * 4 * 3)
            self.assertEqual({r["reason"] for r in rows} - {"all checks passed"}, set() if cost == 60 else {"not measured"})

    def test_a_rest_that_overruns_drops_the_run_instead_of_using_cleanup_time(self):
        # Time for the check, plus exactly one 131K Arena 4 run or one MTP measurement.
        failed = {arm.name: dict(status="attempted", setup="failed") for arm in models.ARMS}
        checked = 4 * 300 + 3 * rules.REST
        for late, runs in ((0, 1), (1, 0)):
            _, seen, end = self.play(failed, checked + 3 * late + decision.reserve(4, 1) + rules.CLEANUP, 2700, late=late)
            self.assertEqual(len([x for x in seen if not isinstance(x, str)]), runs)
        for late, runs in ((0, 1), (1, 0)):
            _, seen, _ = self.play(failed, checked + 3 * late + rules.REST + models.ARM + rules.CLEANUP, late=late)
            self.assertEqual(len([x for x in seen if str(x).startswith("mtp")]), runs)

    def test_harness_faults_in_the_check_and_mtp(self):
        broken = valid(client_error="KeyError", speed_valid=False)
        for row, expected in ((valid(), False), (broken, True), (dict(status="attempted", setup="unknown"), True),
                              (dict(status="attempted", setup="failed"), False), (valid(cache_reset=False), True),
                              (valid(client_error="ServerFault"), False), (valid(probes=[False]), False),
                              (dict(status="attempted", setup="unknown", memory_miss=True), False)):
            self.assertIs(long.harness_fault(row), expected)
        with self.assertRaisesRegex(session.screen.HardStop, "every model"):
            self.play({arm.name: broken for arm in models.ARMS})
        # One good model is enough to go on, even after two related models fail in a row.
        run, _, _ = self.play({"q3k": broken, "ornith": broken, "swift-ornith": broken})
        self.assertEqual(run.results["admitted"], dict(models=["swift-inkling"]))
        # MTP ends after two faults in a row; the later arena runs still happen.
        _, seen, _ = self.play({"mtp-swift-off": broken, "mtp-swift-on": broken}, cost=60)
        names = [x if isinstance(x, str) else x[0] for x in seen]
        self.assertEqual([n for n in names if n.startswith("mtp")], ["mtp-swift-off", "mtp-swift-on"])
        self.assertTrue(names[-1].startswith("s103-a4-64k"))

    def test_two_harness_faults_in_a_row_stop(self):
        with self.assertRaises(session.screen.HardStop):
            self.play(faulty=(5, 6))
        self.play(faulty=(5, 7))

    def test_summary_survives_a_stop_at_any_point(self):
        self.assertEqual(long.summary({}), dict(check={}, admitted=None, mtp={}, arenas=[]))
        run, _, _ = self.play()
        stored = json.loads(json.dumps(long.summary(run.results)))
        self.assertEqual(stored["mtp"]["mtp-swift-on"]["speed"], [50, 100])
        self.assertEqual(stored["check"]["ornith"]["verdict"], "works")

    def test_the_unit_command_reaches_this_worker(self):
        command = long.unit_command(Path("/r"), Path("/s"), long.CEILING, 7., 0.)
        self.assertIn("Delegate=yes", command)
        self.assertIn("RuntimeMaxSec=35880s", command)
        command = command[command.index(sys.executable):]
        self.assertEqual(command[2:], [str(models.HERE / "long.py"), "worker", "/r", "/s", "36000", "7.0", "35880"])
        done = subprocess.run(command, capture_output=True, text=True, timeout=20)
        self.assertIn("No such file or directory: '/r/manifest.json'", done.stderr)
        with patch.object(session, "worker") as called, patch.object(session, "Session"), \
                patch.object(session, "summary"):
            long.worker(command[4:])
            self.assertIs(session.Session, long.Long)
        called.assert_called_once_with(Path("/r"), Path("/s"), 36000., 7., 35880)


if __name__ == "__main__":
    unittest.main()
