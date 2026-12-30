#!/usr/bin/python3
"""Arena 4 at 65536 with the server settings Omarchy merged for a 32 GB Arc 140V.

Six sessions: both Pi versions, seeds 101-103, in the order of the earlier 131072 runs.
`context64.py check` starts nothing. `context64.py run <commit>` runs that exact commit.
"""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import time

import config

# The installed Pi has moved on; use the kept 1.10.0, pinned by the same hash.
OLD = config.bridge.PIS["1.10.0"]
NEW = config.ROOT / "pi-1.10.0/pi"
config.bridge.CHECKSUMS[NEW] = config.bridge.CHECKSUMS.pop(OLD)
config.bridge.PIS["1.10.0"] = NEW

import arena as a  # noqa: E402

CTX = 65536
# omacom/omarchy-local-ai#222 as merged: vision loaded, no cache of other
# conversations, eight checkpoints, drafts also from the conversation.
MERGED = ["--cache-ram", "0", "--ctx-checkpoints", "8",
          "--spec-ngram-mod-n-min", "24", "--spec-ngram-mod-n-max", "128"]
MARKERS = ["context checkpoints enabled, max = 8,", "loaded multimodal model, '/models/mmproj-Inkling-2-Mini-BF16.gguf'"]
LOW = 1024 * 1024  # KiB of MemAvailable; two samples in a row below it stop the run


def flags(cfg):
    out = a.flags(dict(cfg, vision=True))
    out[out.index("--spec-type") + 1] = "draft-dflash2,ngram-mod"
    return out + MERGED


def jobs(cfg):
    return [dict(j, cfg=cfg, ctx=CTX, tag="c64-" + j["tag"], label="c64-" + j["label"])
            for j in a.plan() if j["step"] == "4b"]


def memory_stop(sample):
    low = 0

    def checked(label):
        nonlocal low
        rec = sample(label)
        low = low + 1 if rec["MemAvailable"] < LOW else 0
        a.ensure(low < 2, "less than 1 GiB available twice in a row; stopping")
        return rec
    return checked


def settle(seconds=90):
    """Memory of a server that just stopped takes a moment to come back."""
    end = time.monotonic() + seconds
    while True:
        try:
            return a.conditions()
        except RuntimeError:
            if time.monotonic() > end:
                raise
            time.sleep(5)


def main():
    mode = sys.argv[1]
    a.ensure(mode in ("check", "run"), "check or run")
    os.umask(0o077)
    cfg = json.loads(a.SELECTED.read_text())["cfg"]
    todo = jobs(cfg)
    a.ensure(len(todo) == 6, "expected six sessions")
    here = Path(__file__).resolve()
    files = a.verify() | {str(here): a.digest(here)}
    head = sp.check_output(["git", "-C", a.SOURCE, "rev-parse", "HEAD"], text=True).strip()
    if mode == "check":
        print(json.dumps(dict(commit=head, flags=flags(cfg), sessions=[j["label"] for j in todo]), indent=1))
        return
    a.ensure(sys.argv[2] == head, "not the approved commit")
    a.ensure(not sp.check_output(["git", "-C", a.SOURCE, "status", "--porcelain"]), "uncommitted changes")
    lock = (a.DATA / "run.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    pinned = a.DATA / "plan.json"
    a.ensure(not pinned.exists(), "already started once; inspect it")
    (a.DATA / "slots").mkdir()
    a.write(pinned, dict(commit=head, flags=flags(cfg), files=files, image=a.META["image"], plan=todo,
                         sha256={str(p): h for p, h in a.CHECKSUMS.items()}))
    ledger = a.DATA / "results.txt"
    ledger.touch()
    a.sample = memory_stop(a.sample)
    next_health = time.monotonic() + 3600
    for n, j in enumerate(todo, 1):
        run = a.DATA / "arena4" / j["label"]
        settle()
        a.say(f"[{n}/6]", j["label"], "Pi", j["version"], "seed", j["seed"])
        cmd = [a.SUITE / "run_model.sh", j["tag"], str(CTX), str(CTX), a.SERVER,
               "-m", a.TARGET, *flags(cfg), "--seed", str(j["seed"])]
        rc, next_health = a.run_cell(cmd, j, run, next_health)
        a.ensure(rc == 0 and a.completed(ledger.read_text(), j, run), f"review {j['label']}")
        for log in run.glob("server*.log"):
            text = log.read_text(errors="replace")
            for marker in MARKERS:
                a.ensure(marker in text, "missing " + marker)
            if "speculative implementation 'ngram-mod'" not in text:
                a.say("CHECK: no ngram-mod line in", log)
        a.say(ledger.read_text().splitlines()[-2])
    a.audit("oom_exposure.py", "oom.txt", time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)), a.DATA)
    a.audit("restart_causes.py", "restarts.txt", *sorted((a.DATA / "arena4").iterdir()))
    a.verify()
    a.write(a.DATA / "attempts.json", a.compare(a.DATA))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, a.terminate)
    main()
