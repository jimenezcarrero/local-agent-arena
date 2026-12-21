#!/usr/bin/python3
"""Inkling / Pi paired arenas, using the qualification result from tune.py."""
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess as sp
import time
import urllib.request
from compare import compare
from config import (SERVER, TARGET, FILES, META, VERSION, TUNE, container_env, server_process, terminate,
                    headroom, flags, command, write, bridge)
from tune import validate

ROOT = Path.cwd()
SOURCE = ROOT / "source"
SUITE = SOURCE / "suite"
DATA = ROOT / "data"
HERE = Path(__file__).resolve().parent
PIS = bridge.PIS
BASE = VERSION
CHECKSUMS = {p: d for p, d in bridge.CHECKSUMS.items() if p != bridge.MODEL} | FILES
SELECTED = TUNE / "selected.json"
ENV = dict(os.environ, PATH=f"{ROOT}/bin:/usr/bin", BENCH_WORK=str(DATA), BRIDGE_ROOT=str(ROOT),
           BENCH_PORT="8080", PI_PROVIDER="bench", BENCH_FORCE="0", PYTHONDONTWRITEBYTECODE="1")
AC = Path("/sys/class/power_supply/AC/online")
TEMP = next(p / "temp" for p in Path("/sys/class/thermal").glob("thermal_zone*")
            if (p / "type").read_text().strip() == "x86_pkg_temp")
THROTTLES = Path("/sys/devices/system/cpu/cpu0/thermal_throttle/package_throttle_count")


def plan():
    # Adjacent A/B pairs, reversing the leader each pair, including across windows.
    for i, (step, suffix, ctx) in enumerate([("1", "a1", 65536), ("2", "a2", 65536),
                                           ("3", "a3", 65536), ("4s", "a4-32k", 32768),
                                           ("4b", "a4-big", 131072)]):
        for r in range(1, 4):
            versions = list(PIS)
            if (i + r) % 2 == 0:
                versions.reverse()
            for version in versions:
                tag = f"ink-p{version.replace('.', '')}-r{r}"
                yield dict(step=step, ctx=ctx, version=version, seed=100 + r, tag=tag,
                           label=f"{tag}-{suffix}", arena="arena" + step[0])


def say(*args):
    print(dt.datetime.now().astimezone().isoformat(timespec="seconds"), *args, flush=True)


def ensure(ok, text):
    if not ok:
        raise RuntimeError(text)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verify():
    git = ["git", "-C", str(SOURCE)]
    diff = sp.run([*git, "diff", "--quiet", BASE, "HEAD", "--", "suite"])
    ensure(diff.returncode != 1, f"suite/ differs from pinned revision {BASE}")
    ensure(diff.returncode == 0, f"cannot verify suite/ against {BASE} (git exit {diff.returncode})")
    ensure(not sp.check_output([*git, "status", "--porcelain", "--", "suite"]), "suite changed")
    ensure(META["image"] in SERVER.read_text(), "container image mismatch")
    sp.run(["podman", "image", "exists", META["image"]], check=True)
    for path, target in CHECKSUMS.items():
        ensure(digest(path) == target, f"hash mismatch: {path}")
    for program in ("pi", "python3"):
        ensure((ROOT / "bin" / program).resolve() == HERE / "in-cell.sh", f"missing {program} shim")
    ensure((ROOT / "bin/sudo").resolve() == Path("/usr/bin/false"), "sudo shim missing")
    ensure((ROOT / ".venv/bin/python3").is_file(), "pytest venv missing")
    for name in ("config.py", "server.sh", "tune.py"):
        ensure(digest(TUNE / name) == digest(HERE / name), "different screen and arena code")
    return {str(p): digest(p) for p in (HERE / "in-cell.sh", HERE / "arena.py", HERE / "config.py", HERE / "compare.py",
            HERE / "tune.py", SERVER, SELECTED, Path(bridge.__file__), *sorted(SUITE.glob("*.sh")))}


def conditions():
    ensure(int(AC.read_text()) == 1, "AC power required")
    ensure(sp.check_output(["powerprofilesctl", "get"], text=True).strip() == "performance", "power profile changed")
    ensure(not sp.check_output(["ss", "-Hltn", "sport = :8080 or sport = :11435"]), "server port in use")
    ensure(shutil.disk_usage(ROOT).free > 10 * 2**30, "low disk space")
    ensure(headroom() >= 20, "less than 20 GiB effective headroom")


def sample(label):
    rec = dict(at=dt.datetime.now().astimezone().isoformat(timespec="seconds"), label=label,
               ac=int(AC.read_text()), package_mC=int(TEMP.read_text()), throttles=int(THROTTLES.read_text()),
               psi=Path("/proc/pressure/memory").read_text().splitlines())
    for name in ("meminfo", "vmstat"):
        for line in Path("/proc", name).read_text().splitlines():
            k, val, *_ = line.split()
            if k.rstrip(":") in ("MemAvailable", "SwapFree", "GPUActive", "pswpin", "pswpout", "pgmajfault"):
                rec[k.rstrip(":")] = int(val)
    for pid in sp.run(["pgrep", "-x", "llama-server"], text=True, capture_output=True).stdout.split():
        proc = Path("/proc", pid)
        try:
            if TARGET.encode() not in (proc / "cmdline").read_bytes().split(b"\0"):
                continue
            rec["pid"] = pid
            for key, val in re.findall(r"^(VmRSS|VmSwap):\s+(\d+)", (proc / "status").read_text(), re.M):
                rec[key] = int(val)
            for fd in (proc / "fdinfo").iterdir():
                for k, v in re.findall(r"^(drm-resident-gtt|drm-cycles-ccs):\s+(\d+)", fd.read_text(), re.M):
                    rec[k] = rec.get(k, 0) + int(v)
        except OSError:
            pass  # process or fd closed during sampling
    with (DATA / "telemetry.jsonl").open("a") as out:
        print(json.dumps(rec), file=out)
    return rec


def vmstat(prev, rec):
    # The suite's sampler suppresses lines while cumulative pswpin == 0.
    # Also emit its format from our own samples, including zero-swap periods.
    with (DATA / "vmstat.log").open("a") as out:
        print(rec["at"][:19].replace("T", " "), f"swapin={rec['pswpin'] - prev['pswpin']}",
              f"swapout={rec['pswpout'] - prev['pswpout']}", f"majflt={rec['pgmajfault'] - prev['pgmajfault']}",
              f"avail_mb={rec['MemAvailable']//1024}", f"swapfree_mb={rec['SwapFree']//1024}", file=out)


def capture_slot(run, job):
    # Keep only numeric request settings; /slots also returns the entire prompt.
    path = DATA / "slots" / (job["label"] + ".json")
    if path.exists() or not (run / "env.txt").exists():
        return
    try:
        with urllib.request.urlopen("http://127.0.0.1:8080/slots", timeout=3) as reply:
            slot, = json.load(reply)
    except (OSError, ValueError):
        return
    if "params" not in slot:
        return
    keys = ("seed", "temperature", "top_p", "top_k", "min_p", "n_predict", "repeat_penalty")
    rec = {k: slot["params"].get(k) for k in keys}
    rec.update({k: slot.get(k) for k in ("id_task", "n_ctx", "speculative")})
    path.write_text(json.dumps(rec, indent=2) + "\n")
    say(job["label"], "request sample", rec)
    ensure(rec["n_ctx"] == job["ctx"] and bool(rec["speculative"]) == bool(job["cfg"]["draft"]),
           "wrong slot settings")
    ensure(rec["seed"] == job["seed"], "unexpected request seed")


def audit(tool, output, *args):
    with (DATA / output).open("w") as log:
        r = sp.run([SUITE / "tools" / tool, *args], stdout=log, stderr=sp.STDOUT, env=ENV, timeout=180)
    if r.returncode:
        say("AUDIT NEEDS REVIEW:", output)
    return r.returncode


def check_run(job, run):
    env = (run / "env.txt").read_text()
    ensure(f"pi: {job['version']}  provider: bench" in env, f"wrong Pi: {run}")
    sampling = next(s for s in env.splitlines() if s.startswith("sampling:"))
    params = dict(s.split("=") for s in sampling.split()[1:])
    for k, v in dict(temperature=1, top_p=1, top_k=0, min_p=0, repeat_penalty=1,
                     frequency_penalty=0, presence_penalty=0, seed=job["seed"]).items():
        ensure(abs(float(params[k]) - v) < 1e-6, f"wrong {k}: {run}")
    for log in run.glob("server*.log"):
        text = log.read_text(errors="replace")
        validate(text, job["cfg"], job["ctx"])
    if job["step"] == "3":
        ensure(not audit("holdout_audit.py", f"{run.name}-holdout.txt", run), "holdout audit failed")


def completed(log, job, run):
    """Validate just this cell, including any gate retry, also on resume."""
    label = job["label"]
    attempts = {}
    for name in (label, label + "-retry"):
        rows = [line for line in log.splitlines() if f" RESULT {name}:" in line]
        if rows:
            ensure(len(rows) == 1 and "SERVER_FAILED" not in rows[0],
                   f"inspect failed or duplicate cell before resuming: {name}")
            attempts[name] = rows[0]
    if not attempts:
        return False
    ensure(label in attempts, f"missing first attempt: {label}")
    retry = label + "-retry"
    if job["step"] == "1":
        passed = "pytest=PASS guard=INTACT"
        ensure((passed not in attempts[label]) == (retry in attempts), f"incomplete gate: {label}")
        gated = retry in attempts and passed not in attempts[retry]
        ensure(gated == (f" GATE {job['tag']}:" in log), f"inconsistent gate: {label}")
    for name in attempts:
        check_run(job, run.with_name(name))
    return True


def healthcheck(at, label):
    try:
        with (DATA / "health.log").open("a") as health:
            print(at, label, "suite healthcheck (driver is Python)", file=health, flush=True)
            try:
                sp.run([SUITE / "tools/healthcheck.sh"], env=ENV, stdout=health, stderr=sp.STDOUT, timeout=45)
            except sp.TimeoutExpired:
                print("Health check timed out after 45s; continuing the cell", file=health)
    except OSError as exc:
        say(label, "Health check unavailable; continuing the cell:", exc)


def run_cell(cmd, job, run, next_health):
    prev = sample(job["label"])
    with container_env(dict(ENV, BRIDGE_PI=job["version"], STEPS=job["step"])) as env:
        proc = sp.Popen(cmd, env=env, start_new_session=True)
        next_health = monitor(proc, job, run, prev, next_health)
    sample(job["label"])
    return proc.returncode, next_health


def monitor(proc, job, run, prev, next_health):
    unplugged = 0
    try:
        while True:
            try:
                proc.wait(timeout=10)
                return next_health
            except sp.TimeoutExpired:
                pass
            rec = sample(job["label"])
            if (dt.datetime.fromisoformat(rec["at"]) - dt.datetime.fromisoformat(prev["at"])).total_seconds() >= 60:
                vmstat(prev, rec)
                prev = rec
            unplugged = 0 if rec["ac"] else unplugged + 1
            ensure(unplugged < 3, "AC disconnected for three samples; inspect interrupted cell")
            capture_slot(run, job)
            if time.monotonic() >= next_health:
                healthcheck(rec["at"], job["label"])
                next_health = time.monotonic() + 3600
    finally:
        # run_model.sh leads its own process group, separate from this Python driver.
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=5)
            except sp.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()


def smoke(cfg):
    # Independent startup and scratch project per version. These are diagnostics,
    # not scored arena attempts. Preserve any Pi failures for the final audit.
    for version in PIS:
        tag = "ink-" + version
        out = DATA / f"smoke-{version}.txt"
        log_path = out.with_suffix(".log")
        if out.is_file() and re.search(rf"^RESULT {re.escape(tag)}: pi smoke (?:PASS|FAIL) \(\d+/7 checks\)$",
                                       out.read_text(), re.M):
            continue
        ensure(not any(p.exists() for p in (out, log_path, DATA / "pi-smoke" / tag)),
               f"inspect interrupted smoke before resuming: {log_path}")
        conditions()
        with log_path.open("x") as log, server_process(command(cfg, 65536, 701), log) as proc:
            for _ in range(120):
                ensure(proc.poll() is None, "smoke server exited")
                try:
                    with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=4) as r:
                        if json.load(r)["status"] == "ok":
                            break
                except (OSError, ValueError):
                    pass
                time.sleep(1)
            else:
                raise RuntimeError("no response from smoke server")
            result = sp.run([SUITE / "tools/pi_smoke.py", tag, out],
                            env=dict(ENV, BRIDGE_PI=version, PI_MODEL="local65k"))
            ensure(result.returncode in (0, 1), f"smoke runner failed: {version}")


def main():
    os.umask(0o077)
    lock = (DATA / "run.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    (DATA / "slots").mkdir(exist_ok=True)
    if not SELECTED.exists():
        say("Waiting for the screen's atomic selection file")
        sp.run(["inotifywait", "-q", "-e", "moved_to", "--include", r"/selected\.json$",
                "-t", "21600", TUNE], check=True)
    choice = json.loads(SELECTED.read_text())
    cfg = choice["cfg"]
    ensure(json.loads((TUNE / "provenance.json").read_text())["files"] == META["files"],
           "artifacts changed since tuning")
    jobs = [dict(j, cfg=cfg) for j in plan()]
    provenance = dict(suite_base=BASE, sha256={str(k): v for k, v in CHECKSUMS.items()},
                      flags=flags(cfg), files=verify(), image=META["image"], selection=choice, plan=jobs)
    pinned = DATA / "plan.json"
    if pinned.exists():
        ensure(json.loads(pinned.read_text()) == provenance, "plan changed; don't pool runs")
    else:
        pinned.write_text(json.dumps(provenance, indent=2) + "\n")
    watched = [*CHECKSUMS, *map(Path, provenance["files"])]
    stamps = {p: p.stat().st_mtime_ns for p in watched}
    ledger = DATA / "results.txt"
    ledger.touch(exist_ok=True)
    say("Pinned selected profile", choice)
    smoke(cfg)
    next_health = time.monotonic() + 3600
    say("Starting or resuming", len(jobs), "scheduled cells; performance, AC, port and hash checks active")
    for n, job in enumerate(jobs, 1):
        tag, step, label = job["tag"], job["step"], job["label"]
        log = ledger.read_text()
        run = DATA / job["arena"] / label
        if completed(log, job, run):
            continue
        if step == "2" and f" GATE {tag}:" in log:
            say("Skipped by Arena 1 gate:", label)
            continue
        ensure(not run.exists(), f"inspect interrupted cell before resuming: {run}")
        conditions()
        ensure(all(p.stat().st_mtime_ns == t for p, t in stamps.items()), "a pinned input changed")
        say(f"[{n}/30]", label, "Pi", job["version"], "seed", job["seed"])
        cmd = [SUITE / "run_model.sh", tag, "65536", "131072", SERVER, "-m", TARGET,
               *flags(cfg), "--seed", str(job["seed"])]
        rc, next_health = run_cell(cmd, job, run, next_health)
        log = ledger.read_text()
        ensure(completed(log, job, run), f"no usable result: {label}")
        ensure(rc == 0 or (step == "1" and f" GATE {tag}:" in log), f"runner failed: {label}")
        if n % 6 == 0:
            audit("oom_exposure.py", "oom.txt", "2026-12-21", DATA)
            audit("restart_causes.py", "restarts.txt", *sorted(DATA.glob("arena*/*")))
            say("Finished stage", step, "including interruption audit")
    audit("oom_exposure.py", "oom.txt", "2026-12-21", DATA)
    audit("restart_causes.py", "restarts.txt", *sorted(DATA.glob("arena*/*")))
    if (DATA / "arena3").exists():
        audit("holdout_audit.py", "holdout.txt")
    verify()
    write(DATA / "attempts.json", compare(DATA))
    say("Queue complete. Review raw results, interruptions and audit files before interpreting.")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    with (DATA / "suite-vmstat.log").open("a") as out:
        sampler = sp.Popen([SUITE / "tools/vmstat_sampler.sh"], stdout=out, env=ENV)
        try:
            main()
        finally:
            sampler.terminate()
            sampler.wait(timeout=5)
