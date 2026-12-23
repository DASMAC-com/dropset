#!/usr/bin/env python3
# cspell:word ABSK
# cspell:word AKIA
# cspell:word NONBLOCK
# cspell:word RDONLY
"""The dev config reader: one untracked TOML file, typed by a manifest.

The development platform's runtime config is ``.claude/config/dev.toml`` in
the BASE checkout only, git-ignored. A worktree session reads the base's
copy, so an edit there is seen by every worktree at its next read. Keys are
lowercase and sectioned with no prefix (``fleet.total``). The committed
manifest holds one row per key; this reader uses each row's ``key``,
``kind``, ``default`` and ``pinned``, and ignores the rest (``verbs``,
``anchor``).

This module is the one parser, and it is purely mechanical: a tool or hook
imports it and calls :func:`get` / :func:`require` in-process, so nothing
reaches a session's context. Six subcommands serve what cannot import it:

``shell <key>...``
    zsh-quoted ``name=value`` lines a shell function reads into locals
    (``fleet.total`` -> ``fleet_total``). Nothing is exported. A value may
    hold a quoted newline, so the caller evaluates the output whole, never
    line by line. The callers that may name a ``[secrets]`` coordinate
    here are the launcher and the Makefile's 1Password account default
    (``secrets.onepassword_account_ref`` alone); nothing in this module
    can tell callers apart.
    The rate table's shell form is its model ids, one per line, no rates:
    the launcher warns on a model the table does not price.
``get <key>``
    One value, for a session that must type it into an MCP call. Only a
    knob, a toggle or a Linear id prints; a secret coordinate, a model id,
    the rate table and anything under ``[mainnet_key_guard]`` are refused.
``template``
    The committed ``dev.template.toml`` generated from the manifest, printed.
``check``
    The manifest against the code and the template (a lint hook).
``compare``
    The file against the manifest: each row's status, each key no row names,
    and which worktrees still read a retired or untracked key. ``template``,
    ``check`` and ``compare`` live in ``dev_config_check.py``, loaded only by
    them, so this reader stays small.
``drop <key>...``
    The only way an agent deletes a key from the file: a key no live row
    names, that no worktree still reads, with its comments, proved by a
    re-parse (``dev_config_drop.py``). Names only; never a value.

Secrets: ``[secrets]`` holds 1Password coordinates only, each key ending in
``_ref``. No subcommand writes a ``[secrets]`` or ``[mainnet_key_guard]``
value to standard output or standard error, ``shell`` excepted for the
former; an error names the key, never the value. A ``[secrets]`` value
shaped like a token is refused, so a pasted secret fails at the first read.

Resolution of the file, in order: ``DROPSET_DEV_CONFIG``, honoured only in a
test run and refused anywhere else; else the base checkout found from this
tool's own ``.git`` (a directory is the base; a worktree's pointer file is
followed to the common directory). No ``git`` subprocess runs. A reader
resolves the path once, so each later read costs one ``stat``.

A test run is the ``unittest`` process itself, or a process it started: the
run holds an exclusive lock on a run file for its whole life
(:func:`hold_test_run`, which the tools tests package and the shell suites
call) and names it in ``DROPSET_DEV_CONFIG_RUN``, and a process outside
``unittest`` — a tool run as a script, a zsh suite's shell — honours the
override only while that lock is held (:func:`run_vouched`).
An exported or inherited pair outlives no run, so a real session that
carries one is refused, as with the override alone. The private-key guard
honours neither, ever.

Toggles read and print as ``1`` / ``0``, the shape the shell already tests.
Every parse validates every key the manifest knows, so a malformed file, a
mistyped value or a pasted token fails every read, a key with a default
included: a broken file is never half used. A key the file sets but the
manifest does not know is ignored.
"""

from __future__ import annotations

import argparse
import copy
import fcntl
import json
import math
import os
import re
import shlex
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

ENV_OVERRIDE = "DROPSET_DEV_CONFIG"
#: The run file a live test run holds locked, vouching for its subprocesses.
RUN_ENV = "DROPSET_DEV_CONFIG_RUN"
#: Every run file's name starts with it; no other file vouches.
RUN_PREFIX = "dev-config-run-"

CONFIG_DIR = Path(".claude/config")
CONFIG_NAME = "dev.toml"
TEMPLATE_NAME = "dev.template.toml"
MANIFEST_NAME = "dev.manifest.json"

SECRETS = "secrets"
KEY_GUARD = "mainnet_key_guard"

# The kinds a manifest row may carry, and the TOML types each accepts.
KNOB, TOGGLE, LINEAR_ID = "knob", "toggle", "linear-id"
MODEL_ID, SECRET_REF = "model-id", "secret-ref"
RATE_TABLE, DENY_LIST = "rate-table", "deny-list"
KINDS = (KNOB, TOGGLE, LINEAR_ID, MODEL_ID, SECRET_REF, RATE_TABLE, DENY_LIST)

# The only kinds `get` prints: what a session may type into an MCP call.
PRINTABLE = (KNOB, TOGGLE, LINEAR_ID)

# A manifest key: lowercase sections and name, dot-separated, so the shell
# name (dots to underscores) is always a valid identifier.
KEY_SHAPE = re.compile(r"[a-z_][a-z0-9_]*(\.[a-z0-9_]+)+")

# A rate-table entry's four fields, dollars per million tokens, in the order
# the old packed line gives them (``session_metrics.RATE_FIELDS``).
RATE_FIELDS = ("input", "output", "cache_read", "cache_write_1h")

# Known credential prefixes: Linear, GitHub, 1Password service accounts,
# Anthropic, Bedrock API keys, AWS access keys.
TOKEN_PREFIXES = (
    "lin_api_",
    "lin_oauth_",
    "ghp_",
    "gho_",
    "ghr_",
    "ghs_",
    "ghu_",
    "github_pat_",
    "ops_",
    "sk-ant-",
    "ABSK",
    "AKIA",
    "ASIA",
)
# A long unbroken run in a token's alphabet (base64 included). A 1Password
# account names itself by a sign-in host, an email or a 26-character id, all
# clear of it.
LONG_UNBROKEN = re.compile(r"[A-Za-z0-9_+=/-]{32,}")
# Inside an `op://` path a segment is a token only when it carries a known
# prefix AND is token-length in the token alphabet: the shortest real one
# (an AWS access key id) is 20 characters, so `lin_api_key` stays a name.
OP_PATH = "op://"
OP_SEGMENT_TOKEN = re.compile(r"[A-Za-z0-9_+=-]{20,}")

BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


class DevConfigError(Exception):
    """A dev config read failed. The message never carries a value."""


def tool_root() -> Path:
    """The checkout this module lives in (``.claude/tools/`` is two down)."""
    return Path(__file__).resolve().parents[2]


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as err:
        raise DevConfigError(f"cannot read {path}: {type(err).__name__}") from None


def base_checkout(root: Path) -> Path:
    """The base checkout for ``root``, from its ``.git`` alone.

    A ``.git`` directory means ``root`` is the base. A ``.git`` file is a
    worktree's pointer (``gitdir: <path>``); its target names the common
    directory in a ``commondir`` file (relative to the target), and the base
    is the common directory's parent. A pointer that is not a linked
    worktree's (a submodule, a separate git directory) raises rather than
    naming the wrong checkout.
    """
    dot = root / ".git"
    if dot.is_dir():
        return root
    if not dot.is_file():
        raise DevConfigError(f"no .git under {root}: cannot find the base checkout")
    text = _read_text(dot)
    if not text.startswith("gitdir:"):
        raise DevConfigError(f"{dot} is not a gitdir pointer")
    gitdir = Path(text[len("gitdir:") :].strip())
    if not gitdir.is_absolute():
        gitdir = root / gitdir
    gitdir = gitdir.resolve()
    pointer = gitdir / "commondir"
    if pointer.is_file():
        common = Path(_read_text(pointer))
        if not common.is_absolute():
            common = gitdir / common
        common = common.resolve()
    elif gitdir.parent.name == "worktrees":
        # `<common>/worktrees/<name>`, the layout git writes.
        common = gitdir.parent.parent
    else:
        raise DevConfigError(f"{dot} is not a linked worktree's pointer")
    if not common.is_dir():
        raise DevConfigError(f"{dot} points at a missing git directory")
    if common.name != ".git":
        raise DevConfigError(f"{dot} shares a git directory with no checkout")
    return common.parent


def run_vouched(environ: Mapping[str, str] | None = None) -> bool:
    """True while another process holds the lock on the run file
    ``DROPSET_DEV_CONFIG_RUN`` names: a live test run started this process.

    The file must be one :func:`hold_test_run` names (its prefix), so no
    other locked file (a held gate slot) vouches. It is opened read-only and
    non-blocking (a FIFO never hangs the read), never created, and probed
    with a non-blocking shared lock; getting it means no run holds the file.
    """
    env = os.environ if environ is None else environ
    run = env.get(RUN_ENV)
    if not run or not Path(run).name.startswith(RUN_PREFIX):
        return False
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(run, flags)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
    return False


def in_test_run() -> bool:
    """True inside a test run, the one place the override is honoured: the
    ``unittest`` process, or a process a live run vouches for."""
    return "unittest" in sys.modules or run_vouched()


# The run file, and its descriptor held open (and locked) until the process
# exits. The path is kept here, not only in the environment, since a test may
# clear the environment after the first hold.
_run_lock: tuple[int, Path] | None = None


def hold_test_run() -> Path:
    """Lock a fresh run file for this test process's life and name it in
    ``DROPSET_DEV_CONFIG_RUN``, so a subprocess it starts (a tool run as a
    script, a zsh suite's shell) reads the override it is handed. Later
    calls return the same file and name it in the environment again.

    Refused outside a ``unittest`` process: only a test run vouches."""
    global _run_lock
    if "unittest" not in sys.modules:
        raise DevConfigError("hold_test_run is for a unittest process only")
    if _run_lock is None:
        import atexit
        import tempfile

        fd, name = tempfile.mkstemp(prefix=RUN_PREFIX, suffix=".lock")
        fcntl.flock(fd, fcntl.LOCK_EX)
        _run_lock = (fd, Path(name))
        atexit.register(os.unlink, name)
    os.environ[RUN_ENV] = str(_run_lock[1])
    return _run_lock[1]


def config_path(root: Path | None = None) -> Path:
    """The dev config file this process reads."""
    override = os.environ.get(ENV_OVERRIDE)
    if override:
        if not in_test_run():
            raise DevConfigError(
                f"{ENV_OVERRIDE} is honoured only in a test run; unset it"
                f" (and {RUN_ENV})"
            )
        return Path(override)
    base = base_checkout(root if root is not None else tool_root())
    return base / CONFIG_DIR / CONFIG_NAME


def default_manifest() -> Path:
    """The committed manifest in this checkout's config directory."""
    return tool_root() / CONFIG_DIR / MANIFEST_NAME


@dataclass(frozen=True)
class Row:
    key: str
    kind: str
    default: Any = None
    # Read by the manifest's check (a pinned key is read only by the
    # launcher), not by this reader.
    pinned: bool = False
    # Retired spellings of this key a file may still set, read when the
    # file omits the key itself, so a rename lands before the file is edited.
    aliases: tuple[str, ...] = ()
    # A retired row's key this row reads while the file omits both its own key
    # and its aliases, so one retired value can seed several successors.
    fallback: str | None = None

    @property
    def names(self) -> tuple[str, ...]:
        """The spellings read in order: the key, its aliases, its fallback."""
        return (self.key, *self.aliases, *([self.fallback] if self.fallback else []))

    @property
    def section(self) -> str:
        return self.key.rpartition(".")[0]

    @property
    def top(self) -> str:
        return self.key.partition(".")[0]

    @property
    def shell_name(self) -> str:
        return self.key.replace(".", "_")


def _aliases(path: Path, key: str, raw: Any) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(
        isinstance(a, str) and KEY_SHAPE.fullmatch(a) for a in raw
    ):
        raise DevConfigError(f"{path}: {key}: aliases is a list of section.name keys")
    return tuple(raw)


def load_manifest(path: Path) -> dict[str, Row]:
    """The manifest's rows by key. A bad row raises, naming it."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DevConfigError(f"no manifest at {path}") from None
    except json.JSONDecodeError as err:
        raise DevConfigError(f"{path}: malformed at line {err.lineno}") from None
    raw_rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(raw_rows, list):
        raise DevConfigError(f"{path}: expected an object with a rows list")
    rows: dict[str, Row] = {}
    shell_names: dict[str, str] = {}
    for raw in raw_rows:
        if not isinstance(raw, dict):
            raise DevConfigError(f"{path}: a row is not an object")
        key = raw.get("key")
        kind = raw.get("kind")
        if not isinstance(key, str) or not KEY_SHAPE.fullmatch(key):
            raise DevConfigError(f"{path}: a row's key is not section.name: {key!r}")
        if kind not in KINDS:
            raise DevConfigError(f"{path}: {key} has unknown kind {kind!r}")
        if key in rows:
            raise DevConfigError(f"{path}: {key} appears twice")
        row = Row(
            key=key,
            kind=kind,
            default=raw.get("default"),
            pinned=bool(raw.get("pinned", False)),
            aliases=_aliases(path, key, raw.get("aliases", [])),
            fallback=raw.get("fallback"),
        )
        if row.fallback is not None and not (
            isinstance(row.fallback, str) and KEY_SHAPE.fullmatch(row.fallback)
        ):
            raise DevConfigError(f"{path}: {key}: fallback is a section.name key")
        if (row.top == SECRETS) != (kind == SECRET_REF):
            raise DevConfigError(
                f"{path}: {key}: a secret-ref lives under [secrets], and only it"
            )
        if row.top == SECRETS and not key.endswith("_ref"):
            raise DevConfigError(f"{path}: {key} is under [secrets] without _ref")
        if kind == DENY_LIST and row.top != KEY_GUARD:
            raise DevConfigError(
                f"{path}: {key}: a deny-list lives under [{KEY_GUARD}]"
            )
        if row.shell_name in shell_names:
            raise DevConfigError(
                f"{path}: {key} and {shell_names[row.shell_name]} share the"
                f" shell name {row.shell_name}"
            )
        shell_names[row.shell_name] = key
        rows[key] = row
    owners: dict[str, str] = {}
    for key, row in rows.items():
        for alias in row.aliases:
            if alias in rows or alias in owners:
                raise DevConfigError(
                    f"{path}: {key}: alias {alias} is already a key or alias"
                )
            owners[alias] = key
    for key, row in rows.items():
        if row.fallback is not None and row.fallback not in rows:
            raise DevConfigError(f"{path}: {key}: fallback {row.fallback} is no row")
    return rows


def token_shaped(value: str) -> bool:
    """True when a ``[secrets]`` value looks like a credential, not a coordinate."""
    if value.startswith(OP_PATH):
        return any(
            segment.startswith(TOKEN_PREFIXES)
            and OP_SEGMENT_TOKEN.fullmatch(segment) is not None
            for segment in value[len(OP_PATH) :].split("/")
        )
    if value.startswith(TOKEN_PREFIXES):
        return True
    return LONG_UNBROKEN.search(value) is not None


def _lookup(data: dict, key: str) -> tuple[bool, Any]:
    """``(found, value)``. A scalar where a section belongs raises, naming it."""
    node: Any = data
    parts = key.split(".")
    for depth, part in enumerate(parts):
        if not isinstance(node, dict):
            section = ".".join(parts[:depth])
            raise DevConfigError(
                f"{section} is set as a value, not a [{section}] table"
            )
        if part not in node:
            return False, None
        node = node[part]
    return True, node


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _type_ok(kind: str, value: Any) -> bool:
    if kind == TOGGLE:
        return isinstance(value, bool)
    if kind == KNOB:
        return _is_number(value) or isinstance(value, str)
    if kind in (LINEAR_ID, MODEL_ID, SECRET_REF):
        return isinstance(value, str)
    if kind == DENY_LIST:
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if kind == RATE_TABLE:
        return isinstance(value, dict) and all(
            isinstance(entry, dict)
            and set(entry) == set(RATE_FIELDS)
            and all(_is_number(v) and v >= 0 for v in entry.values())
            for entry in value.values()
        )
    return False


class DevConfig:
    """A live reader: one ``stat`` per call, a re-parse only on a change."""

    def __init__(self, manifest: Path | None = None, path: Path | None = None):
        self.manifest_path = manifest if manifest is not None else default_manifest()
        self._path = path
        self._rows: dict[str, Row] | None = None
        self._cache: tuple[tuple[int, int, int], dict] | None = None

    @property
    def rows(self) -> dict[str, Row]:
        if self._rows is None:
            self._rows = load_manifest(self.manifest_path)
        return self._rows

    @property
    def path(self) -> Path:
        """The file, resolved on first use and kept: the base never moves."""
        if self._path is None:
            self._path = config_path()
        return self._path

    def row(self, key: str) -> Row:
        try:
            return self.rows[key]
        except KeyError:
            raise DevConfigError(f"{key} is not a dev config key") from None

    def _validate(self, path: Path, parsed: dict) -> None:
        """Every known key the file sets, type and secret shape, or raise."""
        for key, row in self.rows.items():
            for name in row.names:
                found, value = _lookup(parsed, name)
                if found:
                    break
            else:
                continue
            if not _type_ok(row.kind, value):
                raise DevConfigError(f"{path}: {name} is not a valid {row.kind}")
            if row.kind == SECRET_REF and token_shaped(value):
                raise DevConfigError(
                    f"{path}: {name} holds a token, not a 1Password coordinate"
                )

    def data(self) -> dict:
        """The parsed file, re-read only when its stat signature changed."""
        path = self.path
        try:
            st = path.stat()
        except FileNotFoundError:
            template = path.with_name(TEMPLATE_NAME)
            raise DevConfigError(
                f"no dev config at {path}; copy {template} there and fill it in"
            ) from None
        except OSError as err:
            raise DevConfigError(f"cannot read {path}: {type(err).__name__}") from None
        signature = (st.st_mtime_ns, st.st_size, st.st_ino)
        if self._cache and self._cache[0] == signature:
            return self._cache[1]
        try:
            with path.open("rb") as handle:
                parsed = tomllib.load(handle)
        except tomllib.TOMLDecodeError as err:
            line = getattr(err, "lineno", None)
            where = f"line {line}" if line else "an unknown line"
            raise DevConfigError(f"{path}: malformed TOML at {where}") from None
        except UnicodeDecodeError:
            raise DevConfigError(f"{path}: malformed TOML (not UTF-8)") from None
        except OSError as err:
            raise DevConfigError(f"cannot read {path}: {type(err).__name__}") from None
        self._validate(path, parsed)
        self._cache = (signature, parsed)
        return parsed

    def get(self, key: str) -> Any:
        """The typed value, or the manifest default when the file omits it."""
        row = self.row(key)
        data = self.data()
        for name in row.names:
            found, value = _lookup(data, name)
            if found:
                break
        # A copy, so a caller mutating a table or list never edits the cache.
        return copy.deepcopy(value if found else row.default)

    def require(self, key: str) -> Any:
        """:meth:`get`, raising when there is neither value nor default."""
        value = self.get(key)
        if value is None:
            row = self.row(key)
            name = key.rpartition(".")[2]
            raise DevConfigError(
                f"{key} is required: set {name} under [{row.section}] in {self.path}"
            )
        return value


_default: DevConfig | None = None


def _reader() -> DevConfig:
    global _default
    if _default is None:
        _default = DevConfig()
    return _default


def get(key: str) -> Any:
    """:meth:`DevConfig.get` on this checkout's manifest and file."""
    return _reader().get(key)


def require(key: str) -> Any:
    """:meth:`DevConfig.require` on this checkout's manifest and file."""
    return _reader().require(key)


# --- output -----------------------------------------------------------------


def scalar_text(value: Any) -> str:
    """One scalar as the shell and `get` print it; a toggle is 1 / 0."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value)


def shell_lines(config: DevConfig, keys: list[str]) -> list[str]:
    """``name=value`` lines, zsh-quoted, for the ``shell`` subcommand."""
    lines = []
    for key in keys:
        row = config.row(key)
        if row.top == KEY_GUARD:
            raise DevConfigError(f"{key}: [{KEY_GUARD}] is read by the guard alone")
        if row.kind == DENY_LIST:
            raise DevConfigError(f"{key}: a {row.kind} has no shell form")
        value = config.get(key)
        if row.kind == RATE_TABLE:
            # The ids alone: the launcher asks only whether a model is priced.
            value = "\n".join(value or {})
        lines.append(f"{row.shell_name}={shlex.quote(scalar_text(value))}")
    return lines


def get_line(config: DevConfig, key: str) -> str:
    """The one value `get` prints, after its refusals."""
    row = config.row(key)
    if row.top in (SECRETS, KEY_GUARD):
        raise DevConfigError(f"{key}: [{row.top}] values are never printed by get")
    if row.kind not in PRINTABLE:
        raise DevConfigError(f"{key}: a {row.kind} is never printed by get")
    return scalar_text(config.require(key))


# --- writing a file ---------------------------------------------------------


def from_text(row: Row, text: str) -> Any:
    """The typed value of one row written as text (``"16"``, ``"1"``, packed
    rate lines), the form the test fixtures write a case's config in.

    Raises naming the key, never the value.
    """
    if row.kind == TOGGLE:
        lowered = text.strip().lower()
        if lowered in ("1", "true", "yes", "on"):
            return True
        if lowered in ("0", "false", "no", "off"):
            return False
        raise DevConfigError(f"{row.key} is not a toggle (1 or 0)")
    if row.kind == KNOB:
        stripped = text.strip()
        if re.fullmatch(r"-?\d+", stripped):
            return int(stripped)
        try:
            number = float(stripped)
        except ValueError:
            return stripped
        return number if math.isfinite(number) else stripped
    if row.kind == DENY_LIST:
        return [part.strip() for part in re.split(r"[,;\n]", text) if part.strip()]
    if row.kind == RATE_TABLE:
        table: dict[str, dict[str, float]] = {}
        for raw in text.splitlines():
            fields = raw.split()
            if not fields:
                continue
            if len(fields) != 1 + len(RATE_FIELDS) or fields[0] in table:
                raise DevConfigError(f"{row.key} has a malformed or repeated line")
            try:
                values = [float(f) for f in fields[1:]]
            except ValueError:
                raise DevConfigError(
                    f"{row.key} has a rate that is not a number"
                ) from None
            if any(not math.isfinite(v) or v < 0 for v in values):
                raise DevConfigError(f"{row.key} has a negative or infinite rate")
            table[fields[0]] = dict(zip(RATE_FIELDS, values))
        return table
    # An id or coordinate: a trailing newline is not part of it.
    text = text.strip()
    if row.kind == SECRET_REF and token_shaped(text):
        raise DevConfigError(f"{row.key} holds a token, not a 1Password coordinate")
    return text


def toml_string(text: str) -> str:
    """A TOML basic string: backslash, quote and every control character escaped.

    TOML forbids U+0000-U+001F and U+007F raw in a basic string and accepts a
    ``\\u`` escape only for a scalar value, so neither `json.dumps` form fits.
    """
    out = []
    for char in text:
        if char in ('"', "\\"):
            out.append("\\" + char)
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def toml_key(name: str) -> str:
    return name if BARE_KEY.fullmatch(name) else toml_string(name)


def toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return toml_string(value)
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        inner = ", ".join(f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items())
        return "{ " + inner + " }" if inner else "{}"
    raise TypeError(type(value).__name__)


def render_toml(values: dict[str, Any]) -> str:
    """The file for ``{key: value}``, one ``[section]`` per key prefix.

    A table-valued key (the rate table) is its own section, one inline table
    per entry; a model id with dots or colons is written as a quoted key.
    """
    sections: dict[str, list[str]] = {}
    for key, value in values.items():
        section, _, name = key.rpartition(".")
        if isinstance(value, dict):
            sections.setdefault(key, []).extend(
                f"{toml_key(k)} = {toml_value(v)}" for k, v in value.items()
            )
        else:
            sections.setdefault(section, []).append(
                f"{toml_key(name)} = {toml_value(value)}"
            )
    blocks = []
    for section in sorted(sections):
        header = ".".join(toml_key(part) for part in section.split("."))
        blocks.append(f"[{header}]\n" + "\n".join(sections[section]) + "\n")
    return "\n".join(blocks)


# --- CLI --------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--manifest", type=Path, help="the manifest (default: the committed one)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    shell = sub.add_parser("shell", help="zsh-quoted name=value lines")
    shell.add_argument("keys", nargs="+")
    one = sub.add_parser("get", help="print one knob, toggle or Linear id")
    one.add_argument("key")
    template = sub.add_parser(
        "template", help="print the template generated from the manifest"
    )
    template.add_argument(
        "--write", action="store_true", help="rewrite the committed template instead"
    )
    sub.add_parser("check", help="the manifest against the code and the template")
    compare = sub.add_parser("compare", help="the file against the manifest")
    compare.add_argument(
        "--file", type=Path, help="the dev config (default: the reader's)"
    )
    compare.add_argument(
        "--profile",
        type=Path,
        help="one shell profile to read (default: .zshenv, .zprofile and"
        " .zshrc under $ZDOTDIR, else $HOME)",
    )
    compare.add_argument(
        "--worktrees",
        type=Path,
        help="the directory of worktrees to read manifests from (default: the"
        " base checkout's .claude/worktrees)",
    )
    compare.add_argument(
        "--json", action="store_true", help="one object, the startup step's"
    )
    drop = sub.add_parser("drop", help="delete dead keys from the file")
    drop.add_argument("keys", nargs="+")
    drop.add_argument(
        "--file", type=Path, help="the dev config (default: the reader's)"
    )
    drop.add_argument(
        "--worktrees",
        type=Path,
        help="the directory of worktrees to read manifests from (default: the"
        " base checkout's .claude/worktrees)",
    )
    drop.add_argument(
        "--force", action="store_true", help="drop a key a worktree still reads"
    )
    setter = sub.add_parser("set", help="write one value into the file")
    setter.add_argument("key")
    setter.add_argument("value", help='a TOML value: 5, true, "word", [..], {..}')
    setter.add_argument(
        "--file", type=Path, help="the dev config (default: the reader's)"
    )
    setter.add_argument(
        "--dry-run", action="store_true", help="print the change, write nothing"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command in ("template", "check", "compare"):
        # Loaded here only: every hook imports this module and needs neither.
        import dev_config_check

        return dev_config_check.run(args)
    if args.command == "drop":
        import dev_config_drop

        return dev_config_drop.run(args)
    if args.command == "set":
        import dev_config_set

        return dev_config_set.run(args)
    config = DevConfig(manifest=args.manifest)
    try:
        if args.command == "shell":
            out = shell_lines(config, args.keys)
        else:
            out = [get_line(config, args.key)]
    except DevConfigError as err:
        print(f"dev-config: {err}", file=sys.stderr)
        return 1
    for line in out:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
