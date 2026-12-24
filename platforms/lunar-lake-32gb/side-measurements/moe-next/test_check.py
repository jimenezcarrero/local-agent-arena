from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import check
import models
import probe
import tabs

rules, client, driver = models.rules, models.client, models.driver


def valid(**changes):
    return dict(dict(status="attempted", setup="confirmed", speed_valid=True, pairs=[50], long=100,
                     probes=[True] * 13, tabs=["pass"] * 5), **changes)


def call(**arguments):
    return [dict(id="1", type="function", function=dict(name="edit", arguments=json.dumps(arguments)))]


class Tabs(unittest.TestCase):
    def test_intended_edits_pass_and_a_longer_quote_is_allowed(self):
        for case in tabs.CASES:
            path, content, _, old, new = case
            self.assertEqual(content.count(old), 1)
            self.assertIn("\t", content)
            self.assertEqual(tabs.judge(case, "tool_calls", call(path=path, old=old, new=new)), "pass")
            self.assertEqual(tabs.judge(case, "tool_calls", call(path=path, old=content,
                                                                 new=content.replace(old, new))), "pass")

    def test_no_case_can_pass_without_tabs(self):
        for path, content, _, old, new in tabs.CASES:
            result = content.replace(old, new)
            if path == "src/ring.c":
                # Only the return line changes, and it is the same in both functions.
                self.assertEqual(content.count("return -1;"), 2)
                self.assertEqual(content.count("\n\t\treturn -1;"), 2)
            else:
                self.assertGreater(result.count("\t"), content.count("\t"))

    def test_misses_are_named(self):
        case = tabs.CASES[2]
        path, content, _, old, new = case
        spaces = old.replace("\t", "    ")
        for finish, calls, expected in (
            ("tool_calls", call(path=path, old=spaces, new=new), "whitespace differs"),
            ("tool_calls", call(path=path, old=old, new=new.replace("\t\tline", "        line")), "wrong result"),
            ("tool_calls", call(path=path, old="\t", new=""), "old text not found once"),
            ("tool_calls", call(path=path, old="", new=new), "old text not found once"),
            ("tool_calls", call(path="other", old=old, new=new), "wrong path"),
            ("tool_calls", call(path=path, old=old), "malformed arguments"),
            ("tool_calls", call(path=path, old=old, new=new) * 2, "no single edit call"),
            ("stop", [], "no single edit call"),
            ("tool_calls", [dict(call(path=path, old=old, new=new)[0], id="")], "no single edit call"),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(tabs.judge(case, finish, calls), expected)


class Stage(unittest.TestCase):
    def serve(self, reply):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append(body)
                data = reply(len(seen) - 1)
                self.send_response(200 if data else 500)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                if data:
                    self.wfile.write(data)

            def log_message(self, *_):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_port, seen

    @staticmethod
    def edit(index):
        path, _, _, old, new = tabs.CASES[index]
        item = dict(call(path=path, old=old, new=new)[0], index=0)
        event = dict(choices=[dict(delta=dict(tool_calls=[item]), finish_reason="tool_calls")])
        return f"data: {json.dumps(event)}\n\ndata: [DONE]\n\n".encode()

    def run_stage(self, reply, probes=13):
        port, seen = self.serve(reply)
        config = dict(port=port, model="ornith", request_cap=5, deadline=time.monotonic() + 20, reasoning="thinking-on", tools=True)
        with patch.object(client, "measure", return_value=dict(probes=[True] * probes)), patch.object(client, "emit"):
            return probe.measure(config), seen

    def test_five_cases_with_their_own_seeds_and_the_model_sampler(self):
        result, seen = self.run_stage(self.edit)
        self.assertEqual(result["tabs"], ["pass"] * 5)
        self.assertEqual([body["seed"] for body in seen], [201, 202, 203, 204, 205])
        self.assertTrue(all(body["temperature"] == 1 and body["top_k"] == 20 for body in seen))
        self.assertIn("\t\t\tcontinue", seen[2]["messages"][0]["content"])

    def test_a_server_fault_ends_only_the_tab_stage(self):
        result, _ = self.run_stage(lambda i: self.edit(i) if i < 2 else None)
        self.assertEqual((result["tabs"], result["tabs_ended"]), (["pass"] * 2, "HTTPError"))
        self.assertEqual(check.verdict(valid(**result)), "incomplete")

    def test_not_started_after_an_unfinished_tool_stage(self):
        result, seen = self.run_stage(self.edit, probes=4)
        self.assertNotIn("tabs", result)
        self.assertFalse(seen)


class Schedule(unittest.TestCase):
    def run_check(self, results=None, budget=models.CEILING):
        seen = []

        def arm(self, chosen, reset):
            seen.append((chosen.name, chosen.model, chosen.draft))
            return dict((results or {}).get(chosen.name) or valid())

        with tempfile.TemporaryDirectory() as root, patch.object(check.Check, "arm", arm), \
                patch.object(check.Check, "rest", return_value=True), \
                patch.object(check.Check, "reset_table", return_value=True), \
                patch.object(check.Check, "prepare_corpus"):
            run = check.Check(Path(root), {}, None, time.monotonic() + budget - rules.CLEANUP)
            run.run()
        return run, seen

    def test_order_and_speed_against_inkling(self):
        run, seen = self.run_check()
        self.assertEqual(seen, [("q3k", "q3k", "none"), ("swift-inkling", "swift-inkling", "draft-dflash2"),
                                ("ornith", "ornith", "none"), ("swift-ornith", "swift-ornith", "none")])
        rows = run.summary()[1]
        self.assertEqual({row["verdict"] for row in rows.values()}, {"works"})
        self.assertAlmostEqual(rows["q3k"]["against_inkling"][0], 50 / 54)
        for changes in dict(pairs=[]), dict(cache_reset=False), dict(residency_incomplete=True), dict(long=None):
            self.assertEqual(check.verdict(valid(**changes)), "incomplete")

    def test_one_failed_model_does_not_stop_the_rest(self):
        run, seen = self.run_check({"q3k": dict(status="attempted", setup="failed"),
                                    "ornith": valid(probes=[True] * 12 + [False])})
        self.assertEqual(len(seen), 4)
        rows = run.summary()[1]
        self.assertEqual((rows["q3k"]["verdict"], rows["ornith"]["verdict"]), ("does not run", "tool misses"))

    def test_arms_that_do_not_fit_are_not_started(self):
        run, seen = self.run_check(budget=rules.CLEANUP + rules.TOOL_RESET + models.ARM + 5)
        self.assertEqual([x[0] for x in seen], ["q3k"])
        self.assertEqual(run.summary()[1]["ornith"]["verdict"], "not measured")

    def test_an_arm_that_no_longer_fits_after_the_rest_is_dropped(self):
        clock = [0.]

        def spend(seconds, value=None):
            clock[0] += seconds
            return value

        for rest, started in ((rules.REST, 2), (rules.REST + 6, 1)):
            clock[0], seen = 0., []
            with tempfile.TemporaryDirectory() as root, patch.object(check.time, "monotonic", lambda: clock[0]), \
                    patch.object(check.Check, "prepare_corpus"), \
                    patch.object(check.Check, "reset_table", lambda *_: spend(rules.TOOL_RESET, True)), \
                    patch.object(check.Check, "rest", lambda *_: spend(rest, True)), \
                    patch.object(check.Check, "arm", lambda _, arm, reset: spend(arm.seconds, seen.append(arm.name) or valid())):
                run = check.Check(Path(root), {}, None, rules.TOOL_RESET + 2 * models.ARM + rules.REST + 5)
                run.run()
            self.assertEqual(len(seen), started)
            self.assertEqual(run.results["swift-inkling"]["status"], "attempted" if started == 2 else "not measured")

    def test_a_safety_stop_keeps_the_started_arm_and_still_stops(self):
        for reason, finished, expected in (("low memory", False, "does not run"), ("missing sample", False, "incomplete"),
                                           ("low memory", True, "works"), ("missing sample", True, "works")):
            health = type("Health", (), {"guard": type("Guard", (), {"reason": reason})})()

            def arm(self, chosen, reset):
                (self.root / chosen.name).mkdir()
                check.power.persist(self.root / chosen.name / "result.json", valid(load_s=9) if finished else
                                    dict(status="attempted", setup="confirmed", load_s=9))
                raise driver.HardStop(reason)

            with tempfile.TemporaryDirectory() as root, patch.object(check.Check, "arm", arm), \
                    patch.object(check.Check, "reset_table", return_value=True), \
                    patch.object(check.Check, "prepare_corpus"):
                run = check.Check(Path(root), {}, health, time.monotonic() + models.CEILING)
                with self.assertRaises(driver.HardStop):
                    run.run()
            row = run.results["q3k"]
            self.assertEqual((row["load_s"], row["teardown_stop" if finished else "hard_stop"], row["draft"]), (9, reason, "none"))
            rows = run.summary()[1]
            self.assertEqual((rows["q3k"]["verdict"], rows["swift-inkling"]["verdict"]),
                             (expected, "not measured"))

    def test_a_crashed_server_is_the_models_miss(self):
        health = type("Health", (), {"pid": 1, "sample": lambda self, force=False: None})()
        run = check.Check(Path("/nonexistent"), {}, health, 0)
        with subprocess.Popen(["true"]) as dead:
            dead.wait()
            with self.assertRaises(driver.CandidateMiss):
                run.wait(subprocess.Popen(["true"]), time.monotonic() + 1, dead)

    def test_budget_covers_every_arm_at_its_limit(self):
        self.assertEqual(models.CEILING, rules.PRECHECK + 60 + 120 + 4 * 600 + 3 * rules.REST + rules.CLEANUP)
        self.assertEqual(models.CEILING, 61 * 60)
        self.assertEqual(rules.CEILING, models.CEILING)


class Commands(unittest.TestCase):
    def test_the_unit_runs_this_worker_with_its_exact_arguments(self):
        command = check.unit_command(Path("/r"), Path("/s"), 1000., 7., 0.)
        at = command.index(str(models.HERE / "check.py"))
        self.assertEqual(command[at + 1:], ["worker", "/r", "/s", "1000.0", "7.0", "880"])
        code = ("import runpy, sys\nsys.path.insert(0, {0!r})\nimport check, models\n"
                "models.driver.worker = lambda *a, **k: print(models.driver.Runner.__name__, *map(repr, a), k)\n"
                "sys.argv = {1!r}\nrunpy.run_path({2!r}, run_name='__main__')\n"
                ).format(str(models.HERE), command[at:], command[at])
        out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=20)
        self.assertEqual(out.stdout.strip(), "Check PosixPath('/r') PosixPath('/s') 1000.0 7.0 880 {}", out.stderr)

    def test_servers_get_the_right_files_draft_and_lookup_table(self):
        paths = {key: f"/m/{key}" for key in models.FILES}
        for arm in models.ARMS:
            command = driver.server_command(dict(binary="/b", paths=paths), arm, 65536, 1)
            self.assertEqual(command[command.index("-m") + 1], f"/m/{arm.model}")
            self.assertEqual("--lazy-mode" in command, arm.model == "q3k")
            self.assertEqual("-md" in command, arm.model == "swift-inkling")
            self.assertEqual(command[command.index("--top-k") + 1], "0" if arm.model == "swift-inkling" else "20")


if __name__ == "__main__":
    unittest.main()
