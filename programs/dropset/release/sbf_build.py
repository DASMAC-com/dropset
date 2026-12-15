"""Run a program build and fail it when the log reports a stack overflow.

Under sBPF v3, an oversized stack frame is not a rustc diagnostic: the
toolchain prints one ``Error: Function … overflows the maximum allowed frame
space …`` line per offending function and the build still exits 0, leaving
an artifact whose overflowing frame is undefined behavior at run time
(``docs/program-build.md`` → "Stack frames"). Every program build target runs
through this wrapper so that line fails the build:

    python3 programs/dropset/release/sbf_build.py -- anchor build ...

The build's stdout and stderr are streamed through unchanged, merged into
stdout. The exit status is the build's own when it failed; otherwise 1 when
any stack-overflow line was seen, else 0.

The build runs without ``__CARGO_DEFAULT_LIB_METADATA``, which the dropset
shell's cargo pool exported until 2026-12-12. A session started in a tab
opened before then still carries it, as does one that sets it by hand. The
SBF build runs on the platform tools' own cargo, not the pinned toolchain,
and cargo mixes the value into every unit's hash, so it still changes the
program's bytes (re-measured on a ``make program`` on 2026-12-14). Dropping
it keeps the artifact what a build outside the pool produces. The strip goes
once no tab predates the export's removal, after the same two builds show
equal hashes (``docs/conventions/fleet-and-cargo-pool.md`` → "The cargo
pool").
"""

import os
import re
import subprocess
import sys
from collections.abc import Iterable

# The line cargo-build-sbf 4.6.0 prints at platform-tools v1.57, captured
# from a scratch build with an 8 KiB local array:
#   Error: Function <mangled> overflows the maximum allowed frame space by
#   accessing an offset 4160 bytes greater than the maximum of 4096. ...
STACK_OVERFLOW_RE = re.compile(
    r"^Error: Function (\S+) overflows the maximum allowed frame space"
)

# Terminal color escapes (SGR), stripped before matching so a colored
# rendering of the line cannot slip past the `^Error:` anchor.
SGR_RE = re.compile(r"\x1b\[[0-9;]*m")


def overflowing_functions(lines: Iterable[str]) -> list[str]:
    """The function symbols named by stack-overflow lines, in log order."""
    found = []
    for line in lines:
        match = STACK_OVERFLOW_RE.match(SGR_RE.sub("", line).strip())
        if match:
            found.append(match.group(1))
    return found


#: The cargo pool's hash switch, kept out of the program build (module doc).
POOL_HASH_SWITCH = "__CARGO_DEFAULT_LIB_METADATA"


def build_env(environ=None) -> dict[str, str]:
    """``environ`` (default: this process's) less the pool's hash switch."""
    environ = os.environ if environ is None else environ
    return {k: v for k, v in environ.items() if k != POOL_HASH_SWITCH}


def run(cmd: list[str]) -> int:
    """Run ``cmd``, echo its output, and return the wrapper's exit status."""
    seen = []
    with subprocess.Popen(
        cmd,
        env=build_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            seen.append(line)
        status = proc.wait()
    if status != 0:
        return status
    overflows = overflowing_functions(seen)
    if overflows:
        print(
            f"sbf_build: {len(overflows)} stack frame(s) overflow the 4 KiB "
            "limit; the build exited 0 but its artifact is unsound:",
            file=sys.stderr,
        )
        for name in overflows:
            print(f"  {name}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] != "--":
        print("usage: sbf_build.py -- CMD ARGS...", file=sys.stderr)
        return 2
    return run(argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
