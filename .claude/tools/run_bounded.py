#!/usr/bin/env python3
"""Run a command under a time bound, its standard streams passed straight through.

The launcher's 1Password reads go through this (``_dropset_op_read`` in
``.claude/shell/init.zsh``). 1Password asks for an approval per terminal
session, and a dispatched tab nobody is watching used to wait on that prompt
forever. Bounded, the read returns ``124`` instead, and the launcher refuses in
the tab, naming the secret.

The child inherits this process's stdin, stdout and stderr: nothing is
captured, so a secret the command prints goes from the child to the caller's
``$(…)`` without ever entering this process. The child also stays in this
process's session and process group, so it keeps the terminal 1Password
authorizes; a new session would detach it from that terminal.

Exit status: the child's own; ``124`` on the bound; ``128 + N`` for a child
killed by signal N; ``127`` when the command cannot be started (reported by
the exception's class alone); ``2`` on a usage error. A Ctrl-C (SIGINT to this
process) kills the child and then this process by SIGINT, not a plain exit.

Usage: ``run_bounded.py --timeout SECONDS -- COMMAND [ARG ...]``
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys

#: GNU ``timeout``'s status for a command that ran out of time.
TIMED_OUT = 124
#: The shell's status for a command that could not be started.
NOT_STARTED = 127


def _seconds(raw: str) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of seconds: {raw!r}")
    if not value > 0:
        raise argparse.ArgumentTypeError(f"must be positive: {raw!r}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run COMMAND, stopping it after --timeout seconds."
    )
    parser.add_argument("--timeout", type=_seconds, required=True)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("no command to run")
    try:
        # `run` kills the child on the bound (and on any exception, Ctrl-C
        # included) before raising, and waits for it.
        status = subprocess.run(command, timeout=args.timeout, check=False).returncode
    except subprocess.TimeoutExpired:
        return TIMED_OUT
    except KeyboardInterrupt:
        # Die BY the signal, as the bare command would have: a shell treats
        # a foreground child killed by SIGINT as the operator's interrupt and
        # abandons the launch, while a plain exit 130 would read as a failed
        # read and walk on to the next prompt.
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGINT)
        return 130
    except OSError as exc:
        print(
            f"run_bounded: cannot start {command[0]}: {type(exc).__name__}",
            file=sys.stderr,
        )
        return NOT_STARTED
    return 128 - status if status < 0 else status


if __name__ == "__main__":
    sys.exit(main())
