"""Fixed hardware/runtime and shared sampling for the Inkling comparison."""
from contextlib import contextmanager
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess as sp
import sys
import uuid

ROOT = Path.cwd()
HERE = Path(__file__).resolve().parent
SUITE = ROOT / "source/suite"
SERVER = HERE / "server.sh"
VERSION = "78ea58e96edf1baf8f28a7c33c5a2d60b92cd0ec"
sys.path.insert(0, str(HERE.parent / "ornith-pi-bridge"))
import run as bridge

MODEL_DIR = Path.home() / ".local/share/omarchy/agent-local/models/inkling-2-mini-llamacpp/8ad752d62c5fdc23"
MANIFEST = Path.home() / ".local/state/omarchy/agent-local/models/inkling-2-mini-llamacpp.json"
META = json.loads(MANIFEST.read_text())
FILES = {MODEL_DIR / f["dest"]: f["sha256"] for f in META["files"]}
TARGET, VISION, DRAFT = ["/models/" + p.name for p in FILES]
TUNE = ROOT / "tuning"
URL = "http://127.0.0.1:8080"
NAME = "inkling-night-local"


def terminate(signum, frame):
    # Unwind the active cell on systemd service stop.
    raise SystemExit(128 + signum)


@contextmanager
def container_env(env):
    # conmon can outlive the podman client. Never stop another invocation's
    # server, even if ours lost a port race. --rm may already have removed it.
    name = f"{NAME}-{uuid.uuid4().hex}"
    try:
        yield dict(env, INKLING_CONTAINER=name)
    finally:
        for args in (["stop", "-t", "5"], ["rm", "-f"]):
            try:
                sp.run(["podman", *args, "--ignore", name], check=True, timeout=15)
            except (OSError, sp.SubprocessError) as exc:
                bridge.say("Check container cleanup:", name, exc)


@contextmanager
def server_process(cmd, log):
    proc = None
    try:
        with container_env(os.environ) as env:
            proc = sp.Popen(cmd, stdout=log, stderr=sp.STDOUT, env=env)
            yield proc
    finally:
        if proc is not None:
            try:
                proc.wait(timeout=5)
            except sp.TimeoutExpired:
                proc.kill()
                proc.wait()


def flags(cfg):
    a = ("--gpu-layers all --offline --no-webui --temp 1 --top-p 1 --top-k 0 --min-p 0 "
         "--parallel 1 --flash-attn on --jinja --metrics -lv 4").split()
    a += ["--ubatch-size", str(cfg["ub"]), "-ctk", cfg["kv"], "-ctv", cfg["kv"]]
    if cfg["draft"]:
        a += ["--model-draft", DRAFT, "--spec-type", "draft-dflash2",
              "--spec-draft-n-max", str(cfg["draft"])]
    else:
        a += ["--spec-type", "none"]
    if cfg["vision"]:
        a += ["--mmproj", VISION, "--mmproj-offload"]
    return a


def verify_weights():
    bridge.ensure(META["image"] in SERVER.read_text(), "different container digest")
    sp.run(["podman", "image", "exists", META["image"]], check=True)
    for path, digest in FILES.items():
        with path.open("rb") as f:
            bridge.ensure(hashlib.file_digest(f, "sha256").hexdigest() == digest, f"hash changed: {path.name}")
            os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)


def available():
    mem = Path("/proc/meminfo").read_text()
    return {k: int(v) for k, v in re.findall(r"^(MemAvailable|GPUActive|GPUReclaim|SwapFree):\s+(\d+)", mem, re.M)}


def headroom():
    m = available()
    return (m["MemAvailable"] + m.get("GPUReclaim", 0)) / 1048576


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="milliseconds")


def write(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n")
    tmp.replace(path)


def command(cfg, ctx, seed):
    return [str(SERVER), "-m", TARGET, *flags(cfg), "--seed", str(seed),
            "-c", str(ctx), "--host", "127.0.0.1", "--port", "8080"]
