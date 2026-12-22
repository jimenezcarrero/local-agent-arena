# Muse Glimmer 1.5: tune Unsloth before long coding runs

**Interrupted at the short-screen cutoff, 2026-12-22.** See the
[results and audit](RESULT.md). All seven draft policies completed at
4K, but the microbatch comparison did not finish. No final configuration
was selected. The approved protocol below is preserved for review.

This is a
Lunar Lake side measurement, not formal S1, an arena run or a daily
configuration change. Use only the existing private build and verified
files. No installation, model downloads, AtomicChat reruns or merges.

## Decision

Can a different DFlash2 policy or microbatch reduce time on **both** short
and deep code requests without losing tool reliability or memory headroom?
[PR #120](https://github.com/jimenezcarrero/local-agent-arena/pull/120)
found 61.43 s per short pair with cap 2 versus 77.55 s plain. The six
repeats of one Pi smoke task accepted 1,675/1,866 proposals, but only
covered 1,876–2,417 prompt tokens. Larger caps may cost more to verify.
Decode accounted for 66% of measured Pi server time. At 32K, a cold
prefill could instead take ~243 s at 135 tok/s, versus ~29 s decoding
the pair. A 5% pair-time gate would require nearly doubling decode speed.
Score drafting on decode, microbatch on prefill, and guard wall time.

Baseline B = cap 2, ubatch 512, context 65,536, F16 KV. Measure B again;
historical numbers are planning inputs only. Separate draft and batch effects.
Reserve Q8 KV for a separate review if memory actually limits the winner:
the previous 65K target KV buffers totaled only 929.5 MiB. Keep target sampling
and reasoning fixed. A winner is a candidate for later Pi/arena validation,
not evidence of better coding quality.

## Execution brief

Use a fresh private directory (umask 077). Preserve the previous run.
Use `source/` at `85626fcfbdcc316c7300b3c88277eb2f9a3d04f6`, clean and
detached; the suite is unchanged from #120. Use the reviewed tuning checkout
separately. Verify the following against the [merged manifest](https://github.com/jimenezcarrero/local-agent-arena/blob/85626fcfbdcc316c7300b3c88277eb2f9a3d04f6/platforms/lunar-lake-32gb/side-measurements/muse15-screen/manifest.json):
Unsloth `Muse-Glimmer-1.5-30B-UD-Q4_K_XL.gguf`, matching
`dflash-Muse-Glimmer-1.5-30B-Q4_K_M.gguf`, `llama-server` and its private
libraries, `muse15-screen/probes.py`, `suite/tools/probe_toolcalls.py`
and target template. `llama/` is the clean pinned llama.cpp source at
`5e6424ef90123734b8e31f952c86c5ff0b709900`. Verify `tune.py` SHA-256
`d1bd78fe84183143a6c429fcfa65fd4a8087c3205d5096a5ee2c5f6397d6eaf9`.
Record driver hash, Mesa, Vulkan budget, AC and initial power profile.
Reuse the audited embedded sampling record for these identical weights.
Parallelize independent setup checks and offline analysis where safe;
serialize inference, with no background transfers, builds or bulk hashing.

Launch one fresh server per cell, with fresh exclusive logs. Substitute
`C`, `U`, `N`, `P` (literal `0.0`, `0.5` or `0.7`) and `S` (draft
sampling mode) from the schedule. Set two inference and batch threads
explicitly to reproduce the effective #120 server settings (not the
four-thread formal S1 profile).

```sh
"$SERVER" -m "$TARGET" --model-draft "$DRAFT" --host 127.0.0.1 --port 8080 \
  --alias local65k --seed 101 --offline --no-webui --no-mmproj --slots \
  --metrics --jinja --fit off -ngl all --spec-draft-ngl all -fa on \
  -ctk f16 -ctv f16 -np 1 -t 2 -tb 2 -c "$C" -b 2048 -ub "$U" \
  --cache-ram 0 --ctx-checkpoints 4 -lv 4 --spec-type draft-dflash2 \
  --spec-draft-n-max "$N" --spec-draft-p-min "$P" --spec-draft-sampling "$S" \
  --chat-template-kwargs '{"reasoning_effort":"high"}' \
  --temp 1 --top-p 0.95 --top-k 64 --min-p 0 --repeat-penalty 1 \
  --presence-penalty 0 --frequency-penalty 0
```

Verify PID/argv, loopback ownership, health, Intel Vulkan offload (53/53
and 6/6), threads, both batches, F16 KV, FA, one speculative slot, no
clamping, cap, checkpoint/cache settings, template hash and rendered
strength 256 via `/apply-template`. Verify `/props` and active `/slots`
sampler, output limits and seeds per request. Correlate final timing
objects with slot IDs, server task order, checkpoint and stop logs.
Keep stdout JSONL and stderr private per cell. From the private root:

```sh
/usr/bin/python3 -B "$TUNING/tune.py" "$STAGE" --server-log "$LOG" \
  --cap "$N" --ubatch "$U" --depth "$DEPTH" --pid "$PID" \
  --p-min "$P" --sampling "$S"
```

`TUNING` points at this directory in the reviewed checkout. Use `speed`
at the stated depth; `tools` and `load` use the default depth argument
4096, ignored for those modes. Only `load` uses C=131072; all other
cells use C=65536. PID is the verified listening server. Clear inherited
`LLAMA_ARG_*` overrides. Require exact launch argv, constructor n_max,
n_min=0 and p_min, and positive proposals. The constructor does not log
sampling mode: report it as argv-verified, not a measured rejection count.
The [pinned server](https://github.com/ggml-org/llama.cpp/blob/5e6424ef90123734b8e31f952c86c5ff0b709900/tools/server/server-context.cpp#L5359)
can use rejection at positive target temperature when draft distributions
are supplied. Flag any fallback or warning for audit before selection.

## Schedule and gates

Proposed hard limit **160 minutes**, increased from 120 for review.
Cumulative cutoffs from launch: 5 setup, 48 short screen, 128 depth
checks, 150 tools, 153 optional load, 160 cleanup. Unused time carries
forward. Nine short cells at ~4–4.5 min; at most nine pairs per deep
depth at ~150/275 s plus six starts and warm-ups (~70–75 min total);
~15 min tools. Slower kernels may exhaust the budget. At a cutoff terminate
the active cell, preserve partial work, skip dependent stages and audit.
Never rank an incomplete required comparison.

For every speed cell first discard one **4096-token cold generation**
(seed 100, first 4096 IDs of `llama/src/llama-context.cpp`, no special
tokens, separate from both measured corpora). Require its hash to match
across cells. Then run three cold/follow pairs (101/102/103). Each request
generates 128 tokens. For each seed compute:

- D = sum of cold and follow `predicted_ms` (fixed 256 generated tokens).
- F = cold `prompt_ms` only; W = sum of both client wall times; H =
  follow-up wall time including any replay.

An improvement requires ≥5% lower **median** of the named metric and a
strict win on ≥2/3 matched seeds for that metric. For every comparison,
median W must not exceed the reference at 4096. At 16,384 and 32,768
allow median W up to 3% above the reference because cold prefill dominates
the pair and small drift can mask a decode gain. Report any slowdown
explicitly. At all depths median H may be at most 5% above the reference.
Use unrounded values, publish all pairs and acknowledge
thermal drift, small samples, multiple comparisons and untested interactions.

1. **Draft policy at 4096.** At U=512 run greedy P=0.0 with N=2 (B),
   6, 4, 8 in that order. Next run N=8 greedy P=0.5, N=8 probabilistic
   P=0.0, N=8 greedy P=0.7. Never mix probabilistic with a confidence
   cutoff. Match all six measured input hashes to #120 `speed-unsloth-2`
   (same code prefixes and fixed 128-token extensions). Report each
   policy variant versus greedy cap 8 to isolate its contribution.
   Among arms improving D versus B with both wall guards, take lowest
   median D, ties by listed order. If none qualify retain B. Call the
   retained draft policy at U=512 **A**.
2. **Microbatch at 4096.** Hold A's N/P/S fixed and run U=1024 then
   2048. Against A require improvement in F, both wall guards, and ≤5%
   median D regression. Choose lowest eligible median F, ties toward
   smaller U. If neither qualifies use A. Call this finalist **X**.
   Require both wall guards for X vs B as well.
3. **Depth.** Run B, A, X at 16,384, reverse at 32,768. Deduplicate
   identical configurations before reversing. This keeps the U=512
   control when both knobs change. If A=X=B characterize B alone.
   One server per configuration per depth, same warm-up and seeds.
   Tokenize the pinned `common/arg.cpp`, `tools/server/server-context.cpp`
   and `common/speculative.cpp` joined by newlines without special tokens.
   Use starts 0, 32896 and 65792, same prefix at both depths per seed.
   Match corpus and input hashes between arms. Keep the 128-token
   extension and output length. At **each** depth repeat the same
   gates for each changed component: A vs B on D, X vs A on F with
   the D guard, plus both wall guards on every comparison including
   X vs B. When A differs from B also require X to improve D vs B at
   all three depths so a prefill gain cannot hide a decode loss.

   **Fixed selection order:** choose X if all applicable gates pass at
   all three depths. Otherwise choose A if A differs from B and passes
   every A vs B gate at all three depths, independently of X. Otherwise
   retain B. Treat identical candidates as one. A failed microbatch
   comparison cannot invalidate a complete draft-policy result. This
   order does not override cutoffs or infrastructure stops.
4. **Reliability.** Only the selected non-baseline configuration (X or A)
   runs the pinned
   #120 `tools` workload: ten streamed exact edits and three simulated
   receipt loops, seed 101, high effort, 4096 output limit. Require
   10/10 and 3/3, exact arguments, nonempty IDs, correct finish reasons
   and receipts, no stream defects or truncation. No tool execution.
   A tool failure returns directly to B without testing another candidate.
   Cite B's previous tool result as historical only.
5. **Capacity.** If ≥3 minutes remain before minute 153, load the
   retained configuration at 131072 and verify settings, health,
   buffers and 60 s idle telemetry. Limit startup here to 90 s.
   A capacity miss does not invalidate 65K. No 131K speed claim.

## Why these optimizations

The [DFlash2 selector](https://github.com/ggml-org/llama.cpp/blob/5e6424ef90123734b8e31f952c86c5ff0b709900/common/speculative.cpp#L1740)
decodes N+1 positions before applying the confidence cutoff. A cutoff
can save target verification, not that draft pass. Report total proposed
and accepted tokens per generated token as well as acceptance percentage:
shorter drafts can inflate the latter. Probabilistic sampling can change
the output trajectory at the same seed; measure speed, not token identity.
Defer `ngram-mod,draft-dflash2` to a repeat-edit workload with explicit
per-method verification; repeated synthetic code could flatter n-grams.
The pinned DFlash2 path disables backend draft sampling internally.
Separate draft microbatch is a memory fallback, not part of this comparison.

## Validity, stops and reporting

- Require full cold evaluation, 128 generated, positive follow-up reuse
  and `cache_n + prompt_n = depth + 128`. Cross-check log offsets; report
  replay as `max(0, depth - cache_n)`. Require proposals and valid counts.
  Exclude warm-ups from scores and aggregate acceptance; include them in
  peaks. Record cold TTFT, prefill, decode, paired and follow-up times,
  proposed/accepted counts and restore activity. Compare identical inputs,
  not identical generated text.
- Logged in on AC, temporary performance hold and sleep inhibitor, no
  lingering change. Require free 8080/8081/11435, ≥10 GiB disk free,
  ≥22 GiB MemAvailable + GPUReclaim before each launch and readable
  persistent kernel journal. Sample AC, profile, RSS, resident GTT,
  available memory, swap, PSI, temperature and throttle counters every
  10 s and at boundaries. Check health hourly. Require ≥2 GiB available
  at readiness and no sampled server swap. On allocation failure, swap
  or two consecutive samples below 1 GiB, end that arm and report it as
  ineligible. A confirmed resource failure is a fit result, not a timing.
  Stop if B fails at 65K.
- Stop the queue on lost AC/profile, low disk, drift, unsafe ports,
  unexpected server exit, missing evidence, kernel OOM or lost journal
  coverage. Limit startup to 300 s except step 5, speed requests to
  600 s, tool turns to 600 s externally, retaining the pinned 300 s
  socket inactivity timeout. Exit 1 is a classified arm failure; exit 2,
  timeouts and unexplained exits are infrastructure interruptions. Stop
  on infrastructure failure. No retries or pooling interrupted samples.
- Stop owned processes, release holds, check ports and initial profile.
  Audit request counts, raw timings, settings, guards and failures.
  Publish sanitized per-request counters, per-cell peaks, selection math,
  skipped and interrupted cells and deviations here for human review.
  Keep raw prompts, logs, local paths and device IDs private. Separate
  approval is required for subsequent Pi validation and long benchmarks.
