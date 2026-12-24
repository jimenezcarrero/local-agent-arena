"""Supervised, single-start arm runner. The public entry point is launch.py."""
from dataclasses import replace
from collections import deque
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error

import client
import pins
import placement
import power
import rules

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "muse15-memory"))
sys.path.insert(0, str(HERE.parent / "muse15-launches"))
from guard import Guard
import idle_hold
import clocks

PORT = 8081
CLIENT = HERE / "client.py"
PORTS = "sport = :8080 or sport = :8081 or sport = :11435"
RECOVERY_WINDOW = 30
RECOVERY_SWAP_PAGES = 1024


class HardStop(RuntimeError):
    pass


class CandidateMiss(RuntimeError):
    pass


def output(*argv, timeout=2):
    return subprocess.check_output(argv, timeout=timeout, text=True).strip()


def append(path, **row):
    with path.open("a") as out:
        print(json.dumps(row), file=out)


def free_ports():
    if output("ss", "-Hltn", PORTS):
        raise HardStop("reserved ports are not free")


def meminfo(path=Path("/proc/meminfo")):
    return {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+) kB$", path.read_text(), re.M)}


def kernel_audit(epoch):
    text = output("journalctl", "--system", "-k", "--since", f"@{int(epoch)}",
                  "-q", "--no-pager", "-o", "cat", timeout=3)
    if re.search(r"Killed process \d+|oom-kill:|Out of memory:|Memory cgroup out of memory", text, re.I):
        raise HardStop("kernel OOM")


def desktop():
    if output("omarchy-shell", "lock", "isLocked") != "false":
        raise HardStop("desktop locked")
    current = idle_hold.status()
    if current["screensaverStarted"] or current["processes"]["screensaver"] or current["processes"]["lock"]:
        raise HardStop("screensaver or lock")
    return current


def boot_uptime():
    return float(Path("/proc/uptime").read_text().split()[0])


def precheck(root, epoch):
    uptime = boot_uptime()
    memory = meminfo()
    if not 0 <= uptime < 1800 or os.sysconf("SC_PAGE_SIZE") != 4096:
        raise HardStop("fresh boot and expected page size required")
    if memory["SwapTotal"] - memory["SwapFree"] > 256 * 1024:
        raise HardStop("initial swap exceeds limit")
    headroom = memory["MemAvailable"] + memory.get("GPUReclaim", 0)
    if headroom < 22 * 1024**2:
        raise HardStop("initial memory headroom too low")
    check_disk(root)
    free_ports()
    if not Path("/var/log/journal").is_dir() or not output("journalctl", "--system", "-k", "-n", "1",
                                                            "-q", "--no-pager", "-o", "cat"):
        raise HardStop("kernel journal unavailable")
    kernel_audit(epoch)
    return uptime, desktop()["stayAwake"]


def check_disk(root):
    disk = os.statvfs(root)
    if disk.f_bavail * disk.f_frsize < 10 * 1024**3:
        raise HardStop("disk reserve")


class Health:
    def __init__(self, root, state, inputs, idle, epoch):
        self.root, self.state, self.inputs, self.idle, self.epoch = root, state, inputs, idle, epoch
        self.guard = Guard()
        self.next = 0.
        self.arm = "precheck"
        self.pid = None
        self.xe = clocks.discover()
        memory = meminfo()
        self.initial_swap = memory["SwapTotal"] - memory["SwapFree"]
        self.swap_pages = None
        self.last_sample_ns = None
        self.headroom = 0

    def sample(self, force=False, *, retiring=None):
        if not force and time.monotonic() < self.next:
            return
        now = time.monotonic_ns()
        memory = meminfo()
        vmstat = dict(re.findall(r"^(pswpin|pswpout) (\d+)$", Path("/proc/vmstat").read_text(), re.M))
        pages = int(vmstat["pswpin"]), int(vmstat["pswpout"])
        proc = Path("/proc") / str(self.pid) if self.pid is not None else None
        row = dict(ns=now, phase=self.arm, **memory_components(memory),
                   swap_free_kib=memory["SwapFree"], swap_in_pages=pages[0], swap_out_pages=pages[1],
                   swap_growth_kib=memory["SwapTotal"] - memory["SwapFree"] - self.initial_swap,
                   teardown=retiring is not None, server_swap_kib=0)
        if proc and (retiring is None or retiring.poll() is None):
            try:
                row.update(server_memory(proc))
            except (FileNotFoundError, ProcessLookupError, KeyError):
                if retiring is None or retiring.poll() is None:
                    raise
        if self.xe:
            row["xe"] = clocks.sample(self.xe)
        append(self.root / "health.jsonl", **row)
        # Keep counting host telemetry while retiring the server, including
        # after it exits. Only the candidate's inference floor is suspended.
        swap = row["server_swap_kib"]
        reason = self.guard.sample(now, memory["MemAvailable"], swap, pages[0])
        if reason:
            raise HardStop(reason)
        if self.swap_pages is not None and pages[1] < self.swap_pages[1]:
            raise HardStop("swap-out counter reset")
        self.swap_pages = pages
        self.last_sample_ns = now
        self.headroom = memory["MemAvailable"] + memory.get("GPUReclaim", 0)
        if power.current(self.state)["stage"] != "held":
            raise HardStop("power hold missing")
        self.idle()
        desktop()
        check_disk(self.root)
        if any(pins.stamp(Path(path)) != expected for path, expected in self.inputs.items()):
            raise HardStop("pinned input changed")
        kernel_audit(self.epoch)
        self.next = now / 1e9 + 8
        if proc and retiring is None and (memory["MemAvailable"] < 2 * 1024**2 or swap):
            raise CandidateMiss("candidate memory or swap floor")

    def recovered(self, start_ns, start_pages):
        elapsed = self.last_sample_ns - start_ns
        read, written = (after - before for after, before in zip(self.swap_pages, start_pages, strict=True))
        recovered = (self.headroom >= 22 * 1024**2 and elapsed >= RECOVERY_WINDOW * 10**9
                     and 0 <= read <= RECOVERY_SWAP_PAGES and 0 <= written <= RECOVERY_SWAP_PAGES)
        append(self.root / "health.jsonl", phase=self.arm, event="recovery", ns=self.last_sample_ns,
               window_ns=elapsed, headroom_kib=self.headroom, swap_in_delta_pages=read,
               swap_out_delta_pages=written, recovered=recovered)
        return recovered


def server_memory(proc):
    swap = meminfo(proc / "status")["VmSwap"]
    clients = {}
    for fd in (proc / "fdinfo").iterdir():
        text = read_if_present(fd)
        device = re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
        gtt = re.search(r"^drm-resident-gtt:\s*(\d+) KiB", text, re.M)
        if device and gtt:
            clients[device[1]] = int(gtt[1])
    return dict(server_swap_kib=swap, server_gtt_kib=sum(clients.values()))


def memory_components(memory):
    return dict(available_kib=memory["MemAvailable"], gpu_reclaim_kib=memory.get("GPUReclaim"),
                gpu_active_kib=memory.get("GPUActive"), page_cache_kib=memory.get("Cached"),
                swap_cached_kib=memory.get("SwapCached"),
                swap_used_kib=memory["SwapTotal"] - memory["SwapFree"])


@contextmanager
def watch_load(path, process):
    """Record load memory as evidence only. Health and its guard own every stop."""
    stop, publishing, closed = threading.Event(), threading.Lock(), False
    state = dict(samples=0, errors=0, max_gap_s=0.0, finished=False)
    last = time.monotonic_ns()

    def collect():
        nonlocal last
        while not stop.is_set() and process.poll() is None:
            try:
                # Stamped after the read, so one slow read already shows as a gap.
                row = dict(**server_memory(Path("/proc") / str(process.pid)),
                           **memory_components(meminfo()), ns=time.monotonic_ns())
                with publishing:
                    if closed:
                        return
                    gap = (row["ns"] - last) / 10**9
                    state["max_gap_s"] = max(state["max_gap_s"], gap)
                    if gap > 1:
                        append(path, ns=row["ns"], event="gap", seconds=gap)
                    append(path, **row)
                    state["samples"] += 1
                    last = row["ns"]
            except Exception as error:
                # An exiting server loses VmSwap before it can be reaped.
                with publishing:
                    if closed:
                        return
                    state["errors"] += 1
                    try:
                        append(path, ns=time.monotonic_ns(), event="error", reason=repr(error))
                    except OSError:
                        pass
            stop.wait(.5)
        state["finished"] = True

    thread = threading.Thread(target=collect, name="load-log", daemon=True)
    report = {}
    thread.start()
    try:
        yield report
    finally:
        stop.set()
        thread.join(timeout=1)
        with publishing:
            # A read that returns after this must not change the log or the report.
            closed = True
            report.update(state)
            # A stretch without samples at the end, or a stuck read, is a gap too.
            report["max_gap_s"] = max(report["max_gap_s"], (time.monotonic_ns() - last) / 10**9)


def read_if_present(path):
    try:
        return path.read_text()
    except FileNotFoundError:
        return ""


def server_command(manifest, arm, context, port):
    paths = manifest["paths"]
    sampling = client.SAMPLERS[arm.model]
    command = [manifest["binary"], "-m", paths[arm.model], "--offline", "--host", "127.0.0.1",
               "--port", str(port), "--alias", arm.model, "--no-webui", "--no-mmproj", "--no-warmup",
               "--slots", "--fit", "off", "-ngl", "all", "-np", "1", "-c", str(context),
               "-fa", "on", "-ctk", "f16", "-ctv", "f16", "-t", "2", "-tb", "2",
               "-b", "2048", "-ub", "1024", "--cache-ram", "0", "--ctx-checkpoints", "4", "--jinja",
               "--chat-template-kwargs", '{"enable_thinking":true}', "-lv", "5",
               "--spec-type", arm.draft]
    command += [x for key, value in sampling.items() for x in
                ("--" + ("temp" if key == "temperature" else key.replace("_", "-")), str(value))]
    if arm.model in pins.TABLED:
        command += ["--lazy-mode", "on"]
    if arm.draft != "none":
        command += ["--spec-draft-n-max", "2", "--spec-draft-ngl", "all", "-ctkd", "f16", "-ctvd", "f16"]
    if arm.draft == "draft-dflash2":
        command += ["-md", paths["inkling-draft"], "--spec-draft-p-min", "0", "--spec-draft-sampling", "greedy"]
    return command


def table_mapped(pid, table, identity):
    path = Path(table).resolve(strict=True)
    if pins.stamp(path) != list(identity):
        return False
    inode = str(identity[1])
    # Btrfs maps reports the filesystem device while stat reports the
    # subvolume device. Anchor the maps inode to the pinned, resolved path.
    maps_path = str(path).replace("\n", r"\012")
    for line in (Path("/proc") / str(pid) / "maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) == 6 and fields[4] == inode and fields[5] == maps_path:
            return pins.stamp(path) == list(identity)
    return False


def matching_tool_setup(arm, observed, load_modes):
    encoded = json.dumps(observed, sort_keys=True, separators=(",", ":")).encode()
    return load_modes == ["none"] and hashlib.sha256(encoded).hexdigest() == rules.TOOL_SIGNATURES[arm.name]


class SetupMismatch(placement.Contradiction):
    """The server ran other settings; this is not a placement failure."""


def tool_client_result(path):
    probes = []
    with path.open("rb") as events:
        for line in events:
            if not line.endswith(b"\n"):
                break
            row = json.loads(line)
            phase = row.pop("phase", None)
            if phase == "result":
                return row
            if (phase == "tools" and row.get("case") == len(probes)
                    and row.get("verdict") in ("pass", "fail")):
                probes.append(row["verdict"] == "pass")
    return {"probes": probes}


def signature(server, arm, context, log, expected):
    with client.cap(3):
        props, slots = server.json("/props"), server.json("/slots")
    build = re.fullmatch(r"b\d+-([0-9a-f]{7,40})", props.get("build_info", ""))
    if not build or not pins.LLAMA_REVISION.startswith(build[1]):
        raise SetupMismatch("server build differs from the pinned revision")
    if len(slots) != 1:
        raise SetupMismatch("wrong slot count")
    slot, = slots
    if slot.get("n_ctx") != context or slot.get("speculative") is not (arm.draft != "none"):
        raise SetupMismatch("effective slot context or speculation differs")
    params = props["default_generation_settings"]["params"]
    client.verify_sampling(params, client.SAMPLERS[arm.model])
    method = re.findall(r"adding speculative implementation '([^']+)'", log)
    if list(dict.fromkeys(method)) != ([] if arm.draft == "none" else [arm.draft]):
        raise SetupMismatch("llama.cpp initialized another speculation method")
    if arm.draft != "none" and not re.search(r"- n_max=2,", log):
        raise placement.Ambiguous("draft cap not evidenced")
    actual = placement.check_log(log, expected)
    for pattern in (r"\bn_batch\s*=\s*2048\b", r"\bn_ubatch\s*=\s*1024\b",
                    r"\bn_threads = 2(?:, | \()n_threads_batch = 2\b", r"context checkpoints enabled, max = 4",
                    r"prompt cache is disabled - use",
                    r"K \(f16\)", r"V \(f16\)"):
        if not re.search(pattern, log):
            raise placement.Ambiguous("missing effective context or thread settings")
    caps = props.get("chat_template_caps") or {}
    levels = caps.get("reasoning_effort_levels")
    rejected = caps.get("reasoning_effort_rejected", [])
    reasoning = "unavailable"
    if levels == []:
        reasoning = "thinking-on"
    elif isinstance(levels, list) and "high" in levels and "high" not in rejected:
        reasoning = "high"
    return {"context": context, "draft": arm.draft, "sampler": client.SAMPLERS[arm.model],
            "build": props["build_info"], "placement": actual,
            "template_sha256": client.identity(props.get("chat_template_tool_use") or props["chat_template"]),
            "reasoning": reasoning}


def stop_owned(process, record, limit, *, grace=3, sample=None):
    if process.poll() is not None:
        return
    failure = None

    def monitor(force=False):
        nonlocal failure
        if sample is not None and failure is None:
            try:
                sample(force)
            except Exception as error:
                failure = error
                append(record, event="stop-monitor-failed", ns=time.monotonic_ns(), reason=str(error))

    def wait_until(end, *, grace_period=False):
        while process.poll() is None:
            monitor()
            remaining = end - time.monotonic()
            if remaining <= 0 or grace_period and failure is not None:
                return
            try:
                process.wait(timeout=min(remaining, .2))
            except subprocess.TimeoutExpired:
                continue

    try:
        monitor(force=True)
        append(record, event="planned-stop", ns=time.monotonic_ns())
        process.terminate()
        wait_until(min(limit, time.monotonic() + grace), grace_period=True)
    finally:
        if process.poll() is None:
            process.kill()
            wait_until(limit)
            if process.poll() is None:
                raise HardStop("owned process did not reap")
    append(record, event="reaped", ns=time.monotonic_ns(), returncode=process.returncode)
    if failure is not None:
        raise failure


class Runner:
    def __init__(self, root, manifest, health, cutoff, *, port=PORT):
        self.root, self.manifest, self.health, self.cutoff, self.port = root, manifest, health, cutoff, port
        self.corpus = root / "corpus.txt"
        self.server = client.Server(port)
        self.results = {}
        self.reference_ids = None

    def rest_until(self, deadline):
        while (remaining := deadline - time.monotonic()) > 0:
            self.health.sample()
            time.sleep(min(.1, remaining))

    def reset_table(self, arm, window_start, *, live_check=False):
        free_ports()
        reset = None
        if arm and arm.model in pins.TABLED:
            paths = self.manifest["paths"]
            pins.verify_links(paths)
            table = paths["table"]
            try:
                # Bound mmap/mincore in a child so the hard guard can keep sampling.
                command = [sys.executable, "-B", str(HERE / "driver.py"), "residency",
                           table, json.dumps(self.health.inputs[table])]
                with (self.root / f"{arm.name}-reset.json").open("x+") as log:
                    check = subprocess.Popen(command, stdout=log, stderr=subprocess.DEVNULL)
                    try:
                        self.wait(check, window_start - 3)
                        log.seek(0)
                        reset = check.returncode == 0 and json.load(log)["residency"] <= .01
                    finally:
                        stop_owned(check, self.root / "stops.jsonl", window_start, grace=1,
                                   sample=self.health.sample)
            except TimeoutError:
                if live_check:
                    raise
                reset = False
            except (OSError, ValueError):
                reset = False
        return reset

    def rest(self, arm=None):
        window_start = time.monotonic() + rules.REST - RECOVERY_WINDOW
        self.health.arm = f"rest-before-{arm.name}" if arm else "rest"
        self.health.sample(force=True)
        reset = self.reset_table(arm, window_start)
        self.rest_until(window_start)
        self.health.sample(force=True)
        start_ns = self.health.last_sample_ns
        start_pages = self.health.swap_pages
        self.rest_until(start_ns / 10**9 + RECOVERY_WINDOW)
        self.health.sample(force=True)
        if not self.health.recovered(start_ns, start_pages):
            raise HardStop("memory or swap did not recover between arms")
        return reset

    def check_request_server(self, server, *, live_check=False):
        if server is not None and server.poll() is not None:
            self.health.pid = None
            self.health.sample(force=True)
            error = CandidateMiss if live_check else HardStop
            raise error("server exited during measurement")

    def sample_requests(self, server, *, force=False, live_check=False):
        self.check_request_server(server, live_check=live_check)
        try:
            self.health.sample(force=True) if force else self.health.sample()
        except (FileNotFoundError, ProcessLookupError, KeyError):
            self.check_request_server(server, live_check=live_check)
            raise

    def wait(self, process, deadline, server=None, *, live_check=False):
        while True:
            self.check_request_server(server, live_check=live_check)
            if process.poll() is not None:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError("phase deadline")
            self.sample_requests(server, live_check=live_check)
            time.sleep(.075)

    def ready(self, process, deadline):
        while time.monotonic() < deadline:
            if process.poll() is not None:
                self.health.pid = None
                self.health.sample(force=True)
                raise CandidateMiss("server did not load")
            self.health.sample()
            try:
                if self.server.json("/health", timeout=.8).get("status") == "ok":
                    listen = output("ss", "-Hltnp", PORTS)
                    if len(listen.splitlines()) != 1 or f"127.0.0.1:{self.port}" not in listen or f"pid={process.pid}," not in listen:
                        raise HardStop("listener is not the owned loopback server")
                    if time.monotonic() >= deadline:
                        raise CandidateMiss("load deadline")
                    return
            except (OSError, ValueError):
                pass
            time.sleep(.1)
        raise CandidateMiss("load deadline")

    def request_cap(self, arm):
        return 240 if arm == rules.ARMS[0] else max(150, 1.5 * self.results["inkling-first"]["long"])

    def arm(self, arm, reset=None, *, fit=False, check_end=None, tool_end=None):
        folder = self.root / arm.name
        folder.mkdir()
        self.health.arm = arm.name
        start = time.monotonic()
        live_check = check_end is not None
        tool_only = tool_end is not None
        end = min(check_end if live_check else tool_end if tool_only else start + arm.seconds, self.cutoff)
        work_end = end - rules.REAP - 3
        context = 131072 if fit else 65536
        result = dict(status="attempted", setup="unknown")
        if live_check or tool_only:
            result["step"] = "load"
        if reset is not None:
            result["cache_reset"] = reset
        args = server_command(self.manifest, arm, context, self.port)
        power.persist(folder / "argv.json", args)
        free_ports()
        pin_paths = self.manifest["paths"]
        table = pin_paths["table"] if arm.model in pins.TABLED else None
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("LLAMA_ARG_", "GGML_", "HF_", "LD_", "VK_"))}
        with (folder / "server.log").open("xb") as log:
            process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, env=env)
            if live_check or tool_only:
                self.results[arm.name] = result
                result["status"] = "started"
            self.health.pid = process.pid
            worker = None
            event_path = folder / "client.jsonl"
            try:
                with watch_load(folder / "load-memory.jsonl", process) as telemetry:
                    result["load_telemetry"] = telemetry
                    self.health.sample(force=True)
                    self.ready(process, min(start + rules.LOAD, work_end))
                self.health.sample(force=True)
                if live_check or tool_only:
                    result["step"] = "placement/settings"
                result["load_s"] = time.monotonic() - start
                result["load_io"] = client.io_counters(process.pid)
                expected = self.manifest["totals"][arm.model][arm.draft]
                text = (folder / "server.log").read_text(errors="replace")
                if len(placement.load_modes(text)) != len(expected):
                    raise placement.Ambiguous("resolved load mode not evidenced")
                result["signature"] = signature(self.server, arm, context, text, expected)
                if table:
                    pins.verify_links(pin_paths)
                    if not table_mapped(process.pid, table, self.health.inputs[table]):
                        raise placement.Ambiguous("pinned n-gram shard not mapped")
                result["setup"] = "confirmed"
                if tool_only:
                    result["setup_match"] = matching_tool_setup(arm, result["signature"], placement.load_modes(text))
                if table:
                    result["table_mapped"] = True
                request_cap = (max(0, work_end - time.monotonic()) if live_check else
                               rules.TOOL_REQUEST_CAP if tool_only else
                               self.request_cap(arm))
                config = dict(model=arm.model, draft=arm.draft, tools=arm.tools, fit=fit, pid=process.pid,
                              live_check=live_check, tool_only=tool_only,
                              port=self.port, deadline=work_end - 2, request_cap=request_cap,
                              corpus=str(self.corpus), table=table, table_identity=self.health.inputs.get(table),
                              reasoning=result["signature"]["reasoning"],
                              reference_ids=self.reference_ids if table and not fit else None)
                power.persist(folder / "client.json", config)
                if live_check or tool_only:
                    result["step"] = "during requests"
                with event_path.open("xb") as out, (folder / "client.err").open("xb") as err:
                    worker = subprocess.Popen([sys.executable, "-B", str(CLIENT),
                                               str(folder / "client.json")], stdout=out, stderr=err)
                    self.wait(worker, work_end, process, live_check=live_check)
                    if worker.returncode != 0:
                        if not tool_only:
                            raise placement.Ambiguous("client process did not produce evidence")
                        result["client_error"] = "client process exited"
                if tool_only:
                    result.update(tool_client_result(event_path))
                else:
                    records = [json.loads(line) for line in event_path.read_text().splitlines()]
                    terminal, = [r for r in records if r.pop("phase", None) == "result"]
                    result.update(terminal)
                if table and not fit and self.reference_ids is None:
                    self.reference_ids = result.get("prompt_ids_sha256")
                self.sample_requests(process, force=True, live_check=live_check)
            except CandidateMiss as error:
                result.update(reason=str(error), memory_miss="memory" in str(error))
                if result["setup"] != "confirmed":
                    result["setup"] = "failed"
                if "load_s" not in result:
                    result["load_failed"] = True
                if live_check and str(error) == "load deadline":
                    result["capped_phase"] = "load"
                elif live_check and result["memory_miss"]:
                    result["step"] = "memory"
            except placement.Contradiction as error:
                status = "unknown" if tool_only and isinstance(error, SetupMismatch) else "failed"
                result.update(setup=status, reason=str(error))
            except (placement.Ambiguous, client.Invalid, KeyError) as error:
                result.update(setup="unknown", reason=str(error))
            except TimeoutError:
                result["capped_phase"] = "arm work deadline"
            except Exception as error:
                if live_check or tool_only:
                    result["hard_stop"] = str(error)
                if tool_only and isinstance(error, HardStop) and self.health.guard.reason in (
                    "server swap limit", "continued server swap growth", "low memory"
                ):
                    result["memory_miss"] = True
                append(self.root / "hard-stops.jsonl", phase=arm.name, ns=time.monotonic_ns(), reason=str(error))
                raise
            finally:
                def stop_sample(force):
                    self.health.sample(force, retiring=process)

                try:
                    text = (folder / "server.log").read_text(errors="replace")
                    result["resolved_load_modes"] = placement.load_modes(text)
                    power.persist(folder / "result.json", result)
                    append(folder / "stops.jsonl", event="measurement-ended", ns=time.monotonic_ns(), result=result)
                finally:
                    try:
                        if worker is not None:
                            stop_owned(worker, folder / "stops.jsonl", min(end, time.monotonic() + 2),
                                       grace=1, sample=stop_sample)
                    finally:
                        try:
                            if tool_only and "probes" not in result and event_path.is_file():
                                result.update(tool_client_result(event_path))
                                power.persist(folder / "result.json", result)
                        finally:
                            try:
                                stop_owned(process, folder / "stops.jsonl", end, sample=stop_sample)
                            finally:
                                self.health.pid = None
                result["elapsed"] = time.monotonic() - start
                power.persist(folder / "result.json", result)
                free_ports()
                self.health.sample(force=True)
        return result

    def prepare_corpus(self):
        source_paths = pins.git(pins.REPO, "ls-files", "suite").splitlines()
        files = [pins.REPO / path for path in source_paths
                 if "/fixtures/" not in path and Path(path).suffix in (".sh", ".py", ".md")]
        self.corpus.write_text("\n".join(path.read_text() for path in files))

    def run_tools(self):
        plain, swift = (replace(arm, seconds=rules.TOOL_ARM, draft="none") for arm in (rules.ARMS[1], rules.ARMS[3]))
        self.results = {arm.name: {"status": "not measured"} for arm in (plain, swift)}
        if time.monotonic() + 2 * rules.TOOL_ARM + rules.REST > self.cutoff:
            return
        # Pin the suite tree that supplied the third run's warm-up corpus.
        if pins.git(pins.REPO, "rev-parse", "HEAD:suite") != rules.TOOL_CORPUS_TREE:
            raise HardStop("tool-only warm-up corpus differs from the third run")
        self.prepare_corpus()
        start = time.monotonic()
        if start + 2 * rules.TOOL_ARM + rules.REST > self.cutoff:
            return
        self.health.arm = "reset-before-qwen-plain"
        reset = self.reset_table(plain, start + rules.TOOL_RESET)
        self.results[plain.name] = self.arm(plain, reset, tool_end=start + rules.TOOL_ARM)
        if time.monotonic() + rules.REST + rules.TOOL_ARM > self.cutoff:
            return
        reset = self.rest(swift)
        start = time.monotonic()
        if start + rules.TOOL_ARM <= self.cutoff:
            self.results[swift.name] = self.arm(swift, reset, tool_end=start + rules.TOOL_ARM)

    def recover_check(self, deadline, *, first):
        samples = deque()
        while time.monotonic() < deadline:
            self.health.sample(force=True)
            if first and self.health.headroom >= 22 * 1024**2:
                return True
            now = self.health.last_sample_ns
            samples.append((now, self.health.swap_pages))
            cutoff = now - RECOVERY_WINDOW * 10**9
            while len(samples) > 1 and samples[1][0] <= cutoff:
                samples.popleft()
            if samples[0][0] <= cutoff and self.health.recovered(*samples[0]):
                return True
            self.rest_until(min(deadline, time.monotonic() + 1))
        return False

    def run_check(self):
        setup_budget = rules.CHECK_CEILING - rules.CHECK_PRECHECK - rules.CHECK_CLEANUP
        self.cutoff = min(self.cutoff, time.monotonic() + setup_budget)
        self.prepare_corpus()
        first, plain, mtp, swift, _, cascade = rules.ARMS
        setups = (plain, first, mtp, replace(swift, draft="draft-mtp"), cascade)
        self.results = {arm.name: dict(status="not reached", step="start") for arm in setups}
        for index, arm in enumerate(setups):
            end = self.cutoff - rules.CHECK_MINIMUM * (len(setups) - index - 1)
            if end - time.monotonic() < rules.CHECK_MINIMUM:
                continue
            self.health.arm = f"recovery-before-{arm.name}"
            start_limit = end - rules.REAP - 3
            if not self.recover_check(start_limit, first=index == 0):
                self.results[arm.name]["step"] = "memory recovery"
                return
            try:
                reset = self.reset_table(arm, start_limit, live_check=True)
            except TimeoutError:
                self.results[arm.name]["step"] = "cache reset"
                continue
            if time.monotonic() >= start_limit:
                self.results[arm.name]["step"] = "load"
                continue
            result = self.arm(arm, reset, check_end=end)
            if result.get("capped_phase"):
                result.update(status="not reached", step=result["capped_phase"])
            elif (result.get("requests_valid") and result.get("tools") == "pass"
                  and not result.get("memory_miss") and not result.get("residency_incomplete")):
                result.update(status="worked", step="complete")
            else:
                result["status"] = "failed"
                if result.get("residency_incomplete"):
                    result["step"] = "after-last-request residency"
            if reset is False:
                if result["status"] != "worked":
                    result["after_reset"] = {"status": result["status"], "step": result["step"]}
                result.update(status="failed", step="cache reset")
            self.results[arm.name] = result

    def run(self):
        self.prepare_corpus()
        chosen = None
        for i, original in enumerate(rules.ARMS):
            arm = original
            prior = self.results
            if arm.name in ("qwen-mtp", "swift") and prior["qwen-plain"].get("load_failed"):
                prior[arm.name] = {"status": "not measured", "reason": "plain Qwen failed to load"}
                continue
            if arm.name == "swift":
                chosen = rules.draft_choice(prior["qwen-plain"], prior.get("qwen-mtp", {}))
                arm = replace(arm, draft=chosen)
            rest = rules.REST if i else 0
            if time.monotonic() + rest + rules.remaining_schedule(rules.ARMS[i:]) > self.cutoff + rules.CLEANUP:
                prior[arm.name] = {"status": "not measured", "reason": "schedule reserve"}
                if i == 0:
                    return
                continue
            reset = self.rest(arm) if i else None
            if time.monotonic() + rules.remaining_schedule(rules.ARMS[i:]) > self.cutoff + rules.CLEANUP:
                prior[arm.name] = {"status": "not measured", "reason": "reserve elapsed before launch"}
                if i == 0:
                    return
                continue
            prior[arm.name] = self.arm(arm, reset)
            if arm == rules.ARMS[0] and not rules.eligible(prior[arm.name]):
                return
        baseline, verdicts = self.summary()
        if baseline:
            selected = []
            for name, result in verdicts.items():
                if result in ("pass", "provisional pass"):
                    key = f"qwen-{'mtp' if chosen == 'draft-mtp' else 'plain'}" if name == "qwen" else name
                    arm = next(a for a in rules.ARMS if a.name == key)
                    selected.append((rules.speed(self.results[key])[0], arm))
            if selected and time.monotonic() + rules.REST + rules.FIT <= self.cutoff:
                _, arm = min(selected, key=lambda x: x[0])
                if arm.name == "swift":
                    arm = replace(arm, draft=chosen)
                fit = replace(arm, name="fit-131k", seconds=rules.FIT, tools=False)
                reset = self.rest(fit)
                if time.monotonic() + rules.FIT <= self.cutoff:
                    self.results[fit.name] = self.arm(fit, reset, fit=True)
                else:
                    self.results[fit.name] = {"status": "not measured", "reason": "fit reserve elapsed"}

    def summary(self):
        results = self.results
        control = rules.reference(results.get("inkling-first", {}), results.get("inkling-last", {}))
        plain, mtp = results.get("qwen-plain", {}), results.get("qwen-mtp", {})
        selected = rules.draft_choice(plain, mtp)
        groups = dict(qwen=mtp if selected == "draft-mtp" else plain,
                      swift=results.get("swift", {}), cascade=results.get("cascade", {}))
        probes = results.get("inkling-first", {}).get("probes", [])
        return control, {name: rules.verdict(arm or {"status": "not measured"}, control, probes,
                                            provisional=name == "cascade") for name, arm in groups.items()}


def check_unit_limits(runtime, unit_name):
    import dbus

    service = "org.freedesktop.systemd1"
    bus = dbus.SessionBus(private=True)
    try:
        unit = bus.call_blocking(service, "/org/freedesktop/systemd1", service + ".Manager",
                                 "GetUnit", "s", (unit_name,), timeout=1)
        values = bus.call_blocking(service, unit, power.PROPERTIES, "GetAll", "s",
                                   (service + ".Service",), timeout=1)
        limits = {key: int(values[key]) for key in ("RuntimeMaxUSec", "TimeoutStopUSec")}
    finally:
        bus.close()
    if limits != dict(RuntimeMaxUSec=runtime * 1_000_000, TimeoutStopUSec=45_000_000):
        raise HardStop("unit deadlines differ")
    return limits


def worker(root, state, end, epoch, runtime, *, live_check=False, tool_only=False):
    # An expiring unit only stops the current arm and begins cleanup.
    def terminate(*_):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise HardStop("unit termination")

    signal.signal(signal.SIGTERM, terminate)
    manifest = power.load(root / "manifest.json")
    inputs = power.load(state / "inputs.json")
    power.persist(state / "worker.pid", os.getpid())
    power.persist(root / "unit-limits.json", check_unit_limits(runtime, state.name + ".service"))
    uptime = boot_uptime()
    if not 0 <= uptime < 1800:
        raise HardStop("unit started outside fresh boot window")
    power.persist(root / "unit-uptime.json", {"seconds": uptime})
    with idle_hold.hold() as idle:
        health = Health(root, state, inputs, idle, epoch)
        run = Runner(root, manifest, health, end - (rules.CHECK_CLEANUP if live_check else rules.CLEANUP))
        failure = None
        try:
            health.sample(force=True)
            if tool_only:
                run.run_tools()
            elif live_check:
                run.run_check()
            else:
                run.run()
        except Exception as error:
            failure = error
            append(root / "hard-stops.jsonl", event="worker-stop", ns=time.monotonic_ns(), reason=str(error))
            raise
        finally:
            summary = dict(arms=run.results, stopped=failure is not None)
            if not (live_check or tool_only):
                baseline, verdicts = run.summary()
                summary.update(inkling_reference=baseline, verdicts=verdicts)
            power.persist(root / "summary.json", summary)


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        worker(Path(sys.argv[2]), Path(sys.argv[3]), float(sys.argv[4]), float(sys.argv[5]), int(sys.argv[6]),
               live_check="--live-check" in sys.argv[7:], tool_only="--tool-only" in sys.argv[7:])
    elif sys.argv[1] == "residency":
        print(json.dumps({"residency": placement.table_residency(sys.argv[2], json.loads(sys.argv[3]), evict=True)}))
