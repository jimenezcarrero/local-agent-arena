"""Screen one setting at a time; constrain selection before running any arenas."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import statistics
import subprocess as sp
import sys
import threading
import time
import urllib.request

from config import (TUNE, SUITE, HERE, NAME, META, ROOT, VERSION, URL, bridge,
                    command, headroom, now, verify_weights, write, available)
from run import ensure, say

sys.path.insert(0, str(SUITE / "tools"))
import probe_toolcalls as probe

BASE = dict(ub=1024, draft=2, vision=False, kv="f16")
SEEDS = (101, 102, 103)


def request(endpoint, body=None, stream=False):
    q = urllib.request.Request(URL + endpoint, None if body is None else json.dumps(body).encode(),
                               {"Content-Type": "application/json"})
    t0 = time.monotonic()
    with urllib.request.urlopen(q, timeout=360) as r:
        if not stream:
            return json.load(r)
        first = None
        out = hashlib.sha256()
        for line in r:
            if not line.startswith(b"data:") or b"[DONE]" in line:
                continue
            x = json.loads(line[5:])
            if x.get("content"):
                first = first or time.monotonic() - t0
                out.update(x["content"].encode())
            if x.get("stop"):
                return dict(ttft=first, elapsed=time.monotonic()-t0, sha256=out.hexdigest(),
                            truncated=x.get("truncated"), timings=x["timings"],
                            settings=x.get("generation_settings"))
    raise RuntimeError("no final timing")


def complete(folder, label, tokens, seed, n=128, cache=False):
    ensure(int(bridge.AC.read_text()) == 1, "AC lost")
    ensure(available()["MemAvailable"] > 850000, "low available memory")
    result = request("/completion", dict(prompt=tokens, seed=seed, n_predict=n,
                     stream=True, ignore_eos=True, cache_prompt=cache), True)
    result.update(label=label, seed=seed, input=len(tokens), predict=n, cache_prompt=cache, at=now())
    with (folder / "requests.jsonl").open("a") as out:
        print(json.dumps(result), file=out)
    t = result["timings"]
    say(folder.name, label, seed, "prefill", t["prompt_n"], "cached", t.get("cache_n"),
        "decode", round(t["predicted_per_second"], 2), "t/s")
    ensure(not result["truncated"] and t["predicted_n"] == n, "short output")
    if not cache:
        ensure(t["prompt_n"] == len(tokens), "unexpected cache hit")
    return result


def sample(stop, path):
    with path.open("w") as out:
        while not stop.is_set():
            rec = available()
            rec.update(at=now(), ac=int(bridge.AC.read_text()), package_mC=int(bridge.TEMP.read_text()),
                       throttles=int(bridge.THROTTLES.read_text()))
            for pid in sp.run(["pgrep", "-x", "llama-server"], capture_output=True, text=True).stdout.split():
                proc = Path("/proc", pid)
                try:
                    rec["pid"] = pid
                    for key, v in re.findall(r"^(VmRSS|VmSwap):\s+(\d+)", (proc / "status").read_text(), re.M):
                        rec[key] = int(v)
                    for fd in (proc / "fdinfo").iterdir():
                        for k, v in re.findall(r"^(drm-resident-gtt|drm-cycles-ccs):\s+(\d+)", fd.read_text(), re.M):
                            rec[k] = rec.get(k, 0) + int(v)
                except OSError:
                    pass
            print(json.dumps(rec), file=out, flush=True)
            stop.wait(2)


def validate(text, cfg, ctx):
    markers = ["offloaded 49/49 layers to GPU", "Vulkan0 KV buffer size", f"n_ctx_slot = {ctx},",
               f"K ({cfg['kv']})", f"V ({cfg['kv']})"]
    if cfg["draft"]:
        markers += [f"n_max={cfg['draft']},", "DFlash target features via device buffer"]
    for marker in markers:
        ensure(marker in text, "missing " + marker)
    ensure(bool("adding speculative implementation 'draft-dflash2'" in text) == bool(cfg["draft"]),
           "wrong speculative mode")
    ensure(re.search(rf"n_ubatch\s+= {cfg['ub']}\b", text), "wrong ubatch")


def tools(folder, seeds):
    successes = 0
    with (folder / "tools.jsonl").open("w") as out:
        for seed in seeds:
            reply, issues = probe.stream_call(URL, dict(messages=probe.PROBE, tools=probe.TOOLS,
                                              max_tokens=400, seed=seed), timeout=120)
            verdict = "stream-defect" if issues else probe.classify(reply)
            print(json.dumps(dict(seed=seed, verdict=verdict, issues=issues, response=reply)), file=out)
            successes += verdict == "pass"
    return successes


def measure(folder, cfg, ctx, deep, qualification):
    for _ in range(120):
        if proc.poll() is not None:
            raise RuntimeError("load failed; see server.log")
        try:
            if request("/health").get("status") == "ok":
                break
        except (OSError, ValueError):
            pass
        time.sleep(1)
    else:
        raise RuntimeError("load timeout")
    props = request("/props")
    gen = props["default_generation_settings"]
    p = gen["params"]
    write(folder / "props.json", dict(build=props["build_info"], settings=gen, slots=props["total_slots"],
          template_sha256=hashlib.sha256(props["chat_template"].encode()).hexdigest()))
    ensure(gen["n_ctx"] == ctx and props["total_slots"] == 1, "wrong window")
    ensure([p[k] for k in ("top_k", "top_p", "min_p", "temperature")] == [0, 1, 0, 1], "wrong sampler")
    validate((folder / "server.log").read_text(errors="replace"), cfg, ctx)
    idsfile = TUNE / "ids.json"
    if not idsfile.exists():
        corpus = "\n".join(f.read_text() for f in sorted((SUITE/"fixtures/arena4").rglob("*")) if f.is_file())
        ids = request("/tokenize", dict(content=corpus, add_special=True))["tokens"][:16384]
        ensure(len(ids) == 16384, "insufficient fixture")
        write(idsfile, ids)
    ids = json.loads(idsfile.read_text())
    complete(folder, "warmup", ids[:512], 99, 32)
    times, rates, accepted, drafted = [], [], 0, 0
    for seed in SEEDS:
        cold = complete(folder, "cold", ids[:4096], seed)
        follow = complete(folder, "follow", ids[:4608], seed, cache=True)
        times.append(cold["elapsed"] + follow["elapsed"])
        for row in (cold, follow):
            t = row["timings"]
            rates.append(t["predicted_per_second"])
            accepted += t.get("draft_n_accepted", 0)
            drafted += t.get("draft_n", 0)
    ensure(bool(drafted) == bool(cfg["draft"]), "draft counters disagree")
    long = complete(folder, "long", ids, 104)["elapsed"] if deep else None
    n = 10 if qualification else 3
    passes = tools(folder, range(201, 201+n))
    return dict(name=folder.name, cfg=cfg, ctx=ctx, median_pair_s=statistics.median(times),
                median_decode=statistics.median(rates), long_s=long, accepted=accepted,
                drafted=drafted, tool_pass=passes, tool_n=n)


def test(name, cfg, ctx=65536, deep=False, qualification=False):
    global proc
    folder = TUNE / "arena-screen" / name
    folder.mkdir(parents=True, exist_ok=True)
    output = folder / "result.json"
    cmd = command(cfg, ctx, 701)
    if output.exists():
        saved = json.loads(output.read_text())
        ensure(saved["cmd"] == cmd, "different command on resume")
        return saved
    bridge.conditions()
    ensure(headroom() >= 20, "less than 20 GiB effective headroom")
    say("TEST", name, cfg, ctx)
    (folder / "env.txt").write_text(f"date: {now()}\nboot_id: {Path('/proc/sys/kernel/random/boot_id').read_text()}"
                                   f"cmd: {' '.join(cmd)}\n")
    stop = threading.Event()
    worker = threading.Thread(target=sample, args=(stop, folder / "memory.jsonl"), daemon=True)
    worker.start()
    try:
        with (folder / "server.log").open("x") as log:
            proc = sp.Popen(cmd, stdout=log, stderr=sp.STDOUT)
            try:
                result = measure(folder, cfg, ctx, deep, qualification)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=45)
                except sp.TimeoutExpired:
                    sp.run(["podman", "stop", "-t", "5", NAME], timeout=30)
                    proc.wait(timeout=30)
    except (RuntimeError, ValueError, OSError, KeyError) as e:
        result = dict(name=name, cfg=cfg, ctx=ctx, error=str(e))
    finally:
        stop.set()
        worker.join(timeout=5)
    rows = [json.loads(l) for l in (folder / "memory.jsonl").read_text().splitlines()]
    result.update(min_available_gib=min(r["MemAvailable"] for r in rows)/1048576,
                  peak_gtt_gib=max(r.get("drm-resident-gtt", 0) for r in rows)/1048576,
                  peak_swap_kib=max(r.get("VmSwap", 0) for r in rows))
    say("RESULT", result)
    write(output, dict(result, cmd=cmd))
    return result


def eligible(r):
    return ("error" not in r and r["tool_pass"] >= .8*r["tool_n"] and
            not r["peak_swap_kib"] and r["min_available_gib"] >= 1.5)


def choose():
    # Rank by the median time of a 4096/128 cold + 4608/128 follow-up pair.
    # Draft selection includes one 16K/128 traversal as a long-context check.
    lengths = [test(f"d{n}", dict(BASE, draft=n), deep=True) for n in (2, 0, 4, 1)]
    best = min(filter(eligible, lengths), key=lambda r: r["median_pair_s"] + r["long_s"]/3)
    kv = [best] + [test(k, dict(best["cfg"], kv=k)) for k in ("q8_0", "q4_0")]
    # Q4 is exploratory. Prefer Q8 over F16 within a 5% time margin for extra memory.
    best = min(filter(eligible, kv[:2]), key=lambda r: r["median_pair_s"] *
               (1.05 if r["cfg"]["kv"] == "f16" else 1))
    batches = [best] + [test(f"ub{n}", dict(best["cfg"], ub=n)) for n in (128, 256, 512)]
    winner = min(filter(eligible, batches), key=lambda r: r["median_pair_s"])
    test("projector", dict(winner["cfg"], vision=True))
    candidates = [winner["cfg"], dict(winner["cfg"], kv="q8_0"), BASE, dict(BASE, draft=0, kv="q8_0")]
    for i, cfg in enumerate(candidates):
        if cfg in candidates[:i]:
            continue
        big = test(f"final{i}-131k", cfg, 131072, deep=True, qualification=True)
        if not eligible(big):
            continue
        small = test(f"final{i}-32k", cfg, 32768, deep=True)
        mid = test(f"final{i}-65k", cfg, 65536, deep=True, qualification=True)
        if eligible(small) and eligible(mid):
            return dict(cfg=cfg, tests=[small["name"], mid["name"], big["name"]])
    raise RuntimeError("no qualified configuration")


if __name__ == "__main__":
    os.umask(0o077)
    lock = (TUNE / "lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    ensure(sp.check_output(["git", "-C", ROOT/"source", "rev-parse", "HEAD"], text=True).strip() == VERSION,
           "wrong suite source")
    verify_weights()
    write(TUNE / "provenance.json", {k: META[k] for k in ("image", "recipe", "files", "runtime_id")})
    for name in ("config.py", "server.sh", "tune.py"):
        path = TUNE / name
        if path.exists():
            ensure(path.read_bytes() == (HERE/name).read_bytes(), "changed tuner")
        else:
            path.write_bytes((HERE/name).read_bytes())
    chosen = choose()
    with (TUNE / "oom.txt").open("w") as out:
        sp.run([SUITE/"tools/oom_exposure.py", "2026-12-21", TUNE], stdout=out, check=True)
    audit = (TUNE / "oom.txt").read_text()
    for name in chosen["tests"]:
        ensure(re.search(rf"^{name}\s+oom_kills=0\s", audit, re.M), "unverified final config")
    write(TUNE / "selected.json", chosen)
    say("SELECTED", chosen)
