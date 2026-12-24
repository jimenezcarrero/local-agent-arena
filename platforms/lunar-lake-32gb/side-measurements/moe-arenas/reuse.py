"""Load the reviewed screen and Muse modules, whose file names collide."""
import importlib.util
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
SIDE = HERE.parent
REPO = HERE.parents[3]
SUITE = REPO / "suite"

sys.path.insert(0, str(SIDE / "moe-screen"))
import client      # noqa: E402,F401
import driver as screen  # noqa: E402
import launch      # noqa: E402,F401
import pins        # noqa: E402,F401
import placement   # noqa: E402,F401
import power       # noqa: E402,F401
import rules       # noqa: E402,F401


def load(name, path, **aliases):
    """Import one file under its own name; aliases stand in for its siblings."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    saved = {key: sys.modules.get(key) for key in aliases}
    sys.modules.update(aliases)
    try:
        spec.loader.exec_module(module)
    finally:
        for key, value in saved.items():
            if value is None:
                del sys.modules[key]
            else:
                sys.modules[key] = value
    return module


marathon = load("muse_marathon", SIDE / "muse15-marathon/driver.py")
crusher = load("muse_crusher", SIDE / "muse15-crusher/crusher.py", driver=marathon)
runtime = load("muse_runtime", SIDE / "muse15-marathon/runtime.py")
