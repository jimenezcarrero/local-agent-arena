import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from coding_launch import SlowStarts, launch
from preflight import diagnostic


class LaunchTest(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.session = Path(private.name)
        self.events = []

    @contextlib.contextmanager
    def server(self, attempt):
        self.events.append(("start", attempt.name))
        (attempt / "server.log").write_text("task 1 | prompt eval time = 24000 ms / 4096 tokens\n")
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
        with (attempt / "server.log").open("a") as log:
            log.write("task 2 | cached n_tokens = 20, memory_seq_rm\n"
                      "task 2 | cached n_tokens = 532, memory_seq_rm\n"
                      "task 2 | prompt eval time = 5000.00 ms /  600 tokens\n")
        return server.pid

    def test_third_start_and_session_log(self):
        self.times = iter([82000, 143000, 30000])
        self.assertEqual(launch(self.session, self.server, self.check, self.coding), 3)
        row = json.loads((self.session / "startup/3/prefill.jsonl").read_text())
        self.assertEqual((row["task"], row["cache_n"], row["tokens_per_s"]), (2, 20, 120))

    def test_progress_does_not_end_check(self):
        probes = Mock(SAMPLER={})
        progress = dict(processed=2048, total=4096, cache=0, time_ms=70000)
        final = dict(stop=True, timings=dict(prompt_ms=143000))
        line = b"data: " + json.dumps(dict(prompt_progress=progress)).encode() + b"\n"
        probes.post.return_value = io.BytesIO(b": ping\n" + line + b"data: " + json.dumps(final).encode())
        self.assertEqual(diagnostic(probes, [1])[0], final)
        self.assertTrue(probes.post.call_args.kwargs["return_progress"])
        self.assertEqual(probes.emit.call_args.kwargs["processed"], 2048)
        probes.post.return_value = io.BytesIO(line + b"data: [DONE]\n")
        with self.assertRaises(ValueError):
            diagnostic(probes, [1])

    def test_slow_then_boundary(self):
        self.times = iter([40000.1, 40000])
        self.assertEqual(launch(self.session, self.server, self.check, self.coding), 2)
        self.assertEqual(self.events, [("start", "1"), ("exit", "1"), ("start", "2"),
                                       ("coding", "2"), ("exit", "2")])

    def test_exhaustion_and_no_overwrite(self):
        self.times = iter([82000, 143000, 97000])
        with self.assertRaises(SlowStarts):
            launch(self.session, self.server, self.check, self.coding)
        with self.assertRaises(FileExistsError):
            launch(self.session, self.server, self.check, self.coding)
        rows = (self.session / "startup/starts.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(r)["event"] for r in rows],
                         ["start", "slow"] * 3 + ["exhausted"])
        self.assertEqual(self.events, [("start", "1"), ("exit", "1"),
                                       ("start", "2"), ("exit", "2"),
                                       ("start", "3"), ("exit", "3")])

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
