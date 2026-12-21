#!/usr/bin/env python3
# cspell:word getgid
# cspell:word getuid
"""Build the mainnet program from one named commit inside the build image.

``make program-mainnet`` runs this on the host, through ``release_build.py``,
which takes the commit and the image from the release file:

1. **Refuses a commit** that is not in the local repository or not on main's
   history (``--main-ref``, ``origin/main`` by default).
2. **Refuses without Docker or the image**, saying which; there is no native
   fallback. The image is run by its id, and that id is what gets recorded.
3. **Exports the commit** with ``git archive`` into a fresh directory at one
   fixed host path. If that path is already there (a crashed run, a
   concurrent one) it refuses and names it: it never deletes a directory this
   run did not create. The working tree is never read, so a dirty tree
   neither enters the build nor blocks it.
4. **Runs the image** as Linux x86-64 with the export mounted at ``/build``.
   No ``--env`` flag is passed, and the command inside is ``env -i`` with the
   fixed ``CONTAINER_ENV``, so no variable of the calling shell (nor the
   image's own) reaches the build. No credential is mounted. Inside, the
   release Makefile builds and records the artifact.
5. **Copies out** the artifact and its two records to ``target/deploy/`` and
   deletes the export.

``docs/program-build.md`` → "The mainnet artifact" is the reader's account.
"""

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

PLATFORM = "linux/amd64"
MOUNT = "/build"
EXPORT_DIR = Path(tempfile.gettempdir()) / "dropset-mainnet-export"
RELEASE_MAKEFILE = "programs/dropset/release/Makefile"
ARTIFACT = "dropset_mainnet.so"
OUTPUTS = (ARTIFACT, f"{ARTIFACT}.sha256", f"{ARTIFACT}.provenance.json")

# The whole environment of the in-container build: the rust base image's
# paths and nothing else. Fixed here, so the build's environment is the same
# on every machine whatever the caller's shell holds.
CONTAINER_ENV = {
    "CARGO_HOME": "/usr/local/cargo",
    "HOME": "/root",
    "PATH": "/usr/local/cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "RUSTUP_HOME": "/usr/local/rustup",
    # The exported commit's rust-toolchain.toml governs in /build; a channel
    # the image lacks must refuse, never download unchecked mid-build.
    "RUSTUP_AUTO_INSTALL": "0",
}

# Run inside the container by `sh -c`: the build, then hand the export back
# to the host user (a Linux host cannot otherwise delete root-owned output),
# keeping the build's exit status.
IN_CONTAINER = (
    f'make -f {RELEASE_MAKEFILE} mainnet COMMIT="$1" IMAGE="$2"; s=$?; '
    f'chown -R "$3" {MOUNT} 2>/dev/null || true; exit $s'
)

Runner = Callable[..., subprocess.CompletedProcess]


class BuildError(Exception):
    """A refusal: the build did not start, or did not finish."""


def resolve_commit(
    repo: Path, commit: str, main_ref: str, run: Runner = subprocess.run
) -> str:
    """The full sha of ``commit``; refuse one not local or not on ``main_ref``."""
    if not commit:
        raise BuildError("no commit named (the release file's `commit`)")
    if commit.startswith("-"):
        raise BuildError(f"{commit!r} is an option, not a commit")
    found = run(
        ["git", "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if found.returncode != 0:
        raise BuildError(
            f"commit {commit} is not in the local repository (fetch it first)"
        )
    sha = found.stdout.strip()
    on_main = run(
        ["git", "merge-base", "--is-ancestor", sha, main_ref],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    if on_main.returncode == 1:
        raise BuildError(f"commit {sha} is not on {main_ref}'s history")
    if on_main.returncode != 0:
        raise BuildError(
            f"cannot check {sha} against {main_ref}: {on_main.stderr.strip()}"
        )
    return sha


def image_id(image: str, run: Runner = subprocess.run) -> str:
    """The local id of ``image``; refuse when Docker or the image is missing."""
    try:
        found = run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as e:
        raise BuildError(
            "Docker is not installed; the publication build runs only in the image"
        ) from e
    if found.returncode != 0:
        raise BuildError(
            f"image {image} is not available ({found.stderr.strip()}); "
            "pull it (a release's `image`), or build one with `make program-image`. "
            "There is no native fallback"
        )
    return found.stdout.strip()


def claim(dest: Path) -> None:
    """Create ``dest`` fresh; refuse, touching nothing, when it is there."""
    occupied = BuildError(
        f"{dest} already exists; remove it by hand if no build is running"
    )
    if dest.exists() or dest.is_symlink():
        raise occupied
    try:
        dest.mkdir(parents=False)
    except FileExistsError as e:
        # Lost a race with another run between the check and the create.
        raise occupied from e


# `git archive` applies the host's line-ending conversion; these pin it to the
# committed bytes, so the export depends on the commit alone.
GIT_ARCHIVE = [
    "git",
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.eol=lf",
    "-c",
    "core.attributesFile=/dev/null",
    "archive",
]


def export(repo: Path, sha: str, dest: Path) -> None:
    """``git archive`` ``sha`` into the empty directory ``dest``."""
    with subprocess.Popen(
        [*GIT_ARCHIVE, "--format=tar", sha], cwd=repo, stdout=subprocess.PIPE
    ) as proc:
        assert proc.stdout is not None
        try:
            with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                tar.extractall(dest, filter="data")
        except tarfile.TarError as e:
            proc.kill()
            raise BuildError(f"git archive {sha} gave no usable archive: {e}") from e
    if proc.returncode != 0:
        raise BuildError(f"git archive {sha} failed (exit {proc.returncode})")


def docker_argv(
    image: str, export_dir: Path, sha: str, owner: str, name: str
) -> list[str]:
    """The ``docker run`` command: no env flag, and ``env -i`` inside."""
    env = [f"{key}={value}" for key, value in sorted(CONTAINER_ENV.items())]
    return [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--platform",
        PLATFORM,
        "--volume",
        f"{export_dir}:{MOUNT}",
        "--workdir",
        MOUNT,
        image,
        "env",
        "-i",
        *env,
        "sh",
        "-c",
        IN_CONTAINER,
        "sh",
        sha,
        image,
        owner,
    ]


def copy_out(export_dir: Path, out_dir: Path) -> None:
    """Copy the artifact and its records from the export to ``out_dir``."""
    deploy = export_dir / "target" / "deploy"
    # A symlink is refused, not followed: code run in the container could
    # otherwise point an output at a host file and have it copied out.
    links = [name for name in OUTPUTS if (deploy / name).is_symlink()]
    if links:
        raise BuildError(f"the build left {', '.join(links)} as a symlink")
    missing = [name for name in OUTPUTS if not (deploy / name).is_file()]
    if missing:
        raise BuildError(f"the build left no {', '.join(missing)} in {deploy}")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        for name in OUTPUTS:
            shutil.copyfile(deploy / name, out_dir / name, follow_symlinks=False)
    except OSError as e:
        raise BuildError(f"cannot copy the outputs to {out_dir}: {e}") from e


def build(args: argparse.Namespace, run: Runner = subprocess.run) -> None:
    repo = args.repo.resolve()
    # Absolute (docker reads a relative --volume source as a volume name) but
    # not resolved, so a symlink at the path is still claim()'s to refuse.
    export_dir = Path(os.path.abspath(args.export_dir))
    sha = resolve_commit(repo, args.commit, args.main_ref, run)
    image = image_id(args.image, run)
    owner = f"{os.getuid()}:{os.getgid()}"
    name = f"dropset-mainnet-build-{os.getpid()}"
    claim(export_dir)
    # From here the directory is this run's, so it is this run's to delete.
    try:
        export(repo, sha, export_dir)
        print(f"container-build: {sha} in {image} ({PLATFORM})", file=sys.stderr)
        start = time.monotonic()
        status = run(docker_argv(image, export_dir, sha, owner, name)).returncode
        print(
            f"container-build: build took {time.monotonic() - start:.0f}s",
            file=sys.stderr,
        )
        if status != 0:
            raise BuildError(f"the build in the image failed (exit {status})")
        copy_out(export_dir, args.out)
    finally:
        # An interrupted docker CLI can leave its container running and
        # writing into the export; stop it before deleting (a no-op when
        # `--rm` already removed it).
        run(["docker", "rm", "--force", name], capture_output=True)
        shutil.rmtree(export_dir, ignore_errors=True)
        if export_dir.exists():
            print(
                f"container-build: WARNING: could not delete {export_dir}; "
                "remove it by hand before the next run",
                file=sys.stderr,
            )


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--commit", required=True, help="the commit to build")
    parser.add_argument("--image", required=True, help="the build image (tag or id)")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--main-ref", default="origin/main")
    parser.add_argument("--out", type=Path, default=Path("target/deploy"))
    parser.add_argument("--export-dir", type=Path, default=EXPORT_DIR)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        build(args)
    except BuildError as e:
        print(f"container-build: {e}", file=sys.stderr)
        return 1
    for name in OUTPUTS:
        print(args.out / name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
