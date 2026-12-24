"""Point the reviewed screen modules at this check's models. Import this before using them."""
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "moe-screen"))
import client      # noqa: E402
import driver      # noqa: E402
import pins        # noqa: E402
import rules       # noqa: E402
from placement import model_totals  # noqa: E402

FOLDERS = {"swift": "swift-qwen4-35b-a3b", "q3k": "swift-qwen4-35b-a3b", "table": "qwen4-35b-a3b",
           "ornith": "ornith-1.5-9b", "swift-ornith": "swift-1.5-ornith-9b",
           "swift-inkling": "swift-inkling-2-mini"}
FILES = {
    "table": pins.FILES["table"],
    "swift": pins.FILES["swift"],
    "q3k": ("Swift-Qwen4-35B-A3B-GSQ-RCO-Q3_K-00001-of-00002.gguf",
            "9e128e3ec28c73f6f3c4b35493d35fb4905672a129dd545997b3c1bd6b7df800"),
    "swift-inkling": ("Swift-Inkling-2-GSQ-RCO-IQ3_S.gguf",
                      "f672baac5eda6d91ebf83b10381fc1ad8af0e5e89c16209d49c82d347dc19f83"),
    "inkling-draft": pins.FILES["inkling-draft"],
    "ornith": ("Ornith-1.5-9B-Q4_K_M.gguf",
               "70c112196e0b7023803c9762752e46d29e612a92c83f995bc3ba1ceb07e8fab6"),
    "swift-ornith": ("Swift-1.5-Ornith-9B-Q4_K_M.gguf",
                     "43e57e40e762687d83e289123880128f26bac4223c456f379a06555d06e0a926"),
}
ARCH = {"swift": "qwen4exp", "q3k": "qwen4exp", "swift-inkling": "inkling2_loop",
        "ornith": "qwen35", "swift-ornith": "qwen35"}
DRAFTS = {"swift-inkling": ("draft-dflash2",)}
QWEN = client.SAMPLERS["swift"]
SAMPLERS = {"swift": QWEN, "q3k": QWEN, "ornith": QWEN, "swift-ornith": QWEN,
            "swift-inkling": client.SAMPLERS["inkling"]}
ARM = 15 * rules.MINUTE
ARMS = tuple(rules.Arm(name, model, draft, ARM) for name, model, draft in (
    ("swift-plain", "swift", "none"),
    ("swift-mtp", "swift", "draft-mtp"),
    ("q3k", "q3k", "chosen"),
    ("swift-inkling", "swift-inkling", "draft-dflash2"),
    ("ornith-plain", "ornith", "none"),
    ("ornith-mtp", "ornith", "draft-mtp"),
    ("swift-ornith", "swift-ornith", "chosen")))
CEILING = rules.PRECHECK + rules.remaining_schedule(ARMS)


def model_paths(home):
    draft, = (home / ".local/share/omarchy/agent-local/models/inkling-2-mini-llamacpp").glob(
        f"*/{FILES['inkling-draft'][0]}")
    paths = {key: str((home / "models" / folder / FILES[key][0]).resolve(strict=True))
             for key, folder in FOLDERS.items()}
    paths["inkling-draft"] = str(draft.resolve(strict=True))
    pins.verify_links(paths)
    return paths


def header_totals(source, paths):
    totals = {}
    for model, arch in ARCH.items():
        path = Path(paths[model])
        table = Path(paths["table"]) if model in pins.TABLED else None
        plain = model_totals(source, path, table=table)
        if plain["architecture"] != arch:
            raise RuntimeError("GGUF architecture differs from plan")
        totals[model] = {"none": [plain]}
        for draft in DRAFTS.get(model, ("draft-mtp",)):
            totals[model][draft] = ([plain, model_totals(source, Path(paths["inkling-draft"]))]
                                    if draft == "draft-dflash2" else [model_totals(source, path, True, table)])
    return totals


def expected_totals(source, paths):
    totals = header_totals(source, paths)
    if totals != json.loads((HERE / "weight-totals.json").read_text()):
        raise RuntimeError("actual GGUF headers differ from the reviewed weight totals")
    return totals


pins.FILES, pins.ARCH, pins.TABLED = FILES, ARCH, ("swift", "q3k")
pins.model_paths, pins.expected_totals = model_paths, expected_totals
client.SAMPLERS = SAMPLERS
driver.CLIENT = HERE / "probe.py"
rules.CEILING = CEILING
