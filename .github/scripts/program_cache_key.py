#!/usr/bin/env python3
"""The program artifact cache key, and the tool-version drift check.

The three test jobs in `.github/workflows/test.yml` restore the built program
(`target/deploy/*.so`) from the Actions cache under the key this script prints, so the
key must move whenever the program's bytes can and stay put otherwise (docs/ci/toolchain-and-caches.md, "3.
What the caches are expected to do"). A key too narrow restores a stale binary and the
tests pass against it: when unsure whether a file can change the binary, it is an input.

`key <variant>` prints `sbf-<variant>-<os>-<solana>-<anchor>-<sbf>-<tools>-
<digest>`. The digest covers every file in `FILE_INPUTS` (plus the
variant's extra inputs) and the program's dependency closure out of `Cargo.lock`: each
package reachable from the program packages, as name, version, source and checksum (a
git dependency's commit is in its source), read with `tomllib` (no cargo call, no
network). The closure over-counts, since `Cargo.lock` does not split dev-dependencies
out; that only costs a miss. The root Makefile (save the `default` variant's
`VARIANT_MAKE_RULES`, since that entry also holds the generated IDL), the program's
tests, the wrapper's test and the rest of `Cargo.lock` are deliberately not inputs. `--github-output` also appends
`key=<key>` to `$GITHUB_OUTPUT`.

`check-versions` fails when the workflow's tool versions drift from the
root Makefile: `ANCHOR_VERSION` must equal `ANCHOR_CLI_VERSION`,
`PLATFORM_TOOLS_VERSION` the Makefile's variable of the same name, and
`SBF_VERSION` / `SOLANA_VERSION` must satisfy `check-sbf` / `check-solana`'s
floors. The unit tests run it against the real tree, which puts the check in
the lint workflow's tools tests.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
import tomllib
from pathlib import Path

VARIANTS = ("default", "no-teardown", "parity")

# Single files and directory trees (a trailing `/`) whose bytes can change
# the program. A listed file that is absent hashes as absent, so adding or
# deleting one (the program's build script, say) moves the key too.
FILE_INPUTS = (
    "programs/dropset/src/",
    "programs/dropset/Cargo.toml",
    "programs/dropset/build.rs",
    "sdk/math-core/src/",
    "sdk/math-core/Cargo.toml",
    "Cargo.toml",
    "Anchor.toml",
    "rust-toolchain.toml",
    # `make program` runs `anchor keys sync`, which rewrites the localnet
    # `declare_id!` from this keypair before the build.
    "keys/AAAA.json",
    "programs/dropset/release/sbf_build.py",
    "programs/dropset/program.mk",
    ".github/scripts/program_cache_key.py",
)

VARIANT_FILE_INPUTS = {"default": ("programs/cpi-caller/",)}

# Root Makefile rules whose text is an input, while the rest of that file is
# not. The `default` entry also stores the IDL `make idl` generates, so the
# rule that generates it keys that entry.
VARIANT_MAKE_RULES = {"default": ("idl",)}

# The lockfile packages the closure walk starts from.
CLOSURE_ROOTS = ("dropset", "dropset-math-core")
VARIANT_CLOSURE_ROOTS = {"default": ("dropset-cpi-caller",)}

# The workflow environment the key's literal components come from, in key
# order after the runner OS.
VERSION_ENV = (
    "SOLANA_VERSION",
    "ANCHOR_VERSION",
    "SBF_VERSION",
    "PLATFORM_TOOLS_VERSION",
)

WORKFLOW = ".github/workflows/test.yml"
MAKEFILE = "Makefile"


class CacheKeyError(Exception):
    """A key or check input is missing or malformed."""


def iter_input_files(root: Path, entries: tuple[str, ...]):
    """Yield `(relative path, absolute path or None)` in sorted order."""
    found: dict[str, Path | None] = {}
    for entry in entries:
        if entry.endswith("/"):
            base = root / entry
            if not base.is_dir():
                found[entry] = None
                continue
            for path in base.rglob("*"):
                if path.is_file():
                    found[path.relative_to(root).as_posix()] = path
        else:
            path = root / entry
            found[entry] = path if path.is_file() else None
    for rel in sorted(found):
        yield rel, found[rel]


def lock_closure(lock_text: str, roots: tuple[str, ...]) -> list[str]:
    """The sorted `name version source checksum` lines reachable from
    `roots`. The source carries a git dependency's `#<commit>`, which is its
    only identity (git packages have no checksum), so moving a branch-tracked
    git dependency to a new commit moves the key."""
    packages = tomllib.loads(lock_text).get("package", [])
    by_name: dict[str, list[dict]] = {}
    for pkg in packages:
        by_name.setdefault(pkg["name"], []).append(pkg)

    def resolve(spec: str) -> dict:
        # `name`, `name version` or `name version (source)`.
        name, _, rest = spec.partition(" ")
        version, _, source = rest.partition(" ")
        candidates = by_name.get(name, [])
        if version:
            candidates = [p for p in candidates if p["version"] == version]
        if source:
            # Cargo writes the reference without a git source's `#<commit>`,
            # which the package's own `source` keeps.
            want = source.removeprefix("(").removesuffix(")")
            candidates = [
                p for p in candidates if p.get("source", "").partition("#")[0] == want
            ]
        if len(candidates) != 1:
            raise CacheKeyError(f"Cargo.lock: cannot resolve dependency {spec!r}")
        return candidates[0]

    # A path package has neither source nor checksum, so its line is name and
    # version only: its content must be a file input. Today the closure's
    # path packages are the roots (hashed above) and the dev-only
    # `dropset-sdk`, which cannot reach the .so; a new non-dev path
    # dependency of a root needs its tree added to FILE_INPUTS.
    seen: set[str] = set()
    stack = [resolve(name) for name in roots]
    while stack:
        pkg = stack.pop()
        line = " ".join(
            (
                pkg["name"],
                pkg["version"],
                pkg.get("source", "-"),
                pkg.get("checksum", "-"),
            )
        )
        if line in seen:
            continue
        seen.add(line)
        stack.extend(resolve(dep) for dep in pkg.get("dependencies", []))
    return sorted(seen)


def make_rule(makefile: str, target: str) -> str:
    """The `target:` rule line and its tab-indented recipe, plus every
    assignment (`?=`, `:=`, `::=`, `=`) of a variable the rule expands."""
    match = re.search(rf"^{re.escape(target)}:.*\n(?:\t.*\n?)*", makefile, re.MULTILINE)
    if not match:
        raise CacheKeyError(f"{MAKEFILE}: no {target} rule")
    rule = match.group(0)
    defaults = [
        m.group(0)
        for name in sorted(set(re.findall(r"\$\((\w+)\)", rule)))
        if (m := re.search(rf"^{name}\s*(?:\?|::?)?=.*$", makefile, re.MULTILINE))
    ]
    return "\n".join(defaults + [rule])


def digest(root: Path, variant: str) -> str:
    """The hex digest over the variant's file inputs, Makefile rules and lock
    closure."""
    h = hashlib.sha256()
    entries = FILE_INPUTS + VARIANT_FILE_INPUTS.get(variant, ())
    for rel, path in iter_input_files(root, entries):
        content = path.read_bytes() if path else b"<absent>"
        h.update(f"file {rel}\0".encode())
        h.update(hashlib.sha256(content).hexdigest().encode() + b"\n")
    rules = VARIANT_MAKE_RULES.get(variant, ())
    if rules:
        makefile = (root / MAKEFILE).read_text(encoding="utf-8")
        for target in rules:
            rule = make_rule(makefile, target).encode()
            h.update(f"rule {target}\0".encode())
            h.update(hashlib.sha256(rule).hexdigest().encode() + b"\n")
    lock = (root / "Cargo.lock").read_text(encoding="utf-8")
    roots = CLOSURE_ROOTS + VARIANT_CLOSURE_ROOTS.get(variant, ())
    for line in lock_closure(lock, roots):
        h.update(f"lock {line}\n".encode())
    return h.hexdigest()


def cache_key(root: Path, variant: str, env: dict[str, str]) -> str:
    """The full cache key for `variant`, its literals read from `env`."""
    if variant not in VARIANTS:
        raise CacheKeyError(f"unknown variant {variant!r}")
    names = ("RUNNER_OS",) + VERSION_ENV
    missing = [name for name in names if not env.get(name)]
    if missing:
        raise CacheKeyError(f"environment lacks {', '.join(missing)}")
    # The key goes to $GITHUB_OUTPUT and a quoted shell line, and
    # actions/cache refuses a comma: keep every literal to a safe charset.
    # `-` is the key's separator, so a pre-release pin (`1.0.0-rc.1`) is
    # refused too, loudly, rather than blurring the key's fields.
    unsafe = [n for n in names if not re.fullmatch(r"[A-Za-z0-9._]+", env[n])]
    if unsafe:
        raise CacheKeyError(f"unsafe characters in {', '.join(unsafe)}")
    literals = "-".join(env[name] for name in names)
    return f"sbf-{variant}-{literals}-{digest(root, variant)}"


def make_value(makefile: str, name: str) -> str:
    """A `NAME := value` assignment, backslash continuations joined."""
    joined = re.sub(r"\\\n\s*", " ", makefile)
    match = re.search(rf"^{name} := (.*)$", joined, re.MULTILINE)
    if not match:
        raise CacheKeyError(f"{MAKEFILE}: no {name} assignment")
    return match.group(1).strip()


def workflow_env(workflow: str, name: str) -> str:
    """A top-level `env:` value of the workflow (single-quoted)."""
    match = re.search(rf"^  {name}: '([^']*)'$", workflow, re.MULTILINE)
    if not match:
        raise CacheKeyError(f"{WORKFLOW}: no env {name}")
    return match.group(1)


def check_versions(root: Path) -> list[str]:
    """Every drift between the workflow's versions and the Makefile."""
    workflow = (root / WORKFLOW).read_text(encoding="utf-8")
    makefile = (root / MAKEFILE).read_text(encoding="utf-8")
    anchor = workflow_env(workflow, "ANCHOR_VERSION")
    sbf = workflow_env(workflow, "SBF_VERSION")
    solana = workflow_env(workflow, "SOLANA_VERSION")
    tools = workflow_env(workflow, "PLATFORM_TOOLS_VERSION")
    problems = []
    pin = make_value(makefile, "ANCHOR_CLI_VERSION")
    if anchor != pin:
        problems.append(f"ANCHOR_VERSION {anchor} != Makefile ANCHOR_CLI_VERSION {pin}")
    sbf_re = make_value(makefile, "SBF_MIN_VERSION_RE")
    if not re.search(sbf_re, f"cargo-build-sbf {sbf}"):
        problems.append(f"SBF_VERSION {sbf} is below the check-sbf floor")
    solana_re = make_value(makefile, "SOLANA_MIN_VERSION_RE")
    if not re.search(solana_re, f"solana-cli {solana.removeprefix('v')}"):
        problems.append(f"SOLANA_VERSION {solana} is below the check-solana floor")
    tools_pin = make_value(makefile, "PLATFORM_TOOLS_VERSION")
    if tools != tools_pin:
        problems.append(f"PLATFORM_TOOLS_VERSION {tools} != Makefile's {tools_pin}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    key = sub.add_parser("key", help="print the cache key for a variant")
    key.add_argument("variant", choices=VARIANTS)
    key.add_argument(
        "--github-output",
        action="store_true",
        help="also append key=<key> to $GITHUB_OUTPUT",
    )
    key.add_argument("--root", type=Path, default=Path("."))
    check = sub.add_parser("check-versions", help="fail on tool drift")
    check.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args(argv)
    try:
        if args.cmd == "key":
            value = cache_key(args.root, args.variant, dict(os.environ))
            print(value)
            if args.github_output:
                with open(os.environ["GITHUB_OUTPUT"], "a") as out:
                    out.write(f"key={value}\n")
            return 0
        problems = check_versions(args.root)
    except CacheKeyError as exc:
        print(f"program_cache_key: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(f"drift: {problem}", file=sys.stderr)
    if not problems:
        print("tool versions agree with the Makefile")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
