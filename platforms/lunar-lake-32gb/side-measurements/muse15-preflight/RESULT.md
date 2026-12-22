# Muse startup check: six fresh launches on Lunar Lake

**Nominate the full 4K check for further testing.** The one-token
diagnostic and the next independent 128-output-token request agreed on
all six launches. Both validation classes occurred. Only one launch
was slow, so these data cannot establish a dependable miss rate,
restart success rate or stability over a long coding session.

## Classification and progress

Seconds. Classify on server prefill **strictly over 40 s**, not wall
time. Halfway is client elapsed at the first qualifying progress event
(2,048 uncached tokens on every launch). Estimate doubles that event's
server time. Remaining is client time from that event to completion.
Every check ran to completion before validation.

| Launch | Halfway | Estimate | Check prefill | Remaining | Validation prefill | Check / validation |
|---|---:|---:|---:|---:|---:|---|
| 1 | 65.980 | 131.954 | 134.218 | 68.241 | 133.579 | slow / slow |
| 2 | 11.719 | 23.432 | 25.010 | 13.294 | 24.485 | normal / normal |
| 3 | 14.287 | 28.566 | 27.745 | 13.462 | 25.654 | normal / normal |
| 4 | 14.843 | 29.680 | 29.364 | 14.524 | 28.535 | normal / normal |
| 5 | 14.494 | 28.982 | 30.000 | 15.508 | 26.563 | normal / normal |
| 6 | 14.838 | 29.670 | 30.794 | 15.958 | 27.343 | normal / normal |

| Check ↓ / validation → | Slow | Normal |
|---|---:|---:|
| Slow | 1 | 0 |
| Normal | 0 | 5 |

No false normals or false slows. Halfway estimates also had zero
threshold disagreements with either final timing. All 30 progress events
are retained. The slow launch's halfway message arrived **after** 40 s;
its 68.24 s remaining is potential time to investigate, not measured
savings. Cancellation, recovery and shorter prompts were not tested.

## What did checking cost?

Seconds from monotonic timestamps. R = launch to verified readiness;
S = launch to estimated check submission, including clock setup and
tokenization. C and V are client wall times for check and validation.
T covers teardown through confirmed server and sampler exit.

| Launch | R | S | S − R | C | V | T |
|---|---:|---:|---:|---:|---:|---:|
| 1 | 10.682 | 11.147 | 0.465 | 134.221 | 144.925 | 0.366 |
| 2 | 10.949 | 11.248 | 0.299 | 25.013 | 39.210 | 0.432 |
| 3 | 11.292 | 12.212 | 0.919 | 27.748 | 40.634 | 0.265 |
| 4 | 11.927 | 12.232 | 0.305 | 29.367 | 43.380 | 0.440 |
| 5 | 11.277 | 12.200 | 0.923 | 30.002 | 41.495 | 0.888 |
| 6 | 11.831 | 12.230 | 0.400 | 30.797 | 42.365 | 0.273 |

The fixed transitions were **slow → normal**, normal → normal and
normal → normal. No consecutive flags. Launch 2 passed both check and
validation. It followed the full validation on launch 1, so it is only
a proxy for an immediate restart.

### Estimated seconds across the three pairs

K identical cold workloads **per pair**. Each entry is
**no check / check and stay / check and restart once if slow**.
The [cost records](costs.jsonl) use unrounded inputs and the approved
[formulas](README.md). Totals include the two normal first starts.

| Pair | K = 1 | K = 3 | K = 10 |
|---|---|---|---|
| 1→2 | 155.61 / 290.29 / 221.21 | 445.46 / 580.14 / 299.63 | 1459.94 / 1594.62 / 574.10 |
| 3→4 | 51.93 / 80.59 / 80.59 | 133.19 / 161.86 / 161.86 | 417.63 / 446.30 / 446.30 |
| 5→6 | 52.77 / 83.70 / 83.70 | 135.76 / 166.69 / 166.69 | 426.23 / 457.15 / 457.15 |
| **Total** | **260.31 / 454.58 / 385.50** | **714.41 / 908.69 / 628.17** | **2303.79 / 2498.07 / 1477.54** |

Compared with no check, the restart policy costs an extra 125 s at K=1
and saves an estimated 86 s at K=3 and 826 s at K=10 across the pairs.
All modeled benefit comes from a single transition.

### Three-start policy replay

Seconds, **no check / bounded policy**. The first triple accepts launch
2 and the second accepts launch 4. Neither reaches a third attempt or
exhausts the allowance. These overlap the pairs and are not extra trials.

| Triple | K = 1 | K = 3 | K = 10 |
|---|---|---|---|
| 1,2,3 | 155.61 / 221.21 | 445.46 / 299.63 | 1459.94 / 574.10 |
| 4,5,6 | 55.31 / 84.98 | 142.07 / 171.74 | 445.72 / 475.40 |
| **Total** | **210.91 / 306.18** | **587.52 / 471.36** | **1905.66 / 1049.49** |

Both replays substitute validation measured **after** a check for
untouched-server performance. They omit the intervening validation
on rejected starts. Power state may change. Cached coding turns are
not repeated cold prompts. No coding task, live restart or deployment
was performed.

## Execution and audit

2026-12-22 15:57:24–16:09:16 CET, 11 min 52 s including setup and
shutdown. All six serial launches completed within the approved limits
at `c523691`; no retries or skipped cells. Mesa 26.3.1, setup Vulkan
budget 20.80 GiB. Verified [hashes and buffers](manifest.json);
`preflight.py` denotes this PR's client, unchanged from `10df6ca`.
All six servers reported Intel Vulkan 53/53 and 6/6 layers, device-buffer
DFlash, cap 2 greedy, p_min 0, context 65,536, batch 2048/512, threads
2/2, FA, F16 KV, one speculative slot, four checkpoints and disabled
RAM prompt cache. Template hash and strength 256 matched. Startup
warnings concerned loopback defaults, token attributes, idle-slot cache
and reasoning preservation. No logged clamping or fallback.

- [Requests](requests.jsonl) and [progress](progress.jsonl): cell is
  launch number. Checked hashes against #121, seeds 100/101, sampler,
  active slots, task order, server timing lines and untruncated stops.
  All 12 evaluated 4,096 tokens with zero reuse. Output limits and
  generation counts were 1 then 128. No diagnostic draft counters or
  separate TTFT; each validation accepted 80/92 proposals.
- [Launches](launches.jsonl) and [windows](windows.jsonl): 705 clock
  samples, maximum gap 1.001 s rounded up. Longest read 940 ms outside
  requests; under 6 ms during inference. All 12 full and 12 trimmed
  windows had CPU and DRM coverage, at least 22 samples per prefill.
  Submission estimated from flushed receipt minus elapsed; trim 1 s
  from each end of server prompt time. Use only fully enclosed samples.
  GT arrays are min/median/max MHz; zero and throttled are fractions.
  CPU cores use tick deltas over sampled time. Anonymous client engine
  arrays are busy delta, total delta, ratio and excluded intervals,
  sorted by CCS busy delta. No invalid intervals or client changes.
- On the slow check and validation, median GT0 was 1,850 MHz and the
  busier client's CCS ratios were 99.81% and 99.83%. Launch 2 also
  had 1,850 MHz and >99% activity on both, yet normal timings. The
  counters do not identify the cause. Launches 1, 5 and 6 reported
  the same initial GPU free memory; launch 1 had no compaction stalls
  during startup. System-wide snapshots cannot establish placement.
- 104 health samples, maximum gap 8.80 s. AC and performance hold
  throughout sampling. Minimum effective prelaunch headroom 25.25 GiB,
  minimum available 6.45 GiB, peak resident GTT 18.37 GiB, package peak
  88 °C. No CPU throttle increment, sampled server swap or kernel OOM
  kill. System swap activity: 768 pages in, 44,000 out. Peak full
  memory PSI avg10 0.96%. Verified inactive unit, servers and sampler
  stopped, ports clear, holds released and balanced profile restored.
