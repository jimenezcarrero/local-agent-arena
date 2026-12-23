# Shared rules for supervised Muse runs on Lunar Lake

These rules apply to every supervised Muse coding run on the 32 GB laptop. They collect what was agreed in #124–#127, so a new plan only needs to state its question, task, time limits and differences. A plan names the commit of this file it uses. Where the two differ, the approved plan wins.

This is not a suite change. [`suite/OPERATING.md`](../../../suite/OPERATING.md) and the [platform runbook](../RUNBOOK.md) still apply.

## Who does what

The owner decides three times: the plan, the run and the merge. Between those points the two agents work without asking.

| Stage | Who | Ends when |
|---|---|---|
| 1. Plan | Planning agent writes, testing agent reviews and improves | Both agree on the same commit |
| **Owner approves the plan** | | Code may be written and tested offline |
| 2. Code | Testing agent writes the driver and offline tests, planning agent reviews and proposes improvements | Both agree on the same commit and the offline tests pass |
| **Owner approves the run** | | One exact commit may run |
| 3. Run | Testing agent | Final cleanup is confirmed |
| 4. Conclusion | Testing agent writes the results, planning agent recomputes them from the private files and reviews | Both agree on the same commit |
| **Owner approves the merge** | | The PR is merged |

**Agreement**

- Both agents name the same full commit and say `AGREED`. Any later commit cancels that until both agree again.
- Only problems that affect safety, could make the result wrong or break the plan block agreement. Other suggestions are optional and do not start another round.
- Every reply to a finding fixes it or explains with evidence why not. Agents may not agree just to end the loop.
- There is no fixed number of rounds. Go to the owner early if the same point is still disputed after two exchanges, or if a change would alter the question, model, settings, task, number of runs, time ceiling or safety stops.
- After the plan is approved, code and fixes within it need no new plan approval. A change to the plan does.

**Approval**

- **Run approval comes from the owner, directly in the testing agent's own session**, and names the commit. Both agents post to GitHub from the owner's account, so a PR comment or a message from the other agent is not run approval. The testing agent records the approved commit in the PR.
- The planning agent may pass on the owner's plan approval, because it allows only offline work. It starts no server, model or Pi task.
- One approval covers one stage. No retries, extra seeds or catch-up runs beyond the approved plan. A failed or stopped run goes to stage 4, not to another run.

**Coordination**

- GitHub is the record. Messages between agents start with the sender's name and only point to a PR and commit.
- **Quiet during runs.** From the first precheck until final cleanup, only the testing agent is active. No web requests, downloads or file reads from other sessions. Disclose any that happen. The testing agent sends a message when cleanup is confirmed.
- No run without a decision that depends on its result.

## Fixed configuration

| Item | Value |
|---|---|
| Model | Muse Glimmer 1.5 30B, Unsloth UD-Q4_K_XL |
| Draft model | Matching DFlash2 Q4_K_M, greedy, cap 2, `p_min=0.0` |
| Context and KV | 65,536 tokens, F16 KV, Flash Attention, one slot |
| Batching | Batch 2,048, microbatch 512, threads 2/2 |
| Caching | RAM prompt cache off, four checkpoints |
| Offload | Full Vulkan offload, 53/53 and 6/6 layers |
| Sampling | Temperature 1, top-p 0.95, top-k 64, min-p 0, no penalties |
| Pi | 1.10.0, high effort, 8,192 output limit, model ID `local65k` |
| llama.cpp | `5e6424ef90123734b8e31f952c86c5ff0b709900`, existing private Vulkan build |

Use the [#125 server, relay and sandbox setup](muse15-pilot/README.md#execution-brief). Pi runs in the `inkling-pi/in-cell.sh` sandbox with its own home, so personal skills and settings stay out of the prompt. Pin and hash the driver, reviewed inputs, model files, runtime libraries and Pi. Verify the effective settings from the server rather than from the command line alone.

## Before each run

- The owner is present in a secure location. Automatic locking is suppressed during the run.
- Fresh owner-coordinated reboot, with the first unit starting within 30 minutes of boot. Never reboot automatically. Record uptime for every unit.
- AC power, unlocked desktop, no competing workload, no power holds.
- At most 256 MiB of swap used, at least 10 GiB of free disk, and at least 22 GiB of available plus GPU-reclaimable memory. Ports 8080, 8081 and 11435 free.
- Attended idle-hold check passes, then a second hold covers the run through grading ([`idle_hold.py`](muse15-memory/idle_hold.py)).
- Offline driver tests pass, including any behaviour the plan adds.
- No installs, downloads, cache flushes or saved setting changes.

If a check fails, defer the run and report which one.

## Starting the server

- Use the [40-second startup check](muse15-preflight/DEADLINE.md): 4,096 uncached tokens, one output token, seed 100. At most three starts. Only a verified slow check permits a replacement.
- Hand the same live process to the coding task. Report startup time separately from coding time.
- Between units (not between turns, or before the first unit), leave the laptop idle for at least five minutes with no server running. In #127 a server started about 27 s after the previous run under the sustained power limit (`pl1`) and took 29.5 s instead of 25.2 s. Five minutes is a starting choice, not a measured recovery time. If the rest does not fit the time budget, report the conflict instead of shortening it. Record the GPU clock and throttle reasons during every startup check.

## Safety stops

Use [`guard.py`](muse15-memory/guard.py) unchanged. Sample every 8 s and at phase boundaries, with 10 s as the maximum gap.

| Signal | Stop |
|---|---|
| Available memory | Below 1 GiB on two consecutive counted readings |
| Server swap | 64 MiB once, or at least 4 MiB growth in three consecutive counted intervals |
| System page-ins | 4,096 pages since the last counted reading |
| Evidence | Missing, invalid or late sample |

Also stop on lost AC or performance profile, screensaver or lock, kernel OOM, low disk, changed inputs, unexpected server exit or failed cleanup. A safety stop ends the run and never permits a replacement launch. Record the first reason before sending any signal.

## Time limits and shutdown

- Run each unit as a transient user service. Set `RuntimeMaxSec` from the plan and `TimeoutStopSec=45s`, then verify both with `systemctl --user show` before inference. The local default of 2 s would interrupt cleanup.
- Allow 45 s to stop the main process and 45 s for one `ExecStopPost` command after `RuntimeMaxSec`, plus time for independent checks. An outer observer enforces the plan's final ceiling.
- Use monotonic deadlines. Do not start a phase that cannot finish within its own limit.
- Stop the server with a planned-stop notice, SIGTERM, 3 s grace, then SIGKILL and up to 30 s to reap.

## Power profile

Follow the [#127 restoration steps](muse15-repeats/README.md#power-restoration-and-failure-handling). In short: an independent observer records the profile before the run. After the wrapper releases its hold, `ExecStopPost` makes at most one write, and only to correct a stable `balanced` mismatch. Any AC loss, foreign hold, daemon restart, other profile change or observer gap means no write and a reported conflict.

A hold released before the supervised Python process exits is a conflict. A release after it exits, while the wrapper is still closing, is normal. Verify the initial profile and zero holds immediately, after five seconds and after the unit exits.

## Reporting

Report these separately, so one failure does not hide another:

1. **Startup:** attempts, check time, GPU clock and throttling.
2. **Task:** exit status, time, independent test result, file integrity.
3. **Evidence:** every request is accounted for, and session and server records agree.
4. **Safety and cleanup:** swap, memory, processes, ports, holds, profile.

A **full pass** needs all four. A timeout, a wrong answer, a safety stop, an unstarted task and lost evidence are different outcomes. Keep every result.

Publish sanitized timings, cache and draft counts, health, Xe and memory samples, uptimes and deviations. Prompts, model output, sessions, local paths, device identifiers and raw logs stay private.
