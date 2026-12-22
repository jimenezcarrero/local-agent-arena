"""Read-only Xe clock sampler. Run as a private child of the launch driver."""
import json
from pathlib import Path
import time


def discover():
    paths = sorted(Path("/sys/class/drm").glob("card*/device/tile*/gt*/freq0"))
    if [p.parent.name for p in paths] != ["gt0", "gt1"] or paths[0].parents[1] != paths[1].parents[1]:
        raise RuntimeError("expected two clock domains on one tile")
    return paths


def sample(paths):
    row = {"start_ns": time.monotonic_ns()}
    for path in paths:
        values = {key: int((path / key).read_text())
                  for key in ("act_freq", "cur_freq", "min_freq", "max_freq")}
        values["throttle"] = int((path / "throttle/status").read_text())
        values["reasons"] = (path / "throttle/reasons").read_text().strip()
        row[path.parent.name] = values
    row["end_ns"] = time.monotonic_ns()
    return row


if __name__ == "__main__":
    domains = discover()
    while True:
        row = sample(domains)
        print(json.dumps(row), flush=True)
        time.sleep(max(0, 1 - (time.monotonic_ns() - row["start_ns"]) / 1e9))
