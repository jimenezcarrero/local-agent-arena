#!/usr/bin/python3
"""Reconstruct the screen table from completed trials, without querying the server."""
import json
from pathlib import Path
from statistics import median
import sys


def report(root):
    print("trial             ctx   D   KV  ubatch vision  tools  freeGiB GTTGiB  pair_s"
          "   cold_s follow_s cache_n  pp_t/s tg_t/s  accept   16K_s")
    for path in sorted(root.glob("arena-screen/*/result.json"),
                       key=lambda f: (f.parent / "env.txt").read_text().splitlines()[0]):
        trial = json.loads(path.read_text())
        cfg = trial["cfg"]
        row = (f"{trial['name']:<16} {trial['ctx']:6} {cfg['draft']:3} {cfg['kv']:>5}"
               f" {cfg['ub']:6} {str(cfg['vision']):>6}")
        if "error" in trial:
            print(row, "excluded:", trial["error"])
            continue
        requests = [json.loads(line) for line in (path.parent / "requests.jsonl").read_text().splitlines()]
        cold = [r for r in requests if r["label"] == "cold"]
        follow = [r for r in requests if r["label"] == "follow"]
        if not all([r["seed"] for r in arm] == [101, 102, 103] for arm in (cold, follow)):
            raise ValueError(f"{path}: incomplete or mismatched seeds")
        for r in cold + follow:
            t = r["timings"]
            if t["prompt_n"] + t.get("cache_n", 0) != r["input"] or t["predicted_n"] != 128:
                raise ValueError(f"{path}: unexpected token counts for {r['label']} {r['seed']}")
        successes = f"{trial['tool_pass']}/{trial['tool_n']}"
        acceptance = f"{trial['accepted']/trial['drafted']:.1%}" if trial["drafted"] else "-"
        long = f"{trial['long_s']:.1f}" if trial["long_s"] is not None else "-"
        print(f"{row} {successes:>6} {trial['min_available_gib']:8.2f} {trial['peak_gtt_gib']:6.2f}"
              f" {trial['median_pair_s']:7.2f} {median(r['elapsed'] for r in cold):8.2f}"
              f" {median(r['elapsed'] for r in follow):8.2f} {median(r['timings']['cache_n'] for r in follow):7}"
              f" {median(r['timings']['prompt_per_second'] for r in cold):7.1f}"
              f" {trial['median_decode']:6.2f} {acceptance:>7} {long:>7}")
    print("D = draft cap (0 off); free = minimum MemAvailable; GTT = peak sampled server GTT.")
    print("Pair = median combined time. Decode = median of six 128-token generations.")
    print("Acceptance = pooled accepted / drafted. 16K = one 16384/128 observation.")
    if (root / "selected.json").exists():
        print("Selected:", json.loads((root / "selected.json").read_text()))


if __name__ == "__main__":
    report(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("tuning"))
