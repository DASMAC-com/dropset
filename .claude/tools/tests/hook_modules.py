"""Load a guard hook from `.claude/hooks/` by file location, with no path edit.

Hooks run as scripts, so they import their siblings by bare name
(`import _shell_tokens`). `load` registers that shared tokenizer under
its bare name first, which is all a hook needs from its directory.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

HOOKS = Path(__file__).resolve().parents[2] / "hooks"

_SIBLINGS = ("_shell_tokens",)


def _load_file(name: str) -> ModuleType:
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, HOOKS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def load(name: str) -> ModuleType:
    """Return the hook module `name` (no `.py`), loading it once."""
    for sibling in _SIBLINGS:
        _load_file(sibling)
    return _load_file(name)
