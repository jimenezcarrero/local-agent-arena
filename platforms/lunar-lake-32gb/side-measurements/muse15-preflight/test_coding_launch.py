import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from coding_launch import SlowStarts, launch


class LaunchTest(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.session = Path(private.name)
        self.events = []

    @contextlib.contextmanager
    def server(self, attempt):
        self.events.append(("start", attempt.name))
        process = Mock(pid=int(attempt.name))
        process.poll.return_value = None
        try:
            yield process
        finally:
            process.poll.return_value = 0
            self.events.append(("exit", attempt.name))

    def check(self, server, cmd, attempt):
        self.assertIn("--check-only", cmd)
        self.assertEqual(cmd[-1], str(server.pid))
        ms = next(self.times)
        if ms is None:
            raise TimeoutError()
        row = dict(label="diagnostic", slow=ms > 40000, elapsed=ms / 1000,
                   timings=dict(prompt_ms=ms))
        (attempt / "probe.jsonl").write_text(json.dumps(row) + "\n")

    def coding(self, server, attempt):
        self.assertIsNone(server.poll())
        self.events.append(("coding", attempt.name))
        return server.pid

    def test_slow_then_boundary(self):
        self.times = iter([40000.1, 40000])
        self.assertEqual(launch(self.session, self.server, self.check, self.coding), 2)
        self.assertEqual(self.events, [("start", "1"), ("exit", "1"), ("start", "2"),
                                       ("coding", "2"), ("exit", "2")])

    def test_exhaustion_and_no_overwrite(self):
        self.times = iter([82000, 143000])
        with self.assertRaises(SlowStarts):
            launch(self.session, self.server, self.check, self.coding)
        with self.assertRaises(FileExistsError):
            launch(self.session, self.server, self.check, self.coding)
        rows = (self.session / "startup/starts.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(r)["event"] for r in rows],
                         ["start", "slow", "start", "slow", "exhausted"])
        self.assertEqual(self.events, [("start", "1"), ("exit", "1"),
                                       ("start", "2"), ("exit", "2")])

    def test_timeout_is_not_a_slow_result(self):
        self.times = iter([None])
        with self.assertRaises(TimeoutError):
            launch(self.session, self.server, self.check, self.coding)
        self.assertEqual(self.events, [("start", "1"), ("exit", "1")])

    def test_coding_failure_is_not_retried(self):
        self.times = iter([26000])
        task = Mock(side_effect=RuntimeError("task failed"))
        with self.assertRaisesRegex(RuntimeError, "task failed"):
            launch(self.session, self.server, self.check, task)
        task.assert_called_once()
        self.assertEqual(self.events, [("start", "1"), ("exit", "1")])
