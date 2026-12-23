#!/usr/bin/env python3
"""Hold every external action reference to a full-commit pin.

The rule (docs/ci/node-and-releases.md, "Action pins"): a ``uses:`` naming an action outside
this repo is fixed to a full 40-character commit, GitHub-owned actions
included, with the full release version in a comment on the ``uses:`` line.
A local reference (``./.github/...``) runs at the workflow's own commit and
is not pinned. The hook is wired over ``.github/workflows/*.yml`` and every
``action.yml`` under ``.github/actions/``.

The tool reads **lines, not YAML**, and accepts the two shapes the repo
writes: the value on the ``uses:`` line, and the value folded onto the next
line::

    uses: 'owner/repo@<40 hex>' # v1.2.3
    uses: >- # v6.1.0
      actions/checkout@<40 hex>

Any other shape is refused, naming the line. It makes no network call, so it
cannot tell whether a commit matches its comment: the PR that raises a pin
lists each commit for the reviewer to check.

``read_uses`` is the importable line reader; the advisory pin audit reads
pins with it rather than re-parsing the files.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass

# A `uses:` key, bare or as a list item's first key, quoted or not (a quoted
# key is valid YAML and lints clean, so it is read rather than missed), and
# the rest of the line.
USES_KEY = re.compile(
    r"^\s*(?:-\s+)?(?P<key>(?P<quote>['\"]?)uses(?P=quote)):(?P<rest>.*)$"
)
# A trailing YAML comment: whitespace, `#`, the text.
COMMENT = re.compile(r"\s+#\s*(?P<text>.*)$")
FOLDED = ">-"
EXTERNAL = re.compile(
    r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_./-]+)?@(?P<rev>[^@\s]+)$"
)
FULL_COMMIT = re.compile(r"^[0-9a-f]{40}$")
FULL_VERSION = re.compile(r"^v\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class Uses:
    """One ``uses:`` reference: where it is, its value and its comment.

    ``line`` is the 1-based line of the ``uses:`` key. ``ref`` is ``None``
    when the shape is not one of the two the repo writes; ``comment`` is the
    text after ``#`` on the ``uses:`` line, or ``None``.
    """

    line: int
    ref: str | None
    comment: str | None


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    reason: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: {self.reason}"


def _split_comment(text: str) -> tuple[str, str | None]:
    match = COMMENT.search(text)
    if match is None:
        return text.strip(), None
    return text[: match.start()].strip(), match.group("text").strip()


def _unquote(value: str) -> str | None:
    """The plain scalar inside one pair of quotes, or bare; else ``None``."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        inner = value[1:-1]
        return None if value[0] in inner else inner
    if not value or value[0] in "'\"|>[{&*!":
        return None
    return value


def read_uses(text: str) -> list[Uses]:
    """Every ``uses:`` reference in a workflow or action file, in order.

    Lines split on ``\\n`` alone (a trailing ``\\r`` dropped), as YAML does:
    ``str.splitlines`` also breaks on form feeds and other characters YAML
    treats as content, which would shift every later line number.

    A line inside a block scalar (a ``run: |`` script) that starts with
    ``uses:`` is read as a reference too, so a script writing a workflow is
    refused; the reader fails closed rather than track YAML structure.
    """
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    found: list[Uses] = []
    for index, line in enumerate(lines):
        match = USES_KEY.match(line)
        if match is None:
            continue
        value, comment = _split_comment(match.group("rest"))
        if value == FOLDED:
            key_col = match.start("key")
            found.append(Uses(index + 1, _folded_value(lines, index, key_col), comment))
        else:
            found.append(Uses(index + 1, _unquote(value), comment))
    return found


def _folded_value(lines: list[str], index: int, key_col: int) -> str | None:
    """The one-line value folded under the key at ``key_col``, else ``None``."""
    if index + 1 >= len(lines):
        return None
    following = lines[index + 1]
    indent = len(following) - len(following.lstrip())
    value = following.strip()
    if indent <= key_col or not value or " " in value or "#" in value:
        return None
    if index + 2 < len(lines):
        after = lines[index + 2]
        after_indent = len(after) - len(after.lstrip())
        # A second continuation line would fold into the value.
        if after.strip() and after_indent >= indent:
            return None
    return value


def judge(uses: Uses) -> str | None:
    """Why ``uses`` breaks the rule, or ``None`` when it holds."""
    ref = uses.ref
    if ref is None:
        return (
            "unrecognized uses: shape; write the value on the uses: line or "
            "fold it onto the next line with `>- # vX.Y.Z`"
        )
    if ref.startswith("./"):
        return None
    if ref.startswith("docker://"):
        return f"`{ref}` is a docker:// reference; use a pinned action instead"
    match = EXTERNAL.match(ref)
    if match is None:
        return f"`{ref}` is not an owner/repo[/path]@<commit> reference"
    if FULL_COMMIT.match(match.group("rev")) is None:
        return (
            f"`{ref}` is not pinned to a full commit (a tag, a branch, or a "
            "short or uppercase commit); pin the full 40-character lowercase "
            "commit"
        )
    if uses.comment is None:
        return f"`{ref}` has no `# vX.Y.Z` comment on its uses: line"
    if FULL_VERSION.match(uses.comment) is None:
        return (
            f"`{ref}` carries `# {uses.comment}`; the comment is the full "
            "release version, `# vX.Y.Z`"
        )
    return None


def check_text(path: str, text: str) -> list[Finding]:
    findings = []
    for uses in read_uses(text):
        reason = judge(uses)
        if reason is not None:
            findings.append(Finding(path, uses.line, reason))
    return findings


def check_files(paths: list[str]) -> list[Finding]:
    findings: list[Finding] = []
    for path in paths:
        with open(path, encoding="utf-8") as handle:
            findings.extend(check_text(path, handle.read()))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="action_pins.py",
        description=(
            "Fail on any external action reference not pinned to a full "
            "commit with a `# vX.Y.Z` comment (docs/ci/node-and-releases.md, 'Action pins')."
        ),
    )
    parser.add_argument("paths", nargs="*", help="workflow or action files")
    args = parser.parse_args(argv)

    findings = check_files(args.paths)
    for finding in findings:
        print(finding.render(), file=sys.stderr)
    if findings:
        print(
            f"\naction-pins: {len(findings)} unpinned reference(s); see "
            "docs/ci/node-and-releases.md, 'Action pins', for how to pin one.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
