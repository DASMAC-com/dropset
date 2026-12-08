#!/usr/bin/env python3
"""Read the CI-mirror manifest: each required check, and its local mirror.

``cfg/ci-mirror.json`` holds one row per required status context in the
ruleset::

    {"context": "Tests (Postgres)", "workflow": "test.yml",
     "ci": ["test-postgres"], "local": ["test-postgres"],
     "reach": {"test-postgres": ["program"]}}

``ci`` names the ``make`` targets the context's CI job runs; ``local`` names
the targets that mirror it on a workstation, run in order. Either may be
empty: ``Semantic PR`` and ``Detect changes`` run no target and have no
mirror. ``verify_head.py --full`` runs :func:`local_targets` as its stages
(less those out of reach and those ``gate_memory.py`` remembers), so a CI
job gains a local mirror by gaining a row here, never by an edit to the
tool.

``reach`` tags each ``local`` target with the :data:`CLASSES` that make the
gate run it (``ci_reach.py`` resolves a branch's files to classes); its keys
are exactly ``local``, so a row with no mirror carries ``{}``. A target's
classes are the union over its rows. The top-level ``hooks`` object names
the lint hooks the ``lint`` target runs only when their class is reached;
every other hook is file-level and always runs.

Standard library only; not a Cargo workspace member (``CLAUDE.md`` → "Skill
tooling"). Tests: ``tests/test_ci_mirror.py``, via ``make tools-tests``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

#: The committed manifest, from the repository root.
MANIFEST = Path(__file__).resolve().parents[2] / "cfg" / "ci-mirror.json"

_FIELDS = {"context": str, "workflow": str, "ci": list, "local": list, "reach": dict}

#: The reach classes, ``always`` reached by every branch (``ci_reach.py``).
CLASSES = ("rust", "program", "frontend", "tools", "always")


class ManifestError(ValueError):
    """The manifest is missing, unparsable, or a row has the wrong shape."""


@dataclass(frozen=True)
class Row:
    context: str
    workflow: str
    ci: tuple[str, ...]
    local: tuple[str, ...]
    reach: tuple[tuple[str, frozenset[str]], ...] = ()


def _json(text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError("expected a JSON object")
    return data


def _classes(where: str, value) -> frozenset[str]:
    if not isinstance(value, list) or not value:
        raise ManifestError(f"{where}: must list at least one class")
    unknown = sorted(str(c) for c in value if c not in CLASSES)
    if unknown:
        raise ManifestError(
            f"{where}: unknown class(es) {', '.join(unknown)} "
            f"(known: {', '.join(CLASSES)})"
        )
    return frozenset(value)


def _reach(i: int, row: dict) -> tuple[tuple[str, frozenset[str]], ...]:
    reach = row["reach"]
    if set(reach) != set(row["local"]):
        raise ManifestError(
            f"row {i}: `reach` keys must be exactly its `local` targets "
            f"(missing: {', '.join(sorted(set(row['local']) - set(reach))) or '-'}; "
            f"extra: {', '.join(sorted(set(reach) - set(row['local']))) or '-'})"
        )
    return tuple((t, _classes(f"row {i}: `reach.{t}`", reach[t])) for t in row["local"])


def parse(text: str) -> list[Row]:
    """The manifest's rows, in file order; raises :class:`ManifestError`."""
    data = _json(text)
    rows = data.get("contexts")
    if not isinstance(rows, list) or not rows:
        raise ManifestError("expected a non-empty `contexts` list")
    out: list[Row] = []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ManifestError(f"row {i} is not an object")
        for key, kind in _FIELDS.items():
            if not isinstance(row.get(key), kind):
                raise ManifestError(f"row {i}: `{key}` must be a {kind.__name__}")
        for key in ("ci", "local"):
            if not all(isinstance(t, str) and t for t in row[key]):
                raise ManifestError(f"row {i}: `{key}` must list target names")
        out.append(
            Row(
                row["context"],
                row["workflow"],
                tuple(row["ci"]),
                tuple(row["local"]),
                _reach(i, row),
            )
        )
    seen = [r.context for r in out]
    dupes = sorted({c for c in seen if seen.count(c) > 1})
    if dupes:
        raise ManifestError(f"duplicate context(s): {', '.join(dupes)}")
    parse_hooks(text)
    return out


def parse_hooks(text: str) -> dict[str, str]:
    """The reach-gated lint hooks: hook id to its one class, never
    ``always`` (an ungated hook is simply absent)."""
    hooks = _json(text).get("hooks", {})
    if not isinstance(hooks, dict):
        raise ManifestError("`hooks` must map a lint hook id to a class")
    for hook, cls in hooks.items():
        if cls not in CLASSES or cls == "always":
            raise ManifestError(
                f"hook `{hook}`: class must be one of "
                f"{', '.join(c for c in CLASSES if c != 'always')}, not {cls!r}"
            )
    return dict(hooks)


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError as exc:
        raise ManifestError(f"cannot read {path}: {exc}") from exc


def load(path: Path = MANIFEST) -> list[Row]:
    return parse(_read(path))


def load_hooks(path: Path = MANIFEST) -> dict[str, str]:
    return parse_hooks(_read(path))


def target_classes(rows: list[Row], target: str) -> frozenset[str]:
    """The classes that make the gate run ``target``: the union over the
    rows mirroring it."""
    return frozenset(c for r in rows for t, cs in r.reach if t == target for c in cs)


def local_targets(rows: list[Row]) -> list[str]:
    """Every distinct local target, in first-mention order."""
    return list(dict.fromkeys(t for r in rows for t in r.local))


def contexts_for(rows: list[Row], target: str) -> frozenset[str]:
    """The contexts a local target mirrors: all must be green for CI to
    settle it."""
    return frozenset(r.context for r in rows if target in r.local)
