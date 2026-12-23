"""Verify the privately staged runtime and detect changes to installed packages."""
import hashlib
import json
from pathlib import Path
import platform
import stat
import subprocess


DATABASE = Path("/var/lib/pacman")
MANIFEST = Path(__file__).with_name("runtime.json")


def stable_database(database=DATABASE):
    if (database / "db.lck").exists():
        raise RuntimeError("package transaction in progress")
    current = (database / "local").stat()
    return current.st_dev, current.st_ino, current.st_mtime_ns, current.st_ctime_ns


def verify_platform(expected, database=DATABASE):
    before = stable_database(database)
    if platform.release() != expected["kernel"]:
        raise RuntimeError("kernel release changed")
    packages = expected["packages"]
    lines = subprocess.check_output(["pacman", "-Q", *sorted(packages)], text=True, timeout=5)
    actual = dict(line.split(maxsplit=1) for line in lines.splitlines())
    changed = sorted(name for name, version in packages.items() if actual.get(name) != version)
    if changed:
        raise RuntimeError("package version changed: " + ", ".join(changed))
    if stable_database(database) != before:
        raise RuntimeError("package database changed during setup")
    return before


def inventory(folder):
    """Hash a sorted tree of relative names, file modes, types and file bytes."""
    digest = hashlib.sha256()
    files = 0
    dirs = 0
    for path in [folder, *sorted(folder.rglob("*"))]:
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            kind, content = "dir", None
            dirs += 1
        elif stat.S_ISREG(mode) and path != folder:
            with path.open("rb") as source:
                kind, content = "file", hashlib.file_digest(source, "sha256").hexdigest()
            files += 1
        else:
            raise RuntimeError("unexpected path type in the Pi runtime")
        # Root directory mode is controlled by the enclosing private workspace.
        record = [path.relative_to(folder).as_posix(), kind, stat.S_IMODE(mode) if path != folder else None, content]
        digest.update((json.dumps(record, ensure_ascii=True) + "\n").encode())
    return dict(sha256=digest.hexdigest(), files=files, directories=dirs)
