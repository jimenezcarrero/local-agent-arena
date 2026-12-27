"""How the runs are read, fixed before any of them. `python3 verdict.py` prints the tables from the committed results."""
import json
from math import exp, log
from pathlib import Path
from statistics import mean, median, stdev

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
LIMIT = {1: 15 * 60, 2: 15 * 60, 3: 30 * 60, 4: 45 * 60}
ROUNDS = range(1, 9)
FIRST = 3          # rounds before each comparison has to earn the rest
PROMISING = .95
FASTER = .85
CLOSE = 1.10
T90 = {3: 2.920, 8: 1.895}  # two-sided 90% Student t, for 3 and 8 rounds
EARLIER = {"q3k": ("moe-next/results/arenas.json", "moe-night/results/arenas.json"),
           "qwen": tuple(f"moe-arenas/results/session-{n}.json" for n in (1, 2, 3))}


def seed(number):
    """Rounds 1 to 6 repeat the seeds of the earlier Q3_K runs, 1 to 3 those of the original Qwen4."""
    return 100 + number


def committed():
    return [row for path in sorted(RESULTS.glob("rounds-*.json")) for row in json.loads(path.read_text())]


def table(rows):
    found = {}
    for row in rows:
        key = row["model"], row["seed"], row["arena"]
        if key in found:
            raise ValueError(f"repeated run: {key}")
        found[key] = row
    return found


def complete(rows, names, rounds):
    """Every run ended with a pass or a real failure. Missing and void runs say nothing about a model's speed."""
    found = table(rows)
    return all(found.get((name, seed(number), arena), {}).get("outcome") in ("pass", "not passed")
               for name in names for number in rounds for arena in LIMIT)


def seconds(row):
    return row["task_s"] if row["outcome"] == "pass" else LIMIT[row["arena"]]


def compare(rows, new, old, rounds):
    """Time of `new` over `old` on the same arenas and seeds, and the pairs only one of them passed."""
    if not complete(rows, (new, old), rounds):
        return None
    found, means, lost, won = table(rows), [], [], []
    for number in rounds:
        logs = []
        for arena in LIMIT:
            a, b = found[new, seed(number), arena], found[old, seed(number), arena]
            logs.append(log(seconds(a) / seconds(b)))
            if a["outcome"] != b["outcome"]:
                (won if a["outcome"] == "pass" else lost).append((arena, seed(number)))
        means.append(mean(logs))
    half = T90[len(means)] * stdev(means) / len(means) ** .5
    return dict(ratio=exp(mean(means)), low=exp(mean(means) - half), high=exp(mean(means) + half), lost=lost, won=won)


def judge(found):
    if found is None:
        return "incomplete"
    if found["ratio"] > FASTER or found["high"] >= 1:
        return "benefit not demonstrated"
    return "owner decides" if found["lost"] else "keep"


def after_first(rows):
    """For each comparison: "goes on", "stops", or "incomplete" if a run it needs is missing or void."""
    first = range(1, FIRST + 1)
    swift, original = compare(rows, "q3k-pi", "q3k", first), compare(rows, "qwen-pi", "q3k", first)
    say = lambda found, good: "incomplete" if found is None else "goes on" if good(found) else "stops"
    return dict(swift=say(swift, lambda found: found["ratio"] <= PROMISING),
                original=say(original, lambda found: found["ratio"] <= CLOSE and not found["lost"]))


def continuing(rows):
    """The setups of rounds 4 to 8. Plain Swift is the reference of both comparisons."""
    swift, original = (state == "goes on" for state in after_first(rows).values())
    return (["q3k"] if swift or original else []) + ["q3k-pi"] * swift + ["qwen", "qwen-pi"] * original


def better_swift(rows):
    return "q3k-pi" if judge(compare(rows, "q3k-pi", "q3k", ROUNDS)) == "keep" else "q3k"


def earlier(name):
    rows = [row for path in EARLIER[name] for row in json.loads((HERE.parent / path).read_text())]
    return [row for row in rows if row["model"] == name and row.get("context", 65536) == 65536]


def line(title, rows):
    """Passes, the median time of each arena and their sum."""
    if not rows or any(row["outcome"] not in ("pass", "not passed") for row in rows):
        return f"| {title} | incomplete | | | | | |"
    medians = [median(seconds(row) for row in rows if row["arena"] == arena) for arena in LIMIT]
    clock = lambda value: f"{int(value + .5) // 60}m {int(value + .5) % 60:02d}s"
    passed = sum(row["outcome"] == "pass" for row in rows)
    return f"| {title} | {passed}/{len(rows)} | " + " | ".join(map(clock, medians)) + f" | {clock(sum(medians))} |"


HEADER = "| Setup | Passed | Arena 1 | Arena 2 | Arena 3 | Arena 4 | Sum of medians |\n|---|---:|---:|---:|---:|---:|---:|"
TITLES = {"q3k": "Swift Q3_K", "qwen": "Original Qwen4 IQ3_XXS"}


def show(rows, names, rounds):
    """Every line of one table covers the same rounds."""
    print(f"\nRounds {rounds[0]} to {rounds[-1]}\n\n{HEADER}")
    seeds = {seed(number) for number in rounds}
    for name in names:
        title = f"{TITLES[name.removesuffix('-pi')]}, {'with' if name.endswith('-pi') else 'without'} the Pi adapter"
        print(line(title, [row for row in rows if row["model"] == name and row["seed"] in seeds])
              if complete(rows, [name], rounds) else line(title, []))


def tell(rows, new, old, rounds):
    found = compare(rows, new, old, rounds)
    print(f"{new} against {old}: {judge(found) + ', ' if len(rounds) == len(ROUNDS) else ''}{found or 'incomplete'}")


def main():
    rows, first = committed(), range(1, FIRST + 1)
    print(f"Earlier tests\n\n{HEADER}")
    for name, title in TITLES.items():
        print(line(title, earlier(name)))
    if not rows:
        return
    show(rows, ("q3k", "q3k-pi", "qwen", "qwen-pi"), first)
    print()
    for new, old in (("q3k-pi", "q3k"), ("qwen-pi", "qwen"), ("qwen-pi", "q3k")):
        tell(rows, new, old, first)
    print("After round 3:", after_first(rows))
    names = continuing(rows)
    if any(row["seed"] > seed(FIRST) for row in rows):
        show(rows, names, ROUNDS)
        print()
        for new, old in (("q3k-pi", "q3k"), ("qwen-pi", "qwen"), ("qwen-pi", better_swift(rows))):
            if new in names:
                tell(rows, new, old, ROUNDS)


if __name__ == "__main__":
    main()
