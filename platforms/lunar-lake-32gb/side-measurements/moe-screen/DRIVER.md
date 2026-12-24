# MoE screen driver

The [screen plan](README.md) defines the schedule, admission rules and verdicts.
From the repository root, the offline rehearsal is:

```sh
/usr/bin/python3 -B -m unittest discover -s platforms/lunar-lake-32gb/side-measurements/moe-screen -v
```

The test server listens on an ephemeral loopback port and returns fixture
responses. The tests do not start a model or change power or idle settings.
`weight-totals.json` records unrounded tensor bytes from the pinned GGUF
headers; `layers` includes Inkling's expanded loop slots but excludes the output
layer. The runtime logs and checks the output assignment separately.

## Attended entry point

Use only after the stage 2 agreement and direct owner approval for the exact
commit in the executing session. Use a fresh checkout and an empty,
owner-only directory outside the repository. The `approved` file is the
operator's record of that approval; it contains the full commit hash.

```sh
screen=platforms/lunar-lake-32gb/side-measurements/moe-screen
/usr/bin/python3 -B "$screen/pins.py" "$run_directory"
/usr/bin/python3 -B "$screen/launch.py" "$run_directory" "$approved_revision" --attended
```

The first command prepares a private manifest from the existing runtime and
headers. The second verifies input hashes before the session clock starts.
Run the launch command once; never remove its `started` marker to retry.
Admission still requires the owner's presence, AC, a fresh owner-coordinated
boot and no competing workload. There is no interactive prompt during a run.

For the separately approved 15-minute live check, use a fresh private
directory, record the exact revision in `check-approved` instead of
`approved`, and add `--live-check` to the launch command. The second live
check requires a fresh reboot and startup within 30 minutes. Its summary
reports setup outcomes, not full screen verdicts.

For the separately approved 32-minute tool-only run, use a fresh private
directory, record the exact revision in `tools-approved`, and add
`--tool-only` instead. Use a fresh reboot. `tool-verdicts.json` is written
after cleanup and cannot report a pass without verified cleanup.

The private directory contains per-arm evidence, `summary.json` for verdicts,
and `complete.json` for the overall stop and cleanup status. Only sanitized
results are suitable for the PR. The offline rehearsal cannot establish live
placement, actual SSD reads and cache residency, speculative decoding on this
build, inference behavior, or live hold release and restoration.
