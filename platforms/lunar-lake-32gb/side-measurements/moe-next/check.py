"""Short check of the next models: prepare a private folder, or run one approved check."""
import argparse
from dataclasses import replace
import os
from pathlib import Path
import sys
import time

import models
import launch
import power
import tabs

driver, pins, rules = models.driver, models.pins, models.rules
# Means of Inkling's two arms in the third full screen run (8a635d7), same build, corpus and context.
INKLING = (54.0, 119.2)
SCREEN_UNIT = launch.unit_command


def verdict(result):
    """What the owner needs to choose from. Speed and tab edits are reported, not judged here."""
    if result.get("status") == "not measured":
        return "not measured"
    if result.get("setup") == "failed" or result.get("memory_miss"):
        return "does not run"
    probes = result.get("probes", [])
    if False in probes:
        return "tool misses"
    if not rules.eligible(result) or probes != [True] * 13 or len(result.get("tabs", [])) != len(tabs.CASES):
        return "incomplete"
    return "works"


class Check(driver.Runner):
    def request_cap(self, arm):
        return 240

    def check_request_server(self, server, *, live_check=False):
        # One crashing model must not cost the others their turn.
        super().check_request_server(server, live_check=True)

    def run(self):
        # The same corpus as the earlier screen, so that its Inkling times stay comparable.
        if pins.git(pins.REPO, "rev-parse", "HEAD:suite") != rules.TOOL_CORPUS_TREE:
            raise driver.HardStop("corpus differs from the earlier screen")
        self.prepare_corpus()
        self.results = {arm.name: {"status": "not measured"} for arm in models.ARMS}
        for index, arm in enumerate(models.ARMS):
            if arm.draft == "chosen":
                family = "swift" if arm.name == "q3k" else "ornith"
                arm = replace(arm, draft=rules.draft_choice(self.results[f"{family}-plain"],
                                                            self.results[f"{family}-mtp"]))
            # Later arms are dropped rather than shortened.
            if time.monotonic() + (rules.REST if index else 0) + arm.seconds > self.cutoff:
                return
            if index:
                reset = self.rest(arm)
            else:
                reset = self.reset_table(arm, time.monotonic() + rules.TOOL_RESET)
            self.results[arm.name] = self.arm(arm, reset)
            self.results[arm.name]["draft"] = arm.draft

    def summary(self):
        rows = {}
        for name, result in self.results.items():
            speed = rules.speed(result) if rules.eligible(result) else None
            rows[name] = dict(verdict=verdict(result), draft=result.get("draft"),
                              against_inkling=speed and [a / b for a, b in zip(speed, INKLING, strict=True)],
                              tools=sum(result.get("probes", [])),
                              tabs=result.get("tabs", []).count("pass"))
        return INKLING, rows


def unit_command(root, state, deadline, epoch, now, **_):
    command = SCREEN_UNIT(root, state, deadline, epoch, now)
    command[command.index(str(launch.HERE / "driver.py"))] = str(models.HERE / "check.py")
    command[command.index("Attended local MoE screen")] = "Attended local model check"
    return command


def link_table(home):
    """The Q3_K file uses the lookup table that is already on disk."""
    table = home / "models" / models.FOLDERS["table"] / models.FILES["table"][0]
    alias = pins.shard(home / "models" / models.FOLDERS["q3k"] / models.FILES["q3k"][0])
    if not alias.is_symlink():
        alias.symlink_to(Path("..") / table.parent.name / table.name)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "worker":
        driver.Runner = Check
        driver.worker(Path(sys.argv[2]), Path(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5]), int(sys.argv[6]))
        sys.exit()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("run_directory", type=Path)
    go = commands.add_parser("run")
    go.add_argument("run_directory", type=Path)
    go.add_argument("revision")
    go.add_argument("--attended", action="store_true", required=True)
    args = parser.parse_args()
    folder = pins.private_root(args.run_directory)
    if args.command == "prepare":
        link_table(Path.home())
        power.persist(folder / "manifest.json", pins.make_manifest())
    else:
        launch.unit_command = unit_command
        launch.run(folder, args.revision)
