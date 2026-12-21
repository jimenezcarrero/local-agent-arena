#!/usr/bin/python3
"""Paired Inkling checkpoint test on the upstream 131072 profile. Run from this directory."""
import contextlib
import datetime as dt
import fcntl
import io
import json
import os
from pathlib import Path
import re
import signal
import statistics
import subprocess as sp
import sys
import time

ROOT = Path(__file__).resolve().parent
if Path.cwd() != ROOT:
    raise SystemExit(f"Run from {ROOT}")
sys.path.insert(0, str(ROOT / "source/platforms/lunar-lake-32gb/side-measurements/inkling-pi"))
import arena as a

REV = "42dea427917a8ead2463fc608609fa17828ebe04"
CATALOG = "4325c699946ebf5d6ef7f839ba697bcecd3aca52"
# Replays use the published copy of the old plan. Only home paths differ
# from the private input used by the measured driver at fe81e83.
HISTORY = a.HERE / "evidence/plan.json"
DATA = a.DATA
a.ensure(a.digest(HISTORY) == "efa422d28a7fc9da71e667d000ebe891aeb78f63ab5756349271b45b8191b0bd",
         "published baseline plan changed")
OLD = json.loads(HISTORY.read_text())
CFG = dict(OLD["selection"]["cfg"], vision=True)
STOP_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


def stop(signum, frame):
    # A terminal and a forwarding launcher can both signal the driver. Let
    # the first signal unwind monitor() and container_env() without a second
    # one interrupting process-group termination or Podman cleanup.
    for sig in STOP_SIGNALS:
        signal.signal(sig, signal.SIG_IGN)
    a.terminate(signum, frame)


def plan():
    # Adjacent checkpoint pairs. Balance first position 3:3 and reverse the Pi
    # order at seed 102, as in the original comparison.
    jobs = []
    for i, base in enumerate(j for j in a.plan() if j["step"] == "4b"):
        for cap in ((8, 4) if i % 2 == 0 else (4, 8)):
            tag = f"up{cap}-{base['tag']}"
            jobs.append(dict(base, cfg=CFG, cap=cap, tag=tag, label=tag + "-a4-big"))
    a.ensure(len({(j["version"], j["seed"], j["cap"]) for j in jobs}) == 12, "invalid schedule")
    flags = a.flags(CFG)
    flags[flags.index("draft-dflash2")] = "draft-dflash2,ngram-mod"
    flags += "--spec-ngram-mod-n-min 24 --spec-ngram-mod-n-max 128 --cache-ram 0".split()
    return dict(revision=REV, catalog=CATALOG, suite_base=a.BASE, image=a.META["image"],
                recipe_sha256="608d6231d7b898dc10e356e5da863a46abf0c381ce11a2377ce72f2d722ed61c",
                flags=flags, plan=jobs, cap_arg="--ctx-checkpoints")


def verify():
    git = ["git", "-C", str(a.SOURCE)]
    a.ensure(sp.check_output([*git, "rev-parse", "HEAD"], text=True).strip() == REV, "wrong revision")
    a.ensure(not sp.check_output([*git, "status", "--porcelain"]), "checkout changed")
    a.ensure(a.META["image"] == OLD["image"], "unexpected image")
    a.ensure(sorted(a.CHECKSUMS.values()) == sorted(OLD["sha256"].values()), "inputs changed")
    a.ensure(json.loads(a.SELECTED.read_text()) == OLD["selection"], "baseline changed")
    a.ensure(sp.check_output(["podman", "network", "inspect", "omarchy-agent-local",
                             "--format", "{{.Internal}}"], text=True).strip() == "true", "network")
    a.ensure(sp.check_output(["journalctl", "--system", "-k", "-n", "1", "-q", "--no-pager"]), "kernel log")
    files = a.verify()
    for path in (Path(__file__).resolve(), ROOT / "ac.py", HISTORY):
        files[str(path)] = a.digest(path)
    return dict(plan(), files=files, sha256={str(k): v for k, v in a.CHECKSUMS.items()})


def run_cell(cmd, job, run, next_health):
    # The pinned arena driver appends to one telemetry file and skips an
    # existing slot capture. Use these paths only as scratch under run.lock.
    captures = {
        DATA / "telemetry.jsonl": run / "telemetry.jsonl",
        DATA / "slots" / (job["label"] + ".json"): run / "slot.json",
    }
    for path in captures:
        a.ensure(not path.exists(), f"archive orphaned capture before resuming: {path}")
    try:
        return a.run_cell(cmd, job, run, next_health)
    finally:
        # A first stop during normal cleanup must not split the two captures.
        # Restoring the mask delivers any pending stop before the next cell.
        previous = signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
        try:
            if run.is_dir():
                for path, dest in captures.items():
                    if path.exists():
                        a.ensure(not dest.exists(), f"capture already exists: {dest}")
                        path.rename(dest)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def check_cell(job, run):
    a.ensure(a.completed((DATA / "results.txt").read_text(), job, run), f"missing {job['label']}")
    for log in run.glob("server*.log"):
        text = log.read_text(errors="replace")
        for marker in (f"context checkpoints enabled, max = {job['cap']},", "prompt cache is disabled",
                       "adding speculative implementation 'ngram-mod'", "offloaded 6/6 layers to GPU",
                       "loaded multimodal model", "statistics    draft-dflash2:"):
            a.ensure(marker in text, f"{log}: missing {marker}")
        a.ensure(re.search(r"flash_attn\s+= enabled", text), "Flash Attention not enabled")
    a.ensure((run / "telemetry.jsonl").is_file(), f"missing telemetry: {run}")
    slot = json.loads((run / "slot.json").read_text())
    for key, value in dict(seed=job["seed"], n_ctx=131072, temperature=1, top_k=0, top_p=1,
                           min_p=0, repeat_penalty=1, speculative=True, n_predict=8192).items():
        a.ensure(slot[key] == value, f"wrong initial {key} in {run.name}")


def summarize():
    # compare() prints a grouped view by Pi only. Use its individual audited
    # attempts, then group by cap as well; never pool the two configurations.
    with contextlib.redirect_stdout(io.StringIO()):
        rows = a.compare(DATA)
    for r in rows:
        run = DATA / "arena4" / r["label"]
        log = "\n".join(p.read_text(errors="replace") for p in run.glob("server*.log"))
        timings = re.findall(r"\|\s+eval time =\s*([\d.]+) ms /\s*(\d+) tokens", log)
        subset = [json.loads(s) for s in (run / "telemetry.jsonl").read_text().splitlines()]
        a.ensure(all(s["label"] == r["label"] for s in subset), f"wrong telemetry label: {run}")
        a.ensure(any(s.get("drm-resident-gtt") for s in subset), f"missing GPU telemetry: {run}")
        lengths = [json.loads(l).get("message", {}).get("stopReason")
                   for p in run.glob("pisessions/*.jsonl") for l in p.read_text().splitlines()]
        r.update(eval_ms=sum(float(ms) for ms, n in timings),
                 generated=sum(int(n)-1 for ms, n in timings), length_stops=lengths.count("length"),
                 restores=log.count("restored context checkpoint ("),
                 full_reprocess=log.count("forcing full prompt re-processing"),
                 peak_checkpoints=max(map(int, re.findall(r"created context checkpoint (\d+) of", log)), default=0),
                 samples=len(subset), on_ac=all(s["ac"] for s in subset),
                 peak_temp_C=max(s["package_mC"] for s in subset)/1000,
                 throttle_delta=subset[-1]["throttles"]-subset[0]["throttles"],
                 min_avail_GiB=min(s["MemAvailable"] for s in subset)/2**20,
                 peak_full_psi=max(float(s["psi"][1].split()[1].split("=")[1]) for s in subset))
        for key in ("VmRSS", "VmSwap", "drm-resident-gtt"):
            r[key+"_GiB"] = max(s[key] for s in subset if key in s)/2**20
    a.write(DATA / "attempts.json", rows)
    groups = []
    for cap in (4, 8):
        for pi in [*a.PIS, "both"]:
            group = [r for r in rows if r["cap"] == cap and pi in (r["version"], "both")]
            if not group:
                continue
            clean = [r for r in group if r["status"] == "uninterrupted" and r["score"] != "VOID"]
            timed = [r for r in clean if r["timed"] == r["requests"] and r["eval_ms"] > 0]
            stat = dict(cap=cap, pi=pi, attempts=len(group), clean=len(clean),
                        passes=sum(r["score"] == "PASS" for r in clean), timed=len(timed),
                        swaps=sum(r["VmSwap_GiB"] > 0 for r in group),
                        min_avail_GiB=min(r["min_avail_GiB"] for r in group))
            for k in ("VmRSS_GiB", "VmSwap_GiB", "drm-resident-gtt_GiB", "peak_full_psi", "peak_temp_C"):
                stat[k] = max(r[k] for r in group)
            if clean:
                stat["median_s"] = statistics.median(r["seconds"] for r in clean)
            if timed:
                stat["decode_tps"] = sum(r["generated"] for r in timed)*1000 / sum(r["eval_ms"] for r in timed)
            groups.append(stat)
    a.write(DATA / "groups.json", groups)
    return rows


def run():
    a.conditions()
    a.ensure(a.headroom() >= 22, "need 22 GiB available for the daily profile")
    pinned = DATA / "plan.json"
    meta = verify()
    if pinned.exists():
        prior = json.loads(pinned.read_text())
        meta["since"] = prior["since"]
        a.ensure(meta == prior, "plan changed")
    else:
        meta["since"] = dt.date.today().isoformat()
        a.write(pinned, meta)
    stamps = {p: p.stat().st_mtime_ns for p in [*a.CHECKSUMS, *map(Path, meta["files"]), pinned]}
    ledger = DATA / "results.txt"
    ledger.touch(exist_ok=True)
    next_health = time.monotonic() + 3600
    with (DATA / "suite-vmstat.log").open("a") as out:
        sampler = sp.Popen([a.SUITE / "tools/vmstat_sampler.sh"], stdout=out, env=a.ENV)
        try:
            for i, job in enumerate(meta["plan"], 1):
                label = job["label"]
                cell = DATA / "arena4" / label
                if not a.completed(ledger.read_text(), job, cell):
                    a.ensure(not cell.exists(), f"inspect interrupted run {label}")
                    a.conditions()
                    a.ensure(a.headroom() >= 22, "low headroom")
                    a.ensure(all(p.stat().st_mtime_ns == v for p, v in stamps.items()), "input changed")
                    a.say(f"[{i}/12]", label, job["version"], job["seed"], "cap", job["cap"])
                    cmd = [a.SUITE / "run_model.sh", job["tag"], "65536", "131072", a.SERVER,
                           "-m", a.TARGET, *meta["flags"], meta["cap_arg"], str(job["cap"]),
                           "--seed", str(job["seed"])]
                    rc, next_health = run_cell(cmd, job, cell, next_health)
                    a.ensure(rc == 0, f"runner exited {rc}")
                check_cell(job, cell)
                if i % 2 == 0:
                    oom = a.audit("oom_exposure.py", "oom.txt", meta["since"], DATA)
                    restart = a.audit("restart_causes.py", "restarts.txt", *sorted((DATA/"arena4").iterdir()))
                    rows = summarize()
                    a.ensure(not (oom or restart) and all(r["status"] == "uninterrupted" and
                             r["score"] != "VOID" for r in rows), "review interruptions and guards")
                    a.say("Audited", len(rows), "cells")
        finally:
            sampler.terminate()
            sampler.wait(timeout=10)
    a.ensure(len(rows) == 12, "incomplete ledger")
    a.ensure(verify() == {k:v for k,v in meta.items() if k != "since"}, "changed inputs")
    a.say("Twelve cells complete. Review data/attempts.json and data/groups.json.")


if __name__ == "__main__":
    os.umask(0o077)
    for sig in STOP_SIGNALS:
        signal.signal(sig, stop)
    lock = (DATA / "run.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if sys.argv[1:] == ["--check"]:
        print(json.dumps(verify(), indent=2))
    elif not sys.argv[1:]:
        run()
    else:
        raise SystemExit("usage: ab.py [--check]")
