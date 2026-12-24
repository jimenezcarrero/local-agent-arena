"""The fixed schedule and the decision, both independent of the host."""
from itertools import product
import json
from math import isfinite
from pathlib import Path
from statistics import median

MODELS = ("inkling", "qwen", "swift")
CANDIDATES = MODELS[1:]
SEEDS = {1: 101, 2: 102, 3: 103}
ORDER = {
    1: ("IQS", "QSI", "SIQ", "IQS"),
    2: ("QSI", "SIQ", "IQS", "QSI"),
    3: ("SIQ", "IQS", "QSI", "SIQ"),
}
LETTER = {"I": "inkling", "Q": "qwen", "S": "swift"}

MINUTE = 60
TASK = {1: 15 * MINUTE, 2: 15 * MINUTE, 3: 30 * MINUTE, 4: 45 * MINUTE}
TURN = {1: 15 * MINUTE, 2: 15 * MINUTE, 3: 10 * MINUTE, 4: 30 * MINUTE}
TURNS = {1: 1, 2: 1, 3: 11, 4: 8}
LOAD = 3 * MINUTE
CHECKS = 2 * MINUTE
STOP = 1 * MINUTE
REST = 2 * MINUTE
CLEANUP = 7 * MINUTE
CEILING = 300 * MINUTE

PASS, FAIL, VOID, MISSING = "pass", "not passed", "void", "missing"


def order(session, arena, dropped=()):
    return [LETTER[x] for x in ORDER[session][arena - 1] if LETTER[x] not in dropped]


def reserve(arena, runs=3):
    """Everything one whole arena could need, with a rest before every run."""
    return runs * (REST + LOAD + CHECKS + TASK[arena] + STOP)


def extremes(arena, runs):
    """Every distinct (passes, median time) when each missing run takes either extreme."""
    times = [r["task_s"] if r["outcome"] == PASS else TASK[arena] for r in runs if r["outcome"] != MISSING]
    passed = sum(r["outcome"] == PASS for r in runs)
    gaps = 3 - len(times)
    if gaps < 0:
        raise ValueError("more than three runs")
    return {(passed + won, median(times + [0] * won + [TASK[arena]] * (gaps - won)))
            for won in range(gaps + 1)}


def profiles(results):
    """All ((passes per arena), total time) one model could end with."""
    arenas = [extremes(arena, results.get(arena, [])) for arena in TASK]
    return {(tuple(p for p, _ in combo), sum(t for _, t in combo)) for combo in product(*arenas)}


def qualifies(candidate, inkling):
    (mine, time), (theirs, reference) = candidate, inkling
    if min(mine) < 2 or mine[2] < theirs[2] or mine[3] < theirs[3]:
        return False
    extra = sum(mine) - sum(theirs)
    return extra >= 0 and 10 * time <= 9 * reference or extra >= 2 and 4 * time <= 5 * reference


def recommend(inkling, qwen, swift):
    fit = [name for name, row in (("qwen", qwen), ("swift", swift)) if qualifies(row, inkling)]
    if len(fit) < 2:
        return fit[0] if fit else "inkling"
    for key in (lambda p: p[2] + p[3], sum):
        a, b = key(qwen[0]), key(swift[0])
        if a != b:
            return "qwen" if a > b else "swift"
    if 10 * qwen[1] <= 9 * swift[1]:
        return "qwen"
    if 10 * swift[1] <= 9 * qwen[1]:
        return "swift"
    return "tie"


def decide(results):
    """The recommendation if every extreme agrees, otherwise 'open'."""
    seen = set()
    for combo in product(*(profiles(results.get(m, {})) for m in MODELS)):
        seen.add(recommend(*combo))
        if len(seen) > 1:
            return "open"
    return seen.pop()


def dropped(results):
    """Candidates that cannot qualify even if every unfinished run goes their way."""
    inkling = profiles(results.get("inkling", {}))
    return [m for m in CANDIDATES
            if not any(qualifies(mine, ref) for mine in profiles(results.get(m, {})) for ref in inkling)]


def collect(rows):
    """Group reviewed rows of {session, arena, model, outcome, task_s}, one per scheduled run."""
    results, seen = {}, set()
    for row in rows:
        key = row["session"], row["arena"], row["model"]
        if row["session"] not in SEEDS or row["arena"] not in TASK or not isfinite(row["task_s"]):
            raise ValueError("result row outside the fixed grid")
        if key in seen or row["outcome"] not in (PASS, FAIL, VOID, MISSING) or row["model"] not in MODELS:
            raise ValueError("bad or repeated result row")
        if row["outcome"] == PASS and not 0 < row["task_s"] <= TASK[row["arena"]]:
            raise ValueError("a pass needs a task time within its limit")
        seen.add(key)
        results.setdefault(row["model"], {}).setdefault(row["arena"], []).append(row)
    return results


def prior(folder, session):
    """Reviewed, committed results of all earlier sessions; a gap refuses the session."""
    rows = []
    for number in range(1, session):
        part = json.loads((Path(folder) / f"session-{number}.json").read_text())
        if any(row["session"] != number for row in part):
            raise ValueError("result file holds another session")
        rows += part
    return collect(rows)
