"""Check the dev config manifest against the code, and the file against both.

A module with no command line of its own: ``dev_config.py check``,
``template`` and ``compare`` load it and call :func:`run`, so the reader every
hook imports stays small.

``.claude/config/dev.manifest.json`` holds one row per key of the untracked
``dev.toml`` (read by ``dev_config.py``): its kind, default, whether it is
required, whether it is ``pinned`` (read once, by the launcher) and a one-line
``desc`` the template prints; an optional ``hint`` replaces the kind's
placeholder on its template line. Launcher-set session state stays keyed by
environment name, in the manifest's ``environment`` list, and ``retired``
lists the environment names the shell profile set before the config moved to
the file.

``check`` reads only committed files, so CI enforces it (a lint hook):

* every getter call names a row: ``dev_config.get`` / ``require`` with a
  literal key anywhere, and, in a file importing the module, any ``get`` /
  ``require`` call (bare, aliased or on an instance) whose literal key starts
  with a manifest section; every key a ``dev_config.py shell`` / ``get``
  command names in the shell init, the Makefile or a skill; and every literal key of a
  ``_dropset_cfg`` call in the shell init, its backslash continuations joined.
  Any other call split across lines is not seen; a non-config call shaped
  like one (``d.get("models.x")``) in an importing file reports an unknown
  key, failing loud rather than open;
* every row is read by a getter;
* every row has a ``desc``: one line, at most 72 characters;
* the committed template equals the one generated from the manifest, byte for
  byte, and, with each commented key line uncommented and its hint replaced by
  a value of the kind, passes the reader's own validation;
* ``[secrets]`` names end in ``_ref`` (the reader's manifest load refuses any
  other, reported as a manifest error);
* no getter call for a pinned key sits outside the launcher's path (the
  shell init).

A row may carry ``retired: true``: nothing may read it (``check`` requires
that, in place of requiring that something does) and the template skips it.
Retiring a key takes two PRs: the one removing the last read marks the row,
a later one deletes it once no checkout reads it.

``compare`` reads the file (the reader's own resolution, or ``--file``): one
line per row the file sets or requires, with its ``desc`` and one status:
``MISSING`` (required and unset; a ``required_unless`` map lifts it while
another key holds that value), ``unset``, ``default``, ``differs from
default``, ``set`` (no default) or ``retired`` (a warning); then each key the
file sets that no row names, as ``UNTRACKED`` (an unknown table named once,
not walked, and any name segment that is not a plain lowercase name masked,
since a rate table's keys are model ids), and each key set only under a retired
alias as ``ALIASED: old is read as new; rename it`` (a warning, no failure).
Only a knob or toggle value is
printed, beside its default; a model id, a rate, a coordinate, a guard name or
a Linear id shows its status alone. For each retired or untracked key set,
the manifests of the worktrees under the base checkout say which still read
it (``still read by <worktrees>``) or that no checkout does; a worktree whose
manifest is missing or unreadable is ``unknown`` and counts as reading every
key. The output names the manifest ``compare`` read.

``compare`` also reads the shell profile (``--profile`` names one file, else
``.zshenv``, ``.zprofile`` and ``.zshrc`` under ``$ZDOTDIR``, else ``$HOME``;
an absent file is clean, any other unreadable one fails as an unreadable
config) and fails on each manifest name it sets or exports, an
``environment`` or ``retired`` name outside a comment: the profile holds one
line, the guarded source of the shell init, and the config lives in the file.
A file the profile sources is not followed. Names only, never a value.

``compare --json`` prints one object instead, for the startup pass's ``config``
step: ``line`` (leading with any missing row or profile name), ``missing``,
``untracked``, ``retired``, ``profile``, ``aliased`` (a list of ``{old, new,
value}``, one per key the file sets only under a retired name; ``value`` is
TOML text for a knob or toggle, else null), ``dead`` (the retired or untracked
keys no checkout reads, which ``dev_config.py drop`` may delete) and ``held``
(the others, each with the worktrees reading it), or ``line`` and ``error`` for
an unreadable file, which carries no ``aliased``.

Exit 0 clean, 1 drift (check), or a missing required row, an untracked key, an
unreadable file or a profile that sets a manifest name (compare), 2 on an unreadable or malformed
manifest. Standard library only. Tests live in ``tests/test_dev_config_check.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import textwrap
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

import dev_config as dc

REPO = Path(__file__).resolve().parents[2]
MANIFEST = dc.CONFIG_DIR / dc.MANIFEST_NAME
TEMPLATE = dc.CONFIG_DIR / dc.TEMPLATE_NAME
#: The command that rewrites the committed template.
REGENERATE = "python3 .claude/tools/dev_config.py template --write"
#: A `desc` is one line of at most this many characters.
DESC_MAX = 72
#: taplo's column width (`cfg/taplo.toml`): no generated line passes it.
WIDTH = 80
SHELL_FILES = (Path(".claude/shell/init.zsh"),)
#: Build files whose recipes call the reader (a default read from the config).
MAKE_FILES = (Path("Makefile"),)
#: Where a pinned key may be read: the launcher builds the launch there.
LAUNCHER_FILES = SHELL_FILES
#: The named, read-only exceptions to the pinned rule, by file and key: the
#: cost check runs in the startup pass, outside any launcher, so none can hand
#: it the model tiers, and a make target defaults its 1Password account from
#: the config. Nothing else gains one.
PINNED_READ_EXCEPTIONS = frozenset(
    {
        *(
            (Path(".claude/tools/fleet_cost.py"), f"models.{tier}")
            for tier in ("advisor", "background", "executor", "helper")
        ),
        # A make target defaults its 1Password account from the config.
        (Path("Makefile"), "secrets.onepassword_account_ref"),
    }
)
PYTHON_DIRS = (Path(".claude/tools"), Path(".claude/hooks"))
SKILLS_DIR = Path(".claude/skills")
#: Files that name every row without reading one.
NOT_READERS = frozenset({"dev_config.py", "dev_config_check.py"})
#: The zsh startup files a login or interactive shell reads, under
#: ``$ZDOTDIR`` else ``$HOME``: each is the profile's to keep clean.
PROFILE_NAMES = (".zshenv", ".zprofile", ".zshrc")

#: Kinds that may carry a default.
DEFAULTED = (dc.KNOB, dc.TOGGLE)
#: Kinds `compare` may print a value of, under --verbose.
SHOWN = (dc.KNOB, dc.TOGGLE)
ENV_NAME = re.compile(r"[A-Z][A-Z0-9_]*[A-Z0-9]")

#: The reader's ``KEY_SHAPE`` with its group made non-capturing, for findall.
KEY = r"[a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)+"
PY_IMPORT = re.compile(r"^\s*(?:import dev_config\b|from dev_config import\b)", re.M)
PY_QUALIFIED = re.compile(rf"""\bdev_config\.(?:get|require)\(\s*["']({KEY})["']""")
#: In an importing file: any get / require call, bare, aliased or on an
#: instance, filtered to keys whose first segment is a manifest section.
PY_ANY = re.compile(rf"""\b(?:get|require)\(\s*["']({KEY})["']""")
#: The keys after a CLI call, up to a redirect, comment or separator. A quote
#: does not stop it: a key may be quoted, and `"$(...)"` already ends at `)`.
CLI_CALL = re.compile(r"""dev_config\.py["']?\s+(?:shell|get)\s+([^\n;|&)`<>#]*)""")
#: The shell init's own reader helper, ``_dropset_cfg <key>...``, whose keys
#: are what it reads.
SHELL_CALL = re.compile(r"""\b_dropset_cfg\s+([^\n;|&)`<>#]*)""")
#: The retired short prefix, as a function / variable name (``_x_``) or an
#: exported name (a bare leading one, never ``.DS_Store``). Written with
#: bracketed letters so this file does not itself hold the spelling.
RETIRED_PREFIX = re.compile(r"_[d][s]_|_[D][S]_|(?<![\w.])[D][S]_(?!Store)")
CLI_KEY = re.compile(rf"(?<![\w.-])({KEY})(?![\w.])")
#: What a profile that still sets a launcher-set name is told to do, beside the
#: failure: the work of the attended chore that removes the line.
PROFILE_HINTS = {
    "CARGO_BUILD_JOBS": (
        "delete that export from the shell profile (the attended profile "
        "chore): the cargo pool's hook sets it from cargo_pool.build_jobs"
    ),
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": (
        "delete that export from the shell profile (the attended profile "
        "chore): every launch sets it from session.autocompact_window"
    ),
}
#: A name segment `compare` may print; any other (a model id) is masked.
PLAIN_NAME = re.compile(r"[a-z_][a-z0-9_]*")


class ManifestError(Exception):
    pass


@dataclass
class Manifest:
    rows: dict[str, dc.Row]
    raw: dict[str, dict]
    environment: set[str]
    retired: set[str] = field(default_factory=set)

    @property
    def sections(self) -> set[str]:
        return {row.top for row in self.rows.values()}

    @property
    def retired_rows(self) -> set[str]:
        """Rows marked ``retired: true``: read nowhere, absent from the template."""
        return {k for k, r in self.raw.items() if r.get("retired")}

    @property
    def names(self) -> set[str]:
        """Every environment name the manifest carries: none is the profile's."""
        return self.environment | self.retired


def load(path: Path) -> Manifest:
    """The reader's rows plus the fields only this check reads, validated."""
    try:
        rows = dc.load_manifest(path)
    except dc.DevConfigError as err:
        raise ManifestError(str(err)) from None
    data = json.loads(path.read_text(encoding="utf-8"))
    raw = {r["key"]: r for r in data["rows"]}
    for key, r in raw.items():
        row = rows[key]
        if not isinstance(r.get("required"), bool):
            raise ManifestError(f"{key}: `required` must be true or false")
        if not isinstance(r.get("pinned", False), bool):
            raise ManifestError(f"{key}: `pinned` is true or false")
        if not isinstance(r.get("retired", False), bool):
            raise ManifestError(f"{key}: `retired` is true or false")
        if row.default is not None and (r["required"] or row.kind not in DEFAULTED):
            raise ManifestError(
                f"{key}: only an optional knob or toggle carries a default"
            )
        unless = r.get("required_unless", {})
        if not isinstance(unless, dict) or (unless and not r["required"]):
            raise ManifestError(f"{key}: `required_unless` is a map on a required row")
        for other in unless:
            if other not in rows:
                raise ManifestError(
                    f"{key}: `required_unless` names {other}, not a row"
                )
    environment: set[str] = set()
    for entry in data.get("environment", []):
        name = entry.get("name") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
            raise ManifestError(f"environment: {name!r} is not an environment name")
        if name in environment:
            raise ManifestError(f"environment: {name} is listed twice")
        environment.add(name)
    retired = data.get("retired", [])
    if not isinstance(retired, list):
        raise ManifestError("retired: a list of environment names")
    for name in retired:
        if not isinstance(name, str) or not ENV_NAME.fullmatch(name):
            raise ManifestError(f"retired: {name!r} is not an environment name")
        if name in environment:
            raise ManifestError(f"retired: {name} is a launcher-set name too")
    if len(set(retired)) != len(retired):
        raise ManifestError("retired: a name is listed twice")
    return Manifest(rows=rows, raw=raw, environment=environment, retired=set(retired))


@dataclass
class Reads:
    """Getter sites per key."""

    getters: dict[str, list[str]] = field(default_factory=dict)
    #: ``path:line`` of each name still carrying the retired prefix.
    prefixed: list[str] = field(default_factory=list)

    def getter(self, key: str, where: str) -> None:
        self.getters.setdefault(key, []).append(where)

    def prefix_sites(self, rel: Path, text: str) -> None:
        for n, line in enumerate(text.splitlines(), 1):
            if RETIRED_PREFIX.search(line):
                self.prefixed.append(f"{rel}:{n}")


def _lines(path: Path, comments: str | None):
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if comments and line.lstrip().startswith(comments):
            continue
        yield n, line


def _cli_keys(line: str, calls: tuple[re.Pattern, ...] = (CLI_CALL,)) -> list[str]:
    return [
        k for call in calls for m in call.finditer(line) for k in CLI_KEY.findall(m[1])
    ]


def _joined(lines):
    """Shell lines with each backslash continuation folded into its first line,
    which keeps that line's number: a reader call may wrap its keys."""
    held: tuple[int, str] | None = None
    for n, line in lines:
        if held:
            n, line = held[0], held[1] + " " + line
            held = None
        if line.endswith("\\"):
            held = (n, line[:-1])
            continue
        yield n, line
    if held:
        yield held


def scan(root: Path, manifest: Manifest) -> Reads:
    reads = Reads()
    for rel in SHELL_FILES:
        if not (root / rel).exists():
            continue
        reads.prefix_sites(rel, (root / rel).read_text(encoding="utf-8"))
        for n, line in _joined(_lines(root / rel, "#")):
            for key in _cli_keys(line, (CLI_CALL, SHELL_CALL)):
                reads.getter(key, f"{rel}:{n}")
    for rel in MAKE_FILES:
        if (root / rel).exists():
            for n, line in _joined(_lines(root / rel, "#")):
                for key in _cli_keys(line):
                    reads.getter(key, f"{rel}:{n}")
    for directory in PYTHON_DIRS:
        for path in sorted((root / directory).glob("*.py")):
            if path.name in NOT_READERS:
                continue
            rel = path.relative_to(root)
            text = path.read_text(encoding="utf-8")
            reads.prefix_sites(rel, text)
            imports = PY_IMPORT.search(text) is not None
            for n, line in enumerate(text.splitlines(), 1):
                where = f"{rel}:{n}"
                keys = PY_QUALIFIED.findall(line)
                if imports:
                    keys += [
                        k
                        for k in PY_ANY.findall(line)
                        if k.partition(".")[0] in manifest.sections
                    ]
                for key in dict.fromkeys(keys):
                    reads.getter(key, where)
    for path in sorted((root / SKILLS_DIR).rglob("*.md")):
        rel = path.relative_to(root)
        reads.prefix_sites(rel, path.read_text(encoding="utf-8"))
        for n, line in _lines(path, None):
            for key in _cli_keys(line):
                reads.getter(key, f"{rel}:{n}")
    return reads


def static_problems(root: Path, manifest: Manifest, reads: Reads) -> list[str]:
    rows = manifest.rows
    problems: list[str] = []
    for site in reads.prefixed:
        problems.append(f"retired prefix: the old short prefix is named ({site})")
    for key in sorted(reads.getters):
        if key not in rows:
            problems.append(f"unknown key: {key} ({reads.getters[key][0]})")
    retired = manifest.retired_rows
    for key, row in sorted(rows.items()):
        getters = reads.getters.get(key, [])
        if key in retired:
            if getters:
                problems.append(f"retired row read: {key} ({getters[0]})")
            continue
        if not getters:
            problems.append(f"stale row: {key} is read nowhere")
        if row.pinned:
            for site in getters:
                where = Path(site.rsplit(":", 1)[0])
                if (where, key) in PINNED_READ_EXCEPTIONS:
                    continue
                if where not in LAUNCHER_FILES:
                    problems.append(
                        f"pinned read: {key} is read outside the launcher ({site})"
                    )
    problems += template_problems(root, manifest)
    problems += tuning_problems(root, manifest)
    return problems


TUNING_DOC = Path("docs/conventions/tuning.md")
TUNING_HEADING = "## What can be tuned"
TUNING_LINE = re.compile(rf"^[-*] `({KEY})`")


def tuning_problems(root: Path, manifest: Manifest) -> list[str]:
    """Every live knob or toggle has a line in the tuning section, and no line
    names a key the manifest no longer lists (a retired row is not live)."""
    try:
        text = (root / TUNING_DOC).read_text(encoding="utf-8")
    except OSError:
        return [f"tuning: {TUNING_DOC} is missing"]
    section: list[str] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("## "):
            inside = line.strip() == TUNING_HEADING
        elif inside:
            section.append(line)
    if not section:
        return [f"tuning: {TUNING_DOC} has no '{TUNING_HEADING}' section"]
    listed = {m.group(1) for m in map(TUNING_LINE.match, section) if m}
    retired = manifest.retired_rows
    live = {
        key
        for key, row in manifest.rows.items()
        if row.kind in DEFAULTED and key not in retired
    }
    problems = [
        f"tuning: {key} has no line in {TUNING_DOC}" for key in sorted(live - listed)
    ]
    problems += [
        f"tuning: {TUNING_DOC} lists {key}, which is no live knob or toggle"
        for key in sorted(listed - live)
    ]
    return problems


def _leaves(data: dict, known: set[str], prefix: tuple[str, ...] = ()) -> list[str]:
    """Each key path the file sets that is no row, printable.

    A row's own table (the rate table) is never searched inside, and an
    unknown table is named once, not walked: a mistyped ``[models.rate]``
    holds model ids as its keys. A segment that is not a plain lowercase name
    prints as ``<key>`` for the same reason.
    """
    out = []
    for name, value in data.items():
        # Segments, never a split of the joined path: a quoted key may hold dots.
        parts = (*prefix, name)
        path = ".".join(parts)
        if path in known:
            continue
        if isinstance(value, dict) and any(k.startswith(path + ".") for k in known):
            out += _leaves(value, known, parts)
        else:
            shown = (p if PLAIN_NAME.fullmatch(p) else "<key>" for p in parts)
            out.append(".".join(shown))
    return out


def _reader(root: Path, manifest: Manifest, path: Path | None) -> dc.DevConfig:
    """A reader over ``path`` that reuses the rows this check already loaded."""
    reader = dc.DevConfig(manifest=root / MANIFEST, path=path)
    reader._rows = manifest.rows
    return reader


# --- the template -----------------------------------------------------------

#: What a commented key line shows in place of a value, fixed per kind.
HINTS = {
    dc.KNOB: "<number>",
    dc.TOGGLE: "<true or false>",
    dc.LINEAR_ID: '"<UUID>"',
    dc.MODEL_ID: '"<model ID>"',
    dc.SECRET_REF: '"op://<vault>/<item>/<field>"',
}
MODEL_HINT = "<model ID>"
#: A stand-in value per hint, for the check that the filled template parses.
FILLS = {
    "<number>": "1",
    "<true or false>": "true",
    '"<UUID>"': '"00000000-0000-0000-0000-000000000000"',
    '"<model ID>"': '"model"',
    '"op://<vault>/<item>/<field>"': '"op://vault/item/field"',
    '"<account>.1password.com"': '"example.1password.com"',
}
COMMENTED_KEY = re.compile(r"# ([a-z_][a-z0-9_]*) = (.+)")
COMMENTED_TABLE = re.compile(r"# (\[.*\])")
COMMENTED_ENTRY = re.compile(r'#   ("<name>",)')
HEADER = (
    "The dev config template, generated from dev.manifest.json by:",
    f"  {REGENERATE}",
    "Edit the manifest, never this file. Copy it to dev.toml beside it, in the",
    "base checkout, and fill in each commented key. dev.toml is git-ignored;",
    "never commit it.",
)


class TemplateError(Exception):
    pass


def _comment(text: str) -> list[str]:
    wrapped = textwrap.wrap(
        text, WIDTH - 2, break_long_words=False, break_on_hyphens=False
    )
    return [f"# {line}" for line in wrapped]


def _status(raw: dict, row: dc.Row) -> str:
    if row.default is not None:
        return ""
    if raw["required"]:
        unless = raw.get("required_unless")
        if unless:
            lifts = [f"{o} is {dc.toml_value(v)}" for o, v in unless.items()]
            return "Required unless " + " or ".join(lifts)
        return "Required, no default"
    if row.kind == dc.TOGGLE:
        return "No default: unset reads as off"
    return "No default"


def _body(key: str, row: dc.Row, hint: str | None = None) -> list[str]:
    name = key.rpartition(".")[2]
    if row.default is not None:
        if not isinstance(row.default, (bool, int, float, str)):
            raise TemplateError(f"{key}: a default is a number, string or boolean")
        return [f"{name} = {dc.toml_value(row.default)}"]
    if row.kind == dc.DENY_LIST:
        return [f"# {name} = [", '#   "<name>",', "# ]"]
    if row.kind == dc.RATE_TABLE:
        fields = (f"# {f} = {HINTS[dc.KNOB]}" for f in sorted(dc.RATE_FIELDS))
        return [f'# [{key}."{MODEL_HINT}"]', *fields]
    return [f"# {name} = {hint or HINTS[row.kind]}"]


def generate(manifest: Manifest) -> str:
    """The template: sections sorted, keys sorted within one, one block per row.

    Sorted by section first so a section's keys stay contiguous: a key three
    parts deep (`fleet.n_agents.task`) opens `[fleet.n_agents]` after every
    key of `[fleet]`, never splitting it into a second `[fleet]` header."""
    blocks: list[list[str]] = []
    section = None
    live = manifest.rows.keys() - manifest.retired_rows
    for key in sorted(live, key=lambda k: (manifest.rows[k].section, k)):
        row, raw = manifest.rows[key], manifest.raw[key]
        if row.section != section:
            section = row.section
            blocks.append([f"[{section}]"])
        desc, status = raw["desc"], _status(raw, row)
        lines = _comment(f"{desc}. {status}." if status else desc)
        if raw.get("note"):
            lines += _comment(f"Note: {raw['note']}")
        blocks[-1] += lines + _body(key, row, raw.get("hint"))
    head = [*(f"# {line}" for line in HEADER), ""]
    return "\n".join(head + ["\n".join(b) + "\n" for b in blocks]).rstrip("\n") + "\n"


def desc_problems(manifest: Manifest) -> list[str]:
    problems = []
    for key in sorted(manifest.raw):
        desc = manifest.raw[key].get("desc")
        if not isinstance(desc, str) or not desc.strip():
            problems.append(f"desc missing: {key} has no `desc`")
        elif "\n" in desc or "\r" in desc:
            problems.append(f"desc invalid: {key} holds a newline")
        elif len(desc) > DESC_MAX:
            problems.append(f"desc invalid: {key} is over {DESC_MAX} characters")
        elif desc.startswith("[") or desc.endswith("."):
            # The first reads as a commented table header, the second doubles
            # the period the generator adds before a status.
            problems.append(f"desc invalid: {key} starts with [ or ends with .")
    return problems


def _filled(text: str) -> str:
    """The template with each commented key line live and its hint a value."""
    out = []
    for line in text.splitlines():
        if (m := COMMENTED_KEY.fullmatch(line)) and (m[2] in FILLS or m[2] == "["):
            line = f"{m[1]} = {FILLS.get(m[2], '[')}"
        elif m := COMMENTED_TABLE.fullmatch(line):
            line = m[1].replace(MODEL_HINT, "model")
        elif m := COMMENTED_ENTRY.fullmatch(line):
            line = '  "name",'
        elif line == "# ]":
            line = "]"
        out.append(line)
    return "\n".join(out) + "\n"


def template_problems(root: Path, manifest: Manifest) -> list[str]:
    problems = desc_problems(manifest)
    if problems:
        return problems
    try:
        want = generate(manifest)
    except TemplateError as err:
        return [f"template: {err}"]
    path = root / TEMPLATE
    try:
        have = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return [f"template unreadable: {TEMPLATE} ({type(err).__name__})"]
    if have != want:
        problems.append(
            f"template stale: {TEMPLATE} is not what the manifest generates;"
            f" run `{REGENERATE}`"
        )
    try:
        data = tomllib.loads(_filled(have))
    except tomllib.TOMLDecodeError:
        return problems + [f"template invalid: {TEMPLATE} does not parse filled in"]
    try:
        for key in sorted(manifest.rows.keys() - manifest.retired_rows):
            if not dc._lookup(data, key)[0]:
                problems.append(f"template gap: {key} is not in {TEMPLATE}")
        _reader(root, manifest, path)._validate(path, data)
    except dc.DevConfigError as err:
        problems.append(f"template invalid: {err}")
    return problems


def _lifted(config: dc.DevConfig, raw: dict) -> bool:
    return any(
        config.get(other) == value
        for other, value in raw.get("required_unless", {}).items()
    )


def profile_paths(environ: dict[str, str]) -> list[Path]:
    """The zsh startup files ``environ`` names, under ``ZDOTDIR`` else
    ``HOME``; none with neither set (a test's bare environment reads none).

    ``$HOME/.zshenv`` is read too when ``ZDOTDIR`` points elsewhere: zsh
    reads it first, and it is where ``ZDOTDIR`` itself is usually set.
    """
    home, zdotdir = environ.get("HOME"), environ.get("ZDOTDIR")
    base = zdotdir or home
    if not base:
        return []
    paths = [Path(base) / name for name in PROFILE_NAMES]
    if zdotdir and home and Path(home) != Path(zdotdir):
        paths.insert(0, Path(home) / ".zshenv")
    return paths


#: A comment: a `#` opening the line or after whitespace.
COMMENT = re.compile(r"(?:^|\s)#.*")


def profile_names(manifest: Manifest, paths: list[Path]) -> list[str]:
    """Each manifest name the files at ``paths`` set or export, sorted.

    A line assigning one (``NAME=``, ``NAME+=``, ``NAME[k]=``, after
    ``export`` or not) or exporting one by name (``export A B``) counts, its
    comment stripped first. An absent file sets none; any other unreadable
    one raises, naming the path, never its text.
    """
    alt = "|".join(map(re.escape, sorted(manifest.names))) or r"(?!)"
    assigned = re.compile(rf"(?<![\w$.{{/-])({alt})(?:\[[^\]]*\])?\+?=")
    exported = re.compile(r"\b(?:export|typeset|declare)\b([^;&|\n]*)")
    name = re.compile(rf"(?<![\w$.{{/=-])({alt})(?!\w)")
    found: set[str] = set()
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as err:
            raise dc.DevConfigError(
                f"profile {path} unreadable ({type(err).__name__})"
            ) from None
        found.update(_profile_line_names(text, assigned, exported, name))
    return sorted(found)


def _profile_line_names(text, assigned, exported, name) -> set[str]:
    found: set[str] = set()
    for line in text.splitlines():
        line = COMMENT.sub("", line)
        found.update(assigned.findall(line))
        for words in exported.findall(line):
            found.update(name.findall(words))
    return found


#: A row's status in ``compare``.
MISSING, UNSET, DEFAULT = "MISSING", "unset", "default"
DIFFERS, SET, RETIRED = "differs from default", "set", "retired"


@dataclass
class Line:
    key: str
    desc: str
    status: str
    shown: str = ""


def compare_report(
    manifest: Manifest, config: dc.DevConfig
) -> tuple[list[Line], list[str]]:
    """``(lines, untracked)``; raises on an unreadable file."""
    data = config.data()
    lines = []
    for key, row in sorted(manifest.rows.items()):
        raw = manifest.raw[key]
        for name in (key, *row.aliases):
            found, value = dc._lookup(data, name)
            if found:
                break
        retired = key in manifest.retired_rows
        # A fallback is the retired key's value seeding this row; this row is
        # still unset, and the retired key's own line says it is retired.
        if not found:
            if not retired:
                miss = raw["required"] and not _lifted(config, raw)
                lines.append(Line(key, raw["desc"], MISSING if miss else UNSET))
            continue
        if retired:
            status = RETIRED
        elif row.default is None:
            status = SET
        else:
            status = DEFAULT if value == row.default else DIFFERS
        shown = ""
        if row.kind in SHOWN and status != RETIRED:
            default = dc.scalar_text(row.default) or "none"
            shown = f"{dc.scalar_text(value)} (default {default})"
        lines.append(Line(key, raw["desc"], status, shown))
    known = set(manifest.rows).union(*(r.aliases for r in manifest.rows.values()))
    return lines, _leaves(data, known)


def aliased_keys(
    manifest: Manifest, config: dc.DevConfig
) -> list[tuple[str, str, str | None]]:
    """``(old, new, value)`` per key the file sets only under a retired alias.

    ``value`` is the TOML text of a knob or toggle, which `set` can write under
    the new name; any other kind is ``None``, never printed (a model id or a
    secret reference), so the rename is the operator's by hand."""
    data = config.data()
    out = []
    for key, row in sorted(manifest.rows.items()):
        if key in manifest.retired_rows or dc._lookup(data, key)[0]:
            continue
        for alias in row.aliases:
            found, value = dc._lookup(data, alias)
            if found:
                try:
                    shown = dc.toml_value(value) if row.kind in SHOWN else None
                except TypeError:  # a date, which `set` cannot write back
                    shown = None
                out.append((alias, key, shown))
                break
    return out


def worktree_readers(keys: list[str], worktrees: Path) -> dict[str, list[str]]:
    """Per key, the worktrees whose manifest holds it un-retired.

    A worktree whose manifest is missing or unreadable is named ``unknown``
    and reads every key. A key counts as held when a row is that key or sits
    under it (an untracked table is named once, so its rows are its members).
    """
    readers: dict[str, list[str]] = {k: [] for k in keys}
    try:
        trees = sorted(p for p in worktrees.iterdir() if p.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        trees = []
    except OSError:
        for names in readers.values():
            names.append(f"{worktrees.name} (unknown)")
        return readers
    for tree in trees:
        try:
            data = json.loads((tree / MANIFEST).read_text(encoding="utf-8"))
            live = {
                r["key"]
                for r in data["rows"]
                if isinstance(r["key"], str) and r.get("retired") is not True
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            for names in readers.values():
                names.append(f"{tree.name} (unknown)")
            continue
        for key, names in readers.items():
            if key in live or any(k.startswith(key + ".") for k in live):
                names.append(tree.name)
    return readers


def default_worktrees() -> Path:
    return dc.base_checkout(dc.tool_root()) / ".claude" / "worktrees"


def _template(args: argparse.Namespace, root: Path, manifest: Manifest) -> int:
    problems = desc_problems(manifest)
    try:
        text = "" if problems else generate(manifest)
    except TemplateError as err:
        problems.append(f"template: {err}")
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    if args.write:
        if getattr(args, "manifest", None):
            print(
                "dev-config: --write rewrites the committed template from the "
                "committed manifest only; drop --manifest",
                file=sys.stderr,
            )
            return 1
        (root / TEMPLATE).write_text(text, encoding="utf-8")
        print(f"dev-config: wrote {TEMPLATE}")
    else:
        print(text, end="")
    return 0


def main(
    argv: list[str] | None = None,
    env=None,
    root: Path = REPO,
    command: str = "check",
) -> int:
    """``dev_config.py check``'s (or ``compare``'s) arguments parsed by its own
    parser (the tests' entry; the command line is ``dev_config.py``'s alone)."""
    return run(dc.build_parser().parse_args([command, *(argv or [])]), env, root)


def run(args: argparse.Namespace, env=None, root: Path = REPO) -> int:
    """The ``template`` or ``check`` subcommand ``dev_config.py`` parsed."""
    try:
        manifest = load(getattr(args, "manifest", None) or root / MANIFEST)
    except (ManifestError, OSError, ValueError) as err:
        print(f"dev-config-check: manifest: {err}", file=sys.stderr)
        return 2
    if args.command == "template":
        return _template(args, root, manifest)
    if args.command == "compare":
        return _compare(args, root, manifest, env)
    problems = static_problems(root, manifest, scan(root, manifest))
    for line in problems:
        print(line)
    print(
        f"dev-config-check: {len(problems)} problem(s) over {len(manifest.rows)} rows"
    )
    return 1 if problems else 0


def _compare(args, root: Path, manifest: Manifest, env) -> int:
    config = _reader(root, manifest, args.file)
    environ = dict(os.environ) if env is None else env
    paths = [args.profile] if args.profile else profile_paths(environ)
    try:
        if args.profile and not args.profile.is_file():
            raise dc.DevConfigError(f"profile {args.profile} is not a file")
        profile = profile_names(manifest, paths)
        lines, untracked = compare_report(manifest, config)
        aliased = aliased_keys(manifest, config)
    except dc.DevConfigError as err:
        if args.json:
            line = f"config: unreadable: {err}"
            print(json.dumps({"line": line, "missing": [], "error": str(err)}))
        else:
            print(f"dev-config-check: {err}", file=sys.stderr)
        return 1
    missing = [x.key for x in lines if x.status == MISSING]
    retired = [x.key for x in lines if x.status == RETIRED]
    summary = (
        f"{len(missing)} required missing, {len(lines)} rows,"
        f" {len(untracked)} untracked, {len(retired)} retired,"
        f" {len(profile)} set in the profile"
    )
    failed = 1 if missing or untracked or profile else 0
    if args.json:
        # One line leading with what fails; names only, never a value.
        lead = f"MISSING {', '.join(missing)}; " if missing else ""
        lead += f"UNTRACKED {', '.join(untracked)}; " if untracked else ""
        lead += f"PROFILE SETS {', '.join(profile)}; " if profile else ""
        out = {"line": f"config: {lead}{summary}", "missing": missing}
        extra = {"untracked": untracked, "retired": retired, "profile": profile}
        # Each optional live row the file omits, with its default (null when
        # the manifest has none) and purpose; the committed default, never
        # the operator's own value.
        extra["unset"] = [
            {
                "key": x.key,
                "default": manifest.rows[x.key].default,
                "desc": x.desc,
            }
            for x in lines
            # A required row that is not MISSING is lifted by `required_unless`
            # and is rightly absent, so only an optional row is reported.
            if x.status == UNSET and not manifest.raw[x.key]["required"]
        ]
        # Each key set only under a retired name; `value` is null when withheld.
        extra["aliased"] = [{"old": o, "new": n, "value": v} for o, n, v in aliased]
        # What `drop` may delete (no checkout reads it) and what holds the rest.
        named = [k for k in retired + untracked if "<key>" not in k]
        readers = worktree_readers(named, args.worktrees or default_worktrees())
        extra["dead"] = [k for k in named if not readers[k]]
        extra["held"] = {k: v for k, v in readers.items() if v}
        print(json.dumps({**out, **extra}))
        return failed
    print(f"dev-config-check: manifest read: {args.manifest or root / MANIFEST}")
    print(f"dev-config-check: {summary}")
    for x in lines:
        tail = f" = {x.shown}" if x.shown else ""
        print(f"{x.status}: {x.key}{tail} -- {x.desc}")
    for old, new, _ in aliased:
        print(f"ALIASED: {old} is read as {new}; rename it")
    for key in untracked:
        print(f"UNTRACKED: {key}")
    for name in profile:
        hint = PROFILE_HINTS.get(name)
        print(f"profile sets: {name}" + (f" -- {hint}" if hint else ""))
    if retired or untracked:
        _print_readers(retired + untracked, args.worktrees or default_worktrees())
    return failed


def _print_readers(keys: list[str], worktrees: Path) -> None:
    readers = worktree_readers(keys, worktrees)
    print(f"worktree manifests read under {worktrees}:")
    for key in keys:
        names = readers[key]
        if "<key>" in key:
            print(f"  {key}: unknown (a masked key matches no manifest row)")
            continue
        now = f"still read by {', '.join(names)}" if names else "no checkout reads it"
        print(f"  {key}: {now}")
