# Muse coding startup: bound the 4K check at 40 seconds

**Offline implementation for review.** This is a follow-up to
[PR #123](https://github.com/jimenezcarrero/local-agent-arena/pull/123).
The next live step needs its own approved plan for one supervised Pi
task. This PR stages the guard; it does not deploy it.

## Why use elapsed time?

In the six [recorded launches](launches.jsonl), the five normal checks
finished in 25.01–30.80 s. The slow check took 134.22 s. Its first
halfway message arrived after 65.98 s. Applying a 40 s client deadline
to those wall times would flag only that launch and avoid **94.22 s of
waiting** before cleanup. This is a replay estimate from one slow case.
It excludes shutdown, any GPU work still draining and subsequent starts.
It does not establish a general recovery rate.

## Contract for the coding supervisor

- Keep the [launcher and safety contract](README.md) for cap 2 / U512.
  Run `preflight.py --check-only` in its own Linux process from the private
  run root, directly against the verified child on loopback 8081. The
  timer belongs to the main thread of that subprocess only. The supervisor
  keeps its independent safety checks and overall deadline throughout.
- Arm a one-shot 40 s timer immediately before `/completion`, **after**
  loading, readiness checks, tokenization and input hash verification.
  Pings and progress never reset it. Also check monotonic elapsed time
  when the final event arrives. A completed response at exactly 40 s
  is eligible if received before the alarm. Retain the completed
  `prompt_ms > 40000` rule. The original two-request validation client
  continues to wait for final timings.
- A local alarm interrupts the check, closes the response and emits a
  terminal `check-deadline` record with `limit_s=40`, seed and input
  hash. This is a **censored client observation**, not a measured 40 s
  prefill. A stall, transport delay or late final event can look the
  same. Never infer server speed from the cutoff or pool it with measured
  `prompt_ms`. No halfway message is required.
- `supervise` must verify the live server and diagnostic slot (seed 100,
  one output token, sampler), input hash, successful client exit and
  exclusive private output. For a deadline only, final server timings
  may be absent. Reject missing slot evidence, malformed output, socket
  timeouts, client failures, unsafe conditions and unexpected exits as
  infrastructure errors. An external timeout is not a local alarm.
- Log the deadline before stopping the **owned server process** via
  SIGTERM. Allow 3 s, then SIGKILL and up to 30 s to reap. Record the
  shutdown method. The context manager must tolerate an already reaped
  child, finish teardown and verify free ports before the next start.
  A failed reap aborts the queue. The deadline bounds the client check,
  not the time to a new ready server.
- For the live pilot, notify the safety monitor of an intentional stop
  before signaling that specific child. Keep unexpected exits fatal.
  Record monotonic time from the first signal through confirmed exit
  separately from subsequent cleanup, including whether SIGKILL was needed.
- Keep each attempt's evidence. At most three starts within the same
  budget; if exhausted leave the task unstarted. Only a completed normal
  check hands its server to coding. No mid-task restarts or retries.
  Post-task telemetry failures remain separate from the task outcome.

## Offline validation

From `platforms/lunar-lake-32gb/side-measurements/muse15-preflight`:

```sh
python3 -B -m unittest -v test_coding_launch
```

Fourteen tests passed locally. Coverage includes a silent stream and
repeated pings with a shortened real timer, synthetic boundary timestamps,
network errors, real disposable Python children accepting and ignoring
SIGTERM, failed reap, two cancellations followed by success, exhaustion,
and preserving coding outcomes. No model or Pi process was used.
Real Vulkan cancellation latency and the supervisor handoff remain
unmeasured. Use the [original revision](https://github.com/jimenezcarrero/local-agent-arena/tree/c523691ad26202474a8ec217e71a9b0f75c482ae/platforms/lunar-lake-32gb/side-measurements/muse15-preflight)
for the historical manifest hashes.
