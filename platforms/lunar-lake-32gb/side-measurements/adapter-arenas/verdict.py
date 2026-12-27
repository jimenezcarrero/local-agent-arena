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


def swift_goes_on(rows):
    """Without a sign of a gain in three rounds, 0.85 over eight is out of reach often enough to stop."""
    found = compare(rows, "q3k-pi", "q3k", range(1, FIRST + 1))
    return bool(found and found["ratio"] <= PROMISING)


def original_goes_on(rows):
    """The original Qwen4 with the adapter earns rounds 4 to 8 if it stays close to plain Swift and loses nothing."""
    found = compare(rows, "qwen-pi", "q3k", range(1, FIRST + 1))
    return bool(found and not found["lost"] and found["ratio"] <= CLOSE)


def continuing(rows):
    """The setups of rounds 4 to 8. Plain Swift is the reference of both comparisons."""
    swift, original = swift_goes_on(rows), original_goes_on(rows)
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


def main():
    rows = committed()
    print("| Setup | Passed | Arena 1 | Arena 2 | Arena 3 | Arena 4 | Sum of medians |\n|---|---:|---:|---:|---:|---:|---:|")
    for name, title in (("q3k", "Swift Q3_K"), ("qwen", "Original Qwen4 IQ3_XXS")):
        print(line(f"{title}, earlier tests", earlier(name)))
        for end, label in (("", "without the adapter"), ("-pi", "with the Pi adapter")):
            print(line(f"{title}, {label}", [row for row in rows if row["model"] == name + end]))
    if not rows:
        return
    first, names = range(1, FIRST + 1), continuing(rows)
    print("\nRounds 1 to 3, descriptive. Swift, adapter against none:", compare(rows, "q3k-pi", "q3k", first))
    print("Original, adapter against none:", compare(rows, "qwen-pi", "qwen", first))
    print("Original with the adapter against plain Swift:", compare(rows, "qwen-pi", "q3k", first))
    print("Rounds 4 to 8:", ", ".join(names) or "none, the benefit is not demonstrated")
    if "q3k-pi" in names:
        print("\nSwift, adapter against none:", judge(gain := compare(rows, "q3k-pi", "q3k", ROUNDS)), gain)
    if "qwen-pi" in names:
        print("Original, adapter against none:", judge(gain := compare(rows, "qwen-pi", "qwen", ROUNDS)), gain)
        best = better_swift(rows)
        print(f"Original with the adapter against {best}:", judge(gain := compare(rows, "qwen-pi", best, ROUNDS)), gain)


if __name__ == "__main__":
    main()
