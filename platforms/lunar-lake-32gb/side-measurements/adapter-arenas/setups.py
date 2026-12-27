"""The two models of this comparison, each with Hugging Face's Pi adapter loaded: switched off, or on."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "moe-next"))
import long        # noqa: E402

models = long.models
pins, session = models.pins, long.session
ADAPTER = ("Qwen4-35B-A3B-pi-adapted-lora-F16.gguf",
           "ee70b39fb0f0afc794f21ba3784d0d4baee07d9a124e140aa51ccc6c0cca299a")
TENSORS = 80  # two for each of the 40 attention projections it changes
MODELS = ("q3k", "qwen")
ON = "-pi"
ARMS = [model + end for model in MODELS for end in ("", ON)]
TOTALS = json.loads((models.HERE / "weight-totals.json").read_text())


def model_paths(home):
    folders = dict({key: models.FOLDERS[key] for key in (*MODELS, "table")}, adapter="harness-adapters")
    paths = {key: str((home / "models" / folder / pins.FILES[key][0]).resolve(strict=True))
             for key, folder in folders.items()}
    pins.verify_links(paths)
    return paths


def expected_totals(source, paths):
    totals = models.header_totals(source, paths)
    if totals != {model: TOTALS[model] for model in MODELS}:
        raise RuntimeError("actual GGUF headers differ from the reviewed weight totals")
    return totals


# Only the files used here are pinned, so that checking them before a run is quick.
pins.FILES = dict({key: models.FILES[key] for key in (*MODELS, "table")}, adapter=ADAPTER)
pins.TABLED, models.ARCH = MODELS, {model: models.ARCH[model] for model in MODELS}
pins.model_paths, pins.expected_totals = model_paths, expected_totals
SERVER = session.screen.server_command


def scale(arm):
    return 1 if arm.name.endswith(ON) else 0


def server_command(manifest, arm, context, port):
    """The adapter is loaded in every run, so memory and code path are the same. Only its scale differs."""
    return [*SERVER(manifest, arm, context, port), "--lora-scaled", f"{manifest['paths']['adapter']}:{scale(arm)}"]


session.screen.server_command = server_command


def adapter_problem(arm, path, log, adapters):
    """What the server itself says about the adapter. The relay refuses any request that names one."""
    if f"loaded {TENSORS} tensors from lora file" not in log or "fallback to CPU" in log:
        return "adapter not fully loaded on the GPU"
    if [(item.get("id"), item.get("path"), item.get("scale")) for item in adapters] != [(0, path, scale(arm))]:
        return "adapter or its scale differs from the plan"
    return None
