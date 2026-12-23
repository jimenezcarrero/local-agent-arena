# MoE screen: run conclusion

The attempt ended in arm 1 when the driver's client rejected valid
speculation metadata on Inkling's excluded warm-up. Inkling loaded with
DFlash2 and proposed draft tokens. There is no valid speed bracket or tool
result, and Qwen4, Swift and Cascade were **not measured**. This attempt does
not answer whether any candidate is worth testing in coding arenas.

## Attempt and evidence

The owner approved one run of
`65dec583bcca32278030d53b462476c167a118c1` with a 95-minute ceiling.
The [plan](README.md) lists the model hashes. The launcher verified the
pinned files and runtime before the precheck. The transient unit started
3m 35s after boot. Total elapsed time from the first precheck through
verified cleanup was **38.90 s**.

| Arm 1 check | Observed |
|---|---|
| Startup | One start; ready in 4.91 s |
| Build and control | Pinned Vulkan build `5e6424ef90123734b8e31f952c86c5ff0b709900`; Inkling IQ3_S with DFlash2 Q4_K_M at 65,536 tokens, cap 2 |
| Placement | Target 49/49 and draft 6/6 repeating-plus-output layer assignments on Vulkan; 10,001.15 MiB target and 274.66 MiB draft Vulkan weights; 883.41 MiB CPU target weights; observed totals within 1% of the header estimates |
| Context buffers | F16 KV and Flash Attention enabled; logged Vulkan KV buffers of 2,048, 320 and 60 MiB and a Vulkan recurrent buffer of 10.97 MiB |
| Memory and swap | Minimum sampled available memory 9.69 GiB; zero sampled server swap; system swap-in and swap-out counters unchanged |
| Excluded warm-up | 512 prompt tokens, zero reused; 128 generated, EOS ignored, no truncation; 190 draft tokens proposed and 31 accepted |
| Timed speed and tools | No requests started |
| Cleanup | Server reaped with exit code 0; ports and unit cgroup cleared; idle and sleep inhibitors released; original power profile restored and verified; no kernel OOM recorded |

Available-memory samples, in GiB, starting from the first guard sample:

| Time (s) | Available (GiB) |
|---:|---:|
| 0.00 | 25.77 |
| 0.03 | 25.77 |
| 4.91 | 10.04 |
| 12.96 | 9.77 |
| 21.03 | 9.75 |
| 29.09 | 9.75 |
| 32.65 | 9.69 |
| 32.68 | 9.69 |
| 32.91 (after reap) | 11.59 |

## Why the control did not qualify

The warm-up's final response reported `speculative.types` as
`none,draft-dflash2`. The client expected an exact match to `draft-dflash2`
and rejected the response. The pinned source initializes the list with
`none`, appends the requested type when parsing `--spec-type`, and serializes
the list as comma-separated names. `none` creates no implementation. The
startup log, cap and warm-up draft counts show that DFlash2 was active.

The same source implies that the no-draft command (`--spec-type none`)
would report `none,none`. The original client rejected that spelling too,
so Qwen4 plain and Cascade would also have failed this check if reached.
This is a source-based diagnosis, not an observed candidate result.

The error was in the client's validation, so the warm-up is evidence of
loading and active draft proposals only. The driver stopped before the timed
requests or tool probes. Arms 2–6 and the optional 131K check were not
started. There was no retry.
