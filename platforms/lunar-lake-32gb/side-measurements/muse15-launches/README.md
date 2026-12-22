# Muse Glimmer 1.5: does slow prefill recur across fresh Vulkan launches?

**Completed 2026-12-22.** [Results and audit](RESULT.md): retain cap 2.
Slow prefill recurred at cap 2 despite high clocks and GPU activity.
The approved design follows.

In
[PR #121](https://github.com/jimenezcarrero/local-agent-arena/pull/121),
cap 4 took 33.4% less decode time than cap 2 but 5.6× as long to prefill.
Even at fixed cap 8, 4K prefill varied from 30 to 84 seconds across
launches. The discarded warm-up showed the same pattern. Offload and
buffer sizes matched. A single server per policy confounded launch state
with the policy. Keep cap 2 / microbatch 512 as the reference.

## Six launches

Run three adjacent blocks **(2, 4), (4, 2), (2, 4)** in that order.
Every number is a separate, serial, fresh llama-server process, including
adjacent identical caps. Use ordinal-specific directories. Close the prior
server, verify free ports and recheck headroom before proceeding. No cache
flushes, clock changes, replacement launches or adaptive reordering.

Each launch uses the exact #121 4K speed workload: cold 4,096-token
warm-up (seed 100) then three cold/follow pairs (101, 102, 103), 4,096
and 4,224 inputs, 128 generated each. Require all seven ordered input
hashes to match cell 1 in #121. Total: 42 requests, 18 scored pairs.
Only cap changes. No microbatch sweep, depth, tools, Pi or arena runs.

## Execution brief

Use the [pinned #121 protocol](https://github.com/jimenezcarrero/local-agent-arena/blob/a5a1a5b05c8baaf04c353dceaef042f1fa61f931/platforms/lunar-lake-32gb/side-measurements/muse15-tuning/README.md)
for setup, exact server/client commands, validation and safety. This plan
replaces its schedule, selection and deadlines. Fresh private root, umask
077, clean detached suite `85626fcfbdcc316c7300b3c88277eb2f9a3d04f6`,
llama.cpp `5e6424ef90123734b8e31f952c86c5ff0b709900`, tuning checkout
`a5a1a5b05c8baaf04c353dceaef042f1fa61f931` and separately reviewed
clock sampler. Verify Unsloth UD-Q4_K_XL, Q4_K_M assistant, runtime,
libraries, template, suite and probe hashes against #120/#121 before
inference. Record driver and sampler hashes, Mesa and Vulkan budget.
Parallelize independent setup checks only; use existing files and build.

Substitute `STAGE=speed DEPTH=4096 C=65536 U=512 P=0.0 S=greedy`
and `N` from the schedule. Clear inherited `LLAMA_ARG_*`. Verify live
argv and owner, constructor cap and confidence, Intel Vulkan 53/53 and
6/6, FA, F16 KV, batch 2048, threads 2/2, one speculative slot, four
checkpoints, RAM prompt cache off, rendered strength 256, sampler, seeds
and limits via startup, props and active slots. Check task order, final
timings, full cold prefill, positive reuse and draft proposals, cache +
prompt counts, acceptance, stops and replay against logs. Record startup
free GPU memory at both reports, buffer sizes, offload and warnings.

## Clock, activity and memory evidence

Start `python3 -B clocks.py --pid-file "$CELL/server.pid"` before each
server, writing private JSONL until shutdown. Atomically publish the
child PID immediately after spawning it. Sample both Xe domains once
per second, including idle
zeros. Keep actual (`act_freq`) distinct from requested (`cur_freq`) MHz,
limits and throttle flags/reasons. These reads are sequential, not atomic.
Check the sampler before launch and throughout. Have a dedicated reader
drain the unchanged probe's flushed stdout pipe. Timestamp each result
line on arrival with `time.monotonic_ns()` before parsing or writing it.
Estimate submission by subtracting `elapsed` in matching units. Receipt
includes small serialization and pipe delays; record task IDs and
cross-check against server order and durations.

For warm-up and each measured cold request report a **prefill estimate**
from samples wholly inside `[submission + 1 s, submission + prompt_ms
− 1 s]` with units converted. Cross-check against first-token timing.
This window approximates server work, not exact GPU kernel boundaries.
Report counts, median and range of actual/requested clocks, fraction
zero and throttled, plus the full request separately. Keep domains
separate. Record sample gaps and read durations. Treat missing evidence,
gaps over 3 s during inference or fewer than ten samples in any cold
prefill window as infrastructure interruptions. Compare slow and normal
launches within each cap where possible; clock association alone cannot
establish cause. If all launches are alike the split remains unexplained.

For the same windows, difference server user + system CPU ticks from
`/proc/PID/stat` and divide by ticks/second and elapsed seconds to give
mean cores used. Capture every server `drm-cycles-*` and
`drm-total-cycles-*` via fdinfo once per second, deduplicating by
`drm-client-id` within this single-GPU process. For each engine and
continuing client, report summed busy deltas / summed total deltas over
adjacent samples in the window. Report missing denominators as unavailable,
not zero; retain raw deltas. Flag counter resets, zero denominators and
client changes; exclude those intervals from ratios. Do not equate
activity with clock rate or sum percentages across engines. Require CPU
and DRM busy counter coverage during inference. Keep client IDs private.

Call `clocks.memory_snapshot()` immediately before spawning and again at
readiness. Compare `/proc/buddyinfo` free block counts by zone and order
(block bytes = page size × 2^order) and `/proc/vmstat` `compact_*`
deltas. These are system-wide; fragmentation is a hypothesis. Record
the `DFlash target features via ...` startup path per launch. All eight
saved #121 logs reported device buffer, including the slow launches.

## Analysis fixed before execution

- Flag **slow** iff warm-up `prompt_ms > 40000` (server prefill alone).
  Finish every flagged launch. Report all launches, slow counts per cap,
  warm-up versus measured cold medians and threshold disagreements.
  Never reclassify based on scored timings.
- Per seed: D = summed decode ms, F = cold prompt ms, W = combined
  wall seconds, H = follow-up wall seconds. Exclude warm-up from scores.
  Use the median of the three seeds per launch. Publish all pairs and
  within-block cap-4 / cap-2 ratios, both for all blocks and separately
  for blocks with **both** launches normal. Never rematch across blocks.
- Require all six launches complete and at least two normal blocks for
  a conditional comparison. In a block, cap 4 passes if D ≤ 95% of
  cap 2, D wins strictly on ≥2/3 matched seeds, W ≤ baseline and H ≤
  105% of baseline. Require passes in a strict majority of normal blocks
  (2/2 or ≥2/3), using unrounded values. Otherwise retain the reference.
  Even a pass is only a candidate for later validation. A slow launch
  may itself be cap-dependent; report the all-block result alongside
  the conditional one and make no general speed claim. Seeds within
  a launch are not independent launch replicates. Report D descriptively
  for all six launches regardless of flag. **No cap decision is a valid
  outcome.** If the historical 4/8 slow rate held independently, the
  probability of two or more normal blocks would be only 15.625%.

## Limits and cleanup

Estimate 21–66 minutes from observed cells (3 × 641 s + 3 × an
estimated 669 s ≈ 65.5 min if all slow). Proposed hard limit **90
minutes** from unit start: setup by minute 5, inference ends at minute
85, cleanup by 90. At cutoff terminate owned children and preserve
partials. No retries, resume or ranking incomplete runs.

Require AC, temporary performance hold and sleep inhibitor, free ports
8080/8081/11435, ≥10 GiB disk, ≥22 GiB available + GPUReclaim before
each launch and readable persistent kernel journal. Sample #121 health
metrics at boundaries and at least every 10 s; check health hourly.
Require ≥2 GiB available at readiness. End a launch on allocation
failure, server swap or two consecutive samples below 1 GiB. Stop on
baseline failure; continue independent launches after a classified
cap-4 failure only if safe. Stop on AC/profile loss, OOM, low disk,
drift, unexpected exit, evidence loss or infrastructure trouble.
Startup ≤300 s, request ≤600 s, socket inactivity ≤300 s.

Verify ports, sampler and server exit, released holds and restored
initial profile. Audit and publish sanitized request, launch, clock,
resource and failure evidence for review. Keep prompts, raw logs,
local paths and device identifiers private.
