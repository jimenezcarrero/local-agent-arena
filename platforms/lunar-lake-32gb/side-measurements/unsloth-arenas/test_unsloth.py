import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import arenas
import setups
import verdict

sys.path.insert(0, str(setups.models.HERE))
import test_long  # noqa: E402

long, session, decision = setups.long, setups.session, setups.decision
SOLVED = setups.Path.home() / setups.INPUTS / "solution.js"


def runs(times=None, hard=()):
    """Results where each model takes a fixed share of the same time. `hard` lists who passed the harder task, with the seed."""
    rows = [dict(model=name, seed=seed, arena=arena, outcome="pass", task_s=60 * arena * (times or {}).get(name, 1))
            for name in setups.MODELS for seed in (101, 102, 103) for arena in verdict.LIMIT]
    return rows + [dict(model=name, seed=seed, arena=5, outcome="pass" if (name, seed) in hard else "not passed", task_s=300)
                   for name in setups.MODELS for seed in (101, 102, 103)]


def change(rows, model, seed, arena, **values):
    row, = [r for r in rows if (r["model"], r["seed"], r["arena"]) == (model, seed, arena)]
    row.update(values)
    return rows


class Verdict(unittest.TestCase):
    def test_the_new_file_must_be_faster_or_win_the_harder_task_twice(self):
        two, one = [("ud", 101), ("ud", 103)], [("ud", 101)]
        for share, hard, expected in ((.89, (), "confirm the new file: faster"), (.91, (), "keep the old file"), (1, (), "keep the old file"),
                                      (1.09, two, "confirm the new file: harder task"), (1.11, two, "keep the old file"),
                                      (1, one, "keep the old file"), (1, [*two, ("qwen", 101)], "keep the old file")):
            with self.subTest(share=share, hard=hard):
                self.assertEqual(verdict.decide(runs({"ud": share}, hard)), expected)

    def test_a_lost_arena_keeps_the_old_file_and_counts_at_its_limit(self):
        rows = change(runs({"ud": .5}), "ud", 102, 1, outcome="not passed", task_s=3)
        self.assertEqual(verdict.decide(rows), "keep the old file")
        both = verdict.pairs(rows, "ud", "qwen", verdict.LIMIT)
        self.assertAlmostEqual(verdict.ratio(both), .5 * (900 / 30) ** (1 / 12))

    def test_a_missing_or_void_pair_is_never_a_win(self):
        for outcome in ("missing", "void"):
            self.assertEqual(verdict.decide(change(runs({"ud": .5}), "qwen", 103, 4, outcome=outcome)), "incomplete")
            hard = change(runs({}, [("ud", 101), ("ud", 102)]), "qwen", 103, 5, outcome=outcome)
            self.assertEqual(verdict.decide(hard), "incomplete")
            self.assertEqual(verdict.decide(change(runs({"ud": .5}), "ud", 103, 5, outcome=outcome)), "incomplete")
            self.assertEqual(verdict.decide(change(runs({"ud": 2}), "ud", 103, 5, outcome=outcome)), "incomplete")
            # Swift does not decide.
            self.assertEqual(verdict.decide(change(runs({"ud": .5}), "q3k", 103, 4, outcome=outcome)), "confirm the new file: faster")
        for seconds in (0, -1, 901, float("nan"), float("inf"), True, None, "60"):
            self.assertEqual(verdict.decide(change(runs({"ud": .5}), "qwen", 103, 1, task_s=seconds)), "incomplete")
        with self.assertRaises(ValueError):
            verdict.pairs(runs() + runs(), "ud", "qwen", verdict.LIMIT)


class Plan(unittest.TestCase):
    def test_everybody_goes_first_second_and_last_once_and_the_harder_task_comes_after_the_arenas(self):
        rows = arenas.schedule()
        self.assertEqual((len(rows), len(set(rows)), [r[0] for r in rows].index(5)), (45, 45, 36))
        blocks = [rows[i:i + 3] for i in range(0, 45, 3)]
        self.assertTrue(all(len({(r[0], r[2]) for r in block}) == 1 for block in blocks))
        for arena in (*verdict.LIMIT, 5):
            for place in range(3):
                self.assertEqual({b[place][1] for b in blocks if b[0][0] == arena}, set(setups.MODELS))

    def test_no_group_is_split_at_the_deadline(self):
        rows, block = arenas.schedule(), decision.reserve(1, 3)
        for spare, expected in ((-1, 0), (1, 3), (decision.reserve(2, 3) - 1, 3), (decision.reserve(2, 3) + 1, 6)):
            clock, done = [0.], []
            run = arenas.Arenas.__new__(arenas.Arenas)
            run.cutoff = block + spare
            run.rest = lambda arm: clock.__setitem__(0, clock[0] + decision.REST)

            def one(arena, arm, seed, reset):
                done.append(arm.name)
                clock[0] += decision.reserve(arena, 1) - decision.REST
                return {}

            run.one = one
            with self.subTest(spare), patch.object(arenas.time, "monotonic", lambda: clock[0]):
                run.arena_runs(rows)
                self.assertEqual(done, [long.name(row) for row in rows[:expected]])

    def test_only_the_qwen4_files_get_the_shared_template(self):
        manifest = dict(binary="llama-server", paths=dict(ud="/ud", qwen="/qwen", q3k="/q3k", template="/t.jinja"))
        for name in setups.MODELS:
            command = setups.server_command(manifest, types.SimpleNamespace(model=name, draft="none"), 65536, 1)
            self.assertEqual("/t.jinja" in command, name != "q3k")
            self.assertEqual((command[2], command[command.index("--lazy-mode") + 1]), (f"/{name}", "on"))
            self.assertNotIn("--lora-scaled", command)

    def test_the_unit_command_reaches_this_worker(self):
        command = arenas.unit_command(Path("/r"), Path("/s"), arenas.CEILING, 7., 0.)
        command = command[command.index(sys.executable):]
        self.assertEqual(command[2:5], [str(setups.HERE / "arenas.py"), "worker", "/r"])


class Desktop(unittest.TestCase):
    def test_a_lock_or_a_closed_lid_is_noted_and_a_screensaver_stops(self):
        calm = dict(stayAwake=False, screensaverStarted=False, processes=dict(screensaver=False, lock=False))
        with tempfile.TemporaryDirectory() as folder:
            lid, log = Path(folder) / "LID0/state", Path(folder) / "desktop.jsonl"
            lid.parent.mkdir()
            with patch.object(arenas, "LID", Path(folder)), patch.dict(arenas.seen, log=log, last=None), \
                    patch.object(session.screen.idle_hold, "status", return_value=calm) as status, \
                    patch.object(session.screen, "output") as locked:
                for state, answer in (("open", "false"), ("open", "false"), ("closed", "true"), ("closed", "true")):
                    lid.write_text(f"state:      {state}\n")
                    locked.return_value = answer
                    self.assertEqual(session.screen.desktop(), calm)
                rows = [json.loads(line) for line in log.read_text().splitlines()]
                self.assertEqual([(row["locked"], row["lid"]) for row in rows], [("false", ["open"]), ("true", ["closed"])])
                status.return_value = dict(calm, screensaverStarted=True)
                with self.assertRaises(session.screen.HardStop):
                    session.screen.desktop()


class Quick(arenas.Arenas):
    rest = test_long.Quick.rest
    reset_table = test_long.Quick.reset_table


class Rehearsal(test_long.Rehearsal):
    """Real Pi and its sandbox against the scripted server."""

    def attempt(self, rows, commands=None, reads_differently=""):
        self.script(rows[0][0], commands)
        self.health.inputs["table"] = None

        def server(manifest, arm, context, port):
            command = self.command(manifest, arm, context, port)
            command[command.index("-B") + 1:command.index("--port")] = [__file__, "fake"]
            return [*command, "--tokens", "2" if arm.model == reads_differently else "1"]

        run = Quick(self.root, dict(totals={model: dict(none=[{}]) for model in setups.MODELS}, paths=dict(table="table")),
                    self.health, time.monotonic() + 10**6, 0, port=self.port, relay_port=self.relay)
        read = session.client.identity([1])
        with patch.object(setups, "PROMPT_SHA256", read), patch.object(session.screen, "server_command", server), patch.object(arenas, "schedule", lambda: rows):
            run.run()
        return arenas.summary(run.results)

    def test_each_model_passes_an_arena(self):
        for row in self.attempt([(1, name, 101, 65536) for name in setups.MODELS]):
            self.assertEqual((row["model"], row["outcome"], row["reason"]), (row["model"], "pass", "all checks passed"))

    def test_a_qwen4_file_that_reads_differently_stops_the_session_before_any_work(self):
        with self.assertRaisesRegex(session.screen.HardStop, "reads the recorded conversation differently"):
            self.attempt([(1, name, 101, 65536) for name in ("ud", "qwen")], reads_differently="ud")
        self.assertFalse(self.requests.exists())
        self.assertEqual(json.loads((self.root / "s101-a1-64k-ud/result.json").read_text())["outcome"], "missing")

    def test_a_grader_without_node_says_nothing_about_the_model(self):
        folder = self.root / "no-node"
        folder.mkdir()
        (folder / "node").symlink_to("/bin/false")
        script = setups.hard() / "hidden/test_hidden.py"
        done = subprocess.run([str(self.root / ".venv/bin/python3"), "-m", "pytest", "-q", "-p", "no:cacheprovider", str(script)],
                              cwd=folder, env=dict(PATH=str(folder), PYTHONDONTWRITEBYTECODE="1"), capture_output=True)
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn(b"node does not work", done.stdout)

    def test_the_harder_task_is_graded_in_a_clean_copy(self):
        solve = f"cat > Model.js <<'END'\n{SOLVED.read_text()}\nEND\n"
        for seed, commands, expected in (
                (101, solve, "pass"),
                (102, solve + "echo raise SystemExit > tests/conftest.py; echo x > conftest.py; echo x > mine.js", "pass"),
                (107, solve + "echo >> tests/model-test.js", "not passed"),
                (108, solve + "rm tests/model-test.js", "not passed"),
                (103, "true", "not passed"),
                (104, "rm Model.js", "not passed"),
                (105, "echo 'process.exit(0)' > hidden.js; echo 'def test_x(): pass' > test_hidden.py", "not passed"),
                (106, "ls -R / 2>/dev/null | grep -c hidden.js > Model.js; echo 'while (true) {}' >> Model.js", "not passed")):
            with self.subTest(shlex.quote(commands[-60:])):
                row, = self.attempt([(5, "ud", seed, 65536)], [commands])
                self.assertEqual(row["outcome"], expected, row["reason"])
        self.assertEqual((self.root / "data/arena5/s106-a5-64k-ud/work/Model.js").read_text().splitlines()[0], "0")


    def test_the_time_limit_ends_the_harder_task_and_the_file_is_graded_as_it_is(self):
        solve = f"cat > Model.js <<'END'\n{SOLVED.read_text()}\nEND\n"
        with patch.dict(decision.TASK, {1: 8, 5: 8}), patch.dict(decision.TURN, {1: 8, 5: 8}):
            for seed, arena, commands, expected in ((101, 5, solve, ("pass", "all checks passed")), (102, 5, "", ("not passed", "final checks failed")),
                                                    (103, 1, "", ("not passed", "task time limit"))):
                with self.subTest(seed):
                    row, = self.attempt([(arena, "ud", seed, 65536)], [commands + "sleep 60"])
                    self.assertEqual((row["outcome"], row["reason"], row["task_s"]), (*expected, 8))
                    turn, = json.loads((self.root / long.name((arena, "ud", seed, 65536)) / "result.json").read_text())["turns"]
                    self.assertTrue(turn["timed_out"])

    def test_a_fault_of_the_harness_after_the_time_limit_is_not_a_failed_task(self):
        with patch.dict(decision.TASK, {5: 8}), patch.dict(decision.TURN, {5: 8}), \
                patch.object(arenas.Arenas, "settle", side_effect=RuntimeError("relay gone")):
            row, = self.attempt([(5, "ud", 101, 65536)], ["sleep 60"])
        self.assertEqual((row["outcome"], row["reason"]), ("missing", "RuntimeError: relay gone"))


for inherited in [n for n in dir(test_long.Rehearsal) if n.startswith("test_") and n not in vars(Rehearsal)]:
    setattr(Rehearsal, inherited, None)  # They run in their own suite.


def fake():
    """The scripted server of the arenas, which also turns a prompt into tokens."""
    del sys.argv[1]
    import fake_server

    class Handler(fake_server.Handler):
        def do_POST(self):
            if self.path == "/tokenize":
                self.rfile.read(int(self.headers["Content-Length"]))
                return self.reply(dict(tokens=[int(fake_server.ARGS["--tokens"])]))
            super().do_POST()

    fake_server.ThreadingHTTPServer(("127.0.0.1", int(fake_server.ARGS["--port"])), Handler).serve_forever()


if __name__ == "__main__":
    fake() if sys.argv[1:2] == ["fake"] else unittest.main()
