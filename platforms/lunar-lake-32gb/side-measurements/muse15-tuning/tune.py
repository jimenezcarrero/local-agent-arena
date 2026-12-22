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


def verify(log, pid, cap, ubatch, ctx, p_min, sampling):
    argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode().rstrip("\0").split("\0")
    for flag, value in (("--spec-draft-sampling", sampling), ("--spec-draft-p-min", str(p_min)),
                        ("--spec-draft-n-max", str(cap)), ("--spec-type", "draft-dflash2")):
        if argv.count(flag) != 1 or argv[argv.index(flag) + 1] != value:
            raise ValueError(f"unexpected {flag}")
    probes.verify_server(log, cap)
    text = log.read_text(errors="replace")
    settings = re.findall(r"common_speculative_impl_draft_dflash: - n_max=(\d+), "
                          r"n_min=(\d+), p_min=([\d.]+)", text)
    if settings != [(str(cap), "0", f"{p_min:.2f}")]:
        raise ValueError(f"unexpected draft configuration: {settings}")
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
    probes.emit(ubatch=ubatch, ctx=ctx, p_min=p_min, sampling_argv=sampling)


def tokenize(corpus):
    with probes.post("/tokenize", content=corpus, add_special=False) as response:
        return json.load(response)["tokens"]


def speed(cap, depth):
    if depth == 4096:
        corpus = (probes.TOOLS / "probe_toolcalls.py").read_text() * 5
        stride = 4224
    else:
        paths = ("common/arg.cpp", "tools/server/server-context.cpp", "common/speculative.cpp")
        corpus = "\n".join((Path("llama") / p).read_text() for p in paths)
        stride = 32768 + 128
    ids = tokenize(corpus)
    warm = tokenize(Path("llama/src/llama-context.cpp").read_text())[:4096]
    if len(warm) != 4096:
        raise ValueError("short warm-up")
    if len(ids) < 3 * stride:
        raise ValueError("short corpus")
    probes.emit(depth=depth, corpus_sha256=hashlib.sha256(corpus.encode()).hexdigest())
    probes.completion(warm, 100, "warmup", cap)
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
    parser.add_argument("--pid", type=int, required=True)
    parser.add_argument("--p-min", type=float, required=True, choices=(0.0, 0.5, 0.7))
    parser.add_argument("--sampling", required=True, choices=("greedy", "probabilistic"))
    parser.add_argument("--depth", type=int, choices=(4096, 16384, 32768), default=4096)
    args = parser.parse_args()
    if args.stage != "speed" and args.depth != 4096:
        parser.error("--depth only applies to speed")
    if args.p_min and (args.cap != 8 or args.sampling != "greedy"):
        parser.error("confidence cutoff requires greedy cap 8")
    if args.sampling == "probabilistic" and args.cap != 8:
        parser.error("probabilistic arm requires cap 8")
    verify(args.server_log, args.pid, args.cap, args.ubatch,
           131072 if args.stage == "load" else 65536, args.p_min, args.sampling)
    if args.stage == "tools":
        return probes.tools(args.cap)
    if args.stage == "speed":
        emit = probes.emit
        timings = []

        def at_depth(**row):
            if "reused" in row:
                row["reprocessed"] = max(0, args.depth - row["reused"])
            if row.get("label") in ("cold", "follow"):
                timings.append(row)
            if "pair_seconds" in row:
                if [r["label"] for r in timings] != ["cold", "follow"] * 3:
                    raise ValueError("incomplete pairs")
                row["decode_ms"] = [sum(r["timings"]["predicted_ms"] for r in timings[i:i+2])
                                    for i in (0, 2, 4)]
                row["cold_ms"] = [r["timings"]["prompt_ms"] for r in timings[::2]]
                row["follow_seconds"] = [r["elapsed"] for r in timings[1::2]]
            emit(**row)

        probes.emit = at_depth
        try:
            speed(args.cap, args.depth)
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
