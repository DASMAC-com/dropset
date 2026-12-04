#!/usr/bin/env python3
"""Run cfn-lint against the schemas its pinned release bundles, never a download.

The ``cfn-lint`` pre-commit hook's entry (``cfg/pre-commit-lint.yml``)::

    python .claude/tools/cfn_lint_bundled.py [cfn-lint args] FILE...

It runs inside the hook's own environment, where ``cfn-lint`` is installed
from PyPI at the pinned version, and is otherwise ``cfn-lint`` itself.

Why it exists. cfn-lint reads the CloudFormation resource schemas from one of
two places: the set its wheel bundles, or a per-user cache it fills from the
upstream ``latest`` release of ``resource-provider-enhanced-schemas``, which
is rewritten daily. Two failures followed from the second:

- **A git-tag install bundles no schemas**, so every CI run downloaded them
  (the runner's cache directory is never restored). When that download
  failed upstream, cfn-lint logged ``Failed to download enhanced schemas``
  and then reported E3006 ("Resource type ... does not exist") for every
  resource in every template, a red Lint on files nobody touched. A
  workstation downloaded once and never again, so it could not go red that
  way: local green, remote red.
- **The cache wins whenever it is newer than the bundled set**, so a
  workstation holding an old download lints against different schemas from
  a runner holding a fresh one, and a rule can fire on one side only.

The PyPI wheel bundles a dated schema set, which fixes the first. This
wrapper fixes the second by pointing cfn-lint's schema manager at that
bundled set before the run, whatever the cache holds, so a local run and a
CI run at the same pin read the same bytes. If the installed release ever
ships no bundled set, the wrapper exits 2 and says so rather than letting
cfn-lint fall back to the download.

Bumping the pin (``additional_dependencies`` in the hook) is the only way
the schemas move. The wrapper reaches two private names in
``cfnlint.schema.manager`` (the singleton's ``_providers_dir`` and
``_resources_dir``); a release that renames them fails here with exit 2 and
a message naming them, never a silent fallback.

Standard library only (cfn-lint is imported from the hook environment at run
time); not a Cargo workspace member (``CLAUDE.md`` → "Skill tooling").
Tests: ``tests/test_cfn_lint_bundled.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Callable

PREFIX = "cfn-lint-bundled"

#: The provider file cfn-lint loads first: missing, it downloads the whole
#: set; present, every region without its own file falls back to it.
ANCHOR_REGION = "us-east-1.json"

#: The private attributes the pin writes on the schema manager singleton.
PINNED_ATTRS = ("_providers_dir", "_resources_dir")


class PinError(Exception):
    """The installed cfn-lint cannot be pinned to a bundled schema set."""


def bundled_dirs(manager_module: ModuleType) -> tuple[Path, Path]:
    """The provider and resource schema directories the installed cfn-lint
    bundles, at ``cfnlint/data/schemas`` beside the ``schema`` package."""
    data = Path(manager_module.__file__).resolve().parent.parent / "data" / "schemas"
    return data / "providers", data / "resources"


def pin(manager_module: ModuleType) -> Path:
    """Point the module's schema manager singleton at the bundled schemas.

    Returns the providers directory. Raises :class:`PinError` when the
    bundled set lacks :data:`ANCHOR_REGION` (the file whose absence makes
    cfn-lint download, and the one every other region falls back to) or the
    singleton lacks an attribute the pin writes.
    """
    providers, resources = bundled_dirs(manager_module)
    if not (providers / ANCHOR_REGION).is_file():
        raise PinError(
            f"no bundled {ANCHOR_REGION} under {providers}; this cfn-lint "
            "would download its schemas at run time. Install it from PyPI (a "
            "git-tag install bundles none)"
        )
    singleton = getattr(manager_module, "PROVIDER_SCHEMA_MANAGER", None)
    if singleton is None:
        missing = ["PROVIDER_SCHEMA_MANAGER"]
    else:
        wanted = (*PINNED_ATTRS, "reset")
        missing = [
            f"PROVIDER_SCHEMA_MANAGER.{a}" for a in wanted if not hasattr(singleton, a)
        ]
    if missing:
        names = ", ".join(missing)
        raise PinError(
            f"cfnlint.schema.manager no longer has {names}; re-check how this "
            "release resolves its schema directory before bumping the pin"
        )
    singleton._providers_dir = providers
    singleton._resources_dir = resources
    singleton.reset()
    return providers


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    try:
        import cfnlint.schema.manager as manager
        from cfnlint.runner import main as cfn_lint_main
    except ImportError as e:
        print(f"{PREFIX}: cfn-lint is not importable here ({e})", file=sys.stderr)
        return 2
    try:
        pin(manager)
    except PinError as e:
        print(f"{PREFIX}: {e}", file=sys.stderr)
        return 2
    return run(cfn_lint_main, args)


def run(entry: Callable[[], object], args: list[str]) -> int:
    """Call cfn-lint's console entry with ``args`` as its argv and return
    the exit code it raised, the way ``python -m`` would: an int passes
    through, ``None`` is 0, and any other value is printed to stderr and is
    1. An entry that returns instead of exiting is 0."""
    sys.argv = ["cfn-lint", *args]
    try:
        entry()
    except SystemExit as e:
        code = e.code
        if code is None or isinstance(code, int):
            return code or 0
        print(code, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
