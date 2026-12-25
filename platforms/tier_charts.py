#!/usr/bin/env python3
"""Draw the Lunar Lake and VENTUNO Q result charts from the committed ledgers.

Usage: python3 platforms/tier_charts.py   (needs matplotlib)
       python3 platforms/tier_charts.py --table   (prints the cells, no matplotlib)

Every cell is computed from a suite `results.txt`. Muse ran under a separate
supervisor without that ledger, so its cells use the times listed in MUSE. The
MoE arenas also ran supervised; their cells come from their session JSON files.
Style follows jetson-orin-nano-8gb/charts/results_chart_2026_09.py: icon, word
and color together, never color alone.
"""
import json
import re
import sys
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
LAKE = HERE / "lunar-lake-32gb"
SIDE = LAKE / "side-measurements"
VENTUNO = HERE / "ventuno-q-16gb"
CAP = 900  # a failed arena 1-2 attempt counts as the full budget

# Pi times in seconds, from the result pages of each run.
MUSE = {
    "a2": [255.37, 301.70, 490.22],     # muse15-memory, muse15-repeats
    "a3": [838.02],                     # muse15-marathon/results
    "a4": [1626.23, 1629.49, 1747.39],  # muse15-crusher/results
}


def clock(seconds):
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


def ledger(path, prefix, arena):
    """First attempts of one configuration in one arena, in ledger order."""
    rows = []
    for line in path.read_text().splitlines():
        found = re.search(rf"RESULT {prefix}-r\d-{arena}: (.*)", line)
        if found:
            rows.append(dict(re.findall(r"(\w+)=(\S+)", found[1])))
    if len(rows) != 3:
        raise SystemExit(f"{path}: expected 3 rows for {prefix} {arena}, found {len(rows)}")
    if any(row["guard"] != "INTACT" for row in rows):
        raise SystemExit(f"{path}: changed tests in {prefix} {arena}")
    return rows


def state(passed, total):
    return "P" if passed == total else "W" if passed else "F"


def seconds(value):
    return int(value.rstrip("s"))


def cell(path, prefix, arena):
    rows = ledger(path, prefix, arena)
    restarts = [int(row.get("server_restarts", 0)) for row in rows]
    note = f"restarts {','.join(map(str, restarts))}" if any(restarts) else ""
    if arena in ("a1", "a2"):
        good = [row["pytest"] == "PASS" for row in rows]
        times = [seconds(row["time"]) if ok else CAP for row, ok in zip(rows, good)]
        return state(sum(good), 3), f"{sum(good)}/3 · {clock(median(times))}", note
    times = clock(median(seconds(row["total"]) for row in rows))
    if arena == "a3":
        turns = [row["turns_passed"] for row in rows]
        if set(turns) == {"11/11"}:
            return "P", f"11/11 ×3 · {times}", note
        return state(turns.count("11/11"), 3), ", ".join(turns), note
    checks = ("pytest", "anchor_tag", "anchor_naming", "functions_md")
    good = sum(all(row[check] == "PASS" for check in checks) for row in rows)
    return state(good, 3), f"{good}/3 · {times}", note


def moe_rows():
    """The supervised comparison at 65K and `high` effort."""
    runs = [row for path in sorted((SIDE / "moe-arenas/results").glob("session-*.json"))
            for row in json.loads(path.read_text())]
    later = json.loads((SIDE / "moe-next/results/arenas.json").read_text())
    runs += [row for row in later if row["context"] == 65536]
    night = json.loads((SIDE / "moe-night/results/arenas.json").read_text())
    later += [row for row in night if row["context"] != 65536]
    night = [row for row in night if row["context"] == 65536]
    high, same = "SUPERVISED, HIGH EFFORT", "SAME NIGHT, HIGH EFFORT"
    rows = []
    for name, model, badge, runs, later in (
            ("Swift Qwen4 35B-A3B · IQ3_XXS", "swift", same, night, []),
            ("Swift Qwen4 35B-A3B · Q3_K", "q3k", same, night, []),
            ("Swift Qwen4 · IQ3_XXS + MTP", "swift-mtp", same, night, []),
            ("Ornith 1.5 9B · Q4_K_M", "ornith-cool", same, night, []),
            ("Swift Qwen4 35B-A3B · Q3_K", "q3k", high, runs, later),
            ("Swift Qwen4 35B-A3B · IQ3_XXS", "swift", high, runs, later),
            ("Qwen4 35B-A3B · IQ3_XXS", "qwen", high, runs, later),
            ("Inkling 2 Mini · IQ3_S", "inkling", high, runs, later)):
        cells = []
        for arena in (1, 2, 3, 4):
            mine = [row for row in runs if row["model"] == model and row["arena"] == arena]
            if len(mine) != 3:
                raise SystemExit(f"expected 3 MoE rows for {model} arena {arena}, found {len(mine)}")
            good = sum(row["outcome"] == "pass" for row in mine)
            count = "11/11 ×3" if arena == 3 and good == 3 else f"{good}/3"
            cells.append((state(good, 3), f"{count} · {clock(median(row['task_s'] for row in mine))}",
                          "65K window" if arena == 4 else ""))
        small, large = ([row for row in later if row["model"] == model and row["context"] == size]
                        for size in (32768, 131072))
        cells.insert(3, ("-", "", ""))
        if small:
            good = sum(row["outcome"] == "pass" for row in small)
            cells[3] = state(good, 3), f"{good}/3 · {clock(median(row['task_s'] for row in small))}", ""
        if large:
            good = sum(row["outcome"] == "pass" for row in large)
            cells[4] = *cells[4][:2], f"65K; 131K {good}/3 · {clock(median(row['task_s'] for row in large))}"
        rows.append((f"{name}\nPi 1.10.0", badge, cells))
    return rows


def lake_rows():
    rows = []
    for name, folder, prefix in (("Inkling 2 Mini · IQ3_S", "inkling-pi", "ink"),
                                 ("Ornith-1.0-9B · IQ3_M", "ornith-pi-bridge", "o10")):
        for version, tag in (("1.10.0", "p1100"), ("0.80.10", "p08010")):
            path = SIDE / folder / "evidence/results.txt"
            cells = [cell(path, f"{prefix}-{tag}", arena)
                     for arena in ("a1", "a2", "a3", "a4-32k", "a4-big")]
            kind, text, _ = cells[4]
            cells[4] = kind, text, "131K window"
            rows.append((f"{name}\nPi {version}", "", cells))
    muse = [("-", "", "1 pilot, stopped by swap"),
            ("P", f"3/3 · {clock(median(MUSE['a2']))}", "1 missed a cleanup check"),
            ("P", f"11/11 ×1 · {clock(MUSE['a3'][0])}", "one run only"),
            ("-", "", ""),
            ("P", f"3/3 · {clock(median(MUSE['a4']))}", "65K window")]
    rows.insert(2, ("Muse Glimmer 1.5 30B · Q4_K_XL\nPi 1.10.0", "SUPERVISED VARIANT", muse))
    return moe_rows() + rows


def ventuno_rows():
    return [(label, badge, [cell(VENTUNO / f"phase-v1/{folder}/results.txt", prefix, arena)
                            for arena in ("a1", "a2", "a3", "a4-32k")])
            for label, badge, folder, prefix in (
                ("Ternary-Bonsai-2-9B · Q2_0\nB9", "MOST PASSES", "b9", "b9-q20-htp2"),
                ("Ternary-Bonsai-2-4B · Q2_0\nB4", "", "b4", "b4-q20-htp1"),
                ("NeoHorse-1-4B · pure Q4_0\nA32-5", "", "a32", "nh4-q40-a32"))]


SHORT = ["Arena 1\nsingle task", "Arena 2\nmulti-file\n(11 tests)", "Arena 3\nmarathon\n(11 turns)"]
LEGEND = ("✓ pass = every run met the bar (arena 3: 11/11 turns; arena 4: tests, both recall checks and FUNCTIONS.md).   "
          "◑ partial = some runs did.   ✗ fail = none did.\n")


def charts():
    return [
        dict(file=LAKE / "charts/results-chart-2026-12.png", rows=lake_rows(),
             title="Local coding agents on a 32GB laptop:\nwhat four arenas measured",
             subtitle="Intel Core Ultra 5 238V, Arc 130V (Vulkan)  ·  three runs per cell unless noted  ·  December 2026",
             columns=SHORT + ["Arena 4\nheavy ctx,\n32K window", "Arena 4\nheavy ctx,\nbig window"],
             finding="The finding that matters:  every big-window Arena 4 run passed; at 32K, 8 of 24 failed",
             notes=LEGEND +
             "Times are medians. Arena 1-2 failures count as 15 minutes; arena 3-4 medians include failed runs.\n"
             "Not a strict ranking: models, windows and settings differ. The four SAME NIGHT rows share seeds 104-106. The other\n"
             "four HIGH EFFORT rows share seeds 101-103, over several days. Compare rows within a group. Muse ran under a stricter supervised setup, and its marathon's first turn\n"
             "used the suite's reference files. No run here had a server restart.",
             tiles=[("63 of 63", "Arena 4 runs passed with a 65K or\n131K window, across six models.\nAt 32K, 16 of 24 passed."),
                    ("14m 40s", "Swift IQ3_XXS's four arena medians added\nup, same night. Q3_K: 15m 18s. With MTP:\n17m 54s. All three passed 12 of 12."),
                    ("27m 09s", "Muse's median Arena 4 run. It passed\n3 of 3. Compacting the context and\nrereading it took 9 to 11 min per run.")]),
        dict(file=VENTUNO / "charts/results-chart-2026-10.png", rows=ventuno_rows(),
             title="Coding agents on a 16GB board's NPU:\nwhat four arenas measured",
             subtitle="Arduino VENTUNO Q, Qualcomm Hexagon v75  ·  three runs per cell, 32K window, Pi 0.80.10  ·  October 2026",
             columns=SHORT + ["Arena 4\nheavy ctx,\n32K window"],
             finding="The finding that matters:  most failures ran out of time",
             notes=LEGEND +
             "Times are medians. Arena 1-2 failures count as 15 minutes; arena 4 medians include failed runs.\n"
             "restarts = server restarts in each run (an interrupted run). All followed turns that ran out of time, server still alive.\n"
             "The three setups differ in model, size, quantization and software build, so no single cause is isolated.",
             tiles=[("32 of 33", "marathon checkpoints green for the 9B\nmodel, 1 of 3 runs interrupted. The 4B\nmodels: 22 and 16, all interrupted."),
                    ("7.0 tok/s", "writing speed of the 9B model past 24K\ntokens of context. The 4B models fell\nto 4.9 and 4.1."),
                    ("78 servers", "started in the V1 arena runs, over 23\nhours, with no NPU fault and no\nout-of-memory kill.")]),
    ]


def draw(chart):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import FancyBboxPatch, Rectangle

    surface, ink, ink2, muted, blue = "#fcfcfb", "#1a1a1a", "#4a4a4a", "#6f6f6d", "#2a78d6"
    fill = {"P": "#d9f0da", "W": "#fdf0d5", "F": "#fbdedd", "-": "#eeeeec"}
    text = {"P": "#0a7d0a", "W": "#8a5a00", "F": "#b32c2c", "-": muted}
    word = {"P": "✓ pass", "W": "◑ partial", "F": "✗ fail", "-": "not completed"}
    rows, columns = chart["rows"], chart["columns"]
    row_h, gap, left, right = 62, 9, 300, 1042
    grid_top = 290
    bottom = grid_top + len(rows) * (row_h + gap)
    height = bottom + 420
    fig = plt.figure(figsize=(10.8, height / 100), dpi=200)
    fig.patch.set_facecolor(surface)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_xlim(0, 1080)
    ax.set_ylim(height, 0)
    ax.axis("off")

    def box(x, y, w, h, color):
        ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0,rounding_size=9",
                                    linewidth=0, facecolor=color))

    ax.text(59, 42, chart["title"], fontsize=27, fontweight="bold", color=ink, va="top", linespacing=1.4)
    ax.text(59, 158, chart["subtitle"], fontsize=9.6, color=ink2, va="top")
    width = (right - left) / len(columns)
    for i, name in enumerate(columns):
        ax.text(left + width * (i + .5), 208, name, fontsize=8.8, color=ink2, ha="center", va="top", linespacing=1.45)
    for r, (label, badge, cells) in enumerate(rows):
        y = grid_top + r * (row_h + gap)
        ax.text(left - 20, y + row_h * (.38 if badge else .5), label, fontsize=9.4, color=ink,
                ha="right", va="center", linespacing=1.35)
        if badge:
            ax.text(left - 20, y + row_h * .86, badge, fontsize=6.6, color=blue, ha="right", va="center",
                    fontweight="bold")
        for i, (kind, main, note) in enumerate(cells):
            x = left + width * i + 4
            box(x, y, width - 8, row_h, fill[kind])
            cx = x + (width - 8) / 2
            if kind == "-":
                ax.text(cx, y + row_h * (.36 if note else .5), word[kind] if note else "not run", fontsize=8.4,
                        color=muted, ha="center", va="center", style="italic")
                ax.text(cx, y + row_h * .68, note, fontsize=7, color=muted, ha="center", va="center")
                continue
            spots = (.25, .54, .81) if note else (.35, .67, 1)
            ax.text(cx, y + row_h * spots[0], word[kind], fontsize=10, color=text[kind], ha="center", va="center",
                    fontweight="bold")
            ax.text(cx, y + row_h * spots[1], main, fontsize=8.8, color=ink2, ha="center", va="center")
            if note:
                ax.text(cx, y + row_h * spots[2], note, fontsize=7.2, color=muted, ha="center", va="center")

    ax.text(59, bottom + 34, chart["finding"], fontsize=13, fontweight="bold", color=ink, va="top")
    ax.text(59, bottom + 66, chart["notes"], fontsize=7.4, color=muted, va="top", linespacing=1.55)
    tile_w = (right - 59 - 60) / 3
    for i, (big, small) in enumerate(chart["tiles"]):
        x, y = 59 + i * (tile_w + 30), bottom + 176
        box(x, y, tile_w, 178, "#f2f2f0")
        ax.add_patch(Rectangle((x + 24, y + 26), 42, 8, color=blue, linewidth=0))
        ax.text(x + 24, y + 75, big, fontsize=21, fontweight="bold", color=ink, va="center")
        ax.text(x + 24, y + 106, small, fontsize=8.2, color=ink2, va="top", linespacing=1.55)
    ax.text(59, height - 32, "First-party measurements  ·  github.com/jimenezcarrero/local-agent-arena",
            fontsize=8.4, color=muted, va="center")
    chart["file"].parent.mkdir(exist_ok=True)
    fig.savefig(chart["file"], facecolor=surface)
    plt.close(fig)
    print("wrote", chart["file"].relative_to(HERE))


if __name__ == "__main__":
    for item in charts():
        if "--table" in sys.argv[1:]:
            for label, _, cells in item["rows"]:
                print(label.replace("\n", ", "), *(f"{k} {m} {n}".strip() for k, m, n in cells), sep=" | ")
        else:
            draw(item)
