import contextlib
import errno
import io
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from coding_launch import SlowStarts, launch, stop_owned
from preflight import CheckExpired, diagnostic


class DeadlineTest(unittest.TestCase):
    def test_idle_stream_and_pings_cannot_extend_deadline(self):
        previous = signal.getsignal(signal.SIGALRM)
        for ping in (True, False):
            with self.subTest(ping=ping):
                probes = Mock(SAMPLER={})
                @contextlib.contextmanager
                def response():
                    def lines():
                        end = time.monotonic() + 2
                        while time.monotonic() < end:
                            time.sleep(0.005 if ping else 2)
                            yield b": ping\n"
                    yield lines()
                probes.post.return_value = response()
                with patch("preflight.CHECK_SECONDS", 0.05):
                    start = time.monotonic()
                    with self.assertRaises(CheckExpired):
                        diagnostic(probes, [1], deadline=True)
                    elapsed = time.monotonic() - start
                self.assertGreaterEqual(elapsed, 0.049)
                self.assertLess(elapsed, 1)
                self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)
                self.assertEqual(signal.getsignal(signal.SIGALRM), previous)

    def test_completed_and_late_responses(self):
        for elapsed in (39.99, 40, 40.01):
            probes = Mock(SAMPLER={})
            probes.post.return_value = io.BytesIO(b'data: {"stop":true}\n')
            with patch("preflight.time.monotonic", side_effect=[100, 100 + elapsed]):
                if elapsed > 40:
                    with self.assertRaises(CheckExpired):
                        diagnostic(probes, [1], deadline=True)
                else:
                    self.assertAlmostEqual(diagnostic(probes, [1], deadline=True)[1], elapsed)
            self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)

    def test_network_timeout_is_not_a_deadline(self):
        probes = Mock(SAMPLER={})
        probes.post.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            diagnostic(probes, [1], deadline=True)
        self.assertEqual(signal.getitimer(signal.ITIMER_REAL)[0], 0)

    def test_reap_owned_child_including_ignored_term(self):
        for handler, expected in (("SIG_DFL", "terminated"), ("SIG_IGN", "killed")):
            code = (f"import signal,time; signal.signal(signal.SIGTERM,signal.{handler}); "
                    "print('ready',flush=True); time.sleep(10)")
            with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE) as child:
                try:
                    self.assertEqual(child.stdout.readline(), b"ready\n")
                    self.assertEqual(stop_owned(child), expected)
                    self.assertIsNotNone(child.returncode)
                finally:
                    if child.poll() is None:
                        child.kill()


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
        if ms == "deadline":
            server.wait.side_effect = lambda timeout: setattr(server.poll, "return_value", -15)
            row = dict(label="check-deadline", seed=100, limit_s=40)
            (attempt / "probe.jsonl").write_text(json.dumps(row) + "\n")
            return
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
        self.times = iter(["deadline", "deadline", 30000])
        self.assertEqual(launch(self.session, self.server, self.check, self.coding), 3)
        row = json.loads((self.session / "startup/3/prefill.jsonl").read_text())
        self.assertEqual((row["task"], row["cache_n"], row["tokens_per_s"]), (2, 20, 120))
        self.assertEqual(self.events, [("start", "1"), ("exit", "1"), ("start", "2"),
                                       ("exit", "2"), ("start", "3"), ("coding", "3"), ("exit", "3")])

    def test_three_deadlines_never_start_coding(self):
        self.times = iter(["deadline"] * 3)
        with self.assertRaises(SlowStarts):
            launch(self.session, self.server, self.check, self.coding)
        rows = [json.loads(line) for line in (self.session / "startup/starts.jsonl").read_text().splitlines()]
        self.assertEqual([r["event"] for r in rows], ["start", "check-deadline", "cancelled"] * 3 + ["exhausted"])
        self.assertFalse(any("prompt_ms" in r for r in rows))
        self.assertNotIn("coding", [e[0] for e in self.events])

    def test_failed_reap_aborts_queue(self):
        self.times = iter(["deadline", 30000])
        with patch("coding_launch.stop_owned", side_effect=subprocess.TimeoutExpired("wait", 30)):
            with self.assertRaises(subprocess.TimeoutExpired):
                launch(self.session, self.server, self.check, self.coding)
        self.assertEqual(self.events, [("start", "1"), ("exit", "1")])

    def test_planned_stop_precedes_signal_and_times_reap(self):
        self.times = iter(["deadline", 26000])

        def notify(server, attempt):
            server.terminate.assert_not_called()
            self.events.append(("planned", attempt.name))

        with patch("coding_launch.time.monotonic_ns", side_effect=[100, 230]):
            launch(self.session, self.server, self.check, self.coding, planned_stop=notify)
        self.assertEqual(self.events[1:4], [("planned", "1"), ("exit", "1"), ("start", "2")])
        rows = (self.session / "startup/starts.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(rows[2])["shutdown_ns"], 130)

    def test_exit_before_planned_signal_is_fatal(self):
        self.times = iter(["deadline", 26000])

        def lost(server, attempt):
            server.poll.return_value = 1

        with self.assertRaisesRegex(RuntimeError, "exited before cancellation"):
            launch(self.session, self.server, self.check, self.coding, planned_stop=lost)
        self.assertEqual(self.events, [("start", "1"), ("exit", "1")])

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

    def test_prefill_failure_preserves_success(self):
        self.times = iter([26000])
        with patch("coding_launch.session_prefill", side_effect=OSError(errno.ENOSPC, "full")):
            self.assertEqual(launch(self.session, self.server, self.check, self.coding), 1)
        rows = (self.session / "startup/starts.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(rows[-1])["event"], "prefill-log-error")

    def test_full_disk_preserves_task_outcome_even_if_error_record_fails(self):
        error = RuntimeError("original task error")
        for case in ("success", "failure"):
            with self.subTest(case=case):
                root = self.session / case
                root.mkdir()
                self.times = iter([26000])
                full = OSError(errno.ENOSPC, "full")
                with patch("coding_launch.session_prefill", side_effect=full), \
                     patch("coding_launch.os.fsync", side_effect=[None, None, full, full]):
                    if case == "success":
                        self.assertEqual(launch(root, self.server, self.check, self.coding), 1)
                    else:
                        with self.assertRaises(RuntimeError) as caught:
                            launch(root, self.server, self.check, Mock(side_effect=error))
                        self.assertIs(caught.exception, error)
