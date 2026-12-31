"""Shared helpers. Everything here is offline: no device, GPU, network or root."""

import importlib.util
import sys
import types
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
POSIX = sys.platform != "win32"


def load(relative):
    """Import a repo script by path.

    The two samplers import POSIX-only modules. On Windows those become empty
    placeholders, so the parser and math tests still run there. Tests that need
    the real modules are skipped on Windows.
    """
    if not POSIX:
        for name in ("pwd", "pty"):
            sys.modules.setdefault(name, types.ModuleType(name))
    path = REPO / relative
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module
