#!/usr/bin/env python3
# cspell:word getuid
# cspell:word NONBLOCK
# cspell:word ENXIO
# cspell:word ENOENT
"""Hand a dispatched tab the session secrets its dispatcher already holds.

1Password authorizes one terminal session (tty) at a time for ten idle
minutes, so every tab a dispatcher opens used to raise its own approval
prompt, and an unattended launch hung on it. The dispatcher's own process
already holds the secrets its launch read, so it hands them to each tab it
opens, and the operator approves 1Password once per development session.

**The giver** is `session_dispatch.py` and `fleet_resume.py`, through
`Handoff`. Before it types a verb, it makes one named pipe per launch key
(`<state-dir>/handoff/<key>.fifo`, the key being the kick-off file's: the issue
number, or a daily verb's name), in a directory only the user can enter. A
writer thread waits for each pipe's reader, writes the payload once and removes
the pipe. Once the verbs are typed the wait is bounded (`WRITE_TIMEOUT_S`), and
a pipe nobody opened is removed then. Nothing is ever at rest: a value is in
the pipe only while a reader is draining it.

**The taker** is `_dropset_handoff_take` in `.claude/shell/init.zsh`, which each
launching verb calls first (and `_dropset_secrets` again, a no-op once taken). It
reads its launch's pipe, bounded, with tracing off, and exports what the
payload carries. Anything
still empty falls back to the bounded 1Password read. A typed verb finds no
pipe, so it reads 1Password itself: the hand-off is keyed on the launch, never
on the verb's name.

**The payload** is one ``NAME=value`` line per secret. ``NAMES`` is the fixed
list, and every name on it travels. Adding a name is a design change, not a
patch. The taker discards a payload whole if it is over ``MAX_BYTES`` or names
anything else.

**The Bedrock token travels whatever the substrate.** A Bedrock session holds
it as ``AWS_BEARER_TOKEN_BEDROCK``. A subscription session that carries it only
to pass it on holds it as ``HANDOVER`` instead, because an exported Bedrock
variable is what a Bedrock launch reads. The payload names it
``AWS_BEARER_TOKEN_BEDROCK`` either way, and the taker parks it under
``HANDOVER`` until a Bedrock launch promotes it.

**The off switch** is ``fleet.secrets_handoff = 0`` in the dev config, the
key the taker reads too: this side makes no pipe, the taker reads none, and
every launch reads 1Password itself. A dev config this side cannot read
counts as off, the safe side: a launch handed nothing reads 1Password.

**No value is ever shown.** A value moves only from this process's environment
to the pipe. It is never an argument, a typed line or a file's content. Every
message names a key or a secret, never a value or the payload, and an unexpected
exception is reported by its class alone.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
import time
from pathlib import Path

import dev_config

#: Every name a payload may carry. The taker's list in `.claude/shell/init.zsh`
#: (`_DROPSET_HANDOFF_NAMES`) must match it.
NAMES = ("DROPSET_LINEAR_API_KEY", "DROPSET_GITHUB_MCP_PAT", "AWS_BEARER_TOKEN_BEDROCK")

#: Where a subscription session holds the Bedrock token it carries only to pass
#: on (`_DROPSET_HANDOFF_BEDROCK` in the shell), so it cannot switch the substrate.
HANDOVER = "_DROPSET_HANDOFF_BEDROCK"

#: The Bedrock token's payload name, read from ``HANDOVER`` when it is unset.
BEDROCK = "AWS_BEARER_TOKEN_BEDROCK"

#: The largest payload the taker accepts (`_DROPSET_HANDOFF_MAX` in the shell).
MAX_BYTES = 16384

#: How long, once the verbs are typed, a pipe waits for its launcher.
WRITE_TIMEOUT_S = 8.0

#: How often the writer looks for a pipe's reader.
POLL_S = 0.05

#: The subdirectory of the session-substrate directory the pipes live in.
DIR_NAME = "handoff"


def handoff_dir(state_dir: Path) -> Path:
    """The user-only directory the pipes live in, beside the kick-off files."""
    return state_dir / DIR_NAME


def fifo_path(state_dir: Path, key: str) -> Path:
    """Where the launcher's `_dropset_handoff_take` looks for launch ``key``'s pipe."""
    return handoff_dir(state_dir) / f"{key}.fifo"


def _printable(value: str) -> bool:
    """Printable ASCII with no space — the shape every carried token has, and
    the one the taker accepts."""
    return bool(value) and all("!" <= ch <= "~" for ch in value)


def switched_off() -> bool:
    """True when the dev config turns the hand-off off, or cannot be read."""
    try:
        value = dev_config.get("fleet.secrets_handoff")
    except dev_config.DevConfigError:
        return True
    return dev_config.scalar_text(value).strip() == "0"


def payload(env=None) -> tuple[bytes, list[str]]:
    """The bytes to hand over and the names they carry, from ``env``
    (this process's environment when `None`). A name that is unset, empty or
    not a printable token is left out, and the launcher reads it from 1Password.
    The Bedrock token is read from ``HANDOVER`` when its own name is unset. With
    the off switch set (`switched_off`), nothing is handed over.
    """
    env = os.environ if env is None else env
    if switched_off():
        return b"", []
    values = {name: env.get(name, "") for name in NAMES}
    if not _printable(values[BEDROCK]):
        values[BEDROCK] = env.get(HANDOVER, "")
    names = [name for name in NAMES if _printable(values[name])]
    data = "".join(f"{name}={values[name]}\n" for name in names).encode("ascii")
    if len(data) > MAX_BYTES:
        return b"", []
    return data, names


def ensure_dir(path: Path) -> bool:
    """Make ``path`` a directory only this user can enter, or say it cannot be.

    It refuses a symlink and a directory another user owns, and tightens its own
    directory to 0700.
    """
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = os.lstat(path)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return False
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.chmod(path, 0o700)
        return True
    except OSError:
        return False


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


class Handoff:
    """One dispatch's pipes: `open` before the verbs are typed, `finish` after.

    ``keys`` are the launch keys of the tabs about to open, each at most once.
    ``env`` is the environment the secrets are read from. `open` and `finish`
    each return note lines that name keys and secrets, never a value.
    """

    def __init__(
        self,
        state_dir: Path,
        keys: list[str],
        env=None,
        timeout: float | None = None,
        poll: float | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.keys = list(dict.fromkeys(keys))
        # Read at call time, so a suite can shorten the module's bound.
        self.timeout = WRITE_TIMEOUT_S if timeout is None else timeout
        self.poll = POLL_S if poll is None else poll
        self._data, self.names = payload(env)
        self._pending: dict[str, Path] = {}
        self.taken: list[str] = []
        self.gone: list[str] = []
        self._deadline: float | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._failure: str | None = None

    def open(self) -> list[str]:
        """Make each key's pipe and start the writer. Nothing to hand over
        makes no pipe, so the tab reads 1Password itself."""
        if not self.keys or not self._data:
            return []
        directory = handoff_dir(self.state_dir)
        if not ensure_dir(directory):
            return [
                f"secrets hand-off off: {directory} is not a directory only "
                "this user can enter; each tab reads 1Password itself"
            ]
        notes = []
        for key in self.keys:
            path = fifo_path(self.state_dir, key)
            # A pipe left by a giver that died is replaced; its reader, if any,
            # has timed out and fallen back already.
            _unlink(path)
            try:
                os.mkfifo(path, 0o600)
            except OSError as exc:
                notes.append(
                    f"secrets hand-off for {key} not made "
                    f"({type(exc).__name__}); that tab reads 1Password itself"
                )
                continue
            self._pending[key] = path
        if self._pending:
            self._thread = threading.Thread(target=self._serve, daemon=True)
            self._thread.start()
        return notes

    def _expired(self) -> bool:
        with self._lock:
            return self._deadline is not None and time.monotonic() >= self._deadline

    def _serve(self) -> None:
        try:
            while self._pending and not self._expired():
                for key, path in list(self._pending.items()):
                    outcome = self._offer(path)
                    if outcome == "wait":
                        continue
                    del self._pending[key]
                    (self.taken if outcome == "taken" else self.gone).append(key)
                time.sleep(self.poll)
        except Exception as exc:  # reported by class alone, never its message
            self._failure = type(exc).__name__

    def _offer(self, path: Path) -> str:
        """Write the payload once to ``path`` if its reader is there, then
        remove the pipe: ``"taken"``. ``"wait"`` means no reader yet, and
        ``"gone"`` that the pipe vanished (a launcher's timeout removed it, or
        a later giver caught between its unlink and its `mkfifo`), which drops
        this key alone rather than ending the writer for every key still
        pending. A later giver's replacement at the same path is served like
        this one's own pipe; two givers for one key is rare under the
        admission lock, and the taker discards the doubled payload whole."""
        try:
            fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                return "wait"
            if exc.errno == errno.ENOENT:
                return "gone"
            raise
        try:
            os.set_blocking(fd, True)
            view = memoryview(self._data)
            while view:
                view = view[os.write(fd, view) :]
        except BrokenPipeError:
            pass
        finally:
            os.close(fd)
            _unlink(path)
        return "taken"

    def finish(self, abort: bool = False) -> list[str]:
        """Bound the wait from now, then remove every pipe nobody took.
        ``abort`` (the tabs never opened) stops the wait at once."""
        if self._thread is None:
            return []
        with self._lock:
            self._deadline = time.monotonic() + (0.0 if abort else self.timeout)
        self._thread.join(self.timeout + 5 * self.poll + 1.0)
        notes = []
        if self._failure:
            notes.append(
                f"secrets hand-off failed ({self._failure}); "
                "the remaining tabs read 1Password themselves"
            )
        names = ", ".join(self.names)
        for key in self.gone:
            notes.append(
                f"secrets hand-off for {key} ({names}) lost: its pipe vanished; "
                "that tab reads 1Password itself"
            )
        for key, path in list(self._pending.items()):
            _unlink(path)
            if not self._failure:
                notes.append(
                    f"secrets hand-off for {key} ({names}) not taken within "
                    f"{0 if abort else self.timeout:g}s; pipe removed, that tab "
                    "reads 1Password itself"
                )
        self._pending.clear()
        # In dispatch order, not the order the launchers happened to read.
        taken = [key for key in self.keys if key in self.taken]
        if taken:
            notes.append(
                f"secrets handed to {', '.join(taken)} ({', '.join(self.names)})"
            )
        return notes
