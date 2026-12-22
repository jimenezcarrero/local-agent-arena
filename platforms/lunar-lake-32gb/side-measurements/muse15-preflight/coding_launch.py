"""Muse coding-run entry point for the private benchmark supervisor."""
import json
import os
from pathlib import Path
import sys
import time

from preflight import slow


class SlowStarts(RuntimeError):
    """Both verified servers exceeded the prefill limit; no coding task ran."""


def launch(session, verified_server, supervise, coding):
    """Own up to two serial server contexts. Never retry a coding task.

    verified_server(attempt) yields a ready owned Popen on 8081 and reaps it
    on exit. supervise(server, argv, attempt) runs a monitored child to
    successful completion, verifying its active slot and timing evidence.
    coding(server, attempt) starts the relay and coding task on that server.
    """
    root = Path(session) / "startup"
    root.mkdir(mode=0o700)
    with (root / "starts.jsonl").open("x") as ledger:
        def record(event, **fields):
            print(json.dumps(dict(at=time.time(), attempt=number, event=event, **fields)),
                  file=ledger, flush=True)
            os.fsync(ledger.fileno())

        for number in (1, 2):
            attempt = root / str(number)
            attempt.mkdir(mode=0o700)
            record("start")
            phase = "startup"
            try:
                with verified_server(attempt) as server:
                    phase = "check"
                    cmd = [sys.executable, "-Bu", str(Path(__file__).with_name("preflight.py")),
                           "--check-only", "--server-log", str(attempt / "server.log"),
                           "--pid", str(server.pid)]
                    supervise(server, cmd, attempt)
                    rows = (attempt / "probe.jsonl").read_text().splitlines()
                    result = json.loads(rows[-1])
                    if result.get("label") != "diagnostic" or server.poll() is not None:
                        raise RuntimeError("missing check or server exited")
                    ms = result["timings"]["prompt_ms"]
                    flagged = slow(ms)
                    if result["slow"] is not flagged:
                        raise ValueError("inconsistent diagnostic flag")
                    record("slow" if flagged else "normal", prompt_ms=ms,
                           wall_s=result["elapsed"])
                    if not flagged:
                        phase = "coding"
                        return coding(server, attempt)
                    phase = "shutdown"
                if server.poll() is None:
                    raise RuntimeError("previous server still running")
            except BaseException as exc:
                record("error", phase=phase, error=type(exc).__name__)
                raise
        record("exhausted")
        raise SlowStarts("two slow Muse launches; coding not started")
