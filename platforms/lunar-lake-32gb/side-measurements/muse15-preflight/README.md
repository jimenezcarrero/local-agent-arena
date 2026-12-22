# Muse: can a one-token 4K startup check detect slow prefill?

**Follow-up for review:** [40-second coding startup deadline](DEADLINE.md).
This changes `--check-only` for future supervised coding sessions. The
six-launch experiment and its results below used the original full check.

**Completed 2026-12-22.** [Results and audit](RESULT.md): all six
classifications agreed, including one slow launch. Candidate for further
testing only. The approved plan follows.

Lunar Lake 32 GB,
Unsloth Glimmer 1.5, greedy DFlash2 cap 2 / microbatch 512. Test a
startup check for long sessions in isolation. The coding-run launcher
below is staged for later approval. The six-launch validation does not
restart on a flag. No daily launcher changes, installations, downloads
or coding benchmarks.

## Coding-run launch policy

`coding_launch.launch(session, verified_server, supervise, coding)` is
the entry point for future Muse coding cells. The private supervisor
supplies its existing process, safety and coding callbacks. Invoke once
per new session, before starting the relay or opening the task fixture:

1. `verified_server(attempt)` rechecks time and resource reserves, starts
   an owned server on loopback **8081**, writes `attempt/server.log`,
   verifies readiness and listener ownership, and yields its process.
   On context exit stop and reap the server and verify free ports before
   permitting another attempt. Preserve the same model, settings, task
   seed and overall deadline across starts.
2. `supervise(server, cmd, attempt)` runs the supplied `--check-only`
   command directly against that server from the private run root
   containing `llama/src/llama-context.cpp` and `source/suite/tools`,
   with the usual external
   deadlines, guards and active-slot checks. Write stdout exclusively to
   `attempt/probe.jsonl`, keep stderr separate and raise on nonzero exit,
   missing evidence or drift. Only the diagnostic runs in this mode.
3. If prefill exceeds 40,000 ms or the dedicated client reports its
   40 s elapsed deadline, close the server and allow **up to two
   restarts** (three starts total within the original deadline). Three
   slow results raise `SlowStarts` and leave the task
   unstarted. Infrastructure failures abort immediately. Never retry
   after coding begins. A normal result calls `coding(server, attempt)`
   on the **same** process, with the Pi relay on 8080. Keep startup
   requests separate from task counters and account for their time.
4. Preserve `startup/starts.jsonl` and distinct attempt directories.
   Count censored deadlines separately from completed slow and normal
   checks, first starts separately
   from conditional restarts, exhausted sessions and errors. Report
   startup costs even for tasks that never start. An existing session
   cannot silently overwrite evidence or reset the restart allowance.
5. Keep the private server log throughout coding. On callback exit,
   including task failure, extract completed prompt timings after the
   diagnostic into `prefill.jsonl` in task order. Compare token counts,
   initial cache offsets and tokens/s over time; reconcile against
   completed tasks before reporting. Missing offsets are unknown, not
   zero. Never restart mid-task or apply the cold 4K threshold to cached
   turns. Startup speed does not establish stability over hours.
   If extraction fails, record `prefill-log-error` on a best-effort
   basis. Neither that failure nor a failed error write may replace a
   coding result or the task's original exception. Mark missing timing
   evidence separately. Startup records remain mandatory before coding.

Run `python3 -B -m unittest test_coding_launch` here for offline lifecycle
tests. This adapter does not replace the safety supervisor. Live coding
integration and deployment require their own approval.

## Evidence already available

Replay the published #121 and #122 requests separately:

```sh
python3 -B preflight.py --replay ../muse15-tuning
python3 -B preflight.py --replay ../muse15-launches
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
   Use `stream=true, return_progress=true`. Log every `prompt_progress`
   event (processed, total, cache, time_ms and client elapsed), including
   initial and repeated readings. Keep reading until the final response.
   For exploratory analysis use the first uncached 4,096-total event
   with 2,048 ≤ processed < 4,096 and positive time. Compare
   `time_ms × 4096 / processed` with final prompt time and report threshold
   disagreements and remaining elapsed time. If absent, report unavailable.
   Progress is not a stop signal or a substitute for final timing.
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
With independent launches the chance of no slow case is 17.8% at a
1/4 slow rate or 7.1% at 5/14 (mixed policies including the interrupted
launch). Neither is a reliable forecast; #121 had three slow starts in a row.
No inference about long-context or sustained coding speed.

For each fixed pair starting with a flagged check, describe the outcome
of one fresh start. Report whether the second check and validation were both
normal. Report consecutive flags explicitly; never assume a restart
fixes the issue. For each pair estimate costs for K = 1, 3, 10 identical
cold workloads. Let S be launch through check submission, C the check
wall time, V the validation wall time, and T first-server teardown:

- No check: `R1 + K × V1`, where R ends at verified readiness before
  starting the diagnostic client.
- Check, stay: `S1 + C1 + K × V1`.
- Check, restart once if flagged: `S1 + C1 + T + S2 + C2 + K × V2`
  when flagged, otherwise the stay cost. Charge the second server even
  if it too is slow. Include readiness, telemetry setup and tokenization
  in S. Report the extra preparation time S − R separately. Report total cost
  across all pairs, including normal starts. The one-restart expression
  assumes using the second server even if slow, for comparison only.

Separately replay the actual three-start policy on fixed triples
(1,2,3) and (4,5,6). Stop at the first normal check. Sum S + C for
each attempted launch and T for each rejected start, then add K × V
for the accepted start. Compare against R + K × V on the first launch.
On exhaustion report sunk startup time and no completed work, never
count it as a saving. These overlap the pairs, not independent trials.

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
Timestamp launch, verified readiness, result receipt, teardown start and confirmed exit on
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
