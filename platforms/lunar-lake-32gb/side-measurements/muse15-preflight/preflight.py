"""One diagnostic request and one independent cold validation per fresh server."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
import time

TUNING = Path(__file__).resolve().parents[1] / "muse15-tuning"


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


def probe(log, pid):
    sys.path.insert(0, str(TUNING))
    import tune
    from tune import probes

    tune.verify(log, pid, 2, 512, 65536, 0.0, "greedy")
    ids = tune.tokenize(Path("llama/src/llama-context.cpp").read_text())[:4096]
    cold = tune.tokenize((probes.TOOLS / "probe_toolcalls.py").read_text() * 5)[:4096]
    expected = [json.loads(line)["input_sha256"] for line in
                (TUNING / "requests.jsonl").read_text().splitlines()[:2]]
    hashes = [hashlib.sha256(json.dumps(tokens).encode()).hexdigest() for tokens in (ids, cold)]
    if hashes != expected or len(ids) != 4096 or len(cold) != 4096:
        raise ValueError("input drift")
    start = time.monotonic()
    with probes.post("/completion", prompt=ids, seed=100, n_predict=1,
                     cache_prompt=False, ignore_eos=True, stream=False, **probes.SAMPLER) as response:
        event = json.load(response)
    elapsed = time.monotonic() - start
    t = event["timings"]
    if (event.get("truncated") or not event.get("stop") or t["prompt_n"] != 4096
            or t["cache_n"] != 0 or t["predicted_n"] != 1):
        raise ValueError("invalid diagnostic completion")
    probes.emit(label="diagnostic", seed=100, input_sha256=hashes[0], elapsed=elapsed,
                timings=t, settings=event["generation_settings"], slow=slow(t["prompt_ms"]))
    probes.completion(cold, 101, "cold", 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--replay", type=Path)
    group.add_argument("--server-log", type=Path)
    parser.add_argument("--pid", type=int)
    args = parser.parse_args()
    if args.replay:
        replay(args.replay)
    elif not args.pid:
        parser.error("--server-log requires --pid")
    else:
        probe(args.server_log, args.pid)
