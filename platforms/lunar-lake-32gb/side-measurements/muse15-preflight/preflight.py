"""One diagnostic request and one independent cold validation per fresh server."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import signal
import sys
import time

TUNING = Path(__file__).resolve().parents[1] / "muse15-tuning"
CHECK_SECONDS = 40


def slow(ms):
    if not math.isfinite(ms) or ms <= 0:
        raise ValueError("invalid prompt time")
    return ms > 40_000


def replay(directory):
    requests = [json.loads(line) for line in (directory / "requests.jsonl").read_text().splitlines()]
    for cell in sorted({r["cell"] for r in requests}):
        rows = [r for r in requests if r["cell"] == cell]
        warm, = [r for r in rows if r["kind"] == "warmup"]
        cold = [r for r in rows if r["kind"] == "cold"]
        if not cold or any(r["prompt_n"] != 4096 or r["cache_n"] != 0 for r in [warm, *cold]):
            raise ValueError("missing or cached prefill")
        flags = [slow(r["prompt_ms"]) for r in cold]
        print(json.dumps(dict(cell=cell, warm_ms=warm["prompt_ms"], slow=slow(warm["prompt_ms"]),
                              cold_slow=flags, complete=len(cold) == 3 and len(rows) == 7)))


class CheckExpired(Exception):
    """Local check deadline, distinct from a network timeout."""


def diagnostic(probes, ids, *, deadline=False):
    if not deadline:
        return read_completion(probes, ids, time.monotonic())

    # Only the single-purpose --check-only subprocess owns this timer.
    # A socket inactivity timeout would be extended by every SSE ping.
    def expire(signum, frame):
        raise CheckExpired()

    if signal.getitimer(signal.ITIMER_REAL)[0]:
        raise RuntimeError("check timer already in use")
    previous = signal.signal(signal.SIGALRM, expire)
    start = time.monotonic()
    try:
        signal.setitimer(signal.ITIMER_REAL, CHECK_SECONDS)
        event, elapsed = read_completion(probes, ids, start)
        if elapsed > CHECK_SECONDS:
            raise CheckExpired()
        return event, elapsed
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def read_completion(probes, ids, start):
    with probes.post("/completion", prompt=ids, seed=100, n_predict=1,
                     cache_prompt=False, ignore_eos=True, stream=True,
                     return_progress=True, **probes.SAMPLER) as response:
        for line in response:
            if not line.startswith(b"data:") or line[5:].strip() == b"[DONE]":
                continue
            event = json.loads(line[5:])
            if "error" in event:
                raise ValueError("diagnostic server error")
            elapsed = time.monotonic() - start
            if "prompt_progress" in event:
                progress = event["prompt_progress"]
                probes.emit(label="progress", elapsed=elapsed,
                            **{k: progress[k] for k in ("processed", "total", "cache", "time_ms")})
            if event.get("stop"):
                return event, elapsed
    raise ValueError("missing final diagnostic event")


def probe(log, pid, port, check_only):
    sys.path.insert(0, str(TUNING))
    import tune
    from tune import probes

    argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode().rstrip("\0").split("\0")
    for key, value in (("--host", "127.0.0.1"), ("--port", str(port))):
        if argv.count(key) != 1 or argv[argv.index(key) + 1] != value:
            raise ValueError(f"unexpected {key}")
    probes.URL = f"http://127.0.0.1:{port}"
    tune.verify(log, pid, 2, 512, 65536, 0.0, "greedy")
    ids = tune.tokenize(Path("llama/src/llama-context.cpp").read_text())[:4096]
    expected = [json.loads(line)["input_sha256"] for line in
                (TUNING / "requests.jsonl").read_text().splitlines()[:2]]
    if hashlib.sha256(json.dumps(ids).encode()).hexdigest() != expected[0] or len(ids) != 4096:
        raise ValueError("input drift")
    try:
        event, elapsed = diagnostic(probes, ids, deadline=check_only)
    except CheckExpired:
        probes.emit(label="check-deadline", seed=100, input_sha256=expected[0],
                    limit_s=CHECK_SECONDS)
        return
    t = event["timings"]
    if (event.get("truncated") or not event.get("stop") or t["prompt_n"] != 4096
            or t["cache_n"] != 0 or t["predicted_n"] != 1):
        raise ValueError("invalid diagnostic completion")
    probes.emit(label="diagnostic", seed=100, input_sha256=expected[0], elapsed=elapsed,
                timings=t, settings=event["generation_settings"], slow=slow(t["prompt_ms"]))
    if check_only:
        return
    cold = tune.tokenize((probes.TOOLS / "probe_toolcalls.py").read_text() * 5)[:4096]
    if hashlib.sha256(json.dumps(cold).encode()).hexdigest() != expected[1] or len(cold) != 4096:
        raise ValueError("validation input drift")
    probes.completion(cold, 101, "cold", 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--replay", type=Path)
    group.add_argument("--server-log", type=Path)
    parser.add_argument("--pid", type=int)
    parser.add_argument("--check-only", action="store_true", help="direct coding server on 8081")
    args = parser.parse_args()
    if args.replay:
        replay(args.replay)
    elif not args.pid:
        parser.error("--server-log requires --pid")
    else:
        probe(args.server_log, args.pid, 8081 if args.check_only else 8080, args.check_only)
