"""Read GGUF metadata and check the pinned loader's available placement evidence."""
import ctypes
import math
import mmap
import os
from pathlib import Path
import re
import runpy
import struct


MIB = 1024**2
SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f",
           7: "?", 10: "Q", 11: "q", 12: "d"}


class Ambiguous(ValueError):
    pass


class Contradiction(ValueError):
    pass


def gguf_layout(path, quant_sizes):
    """Only read the header; use ggml's pinned block sizes for tensor bytes."""
    with path.open("rb") as file:
        size = os.fstat(file.fileno()).st_size

        def raw(length):
            if not 0 <= length <= size - file.tell():
                raise ValueError("truncated GGUF header")
            data = file.read(length)
            if len(data) != length:
                raise ValueError("truncated GGUF header")
            return data

        def value(fmt):
            return struct.unpack("<" + fmt, raw(struct.calcsize("<" + fmt)))[0]

        def skip(length):
            if not 0 <= length <= size - file.tell():
                raise ValueError("truncated GGUF header")
            file.seek(length, os.SEEK_CUR)

        def string(keep):
            length = value("Q")
            if keep:
                if length > MIB:
                    raise ValueError("oversized GGUF header field")
                return raw(length).decode()
            skip(length)

        def metadata(kind, keep=False):
            if kind == 8:
                return string(keep)
            if kind == 9:
                element, count = value("I"), value("Q")
                if element == 8 and count <= size // 8:
                    for _ in range(count):
                        string(False)
                elif element in SCALARS:
                    skip(struct.calcsize("<" + SCALARS[element]) * count)
                else:
                    raise ValueError("unsupported GGUF array")
                return None
            return value(SCALARS[kind])

        if raw(4) != b"GGUF" or value("I") != 3:
            raise ValueError("expected little-endian GGUF v3")
        n_tensors, n_keys = value("Q"), value("Q")
        info, tensors = {}, {}
        for _ in range(n_keys):
            key = string(True)
            keep = key in ("general.architecture", "split.no", "split.count") or key.endswith(
                (".block_count", ".nextn_predict_layers", ".loop.start", ".loop.end", ".loop.count"))
            field = metadata(value("I"), keep)
            if keep:
                info[key] = field
        for _ in range(n_tensors):
            name, n_dims = string(True), value("I")
            if name in tensors or not 1 <= n_dims <= 4:
                raise ValueError("invalid GGUF tensor layout")
            dims = [value("Q") for _ in range(n_dims)]
            block, width = quant_sizes[value("I")]
            offset = value("Q")
            if not all(dims) or dims[0] % block:
                raise ValueError("tensor is not block-aligned")
            length = math.prod(dims) // block * width
            if offset + length > size:
                raise ValueError("tensor outside GGUF")
            tensors[name] = length
        return info, tensors


def model_totals(source, model, include_mtp=False, table=None):
    sizes = runpy.run_path(str(source / "gguf-py/gguf/constants.py"))["GGML_QUANT_SIZES"]
    info, tensors = gguf_layout(model, sizes)
    if table is not None:
        _, table_tensors = gguf_layout(table, sizes)
        if set(table_tensors) != {"per_layer_token_embd.weight"} or tensors.keys() & table_tensors.keys():
            raise ValueError("unexpected n-gram shard contents")
        tensors.update(table_tensors)
    arch = info["general.architecture"]
    layers = info[f"{arch}.block_count"]
    mtp = info.get(f"{arch}.nextn_predict_layers", 0)
    active = layers if include_mtp else layers - mtp
    totals = {"cpu": 0, "lazy": 0, "vulkan": 0}
    for name, length in tensors.items():
        block = re.match(r"blk\.(\d+)\.", name)
        if block and int(block[1]) >= active:
            continue
        if name == "per_layer_token_embd.weight" and arch == "qwen4exp":
            totals["lazy"] += length
        elif name == "token_embd.weight":
            totals["cpu"] += length
        else:
            totals["vulkan"] += length
    if "output.weight" not in tensors and "token_embd.weight" in tensors:
        totals["vulkan"] += tensors["token_embd.weight"]
    assigned = layers
    if arch == "inkling2_loop":
        start, end, count = (info[f"{arch}.loop.{k}"] for k in ("start", "end", "count"))
        assigned += (count - 1) * (end - start)
    return {"architecture": arch, "layers": assigned, **totals}


def _buffer_class(name):
    lower = name.lower()
    if "lazy" in lower:
        return "lazy"
    if re.fullmatch(r"vulkan\d+", lower):
        return "vulkan"
    if lower.startswith("cpu") or "_host" in lower:
        return "cpu"
    raise Ambiguous("unrecognized backend buffer")


def load_modes(text):
    return re.findall(r"load_tensors: loading model tensors,[^\n]*\(load_mode = ([^)]+)\)", text)


# The token embedding is expected in host memory. The loader reports a move from
# the Vulkan host buffer to plain CPU memory when only this tensor is affected.
HOST_EMBEDDING_MOVE = re.compile(
    r"tensor 'token_embd\.weight' \(\w+\) \(and 0 others\) cannot be used with "
    r"preferred buffer type Vulkan_Host, using CPU instead")


def check_log(text, expected):
    """One loader section per target/draft; don't infer a missing section."""
    if re.search(r"cannot be used with preferred buffer type|buffer type overridden|clamping to",
                 HOST_EMBEDDING_MOVE.sub("", text)):
        raise Contradiction("weight fallback or clamped configuration")
    sections = re.split(r"(?m)^.*load_tensors: loading model tensors,", text)[1:]
    if len(sections) != len(expected):
        raise Ambiguous("incomplete model buffer evidence")
    observed = []
    for section, want in zip(sections, expected, strict=True):
        layers = {int(i): dev for i, dev in re.findall(r"layer\s+(\d+) assigned to device (\w+)", section)}
        if not layers:
            raise Ambiguous("no layer placement evidence")
        if any(not dev.startswith("Vulkan") for dev in layers.values()):
            raise Contradiction("non-Vulkan layer assignment")
        if set(layers) != set(range(want["layers"] + 1)):
            raise Ambiguous("layer assignment inventory incomplete")
        actual = dict(cpu=0., lazy=0., vulkan=0.)
        for device, amount in re.findall(r"(\S+) model buffer size\s*=\s*([\d.]+) MiB", section):
            actual[_buffer_class(device)] += float(amount) * MIB
        if want["lazy"]:
            if not re.search(r"tensor per_layer_token_embd\.weight .*lazy read enabled", section):
                raise Ambiguous("missing lazy table evidence")
            # The pinned Lazy context uses a CPU buffer, not a separate backend.
            actual["cpu"] -= want["lazy"]
            actual["lazy"] += want["lazy"]
        if not actual["vulkan"]:
            raise Ambiguous("missing Vulkan weight totals")
        for kind, total in actual.items():
            if want[kind] and total <= 0:
                raise Ambiguous(f"missing {kind} weight buffer evidence")
            if abs(total - want[kind]) > max(MIB / 64, .01 * want[kind]):
                raise Contradiction(f"{kind} weight buffer total differs from the pinned header")
        observed.append(dict(layers=list(layers.values()), weight_bytes=actual))
    cache = re.findall(r"(\S+) (KV|RS) buffer size\s*=\s*([\d.]+) MiB", text)
    if re.search(r"Flash Attention.*(?:not supported|disabled|forcing off)|flash_attn\s*=\s*disabled", text, re.I):
        raise Contradiction("Flash Attention disabled or fell back")
    if any(_buffer_class(device) != "vulkan" for device, _, amount in cache if float(amount)):
        raise Contradiction("non-Vulkan KV or recurrent state")
    kinds = {kind for _, kind, amount in cache if float(amount)}
    if ("KV" not in kinds or not re.search(r"flash_attn\s*=\s*enabled", text)
            or any(item.get("architecture") in ("inkling2_loop", "qwen4exp", "nemotron_h_moe")
                   for item in expected) and "RS" not in kinds):
        raise Ambiguous("missing KV/state or Flash Attention evidence")
    return dict(models=observed, cache=cache, flash_attention=True)


def table_residency(path, identity, *, evict=False):
    """Observe the resolved table inode without faulting in tensor data."""
    libc = ctypes.CDLL(None, use_errno=True)
    libc.mmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, ctypes.c_long)
    libc.mmap.restype = ctypes.c_void_p
    libc.mincore.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
    libc.munmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
    with Path(path).open("rb") as file:
        stat = os.fstat(file.fileno())
        if (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns) != tuple(identity):
            raise RuntimeError("table identity changed")
        if stat.st_uid != os.getuid() and not os.access(path, os.W_OK):
            raise OSError("mincore requires an owned or writable table")
        if evict:
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        addr = libc.mmap(None, stat.st_size, 0, mmap.MAP_SHARED, file.fileno(), 0)
        if addr == ctypes.c_void_p(-1).value:
            raise OSError(ctypes.get_errno(), "table mapping failed")
        try:
            pages = (stat.st_size + mmap.PAGESIZE - 1) // mmap.PAGESIZE
            residency = (ctypes.c_ubyte * pages)()
            if libc.mincore(addr, stat.st_size, residency) != 0:
                raise OSError(ctypes.get_errno(), "mincore failed")
            return sum(byte & 1 for byte in bytes(residency)) / pages
        finally:
            if libc.munmap(addr, stat.st_size) != 0:
                raise OSError(ctypes.get_errno(), "table unmap failed")
