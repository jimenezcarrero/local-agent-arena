#!/usr/bin/python3
"""Separate follow-up: change only the checkpoint cap for all six A4 131K cells."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess as sp
import time

import arena as a


def main():
    os.umask(0o077)
    lock = (a.DATA / "run.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    original = a.DATA / "plan.json"
    base = json.loads(original.read_text())
    a.ensure(a.verify() == base["files"], "original harness changed")
    a.ensure(base["sha256"] == {str(p): h for p, h in a.CHECKSUMS.items()}, "artifacts changed")
    a.DATA = a.ROOT / "cp4"
    a.ENV["BENCH_WORK"] = str(a.DATA)
    jobs = [dict(j, tag="cp4-" + j["tag"], label="cp4-" + j["label"]) for j in base["plan"] if j["step"] == "4b"]
    a.ensure(len(jobs) == 6 and all(j["ctx"] == 131072 for j in jobs), "unexpected A4 plan")
    flags = base["flags"] + ["--ctx-checkpoints", "4"]
    files = base["files"] | {str(Path(__file__).resolve()): a.digest(Path(__file__)), str(original): a.digest(original)}
    plan = dict(base, plan=jobs, flags=flags, files=files)
    pinned = a.DATA / "plan.json"
    (a.DATA / "slots").mkdir(parents=True, exist_ok=True)
    if pinned.exists():
        a.ensure(json.loads(pinned.read_text()) == plan, "changed follow-up")
    else:
        a.write(pinned, plan)
    stamps = {p: p.stat().st_mtime_ns for p in [*a.CHECKSUMS, *map(Path, files)]}
    ledger = a.DATA / "results.txt"
    ledger.touch(exist_ok=True)
    next_health = time.monotonic() + 3600
    for j in jobs:
        label = j["label"]
        run = a.DATA / "arena4" / label
        if not a.completed(ledger.read_text(), j, run):
            a.ensure(not run.exists(), f"inspect interrupted run: {label}")
            a.conditions()
            a.ensure(all(p.stat().st_mtime_ns == t for p, t in stamps.items()), "a pinned input changed")
            a.say(label, j["version"], j["seed"])
            cmd = [a.SUITE / "run_model.sh", j["tag"], "65536", "131072", a.SERVER,
                   "-m", a.TARGET, *flags, "--seed", str(j["seed"])]
            prev = a.sample(label)
            proc = sp.Popen(cmd, env=dict(a.ENV, BRIDGE_PI=j["version"], STEPS="4b"), start_new_session=True)
            next_health = a.monitor(proc, j, run, prev, next_health)
            a.sample(label)
            a.ensure(proc.returncode == 0 and a.completed(ledger.read_text(), j, run), f"review {label}")
        for log in run.glob("server*.log"):
            a.ensure(re.search(r"context checkpoints enabled, max = 4,", log.read_text()), "wrong cap")
    a.audit("oom_exposure.py", "oom.txt", "2026-12-21", a.DATA)
    a.audit("restart_causes.py", "restarts.txt", *sorted((a.DATA / "arena4").iterdir()))
    a.verify()
    a.write(a.DATA / "attempts.json", a.compare(a.DATA))


if __name__ == "__main__":
    main()
