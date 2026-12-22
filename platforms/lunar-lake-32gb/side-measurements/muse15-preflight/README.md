# Muse: can a one-token 4K startup check detect slow prefill?

**Design for review. Wait for execution approval.** Lunar Lake 32 GB,
Unsloth Glimmer 1.5, greedy DFlash2 cap 2 / microbatch 512. Test a
startup check for long sessions in isolation. No daily launcher changes,
automatic retries, installations, downloads or coding benchmarks.

## Evidence already available

Replay the published #121 and #122 requests separately:

```sh
python3 -B preflight.py --replay ../muse15-tuning
python3 -B preflight.py --replay "$PR122_LAUNCHES"
```

Use the [#121 data](https://github.com/jimenezcarrero/local-agent-arena/blob/80efac8886ac34aceae0fa25d2fb7ad67272712d/platforms/lunar-lake-32gb/side-measurements/muse15-tuning/requests.jsonl)
and [#122 data](https://github.com/jimenezcarrero/local-agent-arena/blob/60741201f870c292e85a7618afe4a962dcc6d306/platforms/lunar-lake-32gb/side-measurements/muse15-launches/requests.jsonl).
A slow launch means **server `prompt_ms > 40000`**, not time to first
token or total generation time. Equality is normal.

| Historical series | Complete launches | Slow warm-ups | Cold prompts agreeing with warm-up |
|---|---:|---:|---:|
| #121, multiple policies | 7 | 3 | 21/21 |
| #122, caps 2 and 4 | 6 | 1 | 18/18 |

The interrupted #121 cell 8 had one agreeing slow cold prompt; exclude it
from the totals. Within the complete series only four launches used the
intended cap 2 / U512, one slow. The three cold requests on each server
share launch state. The threshold was informed by #121. These are
descriptive checks, not 39 independent trials. All historical warm-ups
generated 128 tokens. A one-token completion saves decode work, but
could change the power state of the following request.

## Prospective experiment

Six serial fresh servers in three fixed adjacent pairs (1→2, 3→4, 5→6).
Keep the configuration identical. Run both requests even if flagged:

1. **Check:** seed 100, cold first 4,096 tokens of the pinned
   `llama-context.cpp`, no special tokens, one output token. Record
   flag before validation. Require full prefill, no reuse or truncation,
   valid positive prompt time and one generated token. No minimum draft
   count here: one token can finish before speculation.
2. **Validation:** seed 101, independent cold 4,096-token code slice,
   128 generated tokens with verified speculation. Use the same threshold
   on validation prefill. Both hashes must match #121 cell 1 in order.

These are 12 requests. No early cancellation of slow checks, rematching,
or additional launches to obtain a slow case. The second launch is a
scheduled fresh start even when the first is normal. Since validation
intervenes, it is only a proxy for an immediate restart.

## Decision and cost

Publish the six check/validation times, flags, confusion matrix, threshold
disagreements, launch overhead, check wall cost, validation wall time and
per-pair transitions. A false normal lets a slow start through; a false
slow discards a usable server. Require all six complete, both validation
classes present and zero mismatches to nominate the check for further
testing. Otherwise report inconclusive coverage or failed classification.
No inference about long-context or sustained coding speed.

For each fixed pair starting with a flagged check, consider **at most
one** restart. Report whether the second check and validation were both
normal. Report consecutive flags explicitly; never assume a restart
fixes the issue. For each pair estimate costs for K = 1, 3, 10 identical
cold workloads. Let S be launch through check submission, C the check
wall time, V the validation wall time, and T first-server teardown:

- No check: `S1 + K × V1`.
- Check, stay: `S1 + C1 + K × V1`.
- Check, restart once if flagged: `S1 + C1 + T + S2 + C2 + K × V2`
  when flagged, otherwise the stay cost. Charge the second server even
  if it too is slow. Include readiness, telemetry setup and tokenization
  in S. Report total cost across all pairs, including normal starts.

These are sensitivity estimates: V is observed after a check, not on
an untouched server. Do not treat repeated cold requests as cached
turns. With no flagged first launch, restart benefit is unmeasured.
Require separate approval for any deployment or subsequent comparison.

## Execution brief

Fresh private root, umask 077. Follow the [#122 execution and telemetry
protocol](https://github.com/jimenezcarrero/local-agent-arena/blob/60741201f870c292e85a7618afe4a962dcc6d306/platforms/lunar-lake-32gb/side-measurements/muse15-launches/README.md)
and its [exact #121 server command](https://github.com/jimenezcarrero/local-agent-arena/blob/a5a1a5b05c8baaf04c353dceaef042f1fa61f931/platforms/lunar-lake-32gb/side-measurements/muse15-tuning/README.md).
This brief replaces the schedule, client, output lengths, decision and
deadlines. Use clean detached suite `85626fcfbdcc316c7300b3c88277eb2f9a3d04f6`,
llama.cpp `5e6424ef90123734b8e31f952c86c5ff0b709900`, clock sampler at
`60741201f870c292e85a7618afe4a962dcc6d306`, and this reviewed checkout.
Verify #120/#121 weight, runtime, library, template and probe hashes.
Record driver and client hashes. Parallelize independent setup only.

Clear inherited `LLAMA_ARG_*`; `C=65536 U=512 N=2 P=0.0 S=greedy`.
Verify PID/argv, exclusive loopback listener, Intel Vulkan offload
53/53 and 6/6, FA, F16 KV, batch 2048, threads 2/2, one speculative
slot, four checkpoints, RAM prompt cache off, strength 256, sampler
and seeds. Run from the private root with separate logs per ordinal:

```sh
python3 -Bu "$PREFLIGHT/preflight.py" --server-log "$LOG" --pid "$PID"
```

Correlate active slots, final settings and server task order, counts,
cache offsets and timing logs. Verify `n_predict` 1 then 128. Use #122
clock, CPU, DRM, memory snapshots and timing windows on both requests.
Timestamp launch, result receipt, teardown start and confirmed exit on
the same monotonic clock. Preserve the 3 s maximum sample gap and ten
sample minimum in each trimmed prefill window.

Estimate 8–33 min (roughly 12 s startup + two 25–143 s prefills +
~14 s decode per launch). Proposed **45 min hard limit** from unit
start: setup by minute 5, inference ends at 40, cleanup by 45. Require
AC, temporary performance hold and inhibitor, free 8080/8081/11435,
≥10 GiB disk, ≥22 GiB available + GPUReclaim before launch, ≥2 GiB
available at readiness, persistent kernel journal and #122 safety
sampling at boundaries and at least every 10 s. Stop on any baseline
failure including allocation error, server swap, two samples below
1 GiB, OOM, lost AC/profile, low disk, drift, unsafe ports, missing
evidence or unexpected exit. Startup ≤300 s, request ≤600 s, socket
inactivity ≤300 s. Stop at cutoff; no retry or resumption.
Verify child exit, ports, released holds and restored initial profile.
Audit and publish sanitized evidence and deviations for review; keep
prompts, raw logs, local paths and device/client identifiers private.
