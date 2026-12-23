# MoE screen: can anything replace Inkling on this laptop?

**Status: plan, not approved. Nothing has run.**

**Question:** which of three new mixture-of-experts models is fast and reliable enough on the 32 GB Core Ultra 5 238V to be worth coding arenas against Inkling 2 Mini, the everyday model?

This is a short side measurement. It covers loading, memory, speed and tool calls. It is not S1, not an arena and not evidence of coding quality. Dense models are out of scope: large ones generate slowly here.

**Decision it feeds:** candidates that pass get a separate plan for Arenas 1–4. If none pass, Inkling stays and no arena time is spent.

## Models

| Model | Why it is here | Main doubt |
|---|---|---|
| Inkling 2 Mini IQ3_S + DFlash2 cap 2 | Control, everyday settings | None |
| Qwen4 35B-A3B GSQ-RCO IQ3_XXS | Its publisher reports 63.7 on DeepSWE 1.1 for this file ([card](https://huggingface.co/ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF)) | Vulkan speed ([#34069](https://github.com/ggml-org/llama.cpp/issues/34069)) and output drift ([#34491](https://github.com/ggml-org/llama.cpp/issues/34491)) |
| Flint 1.1 UD-IQ3_XXS | Trained for coding agents; its publisher tested it with Pi ([card](https://huggingface.co/RecursiveSI/flint-v1.1)) | The first Flint read long prompts slowly here |
| LFM2.5 24B-A2B Q4_K_M | Fast generation in [earlier measurements](../lfm2.5-24b-a2b-speed/) | No coding result yet |

Publisher scores come from other hardware and harnesses. They chose the candidates and play no part in the pass rule.

### Files

The owner approved the downloads. Each file is checked against the SHA-256 published at the pinned revision.

```text
ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF @ 5b8788d17dd22efd7ba0b78c05ac2d02ce35a121
  Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf   15537914144
  ngram/Qwen4-35B-A3B-ngram-Q8_0.gguf                 21760487616
unsloth/Qwen4-35B-A3B-GGUF @ 3260a77d6f04ad2a5b227b1915b6a1d148140fad
  MTP/dflash-Qwen4-35B-A3B-Q4_K_M.gguf                  240357440
unsloth/flint-v1.1-GGUF @ 3a53d35c54c9cc25c24d535df4d262e10ab04b33
  flint-v1.1-UD-IQ3_XXS.gguf                          14584710912
LiquidAI/LFM2.5-24B-A2B-GGUF @ d790f111166905bfb36a81e12a403701ac23a1ca
  LFM2.5-24B-A2B-Q4_K_M.gguf                          14526258464
```

The n-gram table is Qwen4's second shard. It is memory-mapped and read from the SSD on demand, so it should not occupy GPU memory. The published Qwen4 results used the BF16 table; this screen uses Q8_0. The manifest records the full hashes of every file, including Inkling's.

## Settings

- **llama.cpp:** the existing private Vulkan build at `5e6424ef90123734b8e31f952c86c5ff0b709900`, for all models including Inkling. It lists the `qwen4exp`, `flint` and `lfm2moe` architectures. No rebuild.
- **Server:** loopback, offline, one slot, 65,536 tokens, full target and draft offload, Flash Attention, F16 KV, batch 2,048, microbatch 1,024, threads 2/2, RAM prompt cache off, four checkpoints, Jinja, no vision projector.
- **Qwen4:** add `--load-mode mmap --lazy-mode on`. The n-gram table and the token embedding stay on the CPU by design. Any other tensor on the CPU is a failure to offload.
- **Sampling:** each model card's values, sent explicitly. Inkling 1.0 / top-p 1 / top-k 0; Qwen4 and Flint 1.0 / 0.95 / 20; LFM 0.1 / top-k 50 / repeat penalty 1.05, top-p 1. Min-p is 0 for all.
- **Reasoning effort:** each template's default, recorded.

Verify the effective values from the server, not from the command line.

## Arms

One server per arm, in this order, with at least two idle minutes and no server between arms:

1. Inkling, DFlash2 cap 2
2. Qwen4, no draft
3. Qwen4, built-in MTP cap 2
4. Qwen4, external DFlash cap 2 (method read from the draft's metadata)
5. Flint, no draft
6. LFM, no draft
7. Inkling, DFlash2 cap 2, speed only, to show drift during the session

Skip arms 3 and 4 if arm 2 fails to load. A draft that the pinned build rejects is recorded and skipped, not repaired.

## Measurements

**Speed.** One excluded 512-token warm-up. Then three pairs: a cold 4,096-token prompt with 128 generated tokens, followed by the same prompt extended to 4,608 tokens with the first part cached and 128 more generated. Then one cold 16,384-token prompt with 128 generated tokens. Seeds 101, 102, 103 and 104.

The four prompts are disjoint slices of pinned suite source text, tokenized per model. They must not share text, because repeating a prompt would find Qwen4's n-gram rows already in the page cache and hide the SSD reads. Models tokenize differently, so token counts match but the exact text does not.

Record time to first token, prefill and decode rates, wall time, draft acceptance, cached and evaluated tokens, SSD bytes read, GPU memory, available memory and swap.

**Tool calls.** The ten streamed single-tool probes and three simulated multi-turn loops from [`muse15-screen/probes.py`](../muse15-screen/probes.py), with the sampler and speculation checks adapted per model. Probe commands are never executed. Qwen4 is tested once, on the arm chosen below. Inkling runs them once, in arm 1.

**131K fit.** For each candidate that passes everything else: one start at 131,072 tokens and one 4,096-token request. This is reported, not required.

## Pass rule

Fixed before any result. A candidate passes when all of these hold at 65,536 tokens:

| Check | Requirement |
|---|---|
| Load | Full offload as defined above |
| Memory | Available memory never below 2 GiB, no server swap |
| Tool calls | 10/10 probes and 3/3 loops |
| Short prompts | Median pair time at most 1.25 times Inkling's |
| Long prompt | 16K time at most 1.25 times Inkling's |

Inkling's times are the mean of arms 1 and 7. If those two differ by more than 10%, the session is reported as unstable and speed decides nothing.

For Qwen4, use the fastest arm by median pair time, but keep "no draft" unless a draft is at least 10% faster. Run the tool calls on that arm only.

**Why 25%:** a somewhat slower model can still finish a task sooner if it needs fewer turns. A much slower one is unlikely to. The margin is a judgement, not a measured threshold.

A pass means "worth testing in the arenas". It does not mean "better than Inkling". Failing means only that this file, with these settings and this build, did not qualify.

## Limits

- **Time:** 90 minutes from first launch to final cleanup. Each arm gets at most 12 minutes, including 3 to load. No arm starts unless it can finish in time. The expected total is about one hour.
- **Attempts:** one per arm. No retries, extra settings or replacement files.
- **Stops:** the [shared rules](../RUN_RULES.md) at `61a6e74` apply where they fit, including the conditions before a run, quiet period, power handling, `guard.py` and reporting. The Muse model table, the 40-second startup check and the Pi steps do not apply. The rest between arms is two minutes instead of five, to fit the budget.
- A guard stop during one arm ends that arm as failed. The next arm starts only if memory, swap and temperature have recovered; otherwise the session ends. AC loss, a lock, an OOM kill or failed cleanup always ends the session.
- Qwen4's table reads are ordinary file reads. They must not be counted as swap-ins.

## Offline work before the run

The driver, plus tests for: the pass rule and its edge cases, the Qwen4 arm choice, the unstable-control rule, disjoint prompts, the CPU-tensor check, skipped arms, both time limits, guard stops and cleanup. Tests use a fake server and load no model.

## Published results

Sanitized timings, memory samples, tool verdicts, file hashes, settings and deviations. Prompts, model output, local paths, device identifiers and raw logs stay private.
