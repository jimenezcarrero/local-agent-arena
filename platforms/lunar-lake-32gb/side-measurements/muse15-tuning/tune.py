"""One cell on an already verified server. Run from the private run root."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import statistics
import sys

BASE = Path(__file__).resolve().parents[1] / "muse15-screen"
sys.path.insert(0, str(BASE))
import probes


def verify(log, cap, ubatch, ctx):
    probes.verify_server(log, cap)
    text = log.read_text(errors="replace")
    # Require both target and assistant, not a match in just one context.
    for key, value in (("n_ctx", ctx), ("n_batch", 2048), ("n_ubatch", ubatch),
                       ("flash_attn", "enabled")):
        found = re.findall(rf"llama_context: {key}\s*=\s*(\S+)", text)
        if found != [str(value)] * 2:
            raise ValueError(f"{key}: {found}, expected {value} twice")
    if re.findall(r"offloaded (\d+/\d+) layers to GPU", text) != ["53/53", "6/6"]:
        raise ValueError("incomplete offload")
    if f"n_slots = 1, n_ctx_slot = {ctx}," not in text:
        raise ValueError("slot mismatch")
    probes.emit(ubatch=ubatch, ctx=ctx)


def deep(cap, depth):
    paths = ("common/arg.cpp", "tools/server/server-context.cpp", "common/speculative.cpp")
    corpus = "\n".join((Path("llama") / p).read_text() for p in paths)
    with probes.post("/tokenize", content=corpus, add_special=False) as response:
        ids = json.load(response)["tokens"]
    stride = 32768 + 128
    if len(ids) < 3 * stride:
        raise ValueError("short corpus")
    probes.emit(depth=depth, corpus_sha256=hashlib.sha256(corpus.encode()).hexdigest())
    probes.completion(ids[:256], 100, "warmup", cap)
    pairs = []
    for i, seed in enumerate((101, 102, 103)):
        prefix = ids[i * stride:i * stride + depth + 128]
        cold = probes.completion(prefix[:depth], seed, "cold", cap)
        follow = probes.completion(prefix, seed, "follow", cap)
        pairs.append(cold + follow)
    probes.emit(cap=cap, depth=depth, pair_seconds=pairs,
                median_seconds=statistics.median(pairs))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("speed", "tools", "load"))
    parser.add_argument("--cap", type=int, required=True, choices=(2, 4, 6, 8))
    parser.add_argument("--ubatch", type=int, required=True, choices=(512, 1024, 2048))
    parser.add_argument("--server-log", type=Path, required=True)
    parser.add_argument("--depth", type=int, choices=(4096, 16384, 32768), default=4096)
    args = parser.parse_args()
    if args.stage != "speed" and args.depth != 4096:
        parser.error("--depth only applies to speed")
    verify(args.server_log, args.cap, args.ubatch, 131072 if args.stage == "load" else 65536)
    if args.stage == "tools":
        return probes.tools(args.cap)
    if args.stage == "speed":
        if args.depth == 4096:
            probes.speed(args.cap)
        else:
            # The pinned 4K helper emits one derived replay field using 4096.
            # Correct only that field; leave raw timings and checks intact.
            emit = probes.emit

            def at_depth(**row):
                if "reused" in row:
                    row["reprocessed"] = max(0, args.depth - row["reused"])
                emit(**row)

            probes.emit = at_depth
            try:
                deep(args.cap, args.depth)
            finally:
                probes.emit = emit
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except probes.ArmFailure as exc:
        probes.emit(verdict=str(exc))
        sys.exit(1)
    except Exception as exc:
        probes.emit(verdict="infra-error", error=type(exc).__name__, detail=str(exc))
        sys.exit(2)
