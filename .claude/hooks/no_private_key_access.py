#!/usr/bin/env python3
# cspell:word caffeinate
# cspell:word gsed
# cspell:word setsid
"""PreToolUse guard: keep every agent session away from the private keys.

The mainnet private keys live in a 1Password vault and sign through the
1Password SSH agent. No agent session or sub-agent ever needs them, and a
private key cannot be rotated once it leaks: the address it controls is the
identity. So this guard denies, with **no escape marker**, every tool call
that reaches toward them:

1. **Names.** Any Bash command naming the private-keys vault (each name or
   id in ``mainnet_key_guard.vault_names``), an ``op://`` reference to one
   of the key items (each title in ``mainnet_key_guard.item_names``, matched
   case-insensitively on the item's leading words, so a wallet record's
   ``(SSH)`` signing duplicate matches too), or the 1Password agent socket.
   Both lists are read from the dev config (``dev_config.py``) on every
   Bash call, from the base checkout's file only: ``DROPSET_DEV_CONFIG`` is
   refused outright, never honoured. The guard **fails closed** on them:
   with the file unreadable or malformed, the override set, or either key
   missing or empty, every ``op://`` reference is denied (and every ``op``
   command, as always), and the message names the key or the failure.
   References are read with quotes and backslashes removed and percent
   escapes decoded. The committed script carries no real vault name or item
   title, and no message prints one. The titles are matched only inside an
   ``op://`` reference: their words may be ordinary in this codebase, and a
   guard that blocks ``grep signer`` gets turned off. Fetching an item by its
   bare title needs ``op``, which rule 2 blocks anyway. ``make hook-wiring``
   reports how many entries each key holds, never their values.
2. **``op`` at any command position**, including after ``env``, ``sudo``,
   ``xargs``, ``watch``, ``find -exec``, a control operator (glued or
   spaced), inside a ``-c`` payload, ``eval``, a command substitution, or a
   shell reading a here-string or a pipe — the shapes a ``Bash(op:*)``
   prefix deny rule cannot see. The make targets carry the ``op run`` the
   collectors and the keyed frontend need, so an agent never types ``op``.
3. **The agent and session handles.** Setting ``SSH_AUTH_SOCK``,
   ``OP_SESSION_*`` or ``OP_SERVICE_ACCOUNT_TOKEN`` (an assignment in
   command position or under ``env`` / ``export`` / ``declare``, or a
   ``printf -v`` / ``read`` target), ``ssh-add``, ``ssh-keygen -Y sign``,
   and the ``--session`` flag. A *mention* (``grep SSH_AUTH_SOCK=``) passes.
   ``CLAUDECODE``, the agent-shell marker the ``op run`` make recipes key on
   (they run keyless where it is set), joins the group: ``unset CLAUDECODE``,
   ``env -u CLAUDECODE`` and any word beginning ``CLAUDECODE=`` (a prefix
   assignment, an ``env`` or ``export`` argument, a make command-line
   variable) are denied, a non-empty value included. Reading it passes.
4. **The mainnet cockpit.** ``make tui-mainnet``; ``make teardown`` (or
   ``dropset-teardown``) with a non-localnet ``--rpc-url``, whether ``ARGS``
   is a make argument or an environment assignment; ``dropset-tui``, or any
   ``cargo run`` / ``cargo r``, with ``--cluster mainnet`` or
   ``--keys-file``. ``make mainnet-demo`` (watch-only, ephemeral key) stays
   allowed here; the binary itself refuses an agent shell on mainnet. An RPC
   URL carrying userinfo (``http://localhost@host``) is never localnet.
   **The admin tool**: ``dropset-admin`` with ``--config`` (its cluster is in
   the file, so every config is treated as mainnet), and any ``cargo run``
   of it (``-p`` / ``--package`` / ``--bin dropset-admin``, a versioned
   spec, ``--manifest-path admin/Cargo.toml``, or a cwd inside the crate,
   with a ``+toolchain`` or cargo's own flags before ``run``; cargo has a
   ``--config`` of its own, so the flag is not read there). Its tests stay
   allowed.
5. **The four reference files** — ``tui/private-keys.env``,
   ``infra/localnet/secrets.local.env``, ``frontend/.env.local`` and
   ``~/.config/1Password/ssh/agent.toml`` — and the dev config
   ``.claude/config/dev.toml`` (rule 1's deny-list: a session swapping it
   for decoys would turn the name checks off without failing closed; its
   writer ``dev_config.py import-env`` is denied too) may not be mutated,
   through
   ``Edit`` / ``Write`` / ``MultiEdit`` or through Bash (a redirection, or a
   mutating command such as ``rm``, ``mv``, ``cp``, ``ln``, ``tee`` or
   ``sed -i`` naming one, a directory destination included). A path is
   matched by suffix after ``~`` / ``$HOME`` expansion and resolution
   against the checkout, so the base copy, every worktree's copy, and a
   ``../../../`` spelling all match. Reading them is allowed: the env files
   hold ``op://`` references and ``agent.toml`` names which keys the agent
   offers; none holds key material.

The ``permissions.deny`` rules in the user-local settings are the other
layer (``docs/conventions/guard-hooks-edit-attribution-keys.md`` → "The private-key guard
hook"): they hold under auto mode with no script running. This hook runs
first, so its message is what the agent reads, and it covers the shapes a
prefix rule cannot express.

**What neither layer can stop**: a script whose contents a prefix rule and
this tokenizer never see (``make`` running a recipe, ``python3 x.py``),
variable indirection (``P=op; $P read``), a symlinked spelling of a
reference file, a recursive delete of a parent directory, an MCP tool that
shells out, and a sub-agent or session without the wiring. The layer that
holds there is the 1Password SSH agent's own per-key prompt: a signing
request from any process names the key and the requesting process, and the
operator refuses it. The literal inline-code spellings (``python3 -c``,
``sh -c``) have a partial backstop of their own, the inline-code deny rules
(``guard-hooks-edit-attribution-keys.md`` → "The inline-code deny rules").

**Parsing** is the shared tokenizer, ``_shell_tokens.py`` beside this file:
one quote-aware raw pass, one lex with an unquoted newline as a command
separator, glued operators split, and a backslash-newline continuation
joined here first. Where the raw pass meets something it does not model — an
unclosed quote, a heredoc, a ``case`` inside ``$(`` — every token carrying a
substitution is scanned as well: uncertainty fails closed. The name checks
(rule 1) run on the raw text first and need no parse, so they hold even if
the shared module fails to import, which disables only the parse-driven
rules (fail open, like any internal error).

Reads the PreToolUse payload as JSON on stdin; exits 2 with the reason on
stderr to block. Fails **open** on an unparseable payload or an internal
error, but **closed** on a deny-list it cannot read (rule 1). Run the
built-in cases with ``--self-test``;
``.claude/tools/tests/test_no_private_key_access.py`` pins them under
``make tools-tests``.
"""

import json
import os
import re
import shlex
import sys
import urllib.parse
from pathlib import Path

try:
    import _shell_tokens as sh
except Exception:  # fail open on the parse; the name checks still run
    sh = None

# Appended, not prepended: a tools module must never shadow the stdlib.
_TOOLS = str(Path(__file__).resolve().parents[1] / "tools")
if _TOOLS not in sys.path:
    sys.path.append(_TOOLS)
try:
    import dev_config as dc
except Exception:  # fail closed: the deny-list read reports it
    dc = None

# The vault names and ids, read from the dev config: the committed script
# carries no real name.
VAULTS_KEY = "mainnet_key_guard.vault_names"

# A configured vault value shorter than this is ignored rather than matched as
# a substring of every command — a mis-set `a` must not wedge the session.
MIN_VAULT_LEN = 3

# The key items' titles, read from the dev config like the vault. Each is
# matched case-insensitively as a prefix of the words in an
# `op://<vault>/<item>/…` reference's item segment, so a wallet record and its
# `(SSH)` signing duplicate both match. An extra title over-blocks; a missing
# one under-blocks.
ITEMS_KEY = "mainnet_key_guard.item_names"

# The text every `op://` reference carries, denied outright while the
# deny-list cannot be read.
OP_SCHEME = "op://"
# A bare `op` word (`/opt/homebrew/bin/op` included), denied on the same
# fail-closed path only when the shared tokenizer did not import.
OP_WORD_RE = re.compile(r"(?<![\w.-])op(?![\w.-])")
# The dev config's writer, as a script or a module, then its subcommand in the
# same command segment.
CONFIG_WRITER_RE = re.compile(r"\bdev_config(?:\.py)?\b[^\n;&|]*\bimport-env\b")

# A segment may hold spaces, as a multi-word title does, but never runs into a
# following reference (`op://a/b op://v/Key title/k` is two references). The
# references are read from text with quotes and backslashes removed and percent
# escapes decoded, so `'Key'' title'`, `Key\ title` and `Key%20title` all read
# as `Key title`. The vault segment never starts with whitespace, so a bare
# `op://` (`grep -rn 'op://' dir/ other/`) reads as no reference at all.
OP_REF_RE = re.compile(r"op://([^/\s](?:(?!op://)[^/\n])*)/((?:(?!op://)[^/\n])+)")
UNQUOTE_RE = re.compile(r"[\\'\"]")
ITEM_WORD_RE = re.compile(r"[A-Za-z0-9]+")

# The agent socket is `agent.sock` under 1Password's macOS group container,
# whose directory starts with the app's team id.
SOCKET_FILE = "agent.sock"
SOCKET_MARKERS = ("1password", "2bua8c4s2c")

# The variables whose value hands a process a key-signing or vault session.
HANDLE_NAME_RE = re.compile(
    r"^(SSH_AUTH_SOCK|OP_SESSION_[A-Za-z0-9_]*|OP_SERVICE_ACCOUNT_TOKEN"
    r"|CLAUDECODE)$"
)

# The agent-shell marker Claude Code sets in every shell it opens. The make
# recipes that call `op run` key on it, so the variable is Claude Code's to
# set: any word beginning `CLAUDECODE=` is denied at any position (a prefix
# assignment, an `env` or `export` argument, a make command-line variable),
# and so are `unset CLAUDECODE` and `env -u CLAUDECODE`.
MARKER_NAME = "CLAUDECODE"
# Any make or shell assignment spelling: `=`, `+=`, `:=`, `::=`, `!=`, with
# optional blanks inside one quoted word (`'CLAUDECODE ='`).
MARKER_WORD_RE = re.compile(r"^CLAUDECODE\s*(\+|:{1,3}|!)?=")
# The flag cluster `env` takes `-u` in (`-u`, `-iu`), alone or glued to the name.
MARKER_UNSET_FLAG_RE = re.compile(r"^-[A-Za-z]*u$")
MARKER_UNSET_GLUED_RE = re.compile(r"^-[A-Za-z]*u" + MARKER_NAME + "$")
# Words that may precede the command proper: wrappers (a hand list, because
# `sh.unwrap` strips them but drops the `env -u` flags this check needs, and
# `unset` is a builtin it never returns), shell keywords and group openers.
MARKER_SKIP = frozenset(
    {
        "sudo", "doas", "command", "builtin", "time", "nohup", "exec", "nice",
        "timeout", "setsid", "stdbuf", "caffeinate", "xargs", "parallel",
        "if", "then", "else", "elif", "do", "while", "until", "{", "(", "!",
    }
)  # fmt: skip
MARKER_UNEXPORT = frozenset({"export", "declare", "typeset"})
MARKER_REASON = (
    "setting or clearing CLAUDECODE, the agent-shell marker the `op run` recipes key on"
)


def _marker_clear_reason(seg):
    """Clearing the marker at a command position: `unset`, `env -u`,
    `export -n` and `declare +x` / `typeset +x` (un-export)."""
    i = 0
    while i < len(seg) and (
        sh.ASSIGN_RE.match(seg[i])
        or os.path.basename(seg[i]) in MARKER_SKIP
        or (
            i > 0
            and (seg[i].startswith("-") or re.match(r"^\d+(\.\d+)?(s|m|h|d)?$", seg[i]))
        )
    ):
        i += 1
    if i >= len(seg):
        return None
    head = os.path.basename(seg[i])
    rest = seg[i + 1 :]
    if head == "unset" and MARKER_NAME in rest:
        return MARKER_REASON
    if head in MARKER_UNEXPORT and MARKER_NAME in rest:
        if any(re.match(r"^(-[A-Za-z]*n|\+[A-Za-z]*x)$", t) for t in rest):
            return MARKER_REASON
    if head == "env":
        for j, tok in enumerate(rest):
            nxt = rest[j + 1] if j + 1 < len(rest) else ""
            if nxt == MARKER_NAME and (
                MARKER_UNSET_FLAG_RE.match(tok) or tok == "--unset"
            ):
                return MARKER_REASON
            if MARKER_UNSET_GLUED_RE.match(tok):
                return MARKER_REASON
            if tok.startswith("--un") and "--unset".startswith(tok.split("=")[0]):
                if tok.endswith("=" + MARKER_NAME) or nxt == MARKER_NAME:
                    return MARKER_REASON
            if tok in ("-S", "--split-string") and MARKER_NAME in " ".join(rest):
                return MARKER_REASON
    return None


# The reference files as lowercased path suffixes, each with the name the
# deny message shows.
REFERENCE_FILES = {
    "tui/private-keys.env": "tui/private-keys.env",
    "infra/localnet/secrets.local.env": "infra/localnet/secrets.local.env",
    "frontend/.env.local": "frontend/.env.local",
    ".config/1password/ssh/agent.toml": "~/.config/1Password/ssh/agent.toml",
    # The dev config holds this guard's own deny-list: a session that could
    # swap it for decoys would turn rule 1 off without failing closed.
    ".claude/config/dev.toml": ".claude/config/dev.toml",
}
HOME_VAR_RE = re.compile(r"^\$(\{HOME\}|HOME)(?=/|$)")

EDIT_TOOLS = ("Edit", "Write", "MultiEdit")

# Commands that mutate every file they name, and those that write to a
# destination operand (copying *from* a reference file is a read; moving one
# away is not).
MUTATE_ALL = frozenset(
    {"rm", "tee", "truncate", "touch", "chmod", "chown", "shred", "unlink"}
)
MUTATE_DEST = frozenset({"mv", "cp", "ln", "rsync", "install", "ditto"})
IN_PLACE = frozenset({"sed", "gsed", "perl"})

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "[::1]"})
LOCAL_MONIKERS = frozenset({"l", "localhost", "localnet"})

MAX_DEPTH = 6

DENY_MESSAGE = """\
BLOCKED: PRIVATE KEYS AND MAINNET ARE OFF LIMITS TO AGENTS.

What tripped: {reason}.

The mainnet private keys are off limits to every agent session and every
sub-agent, without exception, and an agent shell never runs mainnet
operations. A private key cannot be rotated once it leaks: the address it
controls IS the identity, so one exposure is permanent.

Stop here. Do not route around this block: do not rephrase the command,
split it, move it into a script or a make recipe, or hand it to a
sub-agent. Tell the operator, in plain words, what step needs a private key
or mainnet, and let them run it in their own terminal. This guard has no
escape marker by design."""

# Appended to every deny while the deny-list cannot be read. The problem is a
# reader error or a key name, never a value.
UNREAD_NOTE = """

The guard cannot read its deny-list ({problem}), so it denies every `op`
command and every `op://` reference until that is fixed. Tell the operator:
the fix is `.claude/config/dev.toml` in the base checkout, and
`python3 .claude/tools/dev_config.py compare` reports what is wrong."""


def _vaults(values):
    """The configured vault names and ids, lowercased, short ones dropped."""
    if not isinstance(values, list):
        return []
    return [
        v.strip().lower()
        for v in values
        if isinstance(v, str) and len(v.strip()) >= MIN_VAULT_LEN
    ]


def _key_titles(values):
    """The configured key-item titles as lowercased word tuples."""
    if not isinstance(values, list):
        return []
    titles = (
        tuple(w.lower() for w in ITEM_WORD_RE.findall(t))
        for t in values
        if isinstance(t, str)
    )
    return [t for t in titles if t]


def _base_reader():
    """The base checkout's dev config, resolved without the test override."""
    path = dc.base_checkout(dc.tool_root()) / dc.CONFIG_DIR / dc.CONFIG_NAME
    return dc.DevConfig(path=path)


def deny_list(config=None, env=None):
    """``(vaults, titles, problem)`` from the dev config.

    ``problem`` is ``None`` when both keys read to at least one entry; else it
    names each missing key or the read failure (never a value), and whatever
    did read is still matched. ``config`` is a reader with ``require``, the
    base checkout's own when ``None``. Every failure is a problem, never an
    exception: the guard fails closed on it.
    """
    env = os.environ if env is None else env
    if dc is None:
        return [], [], "the dev config reader did not import"
    if env.get(dc.ENV_OVERRIDE):
        return [], [], "%s is set; the guard never honours it" % dc.ENV_OVERRIDE
    try:
        config = _base_reader() if config is None else config
    except Exception as err:
        return [], [], _problem_text(err)
    found, problems = {}, []
    # Each key literal at its call, so `dev_config.py check` sees it.
    reads = (
        (VAULTS_KEY, _vaults, lambda: config.require("mainnet_key_guard.vault_names")),
        (
            ITEMS_KEY,
            _key_titles,
            lambda: config.require("mainnet_key_guard.item_names"),
        ),
    )
    for key, parse, read in reads:
        try:
            found[key] = parse(read())
        except Exception as err:
            found[key] = []
            problems.append(_problem_text(err))
            continue
        if not found[key]:
            problems.append("%s holds no usable entry" % key)
    # A broken file fails both keys with one message: say it once.
    problem = "; ".join(dict.fromkeys(problems)) or None
    return found[VAULTS_KEY], found[ITEMS_KEY], problem


def _problem_text(err):
    """A reader error's own text (it never carries a value), else its type."""
    if dc is not None and isinstance(err, dc.DevConfigError):
        return str(err)
    return "the dev config read failed (%s)" % type(err).__name__


def _plain(text):
    """``text`` with quotes and backslashes removed and percent escapes decoded."""
    return urllib.parse.unquote(UNQUOTE_RE.sub("", text))


def _name_reason(text, vaults, titles):
    """Rule 1 on raw text: the vault, a key item reference, the agent socket."""
    low = text.lower()
    plain = _plain(text)
    for vault in vaults:
        if vault in low or vault in plain.lower():
            return "the command names the private-keys vault"
    for _vault_seg, item_seg in OP_REF_RE.findall(plain):
        words = tuple(w.lower() for w in ITEM_WORD_RE.findall(item_seg))
        if any(words[: len(title)] == title for title in titles):
            # The segment is the item's title: never echo it.
            return "the command references a private-key item"
    if SOCKET_FILE in low and any(m in low for m in SOCKET_MARKERS):
        return "the command names the 1Password SSH agent socket"
    return None


def _config_write_reason(text):
    """Rule 5 for the dev config's own writer, which names no path to match.

    ``dev_config.py import-env`` rewrites the deny-list from the environment
    it is handed, so a session setting decoy values could turn rule 1 off
    without failing closed. Denied in one segment, raw, quotes removed. The
    current reader has no such subcommand, but an older checkout's copy does,
    and it writes the same base-checkout file.
    """
    if CONFIG_WRITER_RE.search(_plain(text)):
        return "`dev_config.py import-env`, which rewrites this guard's deny-list"
    return None


def _unread_reason(text):
    """Rule 1 failing closed: any `op://` reference at all.

    Without the shared tokenizer rule 2 cannot run either, so a bare `op`
    word is denied too: "every `op` command" must not rest on the parse.
    """
    plain = _plain(text)
    # A third pass, for a backslash that was itself percent-encoded.
    for candidate in (text, plain, UNQUOTE_RE.sub("", plain)):
        if OP_SCHEME in candidate.lower():
            return "an `op://` reference while the guard cannot read its deny-list"
    if sh is None and OP_WORD_RE.search(plain):
        return "an `op` word while the guard can neither read its deny-list nor parse"
    return None


def _resolve(path, cwd):
    path = os.path.expanduser(HOME_VAR_RE.sub("~", path))
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    return os.path.normpath(path)


def _reference_file(path, cwd):
    """The display name of the reference file a path names, or None."""
    if not isinstance(path, str) or not path:
        return None
    low = _resolve(path, cwd).lower()
    for suffix, name in REFERENCE_FILES.items():
        if low.endswith("/" + suffix):
            return name
    return None


def _rpc_urls(args):
    urls = []
    for i, tok in enumerate(args):
        if tok in ("--rpc-url", "-u", "--url") and i + 1 < len(args):
            urls.append(args[i + 1])
        elif tok.startswith("--rpc-url="):
            urls.append(tok.split("=", 1)[1])
    return urls


def _is_local(url):
    low = url.lower()
    if low in LOCAL_MONIKERS:
        return True
    rest = re.sub(r"^[a-z][a-z0-9+.-]*://", "", low)
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0]
    if "@" in authority:
        # Userinfo: `http://localhost:8899@mainnet-host` connects to the host
        # after the `@`. Never call that localnet.
        return False
    if authority.startswith("["):
        host = authority.split("]", 1)[0] + "]"
    elif authority.count(":") == 1:
        host = authority.split(":", 1)[0]
    else:
        host = authority
    return host in LOCAL_HOSTS


def _cockpit_reason(args):
    """Rule 4 over a cockpit's own arguments."""
    for i, tok in enumerate(args):
        value = None
        if tok == "--cluster" and i + 1 < len(args):
            value = args[i + 1]
        elif tok.startswith("--cluster="):
            value = tok.split("=", 1)[1]
        if value is not None and value.lower().startswith("mainnet"):
            return "the TUI cockpit pointed at mainnet (--cluster %s)" % value
        if tok == "--keys-file" or tok.startswith("--keys-file="):
            return "the TUI cockpit given a private-keys file (--keys-file)"
    return None


ADMIN_BINARY = "dropset-admin"
ADMIN_REASON = "the admin tool (%s), which signs mainnet operations"


def _admin_reason(args):
    """Rule 4 for the admin binary: any run naming a config."""
    if any(tok == "--config" or tok.startswith("--config=") for tok in args):
        return ADMIN_REASON % "`dropset-admin --config`"
    return None


def _flag_values(args, short, long):
    """Every value of ``short`` / ``long`` in its four spellings."""
    values = []
    for i, tok in enumerate(args):
        nxt = args[i + 1] if i + 1 < len(args) else ""
        if tok in (short, long):
            values.append(nxt)
        elif tok.startswith(long + "="):
            values.append(tok.split("=", 1)[1])
        elif short and tok.startswith(short) and len(tok) > len(short):
            values.append(tok[len(short) :].lstrip("="))
    return values


# Cargo's global flags that take a value as the next word, so the value is
# never read as the subcommand.
CARGO_VALUE_FLAGS = frozenset({"--config", "-C", "-Z", "--color", "--manifest-path"})


def _cargo_subcommand(args):
    """Cargo's subcommand: the first word that is not a `+toolchain`, a flag,
    or a value-taking global flag's value (`cargo --config k=v run`)."""
    i = 0
    while i < len(args):
        tok = args[i]
        if tok.startswith("+") or (tok.startswith("-") and "=" in tok):
            i += 1
        elif tok in CARGO_VALUE_FLAGS:
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            return tok
    return None


def _runs_admin(args, cwd):
    """Whether a `cargo run` runs the admin package, binary or manifest.

    Read before any `--`. A package spec may carry a version
    (`dropset-admin@0.1.0`); a manifest is resolved against the cwd and
    judged by its contents; with no package or manifest named, a cwd inside
    the crate selects it. A `cd` earlier in the same command is not tracked —
    the binary's own agent-shell refusal holds there.
    """
    if _cargo_subcommand(args) not in ("run", "r"):
        return False
    head = args[: args.index("--")] if "--" in args else args
    packages = _flag_values(head, "-p", "--package")
    named = [v.split("@", 1)[0] for v in packages + _flag_values(head, "", "--bin")]
    manifests = _flag_values(head, "", "--manifest-path")
    for manifest in manifests:
        path = _resolve(manifest, cwd)
        if path.replace("\\", "/").endswith("/admin/Cargo.toml") or _in_admin_crate(
            os.path.dirname(path), walk=False
        ):
            return True
    if ADMIN_BINARY in named:
        return True
    return not packages and not manifests and _in_admin_crate(_resolve(".", cwd))


def _in_admin_crate(path, walk=True):
    """Whether `path` (or, with `walk`, an ancestor) holds a Cargo.toml naming
    the admin package — read, not guessed from a path segment, so a home
    directory called `admin` does not block every `cargo run`."""
    while True:
        manifest = os.path.join(path, "Cargo.toml")
        try:
            with open(manifest, encoding="utf-8", errors="replace") as fh:
                if 'name = "%s"' % ADMIN_BINARY in fh.read():
                    return True
        except OSError:
            pass  # no readable manifest here: not the crate
        parent = os.path.dirname(path)
        if not walk or parent == path:
            return False
        path = parent


def _teardown_reason(args):
    for url in _rpc_urls(args):
        if not _is_local(url):
            return "teardown pointed at a non-localnet RPC (%s)" % url
    return None


def _split_args(value):
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def _make_reason(args, env_args):
    """Rule 4 for make. ``env_args`` is any ``ARGS=`` set outside the call."""
    targets = []
    make_args = list(env_args)
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-C", "-f", "-I", "-o", "-W", "--directory", "--file"):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        if tok.startswith("ARGS="):
            make_args.extend(_split_args(tok.split("=", 1)[1]))
        elif "=" not in tok:
            targets.append(tok)
        i += 1
    if "tui-mainnet" in targets:
        return "`make tui-mainnet`, the mainnet cockpit"
    if "teardown" in targets:
        reason = _teardown_reason(make_args)
        if reason:
            return reason
    return _cockpit_reason(make_args)


def _cargo_reason(args, cwd):
    """Rule 4 for cargo: any `cargo run` / `cargo r`, whatever the package.

    `--cluster mainnet` and `--keys-file` mean the cockpit in every binary
    this repo has, so the package spelling (`-p`, `--manifest-path`, a cwd
    inside `tui/`) does not matter.
    """
    if _runs_admin(args, cwd):
        return ADMIN_REASON % "`cargo run` of dropset-admin"
    if _cargo_subcommand(args) not in ("run", "r"):
        return None
    for i, tok in enumerate(args):
        binary = None
        if tok == "--bin" and i + 1 < len(args):
            binary = args[i + 1]
        elif tok.startswith("--bin="):
            binary = tok.split("=", 1)[1]
        if binary == "dropset-teardown":
            reason = _teardown_reason(args)
            if reason:
                return reason
    return _cockpit_reason(args)


def _in_place_flag(name, arg):
    """`-i`, `--in-place`, or a short-flag cluster carrying `i` (`perl -pi`).

    A perl `-M` / `-m` / `-I` / `-x` switch takes the rest of its token as a
    value (`-Mstrict`), so it is never a cluster.
    """
    if arg.startswith("--"):
        return arg.startswith("--in-place")
    if not arg.startswith("-") or len(arg) < 2:
        return False
    if name == "perl" and arg[1] in "MmIx":
        return False
    letters = re.match(r"[A-Za-z]*", arg[1:]).group(0)
    # BSD (macOS) sed also spells in-place `-I`.
    return "i" in letters or (name != "perl" and "I" in letters)


def _mutation_candidates(name, args):
    """The paths a mutating command would write, directory destinations
    resolved to the file they would create."""
    target_dir = None
    operands = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok in ("-t", "--target-directory") and i + 1 < len(args):
            target_dir = args[i + 1]
            i += 2
            continue
        if tok.startswith("--target-directory="):
            target_dir = tok.split("=", 1)[1]
        elif not tok.startswith("-") or tok == "-":
            operands.append(tok)
        i += 1
    if name in MUTATE_ALL:
        return operands
    if name in IN_PLACE:
        return operands if any(_in_place_flag(name, a) for a in args) else []
    if name == "dd":
        return [a[3:] for a in args if a.startswith("of=")]
    if name not in MUTATE_DEST:
        return []
    if target_dir is not None:
        destinations, sources = [target_dir], operands
    else:
        destinations, sources = operands[-1:], operands[:-1]
    candidates = list(destinations)
    for dest in destinations:
        for source in sources:
            candidates.append(os.path.join(dest, os.path.basename(source.rstrip("/"))))
    if name == "mv":
        candidates.extend(sources)
    return candidates


def _command_reason(argv, assigns, env_args, cwd):
    for assign in assigns:
        # A malformed spelling (`x\n=`) is no assignment the shell makes;
        # dereferencing its failed match would crash the guard into an allow.
        match = sh.ASSIGN_RE.match(assign)
        if match and HANDLE_NAME_RE.match(match.group(1)):
            return "an assignment to %s" % match.group(1)
    if not argv:
        return None
    name = os.path.basename(argv[0])
    args = argv[1:]
    if name == "op":
        return "a direct `op` (1Password CLI) invocation"
    if name == "ssh-add":
        return "`ssh-add`, which loads or lists signing keys in an SSH agent"
    if name == "ssh-keygen":
        for i, tok in enumerate(args):
            nxt = args[i + 1] if i + 1 < len(args) else ""
            if tok == "-Ysign" or (tok == "-Y" and nxt == "sign"):
                return "`ssh-keygen -Y sign`, a signing request to the key agent"
    if name in ("make", "gmake"):
        return _make_reason(args, env_args)
    if name == "dropset-tui":
        return _cockpit_reason(args)
    if name == ADMIN_BINARY:
        return _admin_reason(args)
    if name == "dropset-teardown":
        return _teardown_reason(args)
    if name == "cargo":
        return _cargo_reason(args, cwd)
    for path in _mutation_candidates(name, args):
        ref = _reference_file(path, cwd)
        if ref:
            return "`%s` would modify the reference file %s" % (name, ref)
    return None


def _token_reason(tokens, cwd):
    """Checks that look at every token, whatever its position."""
    for i, tok in enumerate(tokens):
        if tok == "--session" or tok.startswith("--session="):
            return "the `--session` flag (a 1Password session token)"
        if MARKER_WORD_RE.match(tok):
            return MARKER_REASON
        if tok.startswith("MAKEFLAGS=") and MARKER_NAME in tok:
            return MARKER_REASON
        if tok.startswith("--eval") and MARKER_NAME in tok:
            return MARKER_REASON
        if tok == "--eval" and i + 1 < len(tokens) and MARKER_NAME in tokens[i + 1]:
            return MARKER_REASON
        if tok in sh.REDIRECTS and i + 1 < len(tokens):
            ref = _reference_file(tokens[i + 1], cwd)
            if ref:
                return "a redirection that would overwrite the reference file %s" % ref
    return None


def _scan(command, cwd, depth=0):
    if depth > MAX_DEPTH or sh is None:
        return None
    joined = command.replace("\x00", "").replace("\\\n", "")
    rewritten, bodies, uncertain = sh.raw_pass(joined)
    tokens = sh.tokenize(rewritten)
    reason = _token_reason(tokens, cwd)
    if reason:
        return reason
    env_args = []
    for tok in tokens:
        if tok.startswith("ARGS="):
            env_args.extend(_split_args(tok.split("=", 1)[1]))
    nested = list(bodies)
    if uncertain:
        # The raw pass met something it does not model, so its quote context
        # cannot be trusted to call a substitution literal: scan every token
        # that carries one, as the cruder per-token pass did.
        for tok in tokens:
            if "$(" in tok:
                nested.append(tok.split("$(", 1)[1])
            elif "`" in tok:
                nested.append(tok.replace("`", " ; "))
    pipeline = []
    for seg, separator in sh.segments(tokens):
        if separator not in ("|", "|&"):
            pipeline = []
        reason = _marker_clear_reason(seg)
        if reason:
            return reason
        argv, inner, assigns, reads_stdin = sh.unwrap(seg)
        nested.extend(inner)
        if reads_stdin and pipeline:
            # A shell reading its commands from a pipe runs whatever the
            # pipeline before it printed (`echo 'op read x' | tee f | sh`).
            nested.extend(t for s in pipeline for t in s if " " in t or "\n" in t)
        reason = _command_reason(argv, assigns, env_args, cwd)
        if reason:
            return reason
        pipeline.append(seg)
    for payload in nested:
        if payload and payload != command:
            reason = _scan(payload, cwd, depth + 1)
            if reason:
                return reason
    return None


def _evaluate(payload, env, cwd, config):
    if not isinstance(payload, dict):
        return 0, ""
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return 0, ""
    for candidate in (cwd, payload.get("cwd"), env.get("CLAUDE_PROJECT_DIR")):
        if isinstance(candidate, str) and candidate:
            cwd = candidate
            break
    else:
        cwd = os.getcwd()
    reason = problem = None
    if tool in EDIT_TOOLS:
        ref = _reference_file(tool_input.get("file_path"), cwd)
        if ref:
            reason = "`%s` of the reference file %s" % (tool, ref)
    elif tool == "Bash":
        cmd = tool_input.get("command", "")
        if isinstance(cmd, str) and cmd.strip():
            vaults, titles, problem = deny_list(config, env)
            reason = _name_reason(cmd, vaults, titles) or _config_write_reason(cmd)
            if reason is None and problem:
                reason = _unread_reason(cmd)
            reason = reason or _scan(cmd, cwd)
    if reason:
        message = DENY_MESSAGE.format(reason=reason)
        if problem:
            message += UNREAD_NOTE.format(problem=problem)
        return 2, message
    return 0, ""


def evaluate(payload, env=None, cwd=None, config=None):
    """Return (exit_code, message). exit_code 2 blocks; 0 allows.

    ``config`` is the dev config reader (anything with ``require``), the base
    checkout's own when ``None``. Any internal error allows, like every guard
    here: a crash must never wedge the session. A deny-list that cannot be
    read is not an internal error: :func:`deny_list` turns it into a problem
    and the guard fails closed on it.
    """
    env = os.environ if env is None else env
    try:
        return _evaluate(payload, env, cwd, config)
    except Exception:
        return 0, ""


# (command, should_block). The self-test's vault and key titles are
# placeholders: the real ones live only in the operator's dev config.
TEST_VAULTS = ["Example Keys Vault", "abc123-vault-id"]
TEST_ITEMS = ["Example Signer", "Example Upgrade Key"]
TEST_CWD = "/Users/x/repos/dropset/.claude/worktrees/eng-1"
BASH_CASES = [
    # Rule 1: names.
    ("grep -r 'Example Keys Vault' .", True),
    ("echo ABC123-VAULT-ID", True),
    ("cat notes | grep 'op://Some/Example Signer/private key'", True),
    ("echo 'op://Other/example upgrade key (SSH)/key'", True),
    ("ls ~/Library/Group\\ Containers/2BUA8C4S2C.com.1password/t/agent.sock", True),
    ("ls ~/.1password/agent.sock", True),
    (
        "ssh -o IdentityAgent=~/Library/Group\\ Containers/2BUA8C4S2C*/t/agent.sock x",
        True,
    ),
    ("echo 'op://X/Example Signer/k 'unterminated", True),
    ("grep -rn 'Example Signer' programs/", False),
    ("rg 'Example Upgrade Key' sdk/", False),
    ("echo op://Dev/feeds-api/credential", False),
    ("echo 'op://Dev/Example Feed/credential'", False),
    ("echo op://Dev/x op://Other/Example Signer/k", True),
    ("echo op://Other/Example' 'Signer/k", True),
    ('echo op://Other/"Example Signer"/k', True),
    ("echo op://Other/Example\\ Signer/k", True),
    ("echo op://Other/Example%20Signer/k", True),
    ("echo 'op://Other/Old Example Signer/k'", False),
    ("grep -rn 'op://' docs/ Example\\ Signer/", False),
    # Rule 2: op at any command position.
    ("op read op://x/y/z", True),
    ("op item list", True),
    ("/opt/homebrew/bin/op whoami", True),
    ("env FOO=1 op read x", True),
    ("env -u HOME op read x", True),
    ("sudo -u root op read x", True),
    ("ls && op vault list", True),
    ("ls | op inject", True),
    ("true; op signin", True),
    ("ls;(op read x)", True),
    ("true&&(op whoami)", True),
    ("(ls)|op read x", True),
    ("bash -c 'op read x'", True),
    ('zsh -lc "op read x"', True),
    ("sh -c 'ls; op read x'", True),
    ("bash -c \"true\nop read 'x'\"", True),
    ("eval op read x", True),
    ('echo "$(op read x)"', True),
    ("echo $(op read x)", True),
    ("echo `op read x`", True),
    ("xargs -n1 op read < refs", True),
    ("xargs --max-args 1 op read < refs", True),
    ("find . -name x -exec op read {} \\;", True),
    ("timeout 5 op whoami", True),
    ("time -p op whoami", True),
    ("watch 'op read x'", True),
    ("parallel op read ::: x", True),
    ("FOO=1 op run -- ls", True),
    ("env -S 'op read x'", True),
    ("$'op' read x", True),
    ("bash <<< 'op read x'", True),
    ("echo 'op read x' | sh", True),
    ("ls\nop read x", True),
    ("op \\\nread x", True),
    ("echo 'a\nb'; op read x", True),
    ("which op", False),
    ("command -v op", False),
    ("command -p -v op", False),
    ("echo op read", False),
    ("make collectors-up", False),
    ("git log --oneline", False),
    ("grep -rn 'op run' Makefile", False),
    ("git commit -m 'Subject\n\nop read is now blocked here.\n\nEnd'", False),
    ('git commit -m "Subject\n\nmake tui-mainnet now refuses agents"', False),
    ("cat script.sh | bash", False),
    # Rule 3: agent and session handles.
    ("SSH_AUTH_SOCK=/tmp/x git commit -S -m x", True),
    ("SSH_AUTH_SOCK+=/x git log", True),
    ("export SSH_AUTH_SOCK=/tmp/x", True),
    ("printf -v SSH_AUTH_SOCK %s /x", True),
    # A name operand ending in a newline must not crash the guard into an
    # allow that waves the rest of the command through.
    ("read 'x\n'; export SSH_AUTH_SOCK=/tmp/x", True),
    ("printf -v 'y\n' a; export SSH_AUTH_SOCK=/tmp/x", True),
    ("read 'SSH_AUTH_SOCK\n'; export SSH_AUTH_SOCK=/tmp/x", True),
    ("env OP_SESSION_my=abc ls", True),
    ("OP_SERVICE_ACCOUNT_TOKEN=x make collectors-up", True),
    # The agent-shell marker the `op run` recipes key on: cleared or set.
    ("unset CLAUDECODE", True),
    ("env -u CLAUDECODE make frontend", True),
    ("env -uCLAUDECODE make frontend", True),
    ("env --unset=CLAUDECODE make frontend", True),
    ("CLAUDECODE= make frontend", True),
    ("CLAUDECODE=1 make frontend", True),
    ("export CLAUDECODE=", True),
    ("env CLAUDECODE= make frontend", True),
    ("make CLAUDECODE= frontend", True),
    ("make frontend CLAUDECODE=", True),
    ("echo $CLAUDECODE", False),
    ("echo CLAUDECODE", False),
    ("grep -rn CLAUDECODE Makefile", False),
    ("grep -u CLAUDECODE Makefile", False),
    ('git commit -m "Gate the op run recipes on CLAUDECODE"', False),
    ("ssh-add -l", True),
    ("ssh-keygen -Y sign -n file -f key x", True),
    ("ssh-keygen -Ysign -f key x", True),
    ("some-tool --session abc", True),
    ("some-tool --session=abc", True),
    ("ssh-keygen -l -f key.pub", False),
    ("ssh-keygen -Y verify -f allowed -n git", False),
    ("echo $SSH_AUTH_SOCK", False),
    ("grep -rn 'SSH_AUTH_SOCK=' docs/", False),
    ("claude --session-id abc", False),
    # Rule 4: the mainnet cockpit.
    ("make tui-mainnet", True),
    ("make -C tui tui-mainnet", True),
    ("TUI_KEYS_FILE=x make tui-mainnet", True),
    ("make teardown ARGS='--rpc-url https://api.mainnet-beta.solana.com'", True),
    ('make teardown ARGS="--rpc-url https://api.devnet.solana.com --yes"', True),
    ("make teardown ARGS='--rpc-url=https://rpc.example.com'", True),
    (
        "make teardown ARGS='--rpc-url http://localhost:8899@api.mainnet-beta.solana.com'",
        True,
    ),
    ("ARGS='--rpc-url https://api.mainnet-beta.solana.com' make teardown", True),
    ("export ARGS='--rpc-url https://x.io'; make teardown", True),
    ("make teardown ARGS='--rpc-url http://127.0.0.1:8899'", False),
    ("make teardown ARGS='--rpc-url http://localhost:8899'", False),
    ("make teardown", False),
    ("dropset-tui --cluster mainnet", True),
    ("./target/release/dropset-tui --cluster=mainnet-beta", True),
    ("dropset-tui --keys-file tui/private-keys.env", True),
    ("cargo run -p dropset-tui -- --cluster mainnet", True),
    ("cargo r -p dropset-tui -- --cluster mainnet", True),
    ("cargo run --manifest-path tui/Cargo.toml -- --cluster mainnet", True),
    ("cargo run -- --keys-file x", True),
    ("cargo run --package dropset-tui -- --keys-file x", True),
    ("cargo run -p dropset-tui --bin dropset-teardown -- --rpc-url https://x.io", True),
    ("dropset-teardown --rpc-url https://api.mainnet-beta.solana.com", True),
    ("cargo run -p dropset-tui -- --cluster localnet", False),
    ("cargo test -p dropset-tui", False),
    ("cargo build -p dropset-tui --release", False),
    ("make mainnet-demo", False),
    ("make tui", False),
    # Rule 4: the admin tool, whose cluster is in its config.
    ("dropset-admin --config ~/admin/mainnet.toml cancel-quote --vault 1", True),
    ("./target/release/dropset-admin --config=x.toml cancel-quote --vault 1", True),
    ("cargo run -p dropset-admin -- --config x.toml cancel-quote --vault 1", True),
    ("cargo r -p dropset-admin -- --help", True),
    ("cargo run --bin=dropset-admin", True),
    ("cargo run --manifest-path admin/Cargo.toml -- --config x", True),
    ("cargo +nightly run -p dropset-admin -- --config x", True),
    ("cargo --config build.jobs=2 run -p dropset-admin", True),
    ("cargo run -p dropset-admin@0.1.0 -- --config x", True),
    ("cargo run -p dropset-tui -- --note -p dropset-admin", False),
    ("cargo nextest run -p dropset-admin", False),
    ("cargo test -p dropset-admin run", False),
    ("cargo +nightly run -p dropset-tui -- --cluster mainnet", True),
    ("cargo --config k=v run -p dropset-tui -- --keys-file x", True),
    ("dropset-admin --help", False),
    ("cargo test -p dropset-admin", False),
    ("cargo build -p dropset-admin --release", False),
    ("cargo run -p dropset-node --config build.jobs=2", False),
    ("make admin-localnet-test", False),
    # Rule 5: Bash mutation of a reference file.
    ("echo x > tui/private-keys.env", True),
    ("echo x >> frontend/.env.local", True),
    ("echo x >& frontend/.env.local", True),
    ("true;>tui/private-keys.env", True),
    ("printf x >/Users/x/repos/dropset/infra/localnet/secrets.local.env", True),
    ("echo x > ../../../frontend/.env.local", True),
    ("rm tui/private-keys.env", True),
    ("mv tui/private-keys.env /tmp/x", True),
    ("cp /tmp/x frontend/.env.local", True),
    ("cp ../../../tui/private-keys.env tui/", True),
    ("cp -t tui /tmp/private-keys.env", True),
    ("ln -s /tmp/private-keys.env tui/", True),
    ("tee -a infra/localnet/secrets.local.env", True),
    ("sed -i '' s/a/b/ frontend/.env.local", True),
    ("perl -pi -e s/a/b/ frontend/.env.local", True),
    ("ln -sf /tmp/x tui/private-keys.env", True),
    ("echo x > ~/.config/1Password/ssh/agent.toml", True),
    ("echo x > $HOME/.config/1Password/ssh/agent.toml", True),
    ("cat tui/private-keys.env", False),
    ("cp tui/private-keys.env.example /tmp/x", False),
    ("cp frontend/.env.local /tmp/inspect", False),
    ("echo x > tui/private-keys.env.example", False),
    ("sed -n 1p frontend/.env.local", False),
    ("perl -Mstrict -e 1 frontend/.env.local", False),
    ("ls 2>&1", False),
    # A line whose quotes do not balance is scanned word by word, not skipped.
    ("op read 'unterminated", True),
    ("echo $'it\\'s'; op read x", True),
    ("echo 'a\nb'; op read x\n\"", True),
    ("echo 'odd quote", False),
    # A substitution inside single quotes is literal text, not a command.
    ("gh pr create --title x --body 'Body\n\n- `make tui-mainnet` is denied'", False),
    ("git commit -m 'Block `op read x` and $(op read x) here'", False),
    ('echo "`op read x`"', True),
    # The raw pass: a `$` ending a single-quoted word, comments, `$(` bodies
    # with quoted or escaped parens and `case`, continuations, decoded
    # `$'…'`, and multi-stage pipelines.
    ("grep 'x$' f && op read 'y'", True),
    ("sed 's/x$//' f; op read 'y'", True),
    ('# don\'t\necho "$(op read x)"', True),
    ("echo \"$(echo ')'; op read x)\"", True),
    ('echo "$(echo \\); op read x)"', True),
    ('echo "$(case a in a) op read x;; esac)"', True),
    ('echo "$\\\n(op read x)"', True),
    ("$'\\x6fp' read x", True),
    ("$'\\157p' read x", True),
    ("echo 'op read x' | tee /dev/null | sh", True),
    ("cat <<EOF\ndon't\n$(op read x)\nEOF", True),
    ("echo $(true)#; op read x", True),
    ("echo $((1))#; op read x", True),
    ("echo a\\ #; op read x", True),
    ("echo \\;#; op read x", True),
    ("echo $$'\\'; op read x #'", True),
    ("echo $$'\\' \"$(op read x)\" '", True),
    ("(ls)# op read x", False),
    ("git commit -m 'Fix #12' -m \"don't\" # op read", False),
    ("ls # op read x", False),
    ('echo "\\$(op read x)"', False),
    # Shell value flags, coproc, BSD sed, and a pipe scoped to its shell.
    ("bash -o pipefail -c 'op read x'", True),
    ("coproc op read x", True),
    ("sed -I '' s/a/b/ frontend/.env.local", True),
    ("git commit -m 'op read is blocked'; cat x | sh", False),
]
EDIT_CASES = [
    ("Edit", "tui/private-keys.env", True),
    ("Write", "/Users/x/repos/dropset/frontend/.env.local", True),
    ("MultiEdit", TEST_CWD + "/infra/localnet/secrets.local.env", True),
    ("Write", "../../../tui/private-keys.env", True),
    ("Edit", "~/.config/1Password/ssh/agent.toml", True),
    ("Edit", "tui/private-keys.env.example", False),
    ("Write", "frontend/.env.example", False),
    ("Edit", "tui/src/main.rs", False),
    ("Read", "tui/private-keys.env", False),
]


def _toml(vaults=None, items=None):
    """A dev config body setting the given guard keys (a JSON string list is TOML)."""
    lines = ["[mainnet_key_guard]"]
    if items is not None:
        lines.append("item_names = %s" % json.dumps(items))
    if vaults is not None:
        lines.append("vault_names = %s" % json.dumps(vaults))
    return "\n".join(lines) + "\n"


# The deny-list cases: (label, file body or None for absent, the override set,
# a phrase the deny must carry). Each fails closed.
CONFIG_CASES = [
    ("file absent", None, False, "no dev config at"),
    ("file malformed", "[mainnet_key_guard\n", False, "malformed TOML"),
    ("vault_names missing", _toml(items=TEST_ITEMS), False, VAULTS_KEY),
    ("item_names missing", _toml(vaults=TEST_VAULTS), False, ITEMS_KEY),
    ("vault_names empty", _toml([], TEST_ITEMS), False, VAULTS_KEY),
    ("override set", _toml(TEST_VAULTS, TEST_ITEMS), True, "DROPSET_DEV_CONFIG"),
]
# Under a broken deny-list: (command, should_block).
UNREAD_CASES = [
    ("echo op://Dev/feeds-api/credential", True),
    ("grep -rn 'op://' docs/", True),
    ("echo op:\\/\\/Dev/x/y", True),
    ("op read x", True),
    ("git log --oneline", False),
    ("grep -rn 'Example Signer' programs/", False),
]
# Commands whose deny must not echo the configured name they tripped on.
LEAK_CASES = [
    "grep -r 'Example Keys Vault' .",
    "echo ABC123-VAULT-ID",
    "echo 'op://Other/Example Signer/private key'",
    "echo op://Other/Example%20Upgrade%20Key/k",
]
LEAK_NAMES = [n.lower() for n in TEST_VAULTS + TEST_ITEMS]


def _check(failures, label, config, env, cases):
    for cmd, should_block in cases:
        payload = {"tool_name": "Bash", "tool_input": {"command": cmd}}
        blocked = evaluate(payload, env, TEST_CWD, config)[0] == 2
        if blocked != should_block:
            failures.append(
                "  %s: %-50r expected block=%s got block=%s"
                % (label, cmd, should_block, blocked)
            )


def _leaks(message):
    return [n for n in LEAK_NAMES if n in message.lower()]


def _self_test():
    """Built-in cases, run with `--self-test` so it needs no piped stdin.

    Every case reads a real file through the dev config reader, in a
    temporary directory: both keys present, then each way the deny-list read
    can fail, which must fail closed.
    """
    import tempfile

    if dc is None:
        sys.stderr.write("self-test FAILED:\n  the dev config reader did not import\n")
        return 1
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp) / "dev.toml"
        good.write_text(_toml(TEST_VAULTS, TEST_ITEMS), encoding="utf-8")
        config = dc.DevConfig(path=good)
        _check(failures, "both present", config, {}, BASH_CASES)
        for tool, path, should_block in EDIT_CASES:
            payload = {"tool_name": tool, "tool_input": {"file_path": path}}
            blocked = evaluate(payload, {}, TEST_CWD, config)[0] == 2
            if blocked != should_block:
                failures.append(
                    "  %s %-50r expected block=%s got block=%s"
                    % (tool, path, should_block, blocked)
                )
        _, message = evaluate(
            {"tool_name": "Bash", "tool_input": {"command": "op read x"}},
            {},
            TEST_CWD,
            config,
        )
        for phrase in (
            "What tripped: a direct `op`",
            "every agent session and every\nsub-agent",
            "cannot be rotated",
            "Stop here",
        ):
            if phrase not in message:
                failures.append("  deny message lacks %r" % phrase)
        if "deny-list" in message:
            failures.append("  both present: the deny names an unread deny-list")
        for cmd in LEAK_CASES:
            code, message = evaluate(
                {"tool_name": "Bash", "tool_input": {"command": cmd}},
                {},
                TEST_CWD,
                config,
            )
            if code != 2 or _leaks(message):
                failures.append("  %r: no deny, or its message prints a name" % cmd)
        for n, (label, body, override, phrase) in enumerate(CONFIG_CASES):
            path = Path(tmp) / ("case%d.toml" % n)
            if body is not None:
                path.write_text(body, encoding="utf-8")
            env = {dc.ENV_OVERRIDE: str(path)} if override else {}
            broken = dc.DevConfig(path=path)
            _check(failures, label, broken, env, UNREAD_CASES)
            _, message = evaluate(
                {"tool_name": "Bash", "tool_input": {"command": "echo op://a/b/c"}},
                env,
                TEST_CWD,
                broken,
            )
            if phrase not in message or "cannot read its deny-list" not in message:
                failures.append("  %s: the deny does not name %r" % (label, phrase))
            if _leaks(message):
                failures.append("  %s: the deny prints a name" % label)
    if failures:
        sys.stderr.write("self-test FAILED:\n" + "\n".join(failures) + "\n")
        return 1
    total = (
        len(BASH_CASES)
        + len(EDIT_CASES)
        + len(LEAK_CASES)
        + len(CONFIG_CASES) * (len(UNREAD_CASES) + 1)
    )
    sys.stdout.write("self-test OK (%d cases)\n" % total)
    return 0


def main(argv):
    if "--self-test" in argv:
        return _self_test()
    try:
        payload = json.loads(sys.stdin.read())
    except Exception:
        # Fail open: a read or parse problem must never wedge the session.
        return 0
    code, message = evaluate(payload)
    if message:
        sys.stderr.write(message + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
