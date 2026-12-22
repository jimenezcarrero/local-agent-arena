"""Read-only Xe clock sampler. Run as a private child of the launch driver."""
import argparse
import json
import os
from pathlib import Path
import re
import time


def discover():
    paths = sorted(Path("/sys/class/drm").glob("card*/device/tile*/gt*/freq0"))
    if [p.parent.name for p in paths] != ["gt0", "gt1"] or paths[0].parents[1] != paths[1].parents[1]:
        raise RuntimeError("expected two clock domains on one tile")
    return paths


def memory_snapshot():
    vmstat = Path("/proc/vmstat").read_text().splitlines()
    return {
        "at_ns": time.monotonic_ns(),
        "page_bytes": os.sysconf("SC_PAGE_SIZE"),
        "buddy": Path("/proc/buddyinfo").read_text().splitlines(),
        "compaction": {k: int(v) for k, v in map(str.split, vmstat) if k.startswith("compact_")},
    }


def activity(process):
    # Field 2 (comm) can itself contain spaces and closing parentheses.
    fields = (process / "stat").read_text().rsplit(")", 1)[1].split()
    clients = {}
    for fd in (process / "fdinfo").iterdir():
        try:
            text = fd.read_text()
        except FileNotFoundError:
            continue
        client = re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
        if client and client[1] not in clients:
            clients[client[1]] = {
                key: int(value) for key, value in
                re.findall(r"^(drm-(?:total-)?cycles-[^:\s]+):\s*(\d+)", text, re.M)
            }
    return {"utime": int(fields[11]), "stime": int(fields[12]),
            "ticks_per_second": os.sysconf("SC_CLK_TCK"), "clients": clients}


def sample(paths, pid_file=None):
    row = {"start_ns": time.monotonic_ns()}
    for path in paths:
        values = {key: int((path / key).read_text())
                  for key in ("act_freq", "cur_freq", "min_freq", "max_freq")}
        values["throttle"] = int((path / "throttle/status").read_text())
        values["reasons"] = (path / "throttle/reasons").read_text().strip()
        row[path.parent.name] = values
    if pid_file and pid_file.exists():
        pid = int(pid_file.read_text())
        try:
            row["server"] = activity(Path("/proc") / str(pid))
        except (FileNotFoundError, ProcessLookupError):
            row["server"] = None  # driver checks coverage during inference
    row["end_ns"] = time.monotonic_ns()
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pid-file", type=Path)
    args = parser.parse_args()
    domains = discover()
    while True:
        row = sample(domains, args.pid_file)
        print(json.dumps(row), flush=True)
        time.sleep(max(0, 1 - (time.monotonic_ns() - row["start_ns"]) / 1e9))
