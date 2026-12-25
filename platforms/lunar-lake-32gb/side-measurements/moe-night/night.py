"""One approved night: Arena 4 at 32K, three Swift setups on the same seeds, then Q3_K at 131K."""
import argparse
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "moe-next"))
import models      # noqa: E402
import long        # noqa: E402

rules, session, decision = long.rules, long.session, long.decision
CEILING = 8 * 60 * rules.MINUTE
SETUPS = {"swift": ("swift", "none"), "swift-mtp": ("swift", "draft-mtp"), "q3k": ("q3k", "none"),
          "qwen": ("qwen", "none")}
# 131K comes last: it uses the most memory, and a safety stop there must not cost the other parts.
ROWS = (long.arenas(["q3k", "qwen"], [4], (101, 102, 103), 32768)
        + long.arenas(["swift", "q3k", "swift-mtp"], [1, 2, 3, 4], (104, 105, 106))
        + long.arenas(["q3k"], [4], (101, 102, 103), 131072))


class Night(long.Long):
    def setup(self, row):
        return rules.Arm(long.name(row), *SETUPS[row[1]], 0)

    def run(self):
        for row in ROWS:
            arena, model, seed, context = row
            self.results[long.name(row)] = dict(
                arena=arena, model=model, seed=seed, context=context, outcome=decision.MISSING,
                reason="not measured", task_s=0, turns=[])
        self.arena_runs(ROWS)


def unit_command(root, state, deadline, epoch, now, **_):
    command = long.unit_command(root, state, deadline, epoch, now)
    command[command.index(str(models.HERE / "long.py"))] = str(HERE / "night.py")
    return command


def worker(arguments):
    session.Session, session.summary = Night, long.summary
    session.main(arguments)


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1] == "worker":
        worker(sys.argv[2:])
        sys.exit()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("prepare").add_argument("run_directory", type=Path)
    go = commands.add_parser("run")
    go.add_argument("run_directory", type=Path)
    go.add_argument("revision")
    go.add_argument("--unattended-approved", action="store_true", required=True)
    args = parser.parse_args()
    folder = models.pins.private_root(args.run_directory)
    if args.command == "prepare":
        long.check.link_table(Path.home())
        long.start.settings = lambda _: dict(session=0, dropped=[])
        long.start.prepare(folder, 0)
    else:
        long.start.verify_runtime(folder)
        long.start.launch.unit_command = unit_command
        rules.CEILING = CEILING
        long.start.launch.run(folder, args.revision)
