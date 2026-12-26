"""Prepare and verify the screen's immutable inputs. This never starts a model."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

from placement import model_totals

REPO = Path(__file__).resolve().parents[4]
LLAMA_REVISION = "5e6424ef90123734b8e31f952c86c5ff0b709900"
FILES = {
    "qwen": ("Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf",
             "6c9edd5ee7913f23bb57160408b0f9c7acf9d92354b84dcaba7bdbc0a0e5b033"),
    "table": ("Qwen4-35B-A3B-ngram-Q8_0.gguf",
              "537fac733dd303202d4d13e517fd27eb0726b4e6452a45ae6540fa5db067ba0e"),
    "swift": ("Swift-Qwen4-35B-A3B-GSQ-RCO-IQ3_XXS-00001-of-00002.gguf",
              "f16bc2bd2fec98d1b9157920e7d02cd7aa7aa5f6d7fa950d97e5a02ca3ec1a8c"),
    "cascade": ("Nemotron-Labs-Cascade-3-30B-A3B-FiskQ-IQ4_NL.gguf",
                "f0281a3684dcbb7454d00b109bc33f29ac93de040b8f057b8ab5508b5f0e2b5b"),
    "inkling": ("Inkling-2-Mini-GSQ-RCO-IQ3_S.gguf",
                "8a3515374c3cd9b65a1677b17e805bb1e32df8e98756e5f0d2fe1837d62aa4cb"),
    "inkling-draft": ("Inkling-2-Mini-DFlash2-Q4_K_M.gguf",
                      "f98480a6cbfedb7e10edf4821e380b5764ab53951858ea685c69533f782df21a"),
}
# Models whose second shard is the shared lookup table.
TABLED = ("qwen", "swift")
ARCH = {"inkling": "inkling2_loop", "qwen": "qwen4exp", "swift": "qwen4exp", "cascade": "nemotron_h_moe"}


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def stamp(path):
    s = path.stat()
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns]


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), *args], text=True, timeout=10).strip()


def verify_checkout(source, revision):
    if git(source, "rev-parse", "HEAD") != revision or git(source, "status", "--porcelain"):
        raise RuntimeError("checked-out source or revision differs")


def shard(model):
    return model.with_name(model.name.replace("-00001-of-00002", "-00002-of-00002"))


def verify_links(paths):
    for key in TABLED:
        alias = shard(Path(paths[key]))
        if not alias.is_symlink() or alias.resolve(strict=True) != Path(paths["table"]).resolve(strict=True):
            raise RuntimeError("Qwen shard alias differs from the pinned table")


def model_paths(home):
    models = home / "models"
    local_inkling = home / ".local/share/omarchy/agent-local/models/inkling-2-mini-llamacpp"
    roots = dict(qwen=models / "qwen4-35b-a3b", table=models / "qwen4-35b-a3b",
                 swift=models / "swift-qwen4-35b-a3b", cascade=models / "cascade-3-30b-a3b")
    paths = {}
    for key, (name, _) in FILES.items():
        if key in roots:
            path = roots[key] / name
        else:
            matches = list(local_inkling.glob(f"*/{name}"))
            if len(matches) != 1:
                raise RuntimeError(f"expected exactly one installed {key} weight")
            path, = matches
        paths[key] = str(path.resolve(strict=True))
    verify_links(paths)
    return paths


def expected_totals(source, paths):
    all_totals = {}
    for model, arch in ARCH.items():
        table = Path(paths["table"]) if model in TABLED else None
        plain = model_totals(source, Path(paths[model]), table=table)
        if plain["architecture"] != arch:
            raise RuntimeError("GGUF architecture differs from plan")
        all_totals[model] = {"none": [plain]}
        if table:
            all_totals[model]["draft-mtp"] = [model_totals(source, Path(paths[model]), True, table)]
        if model == "inkling":
            draft = model_totals(source, Path(paths["inkling-draft"]))
            all_totals[model]["draft-dflash2"] = [plain, draft]
    published = json.loads(Path(__file__).with_name("weight-totals.json").read_text())
    if all_totals != published:
        raise RuntimeError("actual GGUF headers differ from the reviewed weight totals")
    return all_totals


def library_paths(binary):
    # Pin every shipped runtime .so target. Do not execute the server to discover them.
    libs = sorted({str(p.resolve(strict=True)) for p in binary.parent.glob("*.so*")})
    if not any(Path(p).name.startswith("libggml-vulkan.so") for p in libs):
        raise RuntimeError("Vulkan runtime library missing")
    return [str(binary), *libs]


def make_manifest(home=Path.home()):
    base = home / "bench-runs/muse15-night"
    source = base / "llama"
    binary = (base / "build/bin/llama-server").resolve(strict=True)
    verify_checkout(source, LLAMA_REVISION)
    paths = model_paths(home)
    return dict(binary=str(binary), source=str(source), paths=paths, totals=expected_totals(source, paths),
                libraries={p: digest(Path(p)) for p in library_paths(binary)})


def verify_manifest(manifest):
    source, binary = Path(manifest["source"]), Path(manifest["binary"])
    paths = manifest["paths"]
    verify_checkout(source, LLAMA_REVISION)
    verify_links(paths)
    libraries = manifest["libraries"]
    if set(library_paths(binary)) != libraries.keys():
        raise RuntimeError("runtime library inventory changed")
    inputs = {Path(p): sha for p, sha in libraries.items()}
    for key, (name, sha) in FILES.items():
        path = Path(paths[key])
        if path.name != name:
            raise RuntimeError(f"wrong filename for {key}")
        inputs[path] = sha
    verified = {}
    for path, sha in inputs.items():
        before = stamp(path)
        if digest(path) != sha or stamp(path) != before:
            raise RuntimeError(f"input SHA-256 or identity changed: {path.name}")
        verified[str(path)] = before
    if expected_totals(source, paths) != manifest["totals"]:
        raise RuntimeError("GGUF buffer manifest differs from headers")
    verify_links(paths)
    return verified


def private_root(root):
    root = root.resolve()
    if root == REPO or REPO in root.parents or not root.is_dir():
        raise RuntimeError("use an existing private directory outside the repository")
    st = root.stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError("run directory must be private")
    return root


if __name__ == "__main__":
    import sys

    root = private_root(Path(sys.argv[1]))
    with (root / "manifest.json").open("x") as file:
        json.dump(make_manifest(), file, indent=2)
        file.write("\n")
