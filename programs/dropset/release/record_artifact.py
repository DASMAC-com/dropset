#!/usr/bin/env python3
"""Check a built program ELF and record its provenance beside it.

Run inside the build image by the release Makefile (``make program-mainnet``)
on the artifact it has just built:

1. Asserts the ELF is sBPF v3 by reading ``e_flags`` straight from the
   header (the 4-byte field at offset ``0x30`` that ``llvm-readelf -h``
   prints as ``Flags``; ``docs/program-build.md`` → "Reading an ELF"),
   so no platform-tools binary has to be on ``PATH``. A wrong-arch build
   fails here instead of at deploy.
2. Writes ``<artifact>.sha256`` in ``sha256sum`` format, so
   ``sha256sum -c`` (or ``shasum -a 256 -c``) re-checks it.
3. Writes ``<artifact>.provenance.json``: the hash, the ``e_flags`` value,
   the byte size, the commit that was exported and built (handed in: the
   export carries no ``.git``), the build image's id, the tool versions
   as the image reports them, and the lockfile's sha256.

It never carries an *expected* hash: it records what was built, so an
upgrade changes nothing here. Tying the on-chain bytes to the recorded
hash is the deploy ceremony's dump-and-compare.
"""

import argparse
import hashlib
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
E_FLAGS_OFF = 0x30
SBPF_V3 = 0x3

# Where cargo-build-sbf keeps each platform-tools release:
# `<cache>/<version>/platform-tools`. The image holds exactly one.
SOLANA_CACHE = Path.home() / ".cache" / "solana"


class ArtifactError(Exception):
    """The artifact is not an sBPF v3 ELF, or a tool cannot be identified."""


def read_e_flags(header: bytes) -> int:
    """Return ``e_flags`` from a 64-bit little-endian ELF header."""
    if len(header) < E_FLAGS_OFF + 4:
        raise ArtifactError("file is shorter than an ELF64 header")
    if header[:4] != ELF_MAGIC:
        raise ArtifactError("not an ELF file (bad magic)")
    if header[4] != ELFCLASS64 or header[5] != ELFDATA2LSB:
        raise ArtifactError("not a 64-bit little-endian ELF")
    return int.from_bytes(header[E_FLAGS_OFF : E_FLAGS_OFF + 4], "little")


def run_version(cmd: list[str]) -> str:
    """The first line ``cmd`` prints, the form every tool's ``--version`` has."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise ArtifactError(f"cannot run {cmd[0]}: {e}") from e
    lines = out.strip().splitlines()
    if not lines:
        raise ArtifactError(f"{cmd[0]} printed no version")
    return lines[0].strip()


def platform_tools_dir(cache: Path = SOLANA_CACHE) -> Path:
    """The one installed platform-tools release; refuse none or several."""
    found = sorted(p for p in cache.glob("*/platform-tools") if p.is_dir())
    if len(found) != 1:
        names = ", ".join(p.parent.name for p in found) or "none"
        raise ArtifactError(
            f"expected exactly one platform-tools release under {cache}, found {names}"
        )
    return found[0]


def toolchain(
    cache: Path = SOLANA_CACHE,
    version: Callable[[list[str]], str] = run_version,
) -> dict:
    """The tool versions the build ran with, as this machine reports them."""
    tools = platform_tools_dir(cache)
    return {
        "anchor_cli": version(["anchor", "--version"]),
        "cargo_build_sbf": version(["cargo-build-sbf", "--version"]),
        "platform_tools": tools.parent.name,
        # The host compiler (build scripts, proc macros), as rust-toolchain.toml
        # in the working directory resolves it.
        "rustc": version(["rustc", "--version"]),
        "sbf_rustc": version([str(tools / "rust" / "bin" / "rustc"), "--version"]),
    }


def record_paths(artifact: Path) -> tuple[Path, Path]:
    """The ``.sha256`` and provenance files beside ``artifact``."""
    return (
        artifact.with_name(artifact.name + ".sha256"),
        artifact.with_name(artifact.name + ".provenance.json"),
    )


def clear_records(artifact: Path) -> None:
    """Remove a previous run's records, so no stale hash outlives a failure."""
    for path in record_paths(artifact):
        path.unlink(missing_ok=True)


def record(artifact: Path, provenance: dict) -> dict:
    """Check ``artifact`` and write its ``.sha256`` and provenance files.

    ``provenance`` (commit, image, tools, lockfile) is merged in after the
    artifact's own fields. A previous run's files are removed first, so a
    failed check never leaves an earlier build's hash beside a newer artifact.
    """
    sha_path, prov_path = record_paths(artifact)
    clear_records(artifact)
    data = artifact.read_bytes()
    e_flags = read_e_flags(data[:64])
    if e_flags != SBPF_V3:
        raise ArtifactError(f"e_flags is {e_flags:#x}, expected {SBPF_V3:#x} (sBPF v3)")
    digest = hashlib.sha256(data).hexdigest()
    manifest = {
        "artifact": artifact.name,
        "sha256": digest,
        "e_flags": f"{e_flags:#x}",
        "bytes": len(data),
        **provenance,
    }
    sha_path.write_text(f"{digest}  {artifact.name}\n")
    prov_path.write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--commit", required=True, help="the exported commit")
    parser.add_argument(
        "--image", required=True, help="the build image's local id (sha256:…)"
    )
    parser.add_argument("--lockfile", required=True, type=Path)
    args = parser.parse_args(argv)
    clear_records(args.artifact)
    for name in ("commit", "image"):
        if not getattr(args, name):
            print(f"record-artifact: --{name} is empty", file=sys.stderr)
            return 2
    try:
        provenance = {
            "commit": args.commit,
            "image": args.image,
            "lockfile_sha256": hashlib.sha256(args.lockfile.read_bytes()).hexdigest(),
            "tools": toolchain(),
        }
        manifest = record(args.artifact, provenance)
    except (OSError, ArtifactError) as e:
        print(f"record-artifact: {args.artifact}: {e}", file=sys.stderr)
        return 1
    print(json.dumps(manifest))
    return 0


if __name__ == "__main__":
    sys.exit(main())
