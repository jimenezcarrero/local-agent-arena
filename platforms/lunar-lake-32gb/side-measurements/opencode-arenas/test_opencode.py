"""OpenCode in its cell against the scripted server. No model. Needs a delegated cgroup, like moe-arenas/test_session.py."""
import json
import os
from pathlib import Path
import shutil
import sys
import time
import unittest
from unittest.mock import patch

import opencode_arenas as oc

sys.path.insert(0, str(oc.setups.HERE))
import test_adapter  # noqa: E402

arenas, session, verdict = oc.arenas, oc.session, oc.verdict
shared = test_adapter.test_long.arenas_test
tasks, marathon = session.tasks, session.marathon


class Quick(oc.OpenCode):
    rest = shared.Quick.rest
    reset_table = shared.Quick.reset_table


class Plan(unittest.TestCase):
    def test_24_runs_in_pairs_and_neither_side_always_first(self):
        rows = arenas.schedule(oc.ROUNDS, oc.setups.ARMS)
        self.assertEqual((len(rows), len(set(rows)), {row[1] for row in rows}), (24, 24, {"q3k", "q3k-oc"}))
        for one, two in zip(rows[::2], rows[1::2]):
            self.assertEqual((one[0], one[2]), (two[0], two[2]))
        self.assertEqual([row[1] for row in rows[::2]].count("q3k"), 6)

    def test_the_adapted_run_is_the_same_model_at_scale_1(self):
        run = Quick.__new__(Quick)
        plain, adapted = (run.setup((1, name, 101, 65536)) for name in oc.setups.ARMS)
        self.assertEqual((plain.model, adapted.model), ("q3k", "q3k"))
        self.assertEqual((oc.setups.scale(plain), oc.setups.scale(adapted)), (0, 1))

    def test_the_rule_for_more_rounds(self):
        rows = lambda share: test_adapter.runs({"q3k-oc": share}, oc.setups.ARMS, oc.ROUNDS)
        self.assertEqual([oc.after(rows(share)) for share in (.9, 1)], ["goes on", "benefit not demonstrated"])
        self.assertEqual(oc.after(test_adapter.change(rows(.5), "q3k-oc", 101, 1, outcome="not passed")), "benefit not demonstrated")
        self.assertEqual(oc.after(test_adapter.change(rows(.5), "q3k", 101, 1, outcome="missing")), "incomplete")

    def test_the_unit_reaches_this_worker(self):
        command = oc.unit_command(Path("/r"), Path("/s"), arenas.CEILING, 7., 0.)
        command = command[command.index(sys.executable):]
        self.assertEqual(command[2:5], [str(oc.HERE / "opencode_arenas.py"), "worker", "/r"])


class Rehearsal(shared.Rehearsal):
    """The shared rehearsals of passes, limits, crashes and stops, with OpenCode in Pi's place."""

    def setUp(self):
        super().setUp()
        (self.root / "bin/opencode").symlink_to(oc.SHIM)
        (self.root / "opencode.json").write_text(oc.CONFIG.read_text().replace(":8080/", f":{self.relay}/"))
        self.stack.enter_context(patch.object(tasks, "Workspace", oc.Workspace))
        self.stack.enter_context(patch.object(marathon, "session", oc.read_session))

    def command(self, manifest, arm, context, port):
        command = super().command(manifest, arm, context, port)
        command[command.index("-B") + 1:command.index("--port")] = [__file__, "fake"]
        return [*command, "--lora-scaled", f"/adapter:{oc.setups.scale(arm)}"]

    def session(self):
        self.health.inputs["table"] = None
        return Quick(self.root, dict(totals=dict(q3k=dict(none=[{}])), paths=dict(table="table", adapter="/adapter")),
                     self.health, time.monotonic() + 10**6, 0, port=self.port, relay_port=self.relay)

    def one(self, arena, model=None, seed=101, name=None, **plan):
        """The shared tests expect this name, which means scale 0."""
        self.script(arena, **plan)
        run = self.session()
        arm = session.rules.Arm(name or f"a{arena}-qwen", "q3k", "none", 0)
        run.results[arm.name] = result = dict(task_s=0, turns=[])
        run.one(arena, arm, seed, None)
        self.assertEqual(result, json.loads((self.root / arm.name / "result.json").read_text()))
        self.assertFalse([path for path in session.own_cgroup().iterdir() if path.is_dir()])
        return result

    def bodies(self):
        return [json.loads(line) for line in self.requests.read_text().splitlines()]

    def test_arena_1_passes_and_every_request_carries_the_settings(self):
        for name, scale in (("q3k", 0), ("q3k-oc", 1)):
            with self.subTest(name):
                result = self.one(1, name=name)
                self.assertEqual((result["reason"], result["signature"]["adapter"]), ("all checks passed", scale))
                self.assertEqual(result["turns"][0]["agent"], dict(replies=2, compactions=0, calls=1, errors=0))
                self.assertNotIn("mismatch", result["turns"][0])
        for body in self.bodies():
            self.assertEqual((body["reasoning_effort"], body["model"], body["max_completion_tokens"]), ("high", "local65k", 8192))
            self.assertFalse({"temperature", "top_p", "top_k", "lora"} & body.keys())
            self.assertFalse({"webfetch", "websearch", "question", "subagent"} & {tool["function"]["name"] for tool in body["tools"]})

    def test_arena_3_passes_through_a_compaction(self):
        noise = "\nseq -s, 1 9000 | fold -w 1000"
        result = self.one(3, commands=[answer + noise for answer in shared.ANSWERS[3]], compact_after=4)
        self.assertEqual(result["reason"], "all checks passed")
        self.assertEqual([turn["tests"] for turn in result["turns"]], [True] * 11)
        self.assertGreaterEqual(sum(turn["agent"]["compactions"] for turn in result["turns"]), 1)
        self.assertFalse([turn["mismatch"] for turn in result["turns"] if "mismatch" in turn])

    def test_a_look_at_the_test_of_a_later_turn_is_found(self):
        names = [line[4:].split("(")[0] for line in (shared.SUITE / "fixtures/arena3/holdout/test_turn5.py").read_text().splitlines()
                 if line.startswith("def test_")]
        answers = [*shared.ANSWERS[3]]
        answers[1] += f"\necho {names[0]}"
        result = self.one(3, commands=answers)
        self.assertEqual((result["outcome"], result["reason"]), ("missing", "RuntimeError: holdout audit did not pass"))

    def test_server_error_is_left_to_the_checks(self):
        # Unlike Pi, OpenCode also asks again after a reply that breaks off with an error.
        for arena, fault in ((1, "reject"), (2, "midstream")):
            with self.subTest(fault):
                result = self.one(arena, faults={"1": fault})
                self.assertEqual((result["turns"][0]["server_errors"], result["outcome"]), (1, "pass"))

    def test_full_session(self):
        """The real schedule with both setups: one fails and the next still runs."""
        run, original = self.session(), oc.OpenCode.one
        session.power.persist(self.root / arenas.SETTINGS, dict(rounds=[1], setups=oc.setups.ARMS))

        def scripted(arena, arm, seed, reset):
            self.script(arena, commands=["true"] if (arena, arm.name) == (1, "s101-a1-64k-q3k") else None)
            return original(run, arena, arm, seed, reset)

        run.one = scripted
        try:
            run.run()
        except session.screen.HardStop as error:
            self.fail(f"{error}: {[row['reason'] for row in run.results.values()]}")
        rows = arenas.summary(run.results)
        self.assertEqual([(row["arena"], row["model"]) for row in rows],
                         [(arena, name) for arena, name, *_ in arenas.schedule([1], oc.setups.ARMS)])
        self.assertEqual({(row["arena"], row["model"]) for row in rows if row["outcome"] != "pass"}, {(1, "q3k")})
        self.assertFalse([turn for result in run.results.values() for turn in result["turns"] if "mismatch" in turn])


class Prompts(list):
    """After a compaction OpenCode sends the summary and the newest prompt as one text."""

    def __contains__(self, text):
        return any(prompt in text for prompt in self)

    def index(self, text):
        return max(number for number, prompt in enumerate(self) if prompt in text)


def fake():
    """The scripted server of the Pi test. Its summary follows the template that OpenCode insists on."""
    flag = sys.argv.pop(1)
    import fake_server
    fake_server.PLAN["prompts"] = Prompts(fake_server.PLAN["prompts"])
    write = fake_server.Handler.event

    def event(self, delta=None, finish=None, **extra):
        if delta and delta.get("content", "").startswith("Summary"):
            delta = dict(content="## Objective\n- Finish the jobs.\n\n## Work State\n### Completed\n- The jobs so far.\n")
        write(self, delta, finish, **extra)

    fake_server.Handler.event = event
    sys.argv.insert(1, flag)
    test_adapter.fake()


if __name__ == "__main__":
    fake() if sys.argv[1:2] == ["fake"] else unittest.main()
