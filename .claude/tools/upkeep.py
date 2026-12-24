"""Shim for the renamed startup tool: runs ``startup.py`` with the same arguments.

REMOVE-ALIAS(ENG-2989): a session launched before the rename still has this path
in its loaded shell functions and skill text, and a board session runs its tools
from the base checkout, so the path must keep working until none is live. Delete
this file, its test and the other holdover aliases together once no session
launched before the merge remains.
"""

import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    target = str(Path(__file__).resolve().with_name("startup.py"))
    sys.argv[0] = target
    runpy.run_path(target, run_name="__main__")
