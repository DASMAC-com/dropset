#!/usr/bin/env python3
"""Raise the node's version for a release PR: the three-file bump.

A release PR changes three things together (docs/conventions/node-staging.md,
"Releases"): the crate version in `node/Cargo.toml`, the crate's entry in
`Cargo.lock` and `ImageTag` in `infra/aws/deploy/node-prod.yml`.

    python3 .claude/tools/node_release_bump.py <MAJOR.MINOR.PATCH> [--root DIR]

The new version must be a plain `MAJOR.MINOR.PATCH`, with no pre-release or
build suffix, and greater than the current one. The three files must agree on
the current version before anything is written; a disagreement is refused, so
the tool never papers over a broken tag rule. The files are written only after
all three pass the checks; a write that fails part way is reported, and a
re-run is refused because the files then disagree. The tool edits files only:
it commits and pushes nothing.

Exit status: 0 bumped; 1 refused (a bad version, or the files disagree);
2 a file missing or not in the expected shape.
"""

import argparse
import os
import re
import sys

CRATE = "dropset-node"
MANIFEST = os.path.join("node", "Cargo.toml")
LOCKFILE = "Cargo.lock"
PROD_DEPLOY = os.path.join("infra", "aws", "deploy", "node-prod.yml")

PLAIN = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
VERSION_LINE = re.compile(r'version = "([^"]*)"')
TABLE_LINE = re.compile(r"\s*\[")
IMAGE_TAG_LINE = re.compile(r"(\s*ImageTag: ')([^']*)('\s*)")


class Refused(Exception):
    """A bump this tool will not make (exit 1)."""


class Failed(Exception):
    """A file that is missing or not in the expected shape (exit 2)."""


def parse_plain(version):
    """Return a plain version as an int tuple, or None."""
    match = PLAIN.fullmatch(version)
    return tuple(int(part) for part in match.groups()) if match else None


def _read(root, rel):
    try:
        with open(os.path.join(root, rel), encoding="utf-8") as handle:
            return handle.read().splitlines(keepends=True)
    except OSError as err:
        raise Failed(f"{rel}: {err}") from err


def manifest_index(lines):
    """The index of the `version` line in the manifest's `[package]` table."""
    table = None
    for index, line in enumerate(lines):
        if TABLE_LINE.match(line):
            table = line.strip()
        elif table == "[package]" and VERSION_LINE.fullmatch(line.strip()):
            return index
    raise Failed(f"{MANIFEST}: no version line in [package]")


def lock_index(lines):
    """The index of the `version` line in the crate's `Cargo.lock` entry."""
    name = f'name = "{CRATE}"'
    hits = [i for i, line in enumerate(lines) if line.strip() == name]
    if len(hits) != 1:
        raise Failed(f"{LOCKFILE}: {len(hits)} entries named {CRATE}, not 1")
    after = hits[0] + 1
    if after >= len(lines) or not VERSION_LINE.fullmatch(lines[after].strip()):
        raise Failed(f"{LOCKFILE}: no version line after {name}")
    return after


def deploy_index(lines):
    """The index of the `ImageTag` line in the prod deployment file."""
    hits = [i for i, line in enumerate(lines) if IMAGE_TAG_LINE.fullmatch(line)]
    if len(hits) != 1:
        raise Failed(f"{PROD_DEPLOY}: {len(hits)} ImageTag lines, not 1")
    return hits[0]


def _current(line):
    return VERSION_LINE.search(line).group(1)


def bump(root, new):
    """Check and write the bump; return (old, new) or raise."""
    target = parse_plain(new)
    if target is None:
        raise Refused(f"{new!r} is not a plain MAJOR.MINOR.PATCH")

    manifest = _read(root, MANIFEST)
    lock = _read(root, LOCKFILE)
    deploy = _read(root, PROD_DEPLOY)
    m_at, l_at, d_at = manifest_index(manifest), lock_index(lock), deploy_index(deploy)

    old = _current(manifest[m_at])
    found = {
        MANIFEST: old,
        LOCKFILE: _current(lock[l_at]),
        PROD_DEPLOY: IMAGE_TAG_LINE.fullmatch(deploy[d_at]).group(2),
    }
    if len(set(found.values())) != 1:
        listing = ", ".join(f"{path} {value!r}" for path, value in found.items())
        raise Refused(f"the files disagree on the current version: {listing}")
    current = parse_plain(old)
    if current is None:
        raise Failed(f"{MANIFEST}: current version {old!r} is not plain")
    if target <= current:
        raise Refused(f"{new} is not greater than the current {old}")

    manifest[m_at] = VERSION_LINE.sub(f'version = "{new}"', manifest[m_at], count=1)
    lock[l_at] = VERSION_LINE.sub(f'version = "{new}"', lock[l_at], count=1)
    deploy[d_at] = IMAGE_TAG_LINE.sub(rf"\g<1>{new}\g<3>", deploy[d_at], count=1)
    for rel, lines in ((MANIFEST, manifest), (LOCKFILE, lock), (PROD_DEPLOY, deploy)):
        try:
            with open(os.path.join(root, rel), "w", encoding="utf-8") as handle:
                handle.writelines(lines)
        except OSError as err:
            raise Failed(
                f"{rel}: write failed, the bump may be partial: {err}"
            ) from err
    return old, new


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("version", help="the new version, MAJOR.MINOR.PATCH")
    parser.add_argument(
        "--root",
        default=os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        ),
        help="the repository root (default: this checkout's)",
    )
    args = parser.parse_args(argv)
    try:
        old, new = bump(args.root, args.version)
    except Refused as err:
        print(f"REFUSED {err}", file=sys.stderr)
        return 1
    except Failed as err:
        print(f"FAILED {err}", file=sys.stderr)
        return 2
    print(f"BUMPED {CRATE} {old} -> {new}: {MANIFEST}, {LOCKFILE}, {PROD_DEPLOY}")
    print("Nothing is committed; commit the three files with the candidate tag.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
