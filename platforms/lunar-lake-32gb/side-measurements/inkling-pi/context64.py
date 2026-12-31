#!/usr/bin/python3
"""Arena 4 at 65536 with the server settings Omarchy merged for a 32 GB Arc 140V.

Six sessions: both Pi versions, seeds 101-103, in the order of the earlier 131072 runs.
`context64.py check` starts nothing. `context64.py run <commit>` runs that exact commit.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess as sp
import sys
import threading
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
MARKERS = ["speculative implementation 'ngram-mod'", "context checkpoints enabled, max = 8,",
           "loaded multimodal model, '/models/mmproj-Inkling-2-Mini-BF16.gguf'"]
# KiB of MemAvailable. Below FLOOR stops at once, below LOW after ten seconds.
FLOOR, LOW = 1024 * 1024, 2 * 1024 * 1024
CONTAINER = []


def flags(cfg):
    out = a.flags(cfg)
    out[out.index("--spec-type") + 1] = "draft-dflash2,ngram-mod"
    return out + MERGED


def jobs(cfg):
    return [dict(j, cfg=cfg, ctx=CTX, tag="c64-" + j["tag"], label="c64-" + j["label"])
            for j in a.plan() if j["step"] == "4b"]


def available():
    text = Path("/proc/meminfo").read_text()
    return int(text.split("MemAvailable:")[1].split()[0])


@contextmanager
def named_container(env, make=a.container_env):
    """Remember the unique name of this run's container for the memory stop."""
    with make(env) as out:
        CONTAINER[:] = [out["INKLING_CONTAINER"]]
        try:
            yield out
        finally:
            CONTAINER.clear()


def servers(names):
    """Servers directly under the conmon of these containers, without starting a process."""
    for proc in Path("/proc").glob("[0-9]*"):
        try:
            if names and (proc / "comm").read_text().strip() == "llama-server":
                parent = (proc / "stat").read_text().rsplit(")", 1)[1].split()[1]
                if names[0].encode() in Path("/proc", parent, "cmdline").read_bytes().split(b"\0"):
                    yield int(proc.name)
        except OSError:
            pass


def stop_run(kib):
    a.say(f"MEMORY STOP: {kib // 1024} MiB available")
    for pid in servers(list(CONTAINER)):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def watch(read=available, stop=stop_run, sleep=time.sleep):
    """Every second, apart from the harness's own slower samples."""
    since = 0
    while True:
        kib = read()
        since = since + 1 if kib < LOW else 0
        if kib < FLOOR or since >= 10:
            return stop(kib)
        sleep(1)


def guard(run=watch):
    """However the watch ends, even by an error, the driver ends too and cleans up."""
    try:
        run()
    finally:
        os.kill(os.getpid(), signal.SIGTERM)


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
    cfg = dict(json.loads(a.SELECTED.read_text())["cfg"], vision=True)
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
    a.container_env = named_container
    settle()  # Swift's memory comes back first; only then watch for low memory
    threading.Thread(target=guard, daemon=True).start()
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
        a.say(ledger.read_text().splitlines()[-2])
    a.audit("oom_exposure.py", "oom.txt", time.strftime("%Y-%m-%d", time.localtime(time.time() - 86400)), a.DATA)
    a.audit("restart_causes.py", "restarts.txt", *sorted((a.DATA / "arena4").iterdir()))
    a.verify()
    a.write(a.DATA / "attempts.json", a.compare(a.DATA))


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, a.terminate)
    main()
