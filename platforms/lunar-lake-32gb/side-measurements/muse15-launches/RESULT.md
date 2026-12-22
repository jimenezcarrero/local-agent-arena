# Muse launch variability — Lunar Lake, 2026-12-22

**Retain greedy DFlash2 cap 2, microbatch 512.** Cap 4 passed one of
two normal blocks; the approved rule required both. The prefill slowdown
recurred at cap 2. In that launch, the GPU compute engine stayed busy
and its clock was higher than in the two normal cap-2 launches. Neither
low GPU clock speed nor extended GPU idle time explains the observation.
The cause remains unknown.

## All six launches

Seconds, in launch order. Warm is the discarded 4K prompt time alone.
The remaining columns are separate medians across the three matched
seeds: cold prefill (F), summed decode for 256 generated tokens (D),
combined client time (W) and cached follow-up time (H).

| Launch | Cap | Warm | F | D | W | H |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 2 | 26.59 | 27.40 | 25.62 | 55.48 | 13.41 |
| 2 | 4 | 25.87 | 30.08 | 25.67 | 57.86 | 14.51 |
| 3 | 4 | 31.12 | 30.85 | 25.56 | 58.61 | 14.51 |
| 4 (slow) | 2 | 142.94 | 142.90 | 22.70 | 169.90 | 15.46 |
| 5 | 2 | 26.10 | 29.79 | 28.33 | 60.43 | 16.11 |
| 6 | 4 | 31.68 | 31.22 | 25.55 | 59.39 | 14.44 |

Warm-up prefill exceeded 40 s in 1/3 cap-2 launches and 0/3 cap-4
launches. All 18 scored cold prompts agreed with their launch's flag.
In launch 4 they took 142.90, 142.43 and 143.55 s; the immediately
following **same-cap** launch took 29.73, 29.79 and 29.92 s. Yet launch
4 had the shortest median decode. Cap alone cannot account for this
split. There was no slow cap-4 launch here for a within-cap comparison.

### The earlier 33% decode gain did not repeat

[PR #121](https://github.com/jimenezcarrero/local-agent-arena/pull/121)
compared a slow-prefill cap-4 launch (median D 18.34 s) with a normal
cap-2 launch (27.54 s). Here all three cap-4 launches had normal prefill
and median D of 25.55–25.67 s. The earlier sensitivity calculation
replaced cold prefill while holding decode fixed. These measurements
undercut that assumption: even at fixed cap, slow prefill coincided
with faster decode. The hypothetical 13% and 8% wall-time gains in
#121 should not be used as forecasts.

The six scored requests per launch generated 768 tokens. At each cap,
accepted and proposed totals matched across launches, including the
[earlier cells](https://github.com/jimenezcarrero/local-agent-arena/blob/a5a1a5b05c8baaf04c353dceaef042f1fa61f931/platforms/lunar-lake-32gb/side-measurements/muse15-tuning/requests.jsonl).
Estimated ms per verification step = total `predicted_ms` divided by
generated minus accepted tokens. Historical values are descriptive only.

| Cap | Accepted / proposed | Slow prefill: ms/step | Normal prefill: ms/step |
|---|---:|---|---|
| 2 | 471 / 576 | 225 (launch 4) | 258, 284 (launches 1, 5); 261 (#121 cell 1) |
| 4 | 553 / 821 | 250 (#121 cell 3) | 345, 345, 350 (launches 2, 3, 6) |

All three full follow-ups in launch 4 had median GT0 clocks of 1,850 MHz.
In launches 2, 3, 5 and 6 they ranged from 1,150 to 1,350 MHz with
throttling in most samples. These windows include cached prompt work.
Fast prefill may leave less power available for decode, inflating the
apparent advantage of a slow-prefill launch. #121 had no GPU clock
measurements, so this explanation for its result remains a hypothesis.

### Cap 4 / cap 2 ratios

Ratios of unrounded launch medians. Wins count lower D at matched seeds.
Pass requires D ≤ 0.95, ≥2 wins, W ≤ 1 and H ≤ 1.05.

| Block | Launches (4 / 2) | D | F | W | H | Wins | Pass | Both normal |
|---|---|---:|---:|---:|---:|---:|---|---|
| 1 | 2 / 1 | 1.0022 | 1.0981 | 1.0428 | 1.0821 | 1/3 | No | Yes |
| 2 | 3 / 4 | 1.1260 | 0.2159 | 0.3450 | 0.9385 | 0/3 | No | No |
| 3 | 6 / 5 | 0.9019 | 1.0481 | 0.9827 | 0.8965 | 3/3 | Yes | Yes |

All blocks: 1/3 passed. Normal subset: blocks 1 and 3 only, 1/2
passed. Block 2's much lower W for cap 4 came with *higher* D. No
rematching or historical pooling. Three seeds on a server are not
three independent launches. Six launches cannot establish the frequency
or cap dependence of slow starts, or predict coding performance.

The normal blocks differed in power limiting. In block 1, PL4 was the
only limit observed during launch 1's warm-up and first cold prefill.
Paired D rose from 21.48 to 25.62 to 29.64 s across different seeds.
Launch 2 reported PL1 in every scored cold prefill sample. This may have
favored cap 2. In block 3 both launches were mostly power-limited during
cold prefill. Cap 4 reduced D by 9.8%, W by 1.7% and H by 10.4% there.
That single block does not override the predeclared comparison.

## What differed during prefill?

Each entry is the median of three scored cold-window summaries. GT0
requested clock was 1,850 MHz by the same measure throughout. CCS is
the busier server client's compute engine busy/total cycle ratio, not
whole-device utilization. CPU is server user + system time in cores.
Throttle is the fraction of samples with GT0 throttle status asserted.

| Launch | GT0 actual MHz | Throttle | CCS busy | CPU cores | Free GPU MiB at selection | Compaction stalls |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 1,550 | 80.0% | 99.21% | 0.187 | 16,567 | 147 |
| 2 | 1,450 | 100% | 99.19% | 0.183 | 8,615 | 83 |
| 3 | 1,500 | 89.7% | 99.54% | 0.174 | 7,208 | 22 |
| 4 | 1,850 | 5.7% | 99.84% | 0.168 | 21,286 | 35 |
| 5 | 1,450 | 100% | 99.09% | 0.181 | 21,300 | 4 |
| 6 | 1,450 | 90.0% | 99.53% | 0.172 | 21,211 | 8 |

The slow launch was busy at high clocks with **less** GPU throttling.
This is consistent with GPU stalls, for example waiting on memory,
but busy cycles cannot distinguish those stalls from useful computation.
CPU use was low throughout. GT0 reported PL1 and PL4
limits during the run. Clock and throttle reads are sequential snapshots.

Launches 4 and 5 had similar free GPU memory and 2,151 versus 2,260
free order-10 Normal-zone blocks before launch. Both had zero such
blocks at readiness. System-wide compaction stalls increased by 35
versus 4 during startup, but normal launch 1 had 147. These snapshots
do not establish fragmentation or physical placement as the cause.
All launches used device-buffer DFlash features and identical reported
buffer sizes. No switch to host feature copies was observed.

## Audit and data

Approved [protocol](README.md) at `26f00d4`, pinned #121 client and
#120 suite, Mesa 26.3.1. Setup Vulkan budget 9.06 GiB; this transient
reading differs from reclaimable system headroom. Six fresh serial
servers, 12:19:19–12:49:33 CET (30 min 14 s including setup and
shutdown). No retries, skipped requests or cutoff. All 42 requests
matched the ordered #121 input hashes. Checked slot and task order,
seeds, sampling, 128-token generations, cache offsets, untruncated
stops, draft counters and final timing objects against server records.
Follow-ups reused 4,103–4,138 tokens, no original-prefix replay or
observed restore. Both contexts reported 65,536 tokens, FA, batch
2048/512, Vulkan 53/53 and 6/6, F16 KV, two threads, one speculative
slot, four checkpoints and disabled RAM prompt cache. Template hash,
strength 256 and constructor cap/confidence matched. Startup warnings
covered loopback API defaults, token attributes, idle-slot cache and
reasoning preservation; no logged fallback.

- [Manifest](manifest.json): setup hashes (including private driver
  and helpers), sampler, template and shared buffer sizes.
- [Requests](requests.jsonl) and [pairs](pairs.jsonl): cell = launch,
  ordinal 1 = warm-up. D and F in ms, W and H in seconds.
- [Launches](launches.jsonl): timing offsets from unit start, peaks,
  both free GPU readings, free block counts by ascending order and
  system compaction deltas from prelaunch to readiness.
- [Windows](windows.jsonl): 42 full requests and 24 estimated prefill
  windows including warm-ups. Arrival of flushed result minus elapsed
  estimates submission. Trim 1 s from both ends of prompt processing;
  include only wholly enclosed samples. TTFT differed from prompt
  time by <23 ms. Each GT clock tuple is min/median/max MHz including
  zeros. `zero` and `throttled` are fractions. Engine arrays per
  anonymous client, sorted by descending CCS busy delta within each
  window: `[busy delta, total delta, ratio, excluded intervals]`.
  Ratios use summed adjacent deltas. No client changes, resets or
  invalid denominators in these windows. CPU uses elapsed time between
  first and last sample starts. 1,808 samples including startup and
  shutdown, maximum start gap 1.001 s rounded up, longest sequential
  read 591 ms, at least 22 samples per prefill window. Windows are
  estimates, not kernel traces.

233 health samples, maximum gap 8.81 s rounded up. AC and performance
hold throughout sampling; minimum prelaunch headroom 22.96 GiB,
minimum available 3.27 GiB, peak resident GTT 18.37 GiB, peak package
temperature 79 °C. No CPU throttle increment, sampled server swap or
kernel OOM kill. System swap activity occurred (76 pages in, 211,380
out); peak full memory PSI avg10 1.46%. Verified inactive unit, servers
and sampler stopped, ports clear, holds and inhibitor released and
initial balanced profile restored.
