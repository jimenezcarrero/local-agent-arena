# Muse Glimmer 1.5 Unsloth tuning — interrupted short screen

**No new configuration qualified.** The seven draft policies completed
at 4,096 tokens with microbatch 512. The draft gate retained greedy cap 2
(A = B). **Caps 4 and 6 remain inconclusive for end-to-end speed** because
cold prefill varied sharply between launches. The 48-minute cutoff
interrupted microbatch 1024. There is no
microbatch winner, depth validation or final selection. Do not extrapolate
the 4K measurements to long coding sessions.

## What completed

Rows are in run order. G = greedy, P = probabilistic draft sampling as
requested in argv. All medians below are seconds across three matched
seeds, excluding each server's separate 4K warm-up. D sums decode time
for two 128-token generations. F is cold prompt processing. W is the
cold plus follow-up client wall time; H is just the follow-up. Wins count
strictly lower D than B at the same seed. Compare unrounded values.

| Cell | Cap / mode / p_min | D | F | W | H | D wins | D change vs B | W change vs B |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| 1 (B) | 2 G 0 | 27.54 | 24.64 | 55.32 | 15.34 | — | — | — |
| 2 | 6 G 0 | 20.49 | 81.86 | 108.31 | 15.48 | 3/3 | −25.59% | +95.79% |
| 3 | 4 G 0 | 18.34 | 137.93 | 161.00 | 13.41 | 3/3 | −33.39% | +191.02% |
| 4 | 8 G 0 | 37.45 | 84.02 | 127.78 | 23.13 | 0/3 | +36.01% | +130.98% |
| 5 | 8 G 0.5 | 31.19 | 30.92 | 64.27 | 17.65 | 0/3 | +13.25% | +16.18% |
| 6 | 8 P 0 | 36.78 | 30.09 | 68.95 | 20.51 | 0/3 | +33.57% | +24.63% |
| 7 | 8 G 0.7 | 27.24 | 30.75 | 60.20 | 15.45 | 1/3 | −1.10% | +8.82% |

Caps 4 and 6 alone met the ≥5% D reduction and ≥2/3 wins. Both passed
H ≤ 1.05 × baseline but failed W ≤ baseline, as did every other
challenger. Cap 4 had the fastest decode and cached follow-up, yet its
cold prefill took 5.6 times as long as B. The three cold prefill times
for cap 4 were 137.92, 138.07 and 137.93 seconds. Its discarded warm-up
was already similarly slow. These are failures of the predeclared wall
guard, not evidence that increasing the cap caused slow prefill.

As a sensitivity check only, replacing each seed's F with B's F
(`W − F/1000 + F_B/1000` per seed, then median) would put cap 4
13.05% below B's median W and cap 6 7.73% below. These are **not measured
speedups**. This calculation assumes the other timings would be unchanged;
it neither establishes causality nor changes selection.

| Cell | Accepted / proposed | Acceptance | Proposals / generated token | Accepted / generated token |
|---|---:|---:|---:|---:|
| 1 | 471 / 576 | 81.77% | 0.750 | 0.613 |
| 2 | 582 / 1059 | 54.96% | 1.379 | 0.758 |
| 3 | 553 / 821 | 67.36% | 1.069 | 0.720 |
| 4 | 578 / 1449 | 39.89% | 1.887 | 0.753 |
| 5 | 580 / 995 | 58.29% | 1.296 | 0.755 |
| 6 | 601 / 1233 | 48.74% | 1.605 | 0.783 |
| 7 | 582 / 785 | 74.14% | 1.022 | 0.758 |

Each denominator for the last two columns is 768 generated tokens.
An estimate of decode cost per verification step is summed measured
`predicted_ms / (generated − accepted)`, using totals over six requests.
In cell order that gives 261, 317, 250, 529, 516, 676 and 461 ms/step.
No cap-8 variant met the decode gate even ignoring prefill. Deprioritize
cap 8 for this workload: the [pinned DFlash2 implementation](https://github.com/ggml-org/llama.cpp/blob/5e6424ef90123734b8e31f952c86c5ff0b709900/common/speculative.cpp#L1741)
decodes all N+1 positions before applying the confidence cutoff. A higher
acceptance fraction need not reduce draft computation.

Compared with greedy cap 8 without a cutoff, cells 5, 6 and 7 reduced
median D by 16.73%, 1.79% and 27.28%, and W by 49.70%, 46.04% and
52.89%, respectively. **Do not attribute those wall-time differences
to draft policy alone.** Even at fixed cap 8, median F shifted from
84.02 s to about 30–31 s across fresh servers. The cause is unresolved.

### Offline launch comparison

The saved startup logs for cap-8 cells 4–7 agreed on device selection,
offload and buffer sizes. In MiB: GPU target/draft weights 14,225.66 /
1,784.23, host model buffer 721.43, GPU KV 832 + 97.50 / 50 and GPU
compute 209.52 / 420.65. Free GPU memory reported at target device
selection varied (18,988 / 19,036 / 21,300 / 18,921 MiB respectively).
The slow cell 4 fell between fast cells 5 and 7. Cells 1 and 2 both
reported 21,300 MiB despite very different prefill times. These readings
do not explain the split or prove identical physical residency. GPU clock
readings were not collected; the CPU throttle counter is not a GPU clock.

The three seeds share a server per cell; they do not measure launch-to-
launch variance. Fixed order, possible thermal drift, small samples,
multiple comparisons and untested interactions limit inference. Before
a longer campaign, a separate review should consider alternating fresh
baseline and cap-4 launches to test whether the prefill difference repeats.

## Cutoff and missing work

On 2026-12-22 CET the unit started at 09:46:32; the driver's clock
started at 09:46:33. Setup finished at 09:46:40. Cells 2–4 spent about
14.12 extra minutes in 4K prefill compared with a reference of 30.752 s
per request (median cold F of cells 5–7, applied to the three warm-ups
and nine scored cold prompts). This estimate illustrates why the short
screen ran out of time; it does not adjust any measurements.

Cell 8 (greedy cap 2,
microbatch 1024) started at 10:29:16. It completed the warm-up and seed
101 pair. The server recorded cancellation during seed 102 cold prefill;
no final timing exists for it. Seed 102 follow-up and both seed 103
requests were unstarted. Cell 8 is **excluded** from selection and from
the pair table; its three completed requests are retained separately by
cell identifier. No retry or restart.

The driver raised `cutoff 48`; termination and cleanup finished at
10:34:41 (48 min 8 s from the driver's start, roughly nine seconds past
the unit-based boundary). The unit exited nonzero. The phase cutoff,
not the overall 160-minute limit, ended the run. Microbatch 2048,
16K and 32K checks, conditional tool stage and 131K load were not run.
No new tool, Pi, arena or capacity claims.

## Audit and evidence

Execution brief at `061c6aa`, suite `85626fc`, llama.cpp `5e6424e`,
Mesa 26.3.1, setup GPU budget 20.80 GiB. See [manifest](manifest.json)
and [protocol](README.md). Eight fresh 65,536-token servers reported
53/53 target and 6/6 draft layers on Vulkan, FA, F16 KV, batch 2048,
two threads, four checkpoints and disabled RAM prompt cache. Constructor
caps and confidence thresholds matched; sampling mode was verified in
argv only. The common startup warnings concerned loopback API defaults,
token attributes, idle-slot cache and reasoning preservation. No logged
draft fallback or clamping. The last server also logged cancellation.

- [Requests](requests.jsonl): 52 completed responses (8 warm-ups,
  42 scored, 2 from the interrupted cell). One further active request
  was cancelled. All 53 active slot records matched sampling, seeds,
  128-token limits and speculation. Cross-checked completed responses
  against server task order, prompt/decode timings, token counts, draft
  counters and untruncated stops. Warm-up hashes agreed; all available
  measured inputs matched #120. Follow-ups reused 4,097–4,138 tokens
  including matching continuations; zero replay of the original 4,096
  tokens and no observed checkpoint restore.
- [Pairs](pairs.jsonl): all 21 scored pairs. D and F are milliseconds;
  W and H are seconds. [Cells](cells.jsonl): offsets from the driver
  start, completion status, request counts and sampled peaks. Cell 8's
  end offset includes shutdown. RSS and resident GTT are not additive.
- 359 telemetry samples (357 cell and 2 setup), AC and performance
  throughout the samples. Maximum sample gap 8.75 s; the last sample
  preceded cleanup completion by 11.74 s. Minimum effective prelaunch
  headroom 24.96 GiB, minimum available 5.64 GiB, peak temperature 77 °C,
  no throttle counter increase, peak memory full PSI avg10 2.47%.
  No sampled server swap. System swap counters rose by 2,740 pages in
  and 12,335 out. No kernel OOM kill found. The service stopped, ports
  were free, holds and inhibitor released and balanced profile restored.
