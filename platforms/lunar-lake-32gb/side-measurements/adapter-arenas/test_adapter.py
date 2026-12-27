import json
from pathlib import Path
import sys
import time
import types
import unittest
from unittest.mock import patch

import arenas
import setups
import verdict

sys.path.insert(0, str(setups.models.HERE))
import test_long  # noqa: E402

long, session = setups.long, setups.session
LOADED = f"loaded {setups.TENSORS} tensors from lora file"


def runs(times, names=setups.ARMS, rounds=verdict.ROUNDS):
    """Results where each setup takes a fixed share of the same time, a little different in every round."""
    return [dict(model=name, seed=verdict.seed(number), arena=arena, outcome="pass", task_s=60 * arena * (1 + number / 100) * times.get(name, 1))
            for name in names for number in rounds for arena in verdict.LIMIT]


def change(rows, model, seed, arena, **values):
    row, = [r for r in rows if (r["model"], r["seed"], r["arena"]) == (model, seed, arena)]
    row.update(values)
    return rows


class Verdict(unittest.TestCase):
    def test_a_clear_gain_is_kept_and_a_small_one_is_not(self):
        for share, expected in ((.7, "keep"), (.9, "benefit not demonstrated"), (1.2, "benefit not demonstrated")):
            found = verdict.compare(runs({"q3k-pi": share}), "q3k-pi", "q3k", verdict.ROUNDS)
            self.assertAlmostEqual(found["ratio"], share)
            self.assertEqual(verdict.judge(found), expected)

    def test_a_gain_that_comes_from_a_few_lucky_rounds_is_not_kept(self):
        rows = runs({})
        for seed in (101, 102):
            for arena in verdict.LIMIT:
                change(rows, "q3k-pi", seed, arena, task_s=5)
        found = verdict.compare(rows, "q3k-pi", "q3k", verdict.ROUNDS)
        self.assertLess(found["ratio"], verdict.FASTER)
        self.assertEqual(verdict.judge(found), "benefit not demonstrated")

    def test_one_lost_run_goes_to_the_owner_and_counts_at_its_limit(self):
        rows = change(runs({"q3k-pi": .5}), "q3k-pi", 104, 1, outcome="not passed", task_s=3)
        found = verdict.compare(rows, "q3k-pi", "q3k", verdict.ROUNDS)
        self.assertEqual((found["lost"], found["won"], verdict.judge(found)), ([(1, 104)], [], "owner decides"))
        self.assertGreater(found["ratio"], .5)

    def test_missing_void_and_repeated_runs(self):
        for outcome in ("missing", "void"):
            self.assertEqual(verdict.judge(verdict.compare(change(runs({"q3k-pi": .5}), "q3k", 108, 4, outcome=outcome),
                                                           "q3k-pi", "q3k", verdict.ROUNDS)), "incomplete")
        with self.assertRaises(ValueError):
            verdict.table(runs({}) + runs({}, ["q3k"], [1]))

    def test_the_original_goes_on_only_if_close_and_without_losses(self):
        first = range(1, 4)
        for share, expected in ((1.05, True), (1.2, False), (.5, True)):
            self.assertIs(verdict.original_goes_on(runs({"qwen-pi": share}, rounds=first)), expected)
        self.assertFalse(verdict.original_goes_on(change(runs({"qwen-pi": .5}, rounds=first), "qwen-pi", 102, 2, outcome="not passed")))
        self.assertEqual(verdict.continuing([]), [])

    def test_who_goes_on_after_round_3(self):
        for swift, original, expected in ((.9, 1, setups.ARMS), (.9, 2, ["q3k", "q3k-pi"]), (1, 1, ["q3k", "qwen", "qwen-pi"]), (1, 2, [])):
            self.assertEqual(verdict.continuing(runs({"q3k-pi": swift, "qwen-pi": original}, rounds=range(1, 4))), expected)

    def test_the_better_swift_is_the_one_its_own_rule_accepts(self):
        self.assertEqual(verdict.better_swift(runs({"q3k-pi": .7})), "q3k-pi")
        self.assertEqual(verdict.better_swift(runs({"q3k-pi": .95})), "q3k")

    def test_earlier_results_are_the_published_ones(self):
        self.assertIn("| 24/24 | 0m 45s | 1m 42s | 5m 06s | 7m 31s | 15m 03s |", verdict.line("x", verdict.earlier("q3k")))
        self.assertIn("| 12/12 | 0m 48s | 1m 35s | 8m 29s | 18m 59s | 29m 51s |", verdict.line("x", verdict.earlier("qwen")))


class Plan(unittest.TestCase):
    def test_pairs_follow_each_other_and_nobody_always_goes_first(self):
        swift = ["q3k", "q3k-pi"]
        self.assertEqual(len(arenas.schedule(range(4, 9), ["q3k", "qwen", "qwen-pi"])), 60)
        for rounds, names, count in ((range(1, 4), setups.ARMS, 48), (range(4, 9), swift, 40), (range(4, 9), setups.ARMS, 80)):
            rows = arenas.schedule(rounds, names)
            self.assertEqual((len(rows), len(set(rows))), (count, count))
            for one, two in zip(rows[::2], rows[1::2]):
                self.assertEqual((one[0], one[2], one[1].removesuffix("-pi")), (two[0], two[2], two[1].removesuffix("-pi")))
                self.assertNotEqual(one[1], two[1])
        rows = arenas.schedule(range(1, 4), setups.ARMS) + arenas.schedule(range(4, 9), swift)
        for arena in verdict.LIMIT:
            first = [r[1] for r in rows[::2] if r[0] == arena and r[1].startswith("q3k")]
            self.assertEqual((first.count("q3k"), first.count("q3k-pi")), (4, 4))

    def test_the_rounds_that_may_be_prepared(self):
        first = runs({"q3k-pi": .9, "qwen-pi": .9}, rounds=range(1, 4))
        with patch.object(verdict, "committed", lambda: []):
            self.assertEqual(arenas.settings([1, 2, 3]), dict(rounds=[1, 2, 3], setups=setups.ARMS))
            for wrong in ([], [0, 1], [1, 3], [1, 2, 3, 4], [4, 5], [8, 9]):
                with self.assertRaises(ValueError):
                    arenas.settings(wrong)
        with patch.object(verdict, "committed", lambda: first):
            self.assertEqual(arenas.settings([4, 5]), dict(rounds=[4, 5], setups=setups.ARMS))
        with patch.object(verdict, "committed", lambda: runs({"qwen-pi": 2}, rounds=range(1, 4))):
            with self.assertRaisesRegex(ValueError, "nothing goes on"):
                arenas.settings([4, 5, 6, 7, 8])

    def test_the_server_must_say_that_the_adapter_is_as_planned(self):
        arm = lambda name: types.SimpleNamespace(name=name)
        self.assertEqual((setups.scale(arm("s101-a1-64k-q3k")), setups.scale(arm("s101-a1-64k-q3k-pi"))), (0, 1))
        good = [dict(id=0, path="/a", scale=1.0)]
        self.assertIsNone(setups.adapter_problem(arm("x-pi"), "/a", LOADED, good))
        for name, path, log, adapters in (("x", "/a", LOADED, good), ("x-pi", "/b", LOADED, good), ("x-pi", "/a", "", good), ("x-pi", "/a", LOADED, []),
                                          ("x-pi", "/a", LOADED + " fallback to CPU", good), ("x-pi", "/a", LOADED, good * 2)):
            self.assertTrue(setups.adapter_problem(arm(name), path, log, adapters))

    def test_the_unit_command_reaches_this_worker(self):
        command = arenas.unit_command(Path("/r"), Path("/s"), arenas.CEILING, 7., 0.)
        command = command[command.index(sys.executable):]
        self.assertEqual(command[2:5], [str(setups.HERE / "arenas.py"), "worker", "/r"])


class Quick(arenas.Arenas):
    rest = test_long.Quick.rest
    reset_table = test_long.Quick.reset_table


class Rehearsal(test_long.Rehearsal):
    """Real Pi and its sandbox against the scripted server, which also reports an adapter."""

    def attempt(self, name, wrong_scale=False):
        self.script(1)
        self.health.inputs["table"] = None

        def server(manifest, arm, context, port):
            command = self.command(manifest, arm, context, port)
            command[command.index("-B") + 1:command.index("--port")] = [__file__, "fake"]
            scale = setups.scale(arm) ^ wrong_scale
            return [*command, "--lora-scaled", f"{manifest['paths']['adapter']}:{scale}"]

        run = Quick(self.root, dict(totals={model: dict(none=[{}]) for model in setups.MODELS}, paths=dict(table="table", adapter="/adapter")),
                    self.health, time.monotonic() + 10**6, 0, port=self.port, relay_port=self.relay)
        session.power.persist(self.root / arenas.SETTINGS, dict(rounds=[1], setups=[name]))
        with patch.object(session.screen, "server_command", server), \
                patch.object(arenas, "schedule", lambda *_: [(1, name, 101, 65536)]):
            run.run()
        return arenas.summary(run.results)[0], run.results[f"s101-a1-64k-{name}"]

    def test_each_setup_runs_with_its_own_scale(self):
        for name, scale in (("q3k", 0), ("q3k-pi", 1), ("qwen-pi", 1)):
            with self.subTest(name):
                self.requests = None
                row, full = self.attempt(name)
                self.assertEqual((row["model"], row["outcome"], full["signature"]["adapter"]), (name, "pass", scale))
                self.assertFalse([b for b in self.requests.read_text().splitlines() if "lora" in json.loads(b)])
                (self.root / arenas.SETTINGS).unlink()

    def test_a_wrong_scale_is_never_counted_as_a_result(self):
        row, _ = self.attempt("q3k-pi", wrong_scale=True)
        self.assertEqual((row["outcome"], row["reason"]), ("missing", "settings: adapter or its scale differs from the plan"))


for inherited in [n for n in dir(test_long.Rehearsal) if n.startswith("test_") and n not in vars(Rehearsal)]:
    setattr(Rehearsal, inherited, None)  # They run in their own suite.


def fake():
    """The scripted server of the arenas, plus the adapter it was started with."""
    del sys.argv[1]
    import fake_server
    path, _, scale = fake_server.ARGS["--lora-scaled"].rpartition(":")
    print(LOADED, flush=True)

    class Handler(fake_server.Handler):
        def do_GET(self):
            if self.path == "/lora-adapters":
                return self.reply([dict(id=0, path=path, scale=float(scale))])
            super().do_GET()

    fake_server.ThreadingHTTPServer(("127.0.0.1", int(fake_server.ARGS["--port"])), Handler).serve_forever()


if __name__ == "__main__":
    fake() if sys.argv[1:2] == ["fake"] else unittest.main()
