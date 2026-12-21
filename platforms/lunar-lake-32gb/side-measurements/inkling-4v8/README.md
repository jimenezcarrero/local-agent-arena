# Inkling 2 Mini: four or eight checkpoints at 131072?

**Use four for memory headroom on this laptop.** Both caps passed 6/6
Arena 4 sessions. Four reduced peak sampled server RSS in all six matched
pairs, by a median **500 MiB** (425–876 MiB). Neither cap showed server
swap in the samples. There was no consistent speed advantage.

| Pi | Cap | Passes | Median s | Decode tok/s | Peak RSS (GiB) | Min available (GiB) |
|---|---:|---:|---:|---:|---:|---:|
| 0.80.10 | 4 | 3/3 | 600 | 10.78 | 1.58 | 3.17 |
| 0.80.10 | 8 | 3/3 | 601 | 10.51 | 2.07 | 2.48 |
| 1.10.0 | 4 | 3/3 | 666 | 10.18 | 1.55 | 2.70 |
| 1.10.0 | 8 | 3/3 | 606 | 10.56 | 2.37 | 2.27 |

The largest slot reached 49,492 tokens. No request restored a checkpoint
or forced full prompt reprocessing. Sessions with long rewinds could
benefit from keeping more history. See the [paired results and audit](RESULT.txt)
for the different work at seed 101, the review pause and the brief loss
of AC. [Ledger](evidence/results.txt) · [Attempts](evidence/attempts.json) ·
[Groups](evidence/groups.json) · [Per-session logs](evidence/arena4/)

## Why repeat the four-checkpoint arm?

The [previous experiment](../inkling-pi/RESULT.txt) compared 32 with 4
checkpoints on a 32 GB Core Ultra 5 238V (Arc 130V). It left the conversation
cache enabled, used DFlash2 alone and omitted the vision projector. The
[upstream recipe](https://github.com/omacom/omarchy-local-ai/blob/4325c699946ebf5d6ef7f839ba697bcecd3aca52/recipes/inkling-2-mini-llamacpp.toml)
now uses eight checkpoints and disables that separate cache at 131072.
We measured a fresh four-checkpoint control to isolate the effect of this limit.
This comparison cannot tell us whether disabling the conversation cache
or adding `ngram-mod` helped independently.

## What changes

Only `--ctx-checkpoints` varies within a pair. Both arms use `--cache-ram 0`,
one slot, F16 KV, Flash Attention, microbatch 1024, DFlash2 capped at two
and `ngram-mod` with min 24 / max 128. The BF16 vision projector is loaded
in both; the Arena 4 prompts are text. The model, projector, drafter and
patched Vulkan image are the [same artifacts as before](../inkling-pi/files.txt).
The prior load-only measurements do not measure these configurations.

| Seed | First Pi and cap order | Second Pi and cap order |
|---|---|---|
| 101 | 0.80.10: 8 → 4 | 1.10.0: 4 → 8 |
| 102 | 1.10.0: 8 → 4 | 0.80.10: 4 → 8 |
| 103 | 0.80.10: 8 → 4 | 1.10.0: 4 → 8 |

Each of the 12 sessions gets a fresh server, Pi home and fixture. Both Pi
versions declare 131072 context, an 8192 output cap and default compaction.
Sampling: temperature 1, top-p 1, top-k 0, min-p 0, repeat penalty 1.
The installed daily Quadlet is outside the experiment. The launcher uses
the existing internal Podman network and publishes only on host loopback
port 8080. Other containers on that network can reach the server.

## How to read the evidence

1. Check all four Arena 4 outcomes (pytest, both anchors, `FUNCTIONS.md`),
   guard integrity, eight turn exits, length stops, server restarts and
   kernel OOM coverage. Keep failures. Report interrupted, invalid or
   uncovered runs separately. No retries for model failures.
2. Compare peak sampled server RSS and swap, resident GPU GTT, minimum
   system `MemAvailable` and full memory pressure (PSI avg10). The desktop
   competes for the same memory; do not add RSS and GTT as independent RAM.
   Ten-second samples can miss short spikes.
3. Check how many checkpoints were created, whether any were restored and
   whether a missing checkpoint forced full prompt reprocessing. Compare
   prefill work, tool counts, duration and generation rate by Pi version.
   Decode rate is `sum(eval tokens - 1) / sum(eval seconds)` over complete
   request timings. Compare matched seeds, not just pooled rates. Equal
   seeds do not ensure equal agent work. The window is a capacity, not a
   promise to fill it.

The original run checks AC, performance profile, at least 22 GiB effective
headroom, over 10 GiB disk and free ports 8080/11435 between sessions. It
stops on three consecutive battery samples, changed inputs, a partial cell,
bad launch or missing settings evidence. Audits run after each pair; an
interruption, guard violation or unknown OOM coverage stops the queue for
review. Health checks run hourly. No privileged cache flush or RAPL access.

## Reproduce outside the checkout

Read [OPERATING.md](../../../../suite/OPERATING.md) and the
[Lunar Lake runbook](../../RUNBOOK.md) first. Use an existing local setup
with the pinned Omarchy image, model files, Vulkan render device, readable
kernel journal, bubblewrap, both Pi binaries and the private pytest environment
from the [Pi bridge](../ornith-pi-bridge/). The example assumes that environment
is in `~/bench-runs/ornith-pi-bridge`. Start at the repository root on the
revision containing this directory. Use a fresh run directory each time.

```bash
set -eu
umask 077
run=$(mktemp -d "$HOME/bench-runs/inkling-4v8.XXXXXXXX")
src=platforms/lunar-lake-32gb/side-measurements
git worktree add --detach "$run/source" 42dea427917a8ead2463fc608609fa17828ebe04
cp "$src/inkling-4v8/"{ab,ac}.py "$run/"
cd "$run"
mkdir -p bin data/slots tuning
ln -s ../ornith-pi-bridge/pi pi
ln -s ../ornith-pi-bridge/.venv .venv
impl=source/$src/inkling-pi
ln -s "../$impl/in-cell.sh" bin/pi
ln -s "../$impl/in-cell.sh" bin/python3
ln -s /usr/bin/false bin/sudo
ln -s "../$impl/"{config.py,server.sh,tune.py} tuning/
ln -s "../$impl/evidence/tuning/selected.json" tuning/selected.json
/usr/bin/python3 -B ab.py --check
systemd-run --user --unit=inkling-4v8 --collect --service-type=exec \
  --working-directory="$run" --property=UMask=0077 --property=TimeoutStopSec=55s \
  --property="StandardOutput=append:$run/data/queue.log" --property=StandardError=inherit \
  /usr/bin/python3 -Bu ac.py
```

`--check` verifies inputs without starting inference. `ac.py` waits up to
two hours for AC, then requests a performance hold and inhibits sleep, idle
and lid handling. A power-source change can cancel the hold. Check
`powerprofilesctl get` and `powerprofilesctl list-holds` after the run
against the initial state. The transient user service is independent of the
launching terminal. Stay logged in. Stop it with `systemctl --user stop
inkling-4v8.service`. The driver handles SIGHUP, SIGINT and SIGTERM by
unwinding the runner process group and stopping the invocation's container.
After a hard kill, inspect Podman and port 8080 before resuming.

Keep `data/` private: it contains Pi sessions, workspaces and host-specific
details. Inspect `data/attempts.json` and
`data/groups.json` against the ledger, logs and audits before interpreting.

### Interruptions and resumes

The replay driver moves each attempt's `telemetry.jsonl` and `slot.json`
into `data/arena4/<label>/` when the runner exits, including on a handled
interruption. The driver defers SIGHUP, SIGINT and SIGTERM until both moves
finish. Summaries read only that directory.

If no `RESULT` was recorded, inspect and archive the whole partial directory
outside `data/` before any authorized rerun. A hard kill, a failed move or
an early exit before directory creation can leave `data/telemetry.jsonl` or
`data/slots/<label>.json` behind. The driver refuses to reuse those files.
Preserve them with the interrupted attempt. Never clear a recorded result
to retry a model failure.

## Provenance

| Sessions | Driver | Inputs |
|---|---|---|
| 1–3, before review | `fe81e83` | [Original plan](evidence/plan.json) |
| 4–12, after review | `963a8ee` | [Continuation plan](evidence/resume-plan.json) |

Both plans describe the entire schedule. The [continuation record](evidence/continuation.json)
maps each label to its actual driver and records the plan hashes before
shortening home paths to `~`. The first three sessions were retained after
the following checks, rather than rerunning or replacing them:

1. Recheck all six input artifacts and the 16 unchanged harness files.
   The revised driver reads the [published baseline](../inkling-pi/evidence/plan.json),
   byte-identical to the private baseline after shortening home paths.
   Both plans agree on every job, flag, image, recipe and suite revision.
   The review fixes change shutdown handling and where captures are stored.
2. Leave the original directory intact. Copy the completed cells and ledger
   into a separate run directory. Omit the empty fourth directory used to
   stop the queue. Split the original telemetry into three contiguous blocks
   by label (80, 69 and 70 samples) and copy the matching slot files. Joining
   the blocks in schedule order reproduces the original file byte for byte.
3. Check all 24 turn exits, settings, guards, restarts and kernel OOM coverage.
   Each session had one server and one Pi session. Both drivers produced
   identical per-session and grouped summaries for all three attempts,
   including 94 timed requests. The reviewed driver recognized exactly three
   completed labels and started with the fourth.

The [queue extract](evidence/queue-extract.txt) shows the stop at the empty
fourth directory, then the approved continuation. The pause between the
last sample of session 3 and the first of session 4 was **17m32s**. It falls
inside the Pi 1.10.0, seed 101 pair, between sessions. [RESULT.txt](RESULT.txt)
also reports seeds 102 and 103 alone, which use only the reviewed driver.
For independent replication use a fresh directory and all 12 sessions.
