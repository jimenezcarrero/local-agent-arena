import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import mmap
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import client
import driver
import launch
import pins
import placement
import power
import rules


def valid(**changes):
    row = dict(status="attempted", setup="confirmed", speed_valid=True, pairs=[40, 50, 60],
               long=100, tools="pass", probes=[True] * 13, signature={"draft": "draft-dflash2"})
    row.update(changes)
    return row


FULL = [True] * 13


class Decisions(unittest.TestCase):
    def test_tool_only_evidence_precedence(self):
        complete = dict(status="attempted", setup="confirmed", setup_match=True, cache_reset=True,
                        probes=[True] * 13)
        for overrides, cleanup, expected in (
            ({}, True, "pass"),
            ({}, False, "inconclusive"),
            ({"status": "not measured"}, True, "not measured"),
            ({"setup": "failed", "cache_reset": False}, False, "fail"),
            ({"memory_miss": True, "setup_match": False}, False, "fail"),
            ({"setup_match": False, "probes": [False]}, True, "inconclusive"),
            ({"cache_reset": False, "probes": [False]}, True, "inconclusive"),
            ({"probes": [False], "capped_phase": "tools"}, False, "fail"),
            ({"probes": [True], "client_error": "ServerFault"}, True, "inconclusive"),
        ):
            with self.subTest(overrides=overrides, cleanup=cleanup):
                self.assertEqual(rules.tool_only_verdict(dict(complete, **overrides),
                                                         cleanup_verified=cleanup), expected)

    def test_tools_are_judged_against_the_control(self):
        control = [True] * 8 + [False] * 2 + [True] * 3
        for probes, expected in (
            ([False] * 2 + [True] * 11, "pass"),            # same score, different misses
            ([False] * 3 + [True] * 10, "fail"),            # one single probe fewer
            (FULL[:12] + [False], "fail"),                  # singles cannot make up for a loop
            ([True] * 9, "inconclusive"),                   # loops not reached
            ([False] * 3 + [True] * 5, "fail"),             # stopped, and 8 is out of reach
            ([], "inconclusive"),
        ):
            with self.subTest(probes=probes):
                self.assertEqual(rules.tool_verdict(probes, control), expected)
        # Only what the control completed is compared.
        self.assertEqual(rules.tool_verdict([True] * 4 + [False] * 9, [True] * 4), "pass")
        self.assertEqual(rules.tool_verdict(FULL, []), "inconclusive")

    def test_schedule_reserves_all_rests_and_cleanup(self):
        self.assertEqual(rules.remaining_schedule(rules.ARMS), 105 * 60)
        self.assertEqual(rules.CEILING - rules.PRECHECK - rules.remaining_schedule(rules.ARMS), 5 * 60)
        self.assertEqual(rules.remaining_schedule(rules.ARMS[-1:]), 23 * 60)

    def test_per_metric_drift_at_and_beyond_boundary(self):
        self.assertEqual(rules.reference(valid(pairs=[95] * 3, long=95), valid(pairs=[105] * 3, long=105)),
                         (100, 100))
        self.assertIsNone(rules.reference(valid(long=95), valid(long=105.01)))
        self.assertIsNone(rules.reference(valid(), valid(pairs=[57] * 3)))
        self.assertEqual(rules.reference(valid(tools="fail", probes=[False] * 13), valid()), (50, 100))
        self.assertIsNone(rules.reference(valid(), valid(signature={"draft": "none"})))

    def test_qwen_choice_excludes_unusable_measurements(self):
        self.assertEqual(rules.draft_choice(valid(), valid(pairs=[45] * 3, long=400, tools="fail")), "draft-mtp")
        for mtp in (valid(pairs=[45.01] * 3), valid(pairs=[35] * 3, memory_miss=True),
                    valid(pairs=[35] * 3, speed_valid=False), valid(pairs=[35] * 3, setup="unknown")):
            self.assertEqual(rules.draft_choice(valid(), mtp), "none")
        self.assertEqual(rules.draft_choice(valid(speed_valid=False), valid(pairs=[30] * 3)), "none")
        for marker in (dict(cache_reset=False), dict(residency_incomplete=True)):
            self.assertEqual(rules.draft_choice(valid(**marker), valid(pairs=[30] * 3)), "none")

    def test_verdicts_at_boundary_and_outside_bracket(self):
        row = valid(pairs=[62.5] * 3, long=125)
        self.assertEqual(rules.verdict(row, (50, 100), FULL), "pass")
        self.assertEqual(rules.verdict(row, (50, 100), FULL, provisional=True), "provisional pass")
        self.assertEqual(rules.verdict(dict(row, long=500), (50, 100), FULL, provisional=True), "provisional speed miss")
        self.assertEqual(rules.verdict(dict(row, probes=[False] * 13), (50, 100), FULL, provisional=True), "fail")
        self.assertEqual(rules.verdict(dict(row, cache_reset=False), (50, 100), FULL), "inconclusive")
        self.assertEqual(rules.verdict(row, None, FULL), "inconclusive")
        self.assertEqual(rules.verdict({"status": "not measured"}, (50, 100), FULL), "not measured")

    def test_censoring_is_not_a_proven_median_miss(self):
        unknown = valid(speed_valid=False, pairs=[30], censored_pairs=[150], long=None, capped_phase="pair")
        self.assertEqual(rules.verdict(unknown, (50, 100), FULL), "inconclusive")
        self.assertEqual(rules.verdict(dict(unknown, pairs=[65]), (50, 100), FULL), "fail")
        self.assertEqual(rules.verdict(dict(unknown, censored_long=126), (50, 100), FULL, provisional=True),
                         "provisional speed miss")

    def test_unit_leaves_independent_cleanup_time(self):
        argv = launch.unit_command(Path("/private"), Path("/state"), 5700, 7, 300)
        self.assertIn("RuntimeMaxSec=5280s", argv)
        self.assertIn("TimeoutStopSec=45s", argv)
        self.assertTrue(any("ExecStopPost=" in x for x in argv))
        with self.assertRaises(RuntimeError):
            launch.unit_command(Path("/private"), Path("/state"), 95, 7, 0)


class PlacementTests(unittest.TestCase):
    def test_tool_only_signature_matches_pinned_values_and_detects_drift(self):
        observed = {
            "context": 65536, "draft": "none", "sampler": client.SAMPLERS["qwen"],
            "build": "b1-5e6424e", "reasoning": "high",
            "template_sha256": "44d35d6906cb6928b52c743a63201a4564c3dc4243416283da6cb22355247b21",
            "placement": {
                "models": [{"layers": ["Vulkan0"] * 42, "weight_bytes": {
                    "cpu": 1017120849.9199982, "lazy": 21760487424.0, "vulkan": 14022994821.12}}],
                "cache": [["Vulkan0", "KV", "1280.00"], ["Vulkan0", "RS", "63.09"], ["Vulkan0", "KV", "320.00"]],
                "flash_attention": True,
            },
        }
        for arm in (rules.ARMS[1], rules.ARMS[3]):
            self.assertTrue(driver.matching_tool_setup(arm, observed, ["none"]))
            self.assertFalse(driver.matching_tool_setup(arm, dict(observed, context=131072), ["none"]))
            self.assertFalse(driver.matching_tool_setup(arm, observed, ["mmap"]))

    def test_auto_load_records_resolved_mode_and_keeps_lazy_setting(self):
        manifest = {"binary": "placeholder", "paths": {"qwen": "model", "swift": "model"}}
        for arm in (rules.ARMS[1], rules.ARMS[3]):
            command = driver.server_command(manifest, arm, 65536, 8081)
            self.assertNotIn("--load-mode", command)
            self.assertEqual(command[command.index("--lazy-mode") + 1], "on")
        self.assertEqual(placement.load_modes(
            "load_tensors: loading model tensors, this can take a while... (load_mode = none)"), ["none"])
        # The pinned backend names normal CPU and file-backed buffers separately.
        self.assertEqual(placement._buffer_class("CPU"), "cpu")
        self.assertEqual(placement._buffer_class("CPU_Mapped"), "cpu")

    def test_table_mapping_checks_live_inode_path_and_pinned_stamp(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / "table shard"
            path.write_bytes(bytes(mmap.PAGESIZE))
            alias = path.with_name("second shard")
            alias.symlink_to(path)
            identity = pins.stamp(path)
            self.assertFalse(driver.table_mapped(os.getpid(), path, identity))
            with path.open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ):
                self.assertTrue(driver.table_mapped(os.getpid(), alias, identity))
                other = path.with_name("another inode")
                other.write_bytes(bytes(mmap.PAGESIZE))
                self.assertFalse(driver.table_mapped(os.getpid(), other, pins.stamp(other)))
                path.unlink()
                other.rename(path)
                self.assertFalse(driver.table_mapped(os.getpid(), path, identity))
                self.assertFalse(driver.table_mapped(os.getpid(), path, pins.stamp(path)))

    def test_qwen_lazy_bytes_in_cpu_buffer(self):
        model = dict(vulkan=64 * placement.MIB, cpu=8 * placement.MIB, lazy=128 * placement.MIB, layers=1)
        log = """load_tensors: loading model tensors, this can take a while... (load_mode = mmap)
load_tensors: layer   0 assigned to device Vulkan0, is_swa = 0
load_tensors: layer   1 assigned to device Vulkan0, is_swa = 0
add: tensor per_layer_token_embd.weight (size = 128 MiB) lazy read enabled
load_tensors: CPU model buffer size = 8.00 MiB
load_tensors: CPU model buffer size = 128.00 MiB
load_tensors: Vulkan0 model buffer size = 64.00 MiB
llama_context: flash_attn            = enabled
llama_kv_cache: Vulkan0 KV buffer size = 16.00 MiB
llama_memory_recurrent: Vulkan0 RS buffer size = 8.00 MiB
"""
        placement.check_log(log, [model])
        # Qwen4 printed this line in the first live check.
        moved = ("done_getting_tensors: tensor 'token_embd.weight' (bf16) (and 0 others) cannot be used with "
                 "preferred buffer type Vulkan_Host, using CPU instead\n")
        placement.check_log(log + moved, [model])
        for other in (moved.replace("0 others", "1 others"), moved.replace("token_embd", "blk.0.ffn_up_exps"),
                      moved.replace("Vulkan_Host", "Vulkan0")):
            with self.subTest(other=other), self.assertRaises(placement.Contradiction):
                placement.check_log(log + moved + other, [model])
        for broken in (log.replace("layer   1 assigned to device Vulkan0", "layer   1 assigned to device CPU"),
                       log.replace("Vulkan0 RS", "CPU RS"),
                       log.replace("64.00 MiB", "62.00 MiB"),
                       log + "tensor xyz cannot be used with preferred buffer type Vulkan0"):
            with self.subTest(broken=broken), self.assertRaises(placement.Contradiction):
                placement.check_log(broken, [model])
        for missing in (log.replace("lazy read enabled", "absent"), log.replace("= enabled", "= unknown")):
            with self.assertRaises(placement.Ambiguous):
                placement.check_log(missing, [model])
        with self.assertRaises(placement.Ambiguous):
            placement.check_log(log, [model, model])

    def test_gguf_header_sizes_and_unused_nextn(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            source = root / "gguf-py/gguf"
            source.mkdir(parents=True)
            (source / "constants.py").write_text("GGML_QUANT_SIZES = {0: (1, 4)}\n")
            model = root / "model.gguf"
            text = lambda s: struct.pack("<Q", len(s)) + s.encode()
            header = b"GGUF" + struct.pack("<IQQ", 3, 3, 3)
            header += text("general.architecture") + struct.pack("<I", 8) + text("qwen4exp")
            for key, n in (("block_count", 2), ("nextn_predict_layers", 1)):
                header += text(f"qwen4exp.{key}") + struct.pack("<II", 4, n)
            for offset, name in enumerate(("token_embd.weight", "output.weight", "blk.1.nextn.eh_proj.weight")):
                header += text(name) + struct.pack("<IQIQ", 1, 16, 0, offset * 64)
            model.write_bytes(header + bytes(3 * 64))
            self.assertEqual(placement.model_totals(root, model)["vulkan"], 64)
            self.assertEqual(placement.model_totals(root, model, include_mtp=True)["vulkan"], 128)

    def test_file_only_residency_and_identity(self):
        with tempfile.TemporaryDirectory() as work:
            table = Path(work) / "table"
            table.write_bytes(b"x" * (4 * os.sysconf("SC_PAGE_SIZE")))
            self.assertTrue(0 <= placement.table_residency(table, pins.stamp(table), evict=True) <= 1)
            with self.assertRaisesRegex(RuntimeError, "identity changed"):
                placement.table_residency(table, [0, 0, 0, 0])
            with patch.object(placement.os, "posix_fadvise", side_effect=OSError):
                with self.assertRaises(OSError):
                    placement.table_residency(table, pins.stamp(table), evict=True)

    def test_both_shards_point_to_same_inode(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            table = root / "table"
            table.touch()
            paths = {"table": str(table)}
            for key in ("qwen", "swift"):
                nw = root / f"{key}-00001-of-00002.gguf"
                nw.touch()
                pins.shard(nw).symlink_to(table)
                paths[key] = str(nw)
            pins.verify_links(paths)
            paths["table"] = paths["qwen"]
            with self.assertRaisesRegex(RuntimeError, "shard alias"):
                pins.verify_links(paths)

    def test_signature_requires_the_running_build_and_effective_settings(self):
        arm = rules.ARMS[-1]
        props = {"build_info": "b1-5e6424e", "chat_template": "test",
                 "chat_template_caps": {"reasoning_effort_levels": ["low", "high"]},
                 "default_generation_settings": {"params": client.SAMPLERS[arm.model]}}

        class Fake:
            def json(self, path):
                return props if path == "/props" else [{"n_ctx": 65536, "speculative": False}]

        log = """load_tensors: loading model tensors, (load_mode = none)
load_tensors: layer 0 assigned to device Vulkan0, is_swa = 0
load_tensors: layer 1 assigned to device Vulkan0, is_swa = 0
load_tensors: CPU model buffer size = 8.00 MiB
load_tensors: Vulkan0 model buffer size = 64.00 MiB
llama_context: flash_attn = enabled
llama_context: n_batch = 2048
llama_context: n_ubatch = 1024
llama_context: n_threads = 2, n_threads_batch = 2
llama_kv_cache: Vulkan0 KV buffer size = 16.00 MiB
llama_kv_cache: size = 16.00 MiB, K (f16): 8.00 MiB, V (f16): 8.00 MiB
llama_memory_recurrent: Vulkan0 RS buffer size = 8.00 MiB
srv init: prompt cache is disabled - use `--cache-ram N` to enable it
srv init: context checkpoints enabled, max = 4, min spacing = 256
"""
        expected = [dict(architecture="nemotron_h_moe", layers=1, lazy=0,
                         cpu=8 * placement.MIB, vulkan=64 * placement.MIB)]
        signature = driver.signature(Fake(), arm, 65536, log, expected)
        self.assertEqual(signature["reasoning"], "high")
        self.assertTrue(signature["placement"]["flash_attention"])
        for levels, rejected, expected_mode in (
            ([], [], "thinking-on"),
            (["low"], [], "unavailable"),
            (["low", "high"], ["high"], "unavailable"),
        ):
            props["chat_template_caps"] = dict(reasoning_effort_levels=levels,
                                               reasoning_effort_rejected=rejected)
            self.assertEqual(driver.signature(Fake(), arm, 65536, log, expected)["reasoning"], expected_mode)
        props["chat_template_caps"] = {}
        self.assertEqual(driver.signature(Fake(), arm, 65536, log, expected)["reasoning"], "unavailable")
        with self.assertRaises(placement.Ambiguous):
            driver.signature(Fake(), arm, 65536, log.replace("n_ubatch = 1024", "n_ubatch = 512"), expected)
        props["build_info"] = "b1-abcdef0"
        with self.assertRaisesRegex(placement.Contradiction, "server build"):
            driver.signature(Fake(), arm, 65536, log, expected)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def stream(self, *events, done=False):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in events:
            self.wfile.write(b"data: " + json.dumps(event).encode() + b"\n\n")
        if done:
            self.wfile.write(b"data: [DONE]\n\n")

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, b))
        if self.path == "/tokenize":
            payload = json.dumps({"tokens": list(range(sum(client.SIZES)))}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(payload)
        elif self.path == "/completion":
            if self.server.final_fixture is not None:
                self.stream({"tokens": [1]}, self.server.final_fixture)
                return
            if self.server.delay:
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for _ in range(10):
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        time.sleep(.025)
                except BrokenPipeError:
                    pass
                return
            n = len(b["prompt"])
            cache = self.server.cache if b["cache_prompt"] else 0
            self.stream({"tokens": [1]}, dict(stop=True, stop_type="limit", truncated=self.server.truncated,
                        tokens_evaluated=n, tokens_predicted=b["n_predict"],
                        generation_settings=dict(b, **{"speculative.types": self.server.method}),
                        timings=dict(cache_n=cache,prompt_n=n-cache,predicted_n=b["n_predict"],prompt_ms=100,
                                     predicted_ms=1000,draft_n=self.server.draft,draft_n_accepted=0)))
        elif self.path == "/v1/chat/completions":
            message = b["messages"][-1]
            if any(not m.get("reasoning_content", "set") for m in b["messages"]):
                # The pinned server fails on null; seen in the third full run. Empty means it was not omitted.
                self.send_error(500)
                return
            if self.server.raw:
                raw = self.server.raw.pop(0)
                self.stream()
                self.wfile.write(raw)
                return
            if message["role"] == "tool":
                delta = {"content": self.server.reply.format(receipt=json.loads(message["content"])["receipt"])}
                finish = "stop"
            else:
                args, _ = json.JSONDecoder().raw_decode(message["content"].split(": ", 1)[1])
                delta = {"tool_calls": [{"index": 0, "id": "test-call",
                                         "function": {"name": "edit", "arguments": json.dumps(args)}}]}
                finish = "tool_calls"
            self.stream({"choices": [{"delta": delta}]}, {"choices": [{"finish_reason": finish}]},
                        done=self.server.done)


@contextlib.contextmanager
def fake_server():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as fake:
        fake.requests = []
        fake.final_fixture = None
        fake.raw = []
        fake.reply = "{receipt}"
        fake.cache, fake.draft, fake.delay, fake.truncated, fake.done = 4096, 0, False, False, True
        fake.method = "none"
        thread = threading.Thread(target=fake.serve_forever, daemon=True)
        thread.start()
        try:
            yield fake
        finally:
            fake.shutdown()
            thread.join(2)


class FakeTransport(unittest.TestCase):
    def test_tool_only_stage_preserves_miss_on_timeout_and_reports_server_fault(self):
        with fake_server() as fake, tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.write_text("synthetic corpus")
            config = dict(model="qwen", draft="none", tools=True, port=fake.server_port, corpus=str(corpus),
                          request_cap=179, deadline=time.monotonic()+250, reasoning="high", tool_only=True)

            def timeout_after_miss(server, sampler, timeout, reasoning, index):
                self.assertEqual(timeout(), 179)
                if index == 0:
                    return False, False
                raise client.Capped("timeout")

            with contextlib.redirect_stdout(io.StringIO()):
                with patch.object(client, "probe_once", side_effect=timeout_after_miss):
                    capped = client.measure(config)
                fake.raw = [b'data: {"error": {"code": 500}}\n\n']
                failed = client.measure(config)
            self.assertEqual(capped["probes"], [False])
            self.assertEqual(capped["capped_phase"], "tools")
            self.assertEqual(failed["probes"], [])
            self.assertEqual(failed["client_error"], "ServerFault")

    def test_tool_only_warmup_and_all_probes_without_speed_requests(self):
        with fake_server() as fake, tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.write_text("synthetic corpus")
            config = dict(model="qwen", draft="none", tools=True, port=fake.server_port, corpus=str(corpus),
                          request_cap=179, deadline=time.monotonic()+15, reasoning="high", tool_only=True)
            with contextlib.redirect_stdout(io.StringIO()):
                result = client.measure(config)
            self.assertFalse(result["speed_valid"])
            self.assertEqual(result["probes"], [True] * 13)
            completion, = [body for path, body in fake.requests if path == "/completion"]
            self.assertEqual((len(completion["prompt"]), completion["n_predict"], completion["seed"]),
                             (512, 128, 100))
            self.assertFalse(completion["cache_prompt"])
            self.assertEqual(sum(path == "/v1/chat/completions" for path, _ in fake.requests), 16)

    def test_live_check_requests_one_short_pair_and_one_tool_loop(self):
        with fake_server() as fake, tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.write_text("synthetic corpus")
            config = dict(model="qwen", draft="none", tools=True, port=fake.server_port, corpus=str(corpus),
                          request_cap=2, deadline=time.monotonic()+15, reasoning="high", live_check=True)
            with contextlib.redirect_stdout(io.StringIO()):
                result = client.measure(config)
                wrong = client.measure(dict(config, reference_ids="different"))
            self.assertTrue(result["requests_valid"])
            self.assertFalse(result["speed_valid"])
            self.assertEqual((result["singles"], result["loops"]), (0, 1))
            samples = [body for path, body in fake.requests if path == "/completion"]
            self.assertEqual([(len(body["prompt"]), body["n_predict"]) for body in samples],
                             [(512, 32), (4096, 32), (4608, 32)])
            self.assertEqual(samples[1]["prompt"], samples[2]["prompt"][:4096])
            self.assertEqual(sum(path == "/v1/chat/completions" for path, _ in fake.requests), 2)
            self.assertIn("token IDs differ", wrong["invalid_reason"])

    def test_tool_reply_needs_the_value_but_not_exact_wording(self):
        for reply, good, exact in (("{receipt}", True, 1), ('{{"receipt": "{receipt}"}}', True, 0),
                                   ("saved", False, 0), ("{receipt}0", False, 0), ("", False, 0)):
            with self.subTest(reply=reply), fake_server() as fake:
                fake.reply = reply
                result = {}
                with contextlib.redirect_stdout(io.StringIO()):
                    client.probe_tools(client.Server(fake.server_port), client.SAMPLERS["qwen"], lambda: 2,
                                       result, "low", smoke=True)
                self.assertEqual((result["tools"], result["exact_replies"]), ("pass" if good else "fail", exact))

    def test_tool_stage_continues_after_misses_and_keeps_speed_when_capped(self):
        with fake_server() as fake, tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.write_text("synthetic corpus")
            config = dict(model="inkling", draft="none", tools=True, port=fake.server_port, corpus=str(corpus),
                          request_cap=2, deadline=time.monotonic() + 15, reasoning="high")
            good = dict(role="assistant", content=None, tool_calls=[])
            for failure, completed, capped in ((client.Invalid("tool ID changed"), 13, None),
                                               (TimeoutError(), 2, "tools")):
                with self.subTest(failure=failure), contextlib.redirect_stdout(io.StringIO()), patch.object(
                    client, "tool_reply", side_effect=[("stop", good)] * 2 + [failure] * 11
                ):
                    result = client.measure(config)
                self.assertTrue(result["speed_valid"])
                self.assertEqual(result["probes"], [False] * completed)
                self.assertEqual(result.get("capped_phase"), capped)

    def test_malformed_reply_is_a_miss_but_server_fault_is_not(self):
        def sse(value):
            return b"data: " + json.dumps(value).encode() + b"\n\n"

        def delta(value):
            return sse({"choices": [{"delta": value}]})

        bad = (b"data: {broken\n\n", b"data: \xff\n\n", sse([]), sse({"choices": {}}), sse({"choices": ["x"]}),
               delta([]), delta({"content": 1}), delta({"tool_calls": ["x"]}),
               delta({"tool_calls": [{"index": 0, "function": {"name": "edit", "arguments": {}}}]}))
        faults = (sse({"error": {"code": 500}}), delta({"content": "cut off"}))
        with fake_server() as fake, contextlib.redirect_stdout(io.StringIO()):
            server = client.Server(fake.server_port)
            for raw in bad:
                with self.subTest(raw=raw):
                    fake.raw, result = [raw], {}
                    client.probe_tools(server, client.SAMPLERS["qwen"], lambda: 2, result, "high")
                    self.assertEqual(result["probes"], [False] + [True] * 12)
            for raw in faults:
                with self.subTest(raw=raw):
                    fake.raw, result = [raw], {}
                    with self.assertRaises(client.ServerFault):
                        client.probe_tools(server, client.SAMPLERS["qwen"], lambda: 2, result, "high")
                    self.assertEqual(result["probes"], [])

    def test_full_measurement_uses_disjoint_blocks_and_caches_only_followups(self):
        with fake_server() as fake, tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.write_text("synthetic corpus")
            config = dict(model="swift", draft="none", tools=True, port=fake.server_port, corpus=str(corpus),
                          request_cap=2,deadline=time.monotonic()+15,reasoning="high")
            with contextlib.redirect_stdout(io.StringIO()):
                result = client.measure(config)
            self.assertTrue(result["speed_valid"])
            self.assertEqual((result["singles"], result["loops"]), (10, 3))
            b = [body for path, body in fake.requests if path == "/completion"]
            self.assertEqual([len(x["prompt"]) for x in b], [512,4096,4608,4096,4608,4096,4608,16384])
            self.assertEqual([x["cache_prompt"] for x in b], [False,False,True,False,True,False,True,False])
            used = set()
            for index in (0, 2, 4, 6, 7):
                block = set(b[index]["prompt"])
                self.assertFalse(used & block)
                used |= block
            for i in (1, 3, 5):
                self.assertEqual(b[i]["prompt"], b[i+1]["prompt"][:4096])
            tool_bodies = [body for path, body in fake.requests if path == "/v1/chat/completions"]
            self.assertEqual(len(tool_bodies), 16)
            self.assertTrue(all(body["reasoning_effort"] == "high"
                                and body["chat_template_kwargs"] == {"enable_thinking": True}
                                for body in tool_bodies))
            with contextlib.redirect_stdout(io.StringIO()):
                wrong = client.measure(dict(config, reference_ids="not the observed hash"))
            self.assertIn("token IDs differ", wrong["invalid_reason"])

    def test_no_levels_uses_thinking_and_missing_low_preserves_speed(self):
        with fake_server() as fake, tempfile.TemporaryDirectory() as tmp:
            corpus = Path(tmp) / "corpus"
            corpus.write_text("synthetic corpus")
            config = dict(model="cascade", draft="none", tools=True, port=fake.server_port, corpus=str(corpus),
                          request_cap=2, deadline=time.monotonic() + 15)
            with contextlib.redirect_stdout(io.StringIO()):
                thinking = client.measure(dict(config, reasoning="thinking-on"))
            self.assertEqual(thinking["tools"], "pass")
            tool_bodies = [body for path, body in fake.requests if path == "/v1/chat/completions"]
            self.assertEqual(len(tool_bodies), 16)
            self.assertTrue(all("reasoning_effort" not in body
                                and body["chat_template_kwargs"] == {"enable_thinking": True}
                                for body in tool_bodies))

            fake.requests.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                unavailable = client.measure(dict(config, reasoning="unavailable"))
            self.assertTrue(unavailable["speed_valid"])
            self.assertEqual(unavailable["tools"], "inconclusive")
            self.assertEqual(rules.verdict(dict(unavailable, setup="confirmed"), (50, 100), FULL,
                                           provisional=True), "inconclusive")
            self.assertFalse(any(path == "/v1/chat/completions" for path, _ in fake.requests))

    def test_bad_cache_truncation_or_draft_are_rejected(self):
        with fake_server() as fake:
            server = client.Server(fake.server_port)
            sample = client.SAMPLERS["qwen"]
            fake.cache = 3900
            with self.assertRaisesRegex(client.Invalid,"prefix reuse"):
                client.completion(server,[1]*4608,101,sample,2,follow=True)
            fake.truncated = True
            with self.assertRaisesRegex(client.Invalid,"terminal completion"):
                client.completion(server,[1]*4096,101,sample,2)
            fake.truncated, fake.draft = False, 4
            with self.assertRaisesRegex(client.Invalid,"unexpected speculative"):
                client.completion(server,[1]*4096,101,sample,2)

    def test_completion_replays_sanitized_inkling_warmup(self):
        fixture = json.loads(Path(__file__).with_name("inkling-warmup-final.json").read_text())
        with fake_server() as fake:
            fake.final_fixture = fixture
            server = client.Server(fake.server_port)
            sample = client.SAMPLERS["inkling"]
            result = client.completion(server, [1] * 512, 100, sample, 2, draft="draft-dflash2")
            self.assertEqual((result["prompt"], result["cached"], result["output"]), (512, 0, 128))
            self.assertEqual((result["proposed"], result["accepted"]), (190, 31))
            methods = fixture["generation_settings"]
            for value in ("none,draft-mtp", "none,draft-dflash2,ngram-mod", "none,draft-dflash2,"):
                methods["speculative.types"] = value
                with self.assertRaisesRegex(client.Invalid, "effective speculative type differs"):
                    client.completion(server, [1] * 512, 100, sample, 2, draft="draft-dflash2")

    def test_plain_completion_accepts_both_none_entries(self):
        with fake_server() as fake:
            fake.method = "none,none"
            server = client.Server(fake.server_port)
            result = client.completion(server, [1] * 512, 100, client.SAMPLERS["qwen"], 2)
            self.assertEqual(result["proposed"], 0)

    def test_keepalives_do_not_extend_request_and_missing_done_fails(self):
        with fake_server() as fake:
            server = client.Server(fake.server_port)
            fake.delay = True
            with self.assertRaises(client.Capped):
                client.completion(server,[1]*4096,101,client.SAMPLERS["qwen"],.075)
            fake.done = False
            with self.assertRaisesRegex(client.ServerFault,"truncated SSE"):
                client.tool_reply(server,[{"role":"user","content":'Call edit: {}'}],client.SAMPLERS["qwen"],2)


class Rehearsal(unittest.TestCase):
    def test_tool_only_arm_verdict_with_interruption_teardown_or_setup_change(self):
        arm = rules.ARMS[1]
        for scenario, expected in (("interrupt", "fail"), ("teardown", "pass"), ("setup", "inconclusive")):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                guard = driver.Guard()
                health = type("Health", (), {
                    "inputs": {"unused": []}, "pid": None, "guard": guard,
                    "sample": lambda self, *args, **kwargs: None,
                })()
                manifest = {"paths": {"table": "unused"}, "totals": {"qwen": {"none": [{}]}}}
                run = driver.Runner(root, manifest, health, time.monotonic() + 480)
                popen, stop = subprocess.Popen, driver.stop_owned
                load_signature = driver.signature

                def start(argv, **kwargs):
                    out = kwargs["stdout"]
                    if argv == ["placeholder-server"]:
                        out.write(b"load_tensors: loading model tensors, (load_mode = none)\n")
                    elif scenario == "interrupt":
                        out.write(b'{"phase":"tools","case":0,"verdict":"pass"}\n'
                                  b'{"phase":"tools","case":1,"verdict":"fail"}\n{"phase":')
                    else:
                        out.write(json.dumps({"phase": "result", "probes": [True] * 13}).encode() + b"\n")
                    out.flush()
                    return popen(["sleep", "60" if argv == ["placeholder-server"] else "0"], **kwargs)

                def signature(server, arm, context, log, expected):
                    if scenario == "setup":
                        with patch.object(server, "json", side_effect=[{"build_info": "b1-fffffff"}, []]):
                            return load_signature(server, arm, context, log, expected)
                    return {"reasoning": "high"}

                def wait(worker, *args, **kwargs):
                    worker.wait(timeout=2)
                    if scenario == "interrupt":
                        raise TimeoutError("interrupted client")

                def stop_owned(process, record, limit, **kwargs):
                    stop(process, record, limit, **kwargs)
                    if scenario == "teardown" and process.pid == run.health.pid:
                        raise driver.HardStop(guard.stop("low memory"))

                with (patch.object(subprocess, "Popen", side_effect=start),
                      patch.object(driver, "stop_owned", side_effect=stop_owned),
                      patch.object(run, "ready"), patch.object(run, "wait", side_effect=wait),
                      patch.object(driver, "server_command", return_value=["placeholder-server"]),
                      patch.object(driver, "signature", side_effect=signature),
                      patch.object(driver, "matching_tool_setup", return_value=True),
                      patch.object(driver, "table_mapped", return_value=True),
                      patch.object(pins, "verify_links"), patch.object(client, "io_counters", return_value={}),
                      patch.object(driver, "free_ports")):
                    if scenario == "teardown":
                        with self.assertRaisesRegex(driver.HardStop, "low memory"):
                            run.arm(arm, True, tool_end=run.cutoff)
                        result = run.results[arm.name]
                    else:
                        result = run.arm(arm, True, tool_end=run.cutoff)
                self.assertEqual(rules.tool_only_verdict(result, cleanup_verified=True), expected)
                if scenario == "interrupt":
                    self.assertEqual(power.load(root / arm.name / "result.json")["probes"], [True, False])

    def test_tool_only_schedule_and_reset_reserves(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = 100
            health = type("Health", (), {})()
            run = driver.Runner(Path(tmp), {}, health, now + 1080)
            calls = []

            def reset(arm, end):
                nonlocal now
                calls.append(("reset", arm.name, end - now))
                now += 60
                return False

            def arm(arm, reset, *, tool_end):
                calls.append((arm.name, arm.draft, reset, tool_end - now))
                return dict(setup="failed")

            def rest(arm):
                nonlocal now
                calls.append(("rest", arm.name))
                now += 120
                return True

            with (patch.object(time, "monotonic", side_effect=lambda: now),
                  patch.object(pins, "git", return_value=rules.TOOL_CORPUS_TREE),
                  patch.object(run, "prepare_corpus"),
                  patch.object(run, "reset_table", side_effect=reset),
                  patch.object(run, "arm", side_effect=arm),
                  patch.object(run, "rest", side_effect=rest)):
                run.run_tools()
                run.cutoff = now + 1079
                run.run_tools()
            self.assertEqual(calls, [("reset", "qwen-plain", 60), ("qwen-plain", "none", False, 420),
                                     ("rest", "swift"), ("swift", "none", True, 480)])
            self.assertEqual(run.results["qwen-plain"]["status"], "not measured")

    def test_live_check_continues_after_child_exits_during_requests(self):
        class Health:
            pid = None
            headroom = 22 * 1024**2
            inputs = {}

            def sample(self, force=False, *, retiring=None):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            manifest = {"paths": {}, "totals": {"inkling": {"draft-dflash2": [{}, {}]}}}
            run = driver.Runner(Path(tmp), manifest, Health(), time.monotonic() + 740)
            popen = subprocess.Popen
            start_arm = run.arm
            attempts = []

            def start(argv, **kwargs):
                if argv == ["placeholder-server"]:
                    kwargs["stdout"].write(b"load_tensors: loading model tensors, (load_mode = none)\n"
                                           b"load_tensors: loading model tensors, (load_mode = none)\n")
                    kwargs["stdout"].flush()
                    argv = ["sleep", ".3"]
                elif any(str(arg).endswith("/client.py") for arg in argv):
                    argv = ["sleep", "60"]
                return popen(argv, **kwargs)

            def arm(arm, reset, **kwargs):
                attempts.append((arm.name, reset))
                if arm == rules.ARMS[0]:
                    return start_arm(arm, reset, **kwargs)
                return dict(step="short-follow", client_error="Invalid")

            with (patch.object(run, "arm", side_effect=arm),
                  patch.object(run, "ready"),
                  patch.object(run, "recover_check", return_value=True),
                  patch.object(run, "reset_table", side_effect=[False, None, None, None, None]),
                  patch.object(driver, "server_command", return_value=["placeholder-server"]),
                  patch.object(driver, "free_ports"),
                  patch.object(driver, "signature", return_value={"reasoning": "low"}),
                  patch.object(client, "io_counters", return_value={}),
                  patch.object(subprocess, "Popen", side_effect=start)):
                run.run_check()
            first = run.results["inkling-first"]
            self.assertEqual((first["status"], first["step"]), ("failed", "during requests"))
            self.assertIn("server exited", first["reason"])
            self.assertEqual(attempts[0], ("qwen-plain", False))
            second = run.results["qwen-plain"]
            self.assertEqual(second["step"], "cache reset")
            self.assertEqual(second["after_reset"], {"status": "failed", "step": "short-follow"})
            self.assertEqual(attempts[-1][0], "cascade")
            row = json.loads((Path(tmp) / "inkling-first/load-memory.jsonl").read_text().splitlines()[0])
            self.assertTrue({"available_kib", "gpu_reclaim_kib", "gpu_active_kib", "page_cache_kib",
                             "swap_used_kib", "server_gtt_kib", "server_swap_kib"} <= row.keys())

    def test_load_telemetry_records_problems_without_stopping(self):
        read = driver.server_memory

        def slow(proc):
            time.sleep(1.1)
            return read(proc)

        def exiting(_):
            raise KeyError("VmSwap")

        for name, reader in (("slow", slow), ("exiting", exiting)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "load-memory.jsonl"
                with subprocess.Popen(["sleep", "60"]) as proc:
                    try:
                        with patch.object(driver, "server_memory", side_effect=reader):
                            # The guard's reason must survive a telemetry problem.
                            with self.assertRaisesRegex(driver.HardStop, "server swap limit"):
                                with driver.watch_load(path, proc) as report:
                                    time.sleep(1.3)
                                    raise driver.HardStop("server swap limit")
                    finally:
                        proc.kill()
                events = [json.loads(line).get("event") for line in path.read_text().splitlines()]
                self.assertGreater(report["max_gap_s"], 1)
                if name == "slow":
                    self.assertGreaterEqual(report["samples"], 1)
                    self.assertIn("gap", events)
                else:
                    self.assertEqual(report["samples"], 0)
                    self.assertGreaterEqual(report["errors"], 2)
                    self.assertTrue(report["finished"])
                    self.assertEqual(set(events), {"error"})

    def test_load_telemetry_reports_a_stuck_reader(self):
        release = threading.Event()
        with tempfile.TemporaryDirectory() as tmp, subprocess.Popen(["sleep", "60"]) as proc:
            try:
                path = Path(tmp) / "load-memory.jsonl"
                with patch.object(driver, "server_memory", side_effect=lambda _: release.wait(5) and {}):
                    with driver.watch_load(path, proc) as report:
                        time.sleep(.1)
                        reader, = (t for t in threading.enumerate() if t.name == "load-log")
                    self.assertFalse(report["finished"])
                    self.assertGreater(report["max_gap_s"], 1)
                    closed = dict(report)
                    release.set()
                    reader.join(5)
                    self.assertFalse(reader.is_alive())
                # A read that returns late publishes nothing.
                self.assertFalse(path.exists())
                self.assertEqual(report, closed)
            finally:
                release.set()
                proc.kill()

    def test_interrupted_setup_keeps_partial_result_and_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            class Health:
                inputs = {}
                pid = None

                def sample(self, force=False, *, retiring=None):
                    pass

            run = driver.Runner(Path(tmp), {"paths": {"table": "unused"}}, Health(), time.monotonic() + 740)
            with (patch.object(run, "recover_check", return_value=True),
                  patch.object(run, "reset_table", return_value=True),
                  patch.object(run, "ready", side_effect=driver.HardStop("server swap limit")),
                  patch.object(driver, "server_command", return_value=["sleep", "60"]),
                  patch.object(driver, "free_ports")):
                with self.assertRaisesRegex(driver.HardStop, "server swap limit"):
                    run.run_check()
            partial = run.results["qwen-plain"]
            self.assertEqual((partial["status"], partial["step"]), ("started", "load"))
            self.assertEqual(partial["hard_stop"], "server swap limit")
            self.assertEqual(power.load(Path(tmp) / "qwen-plain/result.json")["step"], "load")
            self.assertEqual(run.results["inkling-first"]["status"], "not reached")

    def test_precheck_rejects_boot_at_thirty_minutes(self):
        with patch.object(driver, "boot_uptime", return_value=1800):
            with self.assertRaisesRegex(driver.HardStop, "fresh boot"):
                driver.precheck(Path("/unused"), 0)

    def test_live_check_exit_and_sample_race_preserve_hard_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            class Dead:
                def poll(self):
                    return 1

            class Health:
                pid = 123

                def sample(self, force=False):
                    if force:
                        raise driver.HardStop("kernel OOM")

            run = driver.Runner(Path(tmp), {}, Health(), 900)
            with self.assertRaisesRegex(driver.HardStop, "kernel OOM"):
                run.check_request_server(Dead(), live_check=True)
            with patch.object(Dead, "poll", side_effect=[None, 1]), patch.object(
                run.health, "sample", side_effect=[KeyError("VmSwap"), driver.HardStop("system swap-in")]
            ):
                with self.assertRaisesRegex(driver.HardStop, "system swap-in"):
                    run.sample_requests(Dead(), live_check=True)

    def test_live_check_minimum_start_reserve(self):
        with tempfile.TemporaryDirectory() as tmp:
            health = type("Health", (), {"sample": lambda self, **_: None, "headroom": 22 * 1024**2})()
            for budget, first in ((499, "inkling-first"), (500, "qwen-plain")):
                run = driver.Runner(Path(tmp), {}, health, 100 + budget)
                with (patch.object(time, "monotonic", return_value=100),
                      patch.object(run, "arm", return_value={"capped_phase": "short-follow"}) as start,
                      patch.object(run, "recover_check", return_value=True),
                      patch.object(run, "reset_table", return_value=True)):
                    run.run_check()
                self.assertEqual(start.call_args_list[0].args[0].name, first)
                self.assertEqual(run.results[first]["status"], "not reached")
                self.assertEqual(run.results[first]["step"], "short-follow")

    def test_live_check_shares_budget_and_continues_after_control_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            now = 100
            health = type("Health", (), {"sample": lambda self, **_: None, "headroom": 22 * 1024**2})()
            run = driver.Runner(Path(tmp), {}, health, now + 740)
            seen = []

            def arm(arm, reset, *, check_end):
                nonlocal now
                seen.append((arm.name, arm.draft, check_end - now))
                now += 60
                if len(seen) == 1:
                    return dict(step="load", setup="failed")
                return dict(requests_valid=True, tools="pass")

            with (patch.object(time, "monotonic", side_effect=lambda: now),
                  patch.object(run, "arm", side_effect=arm),
                  patch.object(run, "recover_check", return_value=True),
                  patch.object(run, "reset_table", return_value=True)):
                run.run_check()
            self.assertEqual([x[2] for x in seen], [340, 380, 420, 460, 500])
            self.assertEqual(seen[3][:2], ("swift", "draft-mtp"))
            self.assertEqual([x[0] for x in seen], ["qwen-plain", "inkling-first", "qwen-mtp", "swift", "cascade"])
            self.assertEqual(run.results["qwen-plain"]["status"], "failed")
            self.assertEqual(run.results["cascade"]["status"], "worked")

    def test_schedule_runs_both_qwen_arms_and_cascade_after_control(self):
        with tempfile.TemporaryDirectory() as root:
            run = driver.Runner(Path(root), {}, None, time.monotonic()+rules.CEILING)
            seen = []

            def fake_arm(arm, reset, *, fit=False):
                seen.append((arm.name, arm.draft, fit))
                if arm.name == "qwen-mtp":
                    return valid(pairs=[44,45,46])
                return valid()

            with patch.object(run,"rest",return_value=True), patch.object(run,"arm",side_effect=fake_arm):
                run.run()
            self.assertEqual([s[0] for s in seen[:6]], [a.name for a in rules.ARMS])
            self.assertEqual(seen[3][1], "draft-mtp")
            self.assertEqual(run.summary()[1], dict(qwen="pass",swift="pass",cascade="provisional pass"))
            self.assertEqual(len([s for s in seen if s[2]]), 1)

    def test_control_tool_misses_do_not_end_the_session(self):
        misses = [True] * 3 + [False] * 2 + [True] * 8
        with tempfile.TemporaryDirectory() as root:
            run = driver.Runner(Path(root), {}, None, time.monotonic() + rules.CEILING)

            def fake_arm(arm, reset, *, fit=False):
                if arm.name == "swift":
                    return valid(tools="fail", probes=[False] * 3 + [True] * 10)
                return valid(tools="fail", probes=misses)

            with patch.object(run, "rest", return_value=True), patch.object(run, "arm", side_effect=fake_arm):
                run.run()
            self.assertEqual(run.summary()[1], dict(qwen="pass", swift="fail", cascade="provisional pass"))

    def test_failed_control_and_failed_load_do_not_start_extra_arms(self):
        with tempfile.TemporaryDirectory() as root:
            run = driver.Runner(Path(root), {}, None, time.monotonic()+rules.CEILING)
            with patch.object(run,"arm",return_value=valid(speed_valid=False)) as start:
                run.run()
            self.assertEqual(start.call_count,1)
            self.assertEqual(run.summary()[1]["qwen"],"not measured")
            run.results.clear()
            with patch.object(run,"rest",return_value=True), patch.object(
                run,"arm",side_effect=lambda arm,*_,**__: valid(setup="failed",load_failed=True)
                if arm.name=="qwen-plain" else valid()
            ) as start:
                run.run()
            names = [c.args[0].name for c in start.call_args_list]
            self.assertNotIn("qwen-mtp",names)
            self.assertNotIn("swift",names)

    def test_deadline_and_owned_reap(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            h = type("Health", (), {"sample": lambda self: None})()
            run = driver.Runner(path, {}, h, time.monotonic()+rules.CEILING)
            with subprocess.Popen(["sleep", "60"]) as proc:
                try:
                    with self.assertRaises(TimeoutError):
                        run.wait(proc,time.monotonic()+.05)
                finally:
                    driver.stop_owned(proc,path/"stops",time.monotonic()+2,grace=.2)
            self.assertIsNotNone(proc.returncode)
            self.assertIn('"event": "reaped"',(path/"stops").read_text())

    def test_sigterm_resistant_child_is_monitored_and_reaped(self):
        with tempfile.TemporaryDirectory() as folder:
            stop_log = Path(folder) / "stops"
            command = [sys.executable, "-c", "import signal, time; "
                       "signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"]
            guard = driver.Guard()
            self.assertIsNone(guard.sample(1, 3 * 1024**2, 0, 0))
            samples = []

            def sample(force):
                # Exercise the real 10 s guard without waiting through an
                # entire hardware sampling interval in this offline test.
                ns = (8 + 4 * len(samples)) * 10**9
                samples.append(force)
                if reason := guard.sample(ns, 3 * 1024**2, 0, 0):
                    raise driver.HardStop(reason)

            with subprocess.Popen(command, stdout=subprocess.PIPE, text=True) as proc:
                try:
                    self.assertEqual(proc.stdout.readline().strip(), "ready")
                    driver.stop_owned(proc, stop_log, time.monotonic() + 2, grace=.45, sample=sample)
                finally:
                    if proc.poll() is None:
                        proc.kill()
            self.assertEqual(proc.returncode, -9)
            self.assertTrue(samples[0])
            self.assertGreaterEqual(guard.last_ns, 16 * 10**9)
            self.assertIsNone(guard.reason)
            self.assertIn('"event": "reaped"', stop_log.read_text())

    def test_hard_stop_prevents_later_arms_and_keeps_completed_control(self):
        with tempfile.TemporaryDirectory() as root:
            run = driver.Runner(Path(root), {}, None, time.monotonic() + rules.CEILING)
            with patch.object(run, "rest", side_effect=driver.HardStop("AC lost")), patch.object(
                run, "arm", return_value=valid()
            ) as start:
                with self.assertRaisesRegex(driver.HardStop, "AC lost"):
                    run.run()
            self.assertEqual(start.call_count, 1)
            self.assertEqual(run.results["inkling-first"]["tools"], "pass")
            self.assertIsNone(run.summary()[0])

    def test_outer_alarm_interrupts_blocked_precheck_before_start(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            revision = "a" * 40
            (root / "approved").write_text(revision)
            power.persist(root / "manifest.json", {})

            class Observer:
                def poll(self):
                    return None

                def wait(self, timeout):
                    return 0

            def blocked(*_):
                time.sleep(2)
                self.fail("outer timer did not interrupt precheck")

            create_temp = tempfile.TemporaryDirectory
            with (
                patch.object(pins, "verify_checkout"),
                patch.object(pins, "verify_manifest", return_value={}),
                patch.object(tempfile, "TemporaryDirectory", side_effect=lambda **_: create_temp(dir=root)),
                patch.object(launch.subprocess, "Popen", return_value=Observer()),
                patch.object(Path, "exists", autospec=True, side_effect=lambda p: p.name == "power.json"),
                patch.object(driver, "precheck", side_effect=blocked),
                patch.object(rules, "CEILING", 3.2),
            ):
                with self.assertRaisesRegex(TimeoutError, "outer MoE screen ceiling"):
                    launch.run(root, revision)
            self.assertFalse((root / "started").exists())


class RecoveryTests(unittest.TestCase):
    def test_check_waits_for_a_full_recovery_window(self):
        class Health:
            headroom = 22 * 1024**2
            swap_pages = (100, 200)

            def sample(self, force=False):
                self.last_sample_ns = now * 10**9

            def recovered(self, start_ns, start_pages):
                return (self.last_sample_ns - start_ns >= 30 * 10**9
                        and start_pages == self.swap_pages)

        with tempfile.TemporaryDirectory() as root:
            now = 100
            run = driver.Runner(Path(root), {}, Health(), 900)

            def advance(deadline):
                nonlocal now
                now = deadline

            with (patch.object(time, "monotonic", side_effect=lambda: now),
                  patch.object(run, "rest_until", side_effect=advance)):
                self.assertFalse(run.recover_check(130, first=False))
                self.assertTrue(run.recover_check(161, first=False))
                self.assertEqual(now, 160)

    def test_recovery_swap_limits_in_both_directions_and_headroom(self):
        memory = dict(MemAvailable=22 * 1024**2, SwapTotal=1024, SwapFree=1024)
        counters = [100, 200]
        with (
            tempfile.TemporaryDirectory() as work,
            patch.object(driver, "meminfo", return_value=memory),
            patch.object(Path, "read_text", autospec=True,
                         side_effect=lambda _: f"pswpin {counters[0]}\npswpout {counters[1]}\n"),
            patch.object(driver.clocks, "discover", return_value=[]),
            patch.object(power, "current", return_value={"stage": "held"}),
            patch.object(driver, "desktop"),
            patch.object(driver, "check_disk"),
            patch.object(driver, "kernel_audit"),
        ):
            path = Path(work)
            health = driver.Health(path, path, {}, lambda: None, 0)

            def sample(at):
                with patch.object(time, "monotonic_ns", return_value=at * 10**9):
                    health.sample(force=True)

            sample(1)
            memory["SwapFree"] -= 4
            counters[1] += 1500  # Before the recovery window; log it, but do not count it against recovery.
            start = 9
            cases = (
                (1024, 1024, 22 * 1024**2, True),
                (1025, 1024, 22 * 1024**2, False),
                (1024, 1025, 22 * 1024**2, False),
                (1024, 1024, 22 * 1024**2 - 1, False),
            )
            for pages_in, pages_out, headroom, expected in cases:
                with self.subTest(pages_in=pages_in, pages_out=pages_out, headroom=headroom):
                    memory["MemAvailable"] = headroom
                    sample(start)
                    baseline = health.last_sample_ns, health.swap_pages
                    counters[0] += pages_in
                    counters[1] += pages_out
                    for offset in (8, 16, 24, 29):
                        sample(start + offset)
                    self.assertFalse(health.recovered(*baseline))
                    sample(start + 30)
                    self.assertEqual(health.recovered(*baseline), expected)
                    start += 32
            with (path / "health.jsonl").open() as evidence:
                # The read_text mock only supplies synthetic /proc/vmstat.
                rows = [json.loads(line) for line in evidence]
            self.assertEqual(rows[-2]["swap_growth_kib"], 4)
            self.assertEqual(rows[-1]["swap_in_delta_pages"], 1024)
            self.assertEqual(rows[-1]["swap_out_delta_pages"], 1024)


class PowerTests(unittest.TestCase):
    def initial(self):
        return dict(ac=True, owner="test-owner", profile="performance", holds=[])

    def test_ac_loss_early_release_and_conflicting_hold_latch(self):
        initial = self.initial()
        for conflict in (dict(ac=False, holds=[power.TAG]), dict(holds=[]), dict(holds=["foreign"])):
            state = power.Observation(initial)
            state.observe(dict(initial, holds=[power.TAG]))
            state.observe(dict(initial, **conflict))
            self.assertIsNotNone(state.problem)
            state.observe(initial, exited=True)
            self.assertIsNotNone(state.problem)

    def test_restoration_only_writes_a_verified_balanced_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            baseline = self.initial()
            power.persist(state/"baseline.json",baseline)
            row = dict(baseline,stage="released",profile="balanced",problem=None,time=time.monotonic())
            power.persist(state/"power.json",row)
            def write(profile):
                row["profile"] = profile
                power.persist(state/"power.json",row)

            power.restore(state,state,lambda:row,write,pause=lambda _:None)
            self.assertEqual(power.load(state/"power-result.json")["result"],"restored")
            with patch.object(power,"current",return_value=dict(row,stage="released",profile="balanced")):
                with self.assertRaisesRegex(RuntimeError,"power check"):
                    power.restore(state,state,lambda:dict(row,ac=False),lambda _:self.fail("wrote"))
