#!/usr/bin/env python3
"""Build the release the release file names, and refuse a hash that differs.

``make program-mainnet`` runs ``build``: it reads ``release.toml`` beside this
file (four keys: ``version``, ``commit``, ``image``, ``sha256``), refuses a
file of any other shape, pulls the image by the digest the file names (an
image named any other way is refused before Docker runs), builds the commit
in it through ``container_build.build``, and fails when the built artifact's
sha256 is not the file's. On a mismatch the artifact and its records stay in
``target/deploy/`` for the comparison.

``field <key>`` prints one checked value (the artifact image's tag is
``version``).

``docs/program-build.md`` → "The release file" is the reader's account.
"""

import argparse
import hashlib
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import container_build as cb

RELEASE_FILE = Path(__file__).resolve().parent / "release.toml"

# The one repository a release's build image comes from: the one the Program
# build image workflow pushes to.
IMAGE_REPO = "dasmac/dropset-program-build"

# Each key's whole-value pattern, ASCII only. The image is IMAGE_REPO pinned by
# digest, with no tag: a tag can move, a digest cannot.
FIELDS = {
    "version": re.compile(r"[0-9]+\.[0-9]+\.[0-9]+"),
    "commit": re.compile(r"[0-9a-f]{40}"),
    "image": re.compile(re.escape(IMAGE_REPO) + r"@sha256:[0-9a-f]{64}"),
    "sha256": re.compile(r"[0-9a-f]{64}"),
}


def read_release(path: Path) -> dict[str, str]:
    """The release file's four values; refuse a missing or malformed file."""
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError as e:
        raise cb.BuildError(f"no release file at {path}") from e
    except tomllib.TOMLDecodeError as e:
        raise cb.BuildError(f"{path} is not valid TOML: {e}") from e
    keys = set(raw)
    if keys != set(FIELDS):
        unknown = ", ".join(sorted(keys - set(FIELDS))) or "none"
        missing = ", ".join(sorted(set(FIELDS) - keys)) or "none"
        raise cb.BuildError(
            f"{path} must hold exactly {', '.join(FIELDS)} "
            f"(missing: {missing}; unknown: {unknown})"
        )
    for key, pattern in FIELDS.items():
        value = raw[key]
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise cb.BuildError(f"{path}: {key} = {value!r} is not {pattern.pattern}")
    return raw


def pull(image: str, run: cb.Runner = subprocess.run) -> None:
    """Pull ``image`` as Linux x86-64; refuse when Docker or the pull fails."""
    try:
        status = run(["docker", "pull", "--platform", cb.PLATFORM, image]).returncode
    except FileNotFoundError as e:
        raise cb.BuildError("Docker is not installed") from e
    if status != 0:
        raise cb.BuildError(f"cannot pull {image} (exit {status})")


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(args: argparse.Namespace, run: cb.Runner = subprocess.run) -> str:
    """Build the file's release; return the artifact's (matching) sha256."""
    release = read_release(args.release)
    pull(release["image"], run)
    cb.build(
        argparse.Namespace(
            commit=release["commit"],
            image=release["image"],
            repo=args.repo,
            main_ref=args.main_ref,
            out=args.out,
            export_dir=args.export_dir,
        ),
        run,
    )
    got = sha256_of(args.out / cb.ARTIFACT)
    if got != release["sha256"]:
        raise cb.BuildError(
            f"built sha256 {got} is not the release file's {release['sha256']}; "
            f"the artifact stays in {args.out} for the comparison"
        )
    return got


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--release", type=Path, default=RELEASE_FILE)
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="build the release and check its hash")
    b.add_argument("--repo", type=Path, default=Path.cwd())
    b.add_argument("--main-ref", default="origin/main")
    b.add_argument("--out", type=Path, default=Path("target/deploy"))
    b.add_argument("--export-dir", type=Path, default=cb.EXPORT_DIR)
    f = sub.add_parser("field", help="print one checked value")
    f.add_argument("key", choices=sorted(FIELDS))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "field":
            print(read_release(args.release)[args.key])
            return 0
        got = build(args)
    except cb.BuildError as e:
        print(f"release-build: {e}", file=sys.stderr)
        return 1
    print(f"release-build: {got} matches {args.release}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
