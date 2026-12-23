#!/usr/bin/env python3
"""Search the repo's source, skipping generated and never-search trees.

One measured session made **53 bare** ``grep`` **calls** (the Grep tool was
unavailable that run), each re-spelling ``--include="*.rs" --include="*.ts"`` and
a directory list — 53 command shapes, so 53 chances to re-prompt for permission,
and no two quite alike. Separately, the *hoisted* repo-wide sweep that
``review-pr`` step 5 asks for was **unscoped**, and returned the whole regenerated
SDK surface (a 658-line generated instruction file) that no lens needed.

Both are the same missing thing: one search shape, with one owner for the exclude
list. This tool is that shape. It reduces to a single stable allow-rule prefix
(``Bash(python3 .claude/tools/search_source.py:*)``) no matter how the pattern and
filters vary, and it takes its exclusions from ``review_diff.py`` — the module
that already owns ``DIFF_EXCLUDES`` (the generated families) and
``SEARCH_EXCLUDE_DIRS`` (the trees ``grep -r`` would otherwise walk, since it
does not honor gitignore and ``target/`` alone is multi-GB).

Matching is done in Python rather than by shelling out to ``grep``, for three
reasons: no BSD-vs-GNU flag divergence to reason about, the exclude lists are used
directly instead of being translated into flags, and the output can be **capped
with the truncation stated out loud** rather than silently trimmed (per
``CLAUDE.md`` → "Context economy": a cap nobody is told about reads as
"searched everything").

**Prose is not in the default set**, except under a prose root. A ``--dir``
scoped wholly under ``.claude/skills``, ``.claude/shared`` or ``docs`` adds
``md`` and the other prose extensions on its own; anywhere else, searching
markdown needs ``--ext md`` (or ``--all-text``), and a bare sweep looks only at
the source extensions below, so a string that lives only in a ``.md`` comes
back as a confident ``0 match(es)``. That zero now says so on stderr rather
than reading as absence — one measured run took the bare zero at face value
and fell back to a hand-rolled ``grep``, which is exactly what this tool
exists to replace. An explicit ``--ext`` always wins.

Usage::

    python3 .claude/tools/search_source.py 'WARNING 1' --context 2
    python3 .claude/tools/search_source.py 'fn compute_fill' --ext rs --dir programs,sdk
    python3 .claude/tools/search_source.py 'TODO' --files-only
    python3 .claude/tools/search_source.py '^#' --glob docs/fx-survey.md
    python3 .claude/tools/search_source.py 'pnpm --dir' --ext md   # prose

Options: ``--ext`` (extensions, no dot; default is the source set below),
``--all-text`` (every extension, not just the source set), ``--dir`` (roots to
search under; default the repo root), ``--glob`` (path globs a file must match —
see below), ``--context N`` (lines of context each side), ``--files-only`` (just
the matching paths), ``--fixed`` (treat the pattern as a literal, not a regex),
``--ignore-case``, ``--max N`` (cap on reported matches, default 200),
``--root`` (repo root, default cwd), ``--around LINE [--span N]`` (below).

``--around LINE`` answers the single-file search and its surrounding lines
in one call, where the context clamp would otherwise cost a second
slice-``Read``. Valid only when ``--glob`` / ``--dir`` names exactly one file,
it prints lines ``LINE - span`` to ``LINE + span`` (``--span``, default 15)
with their numbers; the pattern is optional, and a line in the window that
matches it is marked ``path:N:`` while the rest read ``path-N-``, grep's
context convention::

    python3 .claude/tools/search_source.py --around 120 --glob src/lib.rs
    python3 .claude/tools/search_source.py 'fn fill' --around 120 --span 8 \
        --glob src/lib.rs

``--ext``, ``--dir`` and ``--glob`` each take a comma-separated list **and**
accumulate across repetitions, so ``--ext ts,tsx`` and ``--ext ts --ext tsx``
are the same request. They were not always: argparse's default ``store`` kept
only the last occurrence, so the repeated spelling searched ``tsx`` alone and
reported a clean ``0 match(es)`` — a false negative indistinguishable from a
true one, on the tool ``review-pr`` leans on to prove repo-wide negatives.
Passing one of them *empty* is now refused rather than silently widening the
search back to the default. ``--dir`` likewise refuses a **file** path: a file
clears the existence check, becomes a dead walk root, and the run then prints a
confident ``0 match(es)`` — the same false-negative class, hit twice in one
session before a third call found what was there all along. A ``--glob``
brace group (``src/{lib,main}.rs``) expands to its alternatives, and its
commas are not list separators.

``--context`` is reported on, not just honored. When a context sweep spans more
than a handful of files, or piles up in a single one, the summary says so: the
narrowness rule is well documented and still gets missed at the moment of
typing, so the reminder is attached to the result where it sits beside the cost
it describes.

``--dir`` and ``--glob`` narrow along different axes, and the gap between them
was measured: getting the section map of **three named docs** cost 3.0k because
``--dir docs --ext md`` was the narrowest scope available, so it returned all
~200 headings across 18 files — ~60 of them from one architecture spec nobody
wanted. ``--dir`` picks *subtrees*; ``--glob`` picks *files*::

    --glob docs/fx-survey.md,docs/node/model.md    # exactly these two
    --glob 'programs/**/state.rs'               # by shape, at any depth
    --glob '*.toml'                             # a bare pattern also
                                                # matches on basename

A ``--glob`` run searches **every** extension unless ``--ext`` / ``--all-text``
is passed explicitly. The default source-extension set is a heuristic for "I
don't know which files"; naming a file already answers that, and silently
dropping the file the caller named — because ``.md`` isn't in the source set —
is precisely the under-report this tool's truncation reporting exists to
prevent. The exclude lists still apply: a glob cannot reach into ``target/`` or
a generated family.

Prints plain ``path:line:text`` lines — the shape a reader already knows from
``grep -n`` — then a one-line summary on stderr. When the cap truncates, the
summary says how many matches were dropped.

Standard library only. A Python skill-tool under ``.claude/tools/`` —
deliberately **not** a Cargo workspace member (see ``CLAUDE.md`` → "Skill
tooling"). Tests live in ``tests/test_search_source.py``, run via
``make tools-tests``.
"""

from __future__ import annotations

import argparse
import posixpath
import re
import sys
from pathlib import Path

from review_diff import DIFF_EXCLUDES, SEARCH_EXCLUDE_DIRS

# Sentinel for "the caller expressed no preference", so `search` can apply the
# same default the CLI does. A plain `SOURCE_EXTENSIONS` default could not tell
# an explicit pass from an omission, which let the library and the CLI disagree
# about a `--glob`ed `.md` — the library silently dropped the named file.
DEFAULT_EXTENSIONS = object()

# The extensions "source" means by default. Deliberately excludes `.md` — a doc
# search is a different question, and mixing prose into a symbol sweep is what
# made the unscoped hoisted grep noisy. Pass `--ext md` or `--all-text` for docs.
#
# That exclusion is a design choice, but it is also a trap, so it is announced:
# a bare sweep for a string that lives only in prose returns a confident
# `0 match(es)` that means "not in the source set", not "not in the repo". One
# measured run read that as absence and fell back to a bare `grep` — the very
# thing this tool replaces. `print_result` now says so whenever a defaulted run
# comes back empty.
#
# `mjs` / `cjs` are here because their absence was a silent under-report of the
# same shape: a sweep for a symbol present six times in a `.mjs` config file
# returned zero hits, and ESM/CJS config files are ordinary source in this repo.
SOURCE_EXTENSIONS = (
    "rs",
    "ts",
    "tsx",
    "js",
    "jsx",
    "mjs",
    "cjs",
    "py",
    "toml",
    "json",
    "yml",
    "yaml",
    "sql",
    "sh",
)

# Default cap on reported matches. High enough that an ordinary symbol sweep is
# never truncated, low enough that a pattern matching half the repo can't dump it
# into context.
DEFAULT_MAX = 200

# A file this large is a generated or vendored blob whatever its extension says.
MAX_FILE_BYTES = 2_000_000

# A matched line longer than this is truncated. Real source lines sit well
# under it; what runs past are minified bundles and embedded data URIs, where
# the whole line can cost thousands of tokens to answer a yes/no question.
MAX_LINE_CHARS = 400


class SearchSourceError(Exception):
    """A user-facing failure: surfaced to stderr, exits non-zero."""


def accumulate_flag(values: list[str] | None) -> tuple[str, ...] | None:
    """Flatten a repeatable comma-separated flag into one ordered tuple.

    ``--ext ts --ext tsx`` and ``--ext ts,tsx`` name the same request, so both
    spellings have to reach the search as ``("ts", "tsx")``. They did not:
    argparse's default ``store`` kept only the **last** occurrence, so the
    repeated form searched ``tsx`` alone and reported a clean
    ``0 match(es) in 0 file(s)`` with grep's non-zero exit — a false negative
    **indistinguishable from a true one**, on the very tool `CLAUDE.md`
    prescribes for proving a repo-wide negative (`review-pr`'s straggler and
    uniqueness sweeps exist to do exactly that, and would have shipped a
    dangling reference without a word of warning).

    Returns ``None`` only when the flag was never given, so a caller can still
    distinguish "unset" from "given, but empty" and refuse the latter loudly
    rather than silently widening the search.

    A comma **inside braces** is not a separator: ``--glob '{a,b}.py'`` stays
    one pattern for `expand_braces`, where a naive split handed the matcher
    ``{a`` and ``b}.py`` — two patterns that name nothing.
    """
    if values is None:
        return None
    out: list[str] = []
    for value in values:
        for part in _split_top_level_commas(value):
            part = part.strip()
            # Drop repeats, preserving first-seen order: `--ext ts --ext ts,tsx`
            # is a plausible thing to type and must not search `ts` twice.
            if part and part not in out:
                out.append(part)
    return tuple(out)


def _split_top_level_commas(value: str) -> list[str]:
    """``value`` split on the commas outside any ``{…}`` group.

    A ``{`` never closed groups nothing, so the tail from the last top-level
    comma falls back to a plain split: a typo'd ``foo{,a.py,b.py`` must not
    swallow the two real paths, nor ``src/{lib,main}.rs,x{`` lose its group.
    """
    parts: list[str] = []
    depth = 0
    start = 0
    for index, char in enumerate(value):
        if char == "{":
            depth += 1
        elif char == "}" and depth:
            depth -= 1
        elif char == "," and not depth:
            parts.append(value[start:index])
            start = index + 1
    if depth:
        return parts + value[start:].split(",")
    parts.append(value[start:])
    return parts


def expand_braces(pattern: str) -> list[str]:
    """Every alternative of a shell-style brace glob, in order.

    ``src/{lib,main}.rs`` is ``src/lib.rs`` and ``src/main.rs``; groups nest
    and multiply (``{a,b}/{c,d}`` is four). Two sessions spent retries on a
    brace glob that `_glob_to_regex` escaped literally, so it matched nothing
    with no hint why. A ``{`` with no matching ``}``, or a group with no
    top-level comma (``{x}``), is left literal, as Bash leaves it.
    """
    depth = 0
    open_at = -1
    for index, char in enumerate(pattern):
        if char == "{":
            if depth == 0:
                open_at = index
            depth += 1
        elif char == "}" and depth:
            depth -= 1
            if depth == 0:
                inner = pattern[open_at + 1 : index]
                options = [o.strip() for o in _split_top_level_commas(inner)]
                if len(options) < 2:
                    continue
                head, tail = pattern[:open_at], pattern[index + 1 :]
                expanded: list[str] = []
                for option in options:
                    for rest in expand_braces(head + option + tail):
                        if rest not in expanded:
                            expanded.append(rest)
                return expanded
    return [pattern]


def expand_glob_braces(globs: tuple[str, ...] | None) -> tuple[str, ...] | None:
    """`expand_braces` over a flattened ``--glob`` tuple, first-seen order.

    An empty alternative (``{,}``) is dropped, so a glob that expands to
    nothing reaches `run`'s "given no patterns" refusal.
    """
    if globs is None:
        return None
    out: list[str] = []
    for glob in globs:
        for pattern in expand_braces(glob):
            if pattern and pattern not in out:
                out.append(pattern)
    return tuple(out)


def excluded_dir_names() -> set[str]:
    """Directory **base names** never descended into.

    Both lists contribute. From ``DIFF_EXCLUDES`` the directory-shaped entries
    reduce to their last segment, so excluding ``sdk/ts/src/generated`` also
    covers its Rust sibling — wider than the diff exclude, and correct here,
    since a search wants no generated tree at all.
    """
    names = set(SEARCH_EXCLUDE_DIRS)
    for entry in DIFF_EXCLUDES:
        basename = entry.rsplit("/", 1)[-1]
        if "." not in basename:
            names.add(basename)
    return names


def excluded_file_names() -> set[str]:
    """File base names never searched — the file-shaped generated families."""
    names = set()
    for entry in DIFF_EXCLUDES:
        basename = entry.rsplit("/", 1)[-1]
        if "." in basename:
            names.add(basename)
    return names


def iter_files(
    roots: list[Path],
    extensions: tuple[str, ...] | None,
    oversized: list[Path] | None = None,
    globs: tuple[str, ...] | None = None,
    base: Path | None = None,
    stats: dict | None = None,
):
    """Yield searchable files under ``roots``, pruning excluded trees.

    ``extensions`` of ``None`` means every extension (``--all-text``); a symlink
    is skipped rather than followed, so a link into ``target/`` cannot smuggle a
    pruned tree back in.

    Files over :data:`MAX_FILE_BYTES` are skipped and appended to ``oversized``
    when a list is given, so the caller can *say* it skipped them rather than
    silently under-reporting.

    **Filter order is load-bearing**, which is why ``globs`` is applied here
    rather than by the caller. It runs *before* the extension and size checks so
    that:

    * ``oversized`` only ever names a file the glob actually selected — a
      ``--glob docs/*.md`` run must not report skipping some huge ``.wasm`` it
      never intended to read; and
    * ``stats["glob_hits"]`` counts files the **glob** matched, independently of
      how many survived ``extensions``. Without that split, "the glob matched
      nothing" and "``--ext`` filtered out everything the glob matched" are
      indistinguishable, and the caller blames a path typo for an extension
      mismatch.
    """
    skip_dirs = excluded_dir_names()
    skip_files = excluded_file_names()
    suffixes = {f".{e.lower().lstrip('.')}" for e in extensions} if extensions else None

    def relative(path: Path) -> str:
        if base is None:
            return path.name
        try:
            return str(path.relative_to(base))
        except ValueError:
            return str(path)

    stack = list(roots)
    while stack:
        current = stack.pop()
        try:
            entries = sorted(current.iterdir())
        except (OSError, PermissionError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in skip_dirs:
                    stack.append(entry)
                continue
            if not entry.is_file():
                continue
            if entry.name in skip_files:
                continue
            if globs is not None and not path_matches_globs(relative(entry), globs):
                continue
            if stats is not None:
                stats["glob_hits"] = stats.get("glob_hits", 0) + 1
            if suffixes is not None and entry.suffix.lower() not in suffixes:
                continue
            try:
                if entry.stat().st_size > MAX_FILE_BYTES:
                    if oversized is not None:
                        oversized.append(entry)
                    continue
            except OSError:
                continue
            yield entry


def path_matches_globs(rel_path: str, globs: tuple[str, ...]) -> bool:
    """Whether ``rel_path`` (repo-relative, ``/``-separated) matches any glob.

    Two conveniences, both because a caller reaches for ``--glob`` to *name*
    files rather than to write a precise pattern:

    * ``**`` is honored across separators — ``programs/**/state.rs`` matches at
      any depth — which plain :func:`fnmatch.fnmatchcase` does not do, since its
      ``*`` already spans ``/``. Translating the pattern ourselves keeps a
      single-star segment from silently behaving like a double-star one.
    * A pattern with **no** separator is also tried against the basename, so
      ``--glob '*.toml'`` finds them at any depth instead of only at the root.
    """
    for raw in globs:
        pattern = raw.strip().strip("/")
        if not pattern:
            continue
        if re.fullmatch(_glob_to_regex(pattern), rel_path):
            return True
        if "/" not in pattern and re.fullmatch(
            _glob_to_regex(pattern), rel_path.rsplit("/", 1)[-1]
        ):
            return True
    return False


def _glob_to_regex(pattern: str) -> str:
    """Translate a path glob to a regex where ``*`` stops at a separator.

    ``fnmatch`` maps ``*`` to ``.*``, which crosses ``/`` — so ``docs/*.md``
    would match ``docs/a/b.md``. Here ``*`` is ``[^/]*``, ``?`` is a single
    non-separator character, and ``**`` spans separators **only when it is a
    whole path segment** (``a/**/b``, a leading ``**/``, a trailing ``/**``).

    That last condition matters: a mid-segment ``docs/fx**.md`` is *not* a
    globstar, and treating it as one would make it match ``docs/fx/a/b.md`` —
    silently contradicting the "stops at a separator" promise above. Bash's
    ``globstar``, gitignore, and ``pathlib`` all degrade a non-boundary ``**``
    to a single ``*``, so this does too.

    Character classes (``[ab]``) are **not** supported — their characters are
    escaped literally. A pattern using them matches nothing, which the caller
    surfaces as "matched no files" rather than silently returning an empty
    result. Multi-option brace groups (``{ts,tsx}``) never reach here from
    `run`, which expands them with `expand_braces` first; a single-option or
    unbalanced brace does, and is escaped literally.
    """
    out: list[str] = []
    i = 0
    while i < len(pattern):
        char = pattern[i]
        if char == "*":
            if pattern[i : i + 2] == "**":
                at_segment_start = i == 0 or pattern[i - 1] == "/"
                after = pattern[i + 2 : i + 3]
                at_segment_end = after in ("", "/")
                if at_segment_start and at_segment_end:
                    # `a/**/b` should also match `a/b`, so swallow the trailing
                    # slash into the optional group rather than requiring an
                    # empty segment.
                    if after == "/":
                        out.append("(?:.*/)?")
                        i += 3
                    else:
                        out.append(".*")
                        i += 2
                    continue
                # Not a whole segment: degrade to a single `*`, consuming both
                # stars so the second isn't re-read as another wildcard.
                out.append("[^/]*")
                i += 2
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(char))
        i += 1
    return "".join(out)


def build_matcher(pattern: str, fixed: bool, ignore_case: bool):
    """Compile the pattern, or raise a readable error for a bad regex."""
    flags = re.IGNORECASE if ignore_case else 0
    text = re.escape(pattern) if fixed else pattern
    try:
        return re.compile(text, flags)
    except re.error as exc:
        raise SearchSourceError(
            f"invalid pattern {pattern!r}: {exc} (pass --fixed to search it literally)"
        ) from exc


#: Separators that mean "alternation" in one dialect or another. `\|` is BRE's
#: (and a literal pipe in Python's), `|` is Python's own — a pattern using the
#: first while this tool compiles the second is the failure the zero-result probe
#: below exists to catch.
_BRE_ALTERNATION = r"\|"


#: Line-start markers that unambiguously introduce a COMMENT rather than a
#: declaration: Rust doc comments, C-family `//`, `%` (TeX), `;` (Lisp / ini).
#: A section map containing one of these as a branch stops being a map — in a
#: comment-dense file it matches most of the content.
#:
#: `#` is handled separately below because it is genuinely ambiguous, and `*` is
#: omitted entirely: anchored `^*` is an invalid-looking quantifier far more often
#: than a block-comment continuation, so judging it would misfire.
COMMENT_MARKERS = ("///", "//!", "//", "%", ";")

#: Extensions whose files are prose, so an anchored `^#` in them is a markdown
#: heading — the document's declaration shape — rather than a comment marker.
PROSE_EXTENSIONS = ("md", "markdown", "txt", "rst")

#: Trees whose files are prose by design. A ``--dir`` scoped wholly under them
#: adds :data:`PROSE_EXTENSIONS` to the default set, so a skill or convention
#: search finds its markdown without ``--ext md``: one session re-ran four
#: such searches because the bare form skipped exactly the files it scoped to.
PROSE_ROOTS = (".claude/skills", ".claude/shared", "docs")


def in_prose_roots(dirs: tuple[str, ...] | list[str] | None) -> bool:
    """Whether every ``--dir`` is a prose root or lies under one.

    ``all``, not ``any``: a mixed scope (``docs,programs``) keeps the source
    set, so markdown never leaks into a symbol sweep of the source half — and
    that run's summary still says prose was skipped.
    """
    if not dirs:
        return False
    for name in dirs:
        norm = posixpath.normpath(name)
        if not any(norm == r or norm.startswith(r + "/") for r in PROSE_ROOTS):
            return False
    return True


#: A branch shaped like a section map's — anchored at line start. Only anchored
#: branches are judged, because an unanchored `#` is an ordinary substring search
#: (a fragment, a channel name) and warning on those would fire constantly.
_ANCHORED_BRANCH = "^"


def is_prose_scope(
    all_text: bool,
    exts: tuple[str, ...] | list[str] | None,
    globs: tuple[str, ...] | list[str] | None,
) -> bool:
    """Whether the scope names prose, so ``^#`` is a heading rather than a comment.

    **``--glob`` counts, and leaving it out was a bug.** The inference originally
    read only ``--all-text`` and ``--ext``, so mapping a doc by path —
    ``--glob 'docs/ci/README.md'``, which names markdown about as unambiguously as a
    scope can — was refused for using the one pattern that is *correct* there.
    A false refusal is worse than a missing one: the rule's own advice is to
    re-ask a refused search, so it sends the caller looking for a narrower
    pattern that does not exist.

    ``any``, not ``all``, matching how ``--ext`` already behaved: a mixed scope
    resolves in favor of allowing the pattern, and ``--force-comments`` remains
    for the genuinely ambiguous case.
    """
    if all_text:
        return True
    for ext in exts or ():
        if ext.lstrip(".") in PROSE_EXTENSIONS:
            return True
    for glob in globs or ():
        # The suffix of the glob's last path segment, so `docs/**/*.md` and a
        # bare `docs/ci/README.md` both read as markdown.
        tail = glob.rsplit("/", 1)[-1]
        if "." in tail and tail.rsplit(".", 1)[-1] in PROSE_EXTENSIONS:
            return True
    return False


def comment_marker_branches(pattern: str, prose: bool = False) -> list[str]:
    """Anchored comment-marker branches in ``pattern``, in order.

    A section map wants the **declaration** shape only. A marker that
    *introduces* a declaration is not the declaration — a Rust `///` sits
    immediately above the item it documents, which is exactly why it reads as part
    of it and keeps getting included.

    Measured twice: a 563-line `Makefile` mapped with
    ``^[a-zA-Z0-9_-]*:|^# |^##`` returned every comment line in a file that is
    mostly prose comments (≈5.4k, that session's largest single result), and a
    Rust test file mapped with a pattern including ``^///`` and ``^//!`` came back
    about as large as the region the map was meant to help choose.

    The rule was already written in two places and violated by sessions that had
    read it, which is why this is a check rather than more prose.

    **Two shapes are deliberately NOT flagged, and both would be wrong to flag.**
    ``^#[`` is a Rust **attribute** — ``^#[test]`` is part of the declaration
    shape a Rust map wants, not a comment. And on a prose sweep ``^#`` is the
    *correct* declaration shape, since a markdown heading is a document's
    declaration; ``prose`` says so, and it is set when the caller asked for
    markdown or for all text.

    Returns ``[]`` for a single-branch pattern whatever it contains: one anchored
    ``^///`` is a deliberate search for doc-comment lines, and only an
    *alternation* is a section map.
    """
    # Left-strip only: a TRAILING space is part of the branch and distinguishes
    # `^# ` from `^#`, so the refusal must quote back what was actually written.
    branches = [raw.lstrip() for raw in pattern.split("|")]
    if len(branches) < 2:
        return []
    found = []
    for branch in branches:
        if not branch.startswith(_ANCHORED_BRANCH):
            continue
        # Escapes are stripped before the comparison, not just leading ones. A
        # caller writing `^#\[test\]` has escaped the bracket for the regex, and
        # testing the raw text would miss the `#[` and misfire on the one Rust
        # shape that most needs to be allowed.
        body = branch[len(_ANCHORED_BRANCH) :].replace("\\", "")
        if body.startswith("#"):
            # A Rust attribute, or a heading on a prose sweep: both are
            # declarations. Anything else starting `#` is a comment.
            if not body.startswith("#[") and not prose:
                found.append(branch)
            continue
        if body.startswith(COMMENT_MARKERS):
            found.append(branch)
    return found


#: What an anchored branch starts with when it is reaching for an INDENTED line:
#: literal spaces or a tab, or the regex spellings of either.
_INDENT_STARTS = (" ", "\t", "\\s", "\\t", "[ ", "[\\t")


def indented_declaration_branches(pattern: str) -> list[str]:
    """Anchored branches in ``pattern`` that match an indented line, in order.

    The sibling of :func:`comment_marker_branches`, enforcing the other half of
    the same documented rule — anchor a section map at column zero, never add a
    leading-space alternative. In a unittest file every method is indented, so
    ``^    def `` turned a map of about six classes into a listing of about fifty
    methods (≈1.6k, the third-largest result of its session) — the Python form of
    the Rust ``^ *fn`` that dumps a whole ``#[cfg(test)]`` module.

    Single-branch patterns are never flagged: a lone ``^    def `` is a deliberate
    search for indented methods, and only an *alternation* is a section map.
    Nor is an OPTIONAL indent (``^ *``, ``^\\s*$``, ``^[ \\t]?``): it also
    matches column zero, so it is not reaching past the declarations.
    """
    branches = [raw.lstrip() for raw in pattern.split("|")]
    if len(branches) < 2:
        return []
    found = []
    for branch in branches:
        if not branch.startswith(_ANCHORED_BRANCH):
            continue
        body = branch[len(_ANCHORED_BRANCH) :]
        if not body.startswith(_INDENT_STARTS):
            continue
        # Where the first indent token ends: a class, an escape, or one char.
        if body.startswith("["):
            end = body.find("]") + 1 or len(body)
        elif body.startswith("\\"):
            end = 2
        else:
            end = 1
        quantifier = body[end:]
        if quantifier.startswith(("*", "?", "{0", "{,")):
            continue
        found.append(branch)
    return found


#: The longest bare word the prefix-collision probe considers "short". Measured:
#: ``pyth`` matched every ``python3`` recipe line in the Makefile and ~40
#: ``Python`` doc comments repo-wide, ≈6k across two calls, before ``\\bpyth\\b``
#: answered on the third. Longer tokens rarely sit inside a common word.
SHORT_TOKEN_CHARS = 6

_BARE_WORD = re.compile(r"^[A-Za-z0-9_]+$")


def short_token_branches(pattern: str) -> list[str] | None:
    """The branches of ``pattern`` when EVERY one is a short bare word, else None.

    Only that shape is probed, which keeps the second search rare: a pattern with
    any regex syntax, anchoring or a long branch has already said what it means.
    """
    branches = pattern.split("|")
    if all(_BARE_WORD.match(b) and len(b) <= SHORT_TOKEN_CHARS for b in branches):
        return branches
    return None


def case_blind_pattern(pattern: str, fixed: bool = False) -> bool:
    """Whether ``pattern`` holds letters but no uppercase ones.

    Escape sequences are dropped first, so ``\\b`` / ``\\S`` / ``\\W`` don't count:
    they are syntax, not the caller's choice of case — except under ``fixed``,
    where a backslash is literal text. Outside ``fixed``, a pattern with a
    character class is never case-blind: ``[a-z]`` is a deliberate choice, not
    an oversight — though an escaped ``\\[`` is a literal bracket, not a class.
    """
    letters = pattern if fixed else re.sub(r"\\.", "", pattern)
    if not fixed and "[" in letters:
        return False
    return any(ch.islower() for ch in letters) and not any(
        ch.isupper() for ch in letters
    )


def frontmatter_end(lines: list[str]) -> int:
    """Index of the closing ``---`` of a leading YAML frontmatter block, or -1."""
    if not lines or lines[0].strip() != "---":
        return -1
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            return index
    return -1


def first_alternation_branch(pattern: str) -> str | None:
    """The first branch of ``pattern``'s alternation, or None if it has none.

    Only the ``\\|`` form is probed. A plain ``|`` already means alternation to
    this tool, so a zero result from one is an ordinary absence and re-probing it
    would fire on almost every empty search — the point is to catch the pattern
    whose separator did NOT do what the caller intended.

    Returns None for a branch that is empty or that still holds a
    special regex character this cannot reason about, so the probe stays a cheap
    literal check rather than a second guess.

    **Anchors are exempt from that exclusion, and excluding them defeated the
    probe on its main case.** ``^`` and ``$`` mean the same thing in BRE and in
    Python, so probing ``^fn `` asks exactly the intended question — whereas the
    grouping and quantifier metacharacters do differ (BRE reads a bare ``(`` as a
    literal, Python as a group), which is why those still disqualify a branch. A
    section map is anchored by construction, and a section map is the pattern most
    likely to be written with BRE separators in the first place, so the original
    exclusion list silenced the hint precisely where it was needed. Measured: a
    ``\\|``-separated map returned a bare zero and cost a round to re-derive.

    An anchor mid-branch is still safe: BRE treats it as a literal there while
    Python treats it as an anchor that cannot match, so the probe finds nothing
    and stays silent — no worse than not probing.
    """
    if _BRE_ALTERNATION not in pattern:
        return None
    branch = pattern.split(_BRE_ALTERNATION, 1)[0].strip()
    if not branch or any(ch in branch for ch in "|()[]{}*+?"):
        return None
    return branch


def alternation_hint(pattern: str) -> str:
    """``pattern`` with BRE alternation rewritten as Python's, for the advisory.

    Shown rather than described: the correction is one character per separator,
    and a caller who is handed the fixed pattern can re-issue it directly instead
    of re-deriving it from a rule about dialects.
    """
    return pattern.replace(_BRE_ALTERNATION, "|")


def search(
    pattern: str,
    root: Path,
    dirs: list[str] | None = None,
    extensions: tuple[str, ...] | None = DEFAULT_EXTENSIONS,
    context: int = 0,
    fixed: bool = False,
    ignore_case: bool = False,
    limit: int = DEFAULT_MAX,
    globs: tuple[str, ...] | None = None,
    skip_frontmatter: bool = False,
) -> dict:
    """Search and return ``{matches, files, total, truncated}``.

    ``skip_frontmatter`` drops matches inside a markdown file's leading YAML
    block and counts them in ``frontmatter_skipped``. A skill's ``description``
    is one line of up to ~1,000 characters, so any rule word it contains returns
    ~300 tokens for that single hit — and no narrower pattern or ``--context 0``
    can fix it, because the match line itself is what is fat.

    ``total`` counts every match found, ``matches`` holds at most ``limit`` of
    them, and ``truncated`` is the difference — reported so a capped result is
    never mistaken for a complete one.

    ``globs`` narrows to files whose repo-relative path matches one of them; it
    composes with ``dirs`` (a file must satisfy both) and is applied *after* the
    exclude lists, so it can never reach into a pruned tree.

    Left at :data:`DEFAULT_EXTENSIONS`, ``extensions`` resolves to the source set
    — except under ``globs``, where it resolves to *every* extension: a named
    glob has already answered "which files?", and applying the source-extension
    heuristic on top would silently drop a ``.md`` the caller asked for by name.
    Pass an explicit tuple (or ``None``) to override either way.
    """
    # Remember that the caller expressed no preference *before* resolving it, so
    # an empty result can distinguish "searched everywhere and found nothing"
    # from "never looked outside the source set".
    defaulted = extensions is DEFAULT_EXTENSIONS
    prose_widened = False
    if extensions is DEFAULT_EXTENSIONS:
        if globs:
            extensions = None
        elif in_prose_roots(dirs):
            extensions = SOURCE_EXTENSIONS + PROSE_EXTENSIONS
            prose_widened = True
        else:
            extensions = SOURCE_EXTENSIONS
    narrowed_by_default = defaulted and extensions is not None and not prose_widened

    matcher = build_matcher(pattern, fixed, ignore_case)

    base = root.resolve()
    if not base.is_dir():
        # A wrong --root would otherwise be silent: `iter_files` swallows the
        # `iterdir` OSError, so the run prints "0 match(es)" and exits 1 — a
        # "searched everything, found nothing" of exactly the kind this tool's
        # truncation reporting exists to prevent.
        raise SearchSourceError(f"--root is not a directory: {root}")

    if dirs:
        roots = []
        for name in dirs:
            candidate = (root / name).resolve()
            if not candidate.exists():
                raise SearchSourceError(f"no such directory: {name}")
            if not candidate.is_dir():
                # A *file* path clears `exists()`, becomes a walk root, and then
                # `iter_files` swallows the `iterdir` OSError — so the run prints
                # a confident `0 match(es)`. One session passed a file to --dir
                # twice and read both zeros as "the identifier is absent" before
                # a third call found it. Same silent-wrong-answer class as the
                # repeated-flag defect, and the same fix: refuse, and name the
                # flag that does what was meant.
                raise SearchSourceError(
                    f"--dir takes a directory, but {name} is a file — scope the "
                    f"walk with the containing directory, or name the file with "
                    f"--glob {name}"
                )
            # Containment. `Path("/repo") / "/etc"` is `/etc`, so without this an
            # absolute (or `../..`) --dir searches outside the tree and prints
            # matching *lines* from it. This tool reduces to one blanket
            # allow-rule, so a --dir that escaped the tree would turn that rule
            # into an unbounded host-filesystem read behind a single approval.
            if not candidate.is_relative_to(base):
                raise SearchSourceError(
                    f"--dir must stay under --root ({base}): {name} resolves to "
                    f"{candidate}"
                )
            roots.append(candidate)
        # Drop a root nested inside another, and any duplicate, so an overlapping
        # --dir can't walk the same tree twice and double-count every match.
        roots = [
            c
            for c in dict.fromkeys(roots)
            if not any(c != other and c.is_relative_to(other) for other in roots)
        ]
    else:
        roots = [base]

    def relative(path: Path) -> str:
        try:
            return str(path.relative_to(base))
        except ValueError:
            return str(path)

    matches: list[dict] = []
    files: list[str] = []
    total = 0
    scanned = 0
    oversized: list[Path] = []
    stats: dict = {"glob_hits": 0}
    frontmatter_skipped = 0
    for path in iter_files(roots, extensions, oversized, globs, base, stats):
        scanned += 1
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        fence = (
            frontmatter_end(lines)
            if skip_frontmatter
            and path.suffix.lstrip(".").lower() in ("md", "markdown")
            else -1
        )
        hit_in_file = False
        for index, line in enumerate(lines):
            if not matcher.search(line):
                continue
            if index <= fence:
                frontmatter_skipped += 1
                continue
            total += 1
            hit_in_file = True
            if len(matches) < limit:
                entry = {"path": relative(path), "line": index + 1, "text": line}
                if context:
                    lo = max(0, index - context)
                    hi = min(len(lines), index + context + 1)
                    entry["context"] = lines[lo:hi]
                    entry["context_start"] = lo + 1
                matches.append(entry)
        if hit_in_file:
            files.append(relative(path))

    files.sort()
    matches.sort(key=lambda m: (m["path"], m["line"]))

    # A *fourth* way a globbed run can under-report, and the one that reads
    # most like a typo: the glob names a path that really is there, and the
    # exclude lists prune it. `--glob sdk/idl/dropset.json` is the live case —
    # a generated family, so it is answered "matched no files", which sends the
    # reader off to re-check a path sitting in plain sight. Resolving only
    # wildcard-free patterns keeps this to one `stat` apiece and no second walk.
    #
    # Computed whenever globs were given, NOT only when nothing matched. Since
    # globs accumulate, `--glob live.rs --glob sdk/idl/dropset.json` is now the
    # encouraged spelling, and there the run *does* scan something — so keying
    # this on an empty result would let the pruned path vanish behind the
    # matched one. That is the same indistinguishable-false-negative shape this
    # diagnostic exists to kill, so it must survive a partial match.
    pruned: list[str] = []
    if globs:
        excluded_files = excluded_file_names()
        excluded_dirs = excluded_dir_names()
        for pattern in globs:
            if "*" in pattern or "?" in pattern:
                continue
            candidate = base / pattern
            if not candidate.exists():
                continue
            try:
                parts = candidate.resolve().relative_to(base).parts
            except ValueError:
                continue
            if candidate.name in excluded_files or any(
                part in excluded_dirs for part in parts
            ):
                pruned.append(pattern)

    return {
        "matches": matches,
        "files": files,
        "total": total,
        "truncated": max(0, total - len(matches)),
        "frontmatter_skipped": frontmatter_skipped,
        # The size cap is the tool's *other* cap, and the same rule applies: a cap
        # nobody is told about reads as "searched everything".
        "skipped_oversized": sorted(relative(p) for p in oversized),
        # How many files the pattern was actually run against, and how many the
        # glob alone selected. Both are needed because three different failures
        # otherwise print an identical `0 match(es)`: the glob named nothing
        # (usually a typo'd path), the glob matched but `--ext` filtered every
        # hit out, or the files were searched and genuinely held no match. Only
        # the third is a real negative, and conflating them is exactly the
        # under-report this tool exists to avoid.
        "scanned": scanned,
        "glob_hits": stats["glob_hits"],
        "globbed": globs is not None,
        # Which named paths exist but are pruned as a generated family or a
        # never-search tree — reported even when *other* globs matched, since a
        # partial match is exactly where a silently-dropped path hides.
        "glob_pruned": sorted(pruned),
        # True when the run fell back to `SOURCE_EXTENSIONS` because the caller
        # named no extension. Only meaningful on an empty result, where it is the
        # difference between a real negative and an unasked question.
        "narrowed_by_default": narrowed_by_default,
    }


def clip(line: str) -> str:
    """A matched line, truncated past ``MAX_LINE_CHARS`` with the cut stated.

    A single line can be arbitrarily long — a minified bundle, or a generated
    SVG carrying a base64 data URI — and echoing one whole costs far more than
    the question was worth: one existence check under ``--all-text`` paid ~5.2k
    for exactly that. Truncating keeps the match visible (you can still see
    *that* it matched, and where) while bounding what it can cost.
    """
    if len(line) <= MAX_LINE_CHARS:
        return line
    return f"{line[:MAX_LINE_CHARS]}… [+{len(line) - MAX_LINE_CHARS} chars]"


def merge_context_blocks(matches: list[dict]) -> list[tuple[str, int, list[str]]]:
    """Collapse overlapping context windows into one block each.

    Several matches a few lines apart otherwise emit near-identical windows
    that re-quote the same source: one ``--context 12`` call against a file
    with five nearby matches returned five overlapping blocks, ~2.2k for
    roughly 400 tokens of distinct content. Adjacent or overlapping windows in
    the same file become a single block covering their union.

    Returns ``(path, start_line, lines)`` triples in input order.
    """
    blocks: list[tuple[str, int, list[str]]] = []
    for match in matches:
        path = match["path"]
        start = match["context_start"]
        lines = list(match["context"])
        end = start + len(lines) - 1
        if blocks:
            prev_path, prev_start, prev_lines = blocks[-1]
            prev_end = prev_start + len(prev_lines) - 1
            # `+ 1` so strictly adjacent windows merge too — a one-line gap
            # between two blocks costs a separator worth more than the line.
            if prev_path == path and start <= prev_end + 1:
                if end > prev_end:
                    prev_lines.extend(lines[prev_end - start + 1 :])
                continue
        blocks.append((path, start, lines))
    return blocks


# How many matches in at most `SPREAD_DEGRADE_FILES` files make a `--context`
# sweep DROP its context and print the matched lines alone. At this many, the
# merged windows approach buying the file outright — one measured sweep bought a
# file roughly twice over *after* --files-only had already identified it — so a
# slice-read of the region is the cheaper move, and the bare match lines carry
# the offsets that slice needs.
#
# This used to be an advisory on the summary line, and it was consumed anyway in
# session after session, including on calls already clamped to one file — the
# clamp bounds the width, never the density. So the tool acts on it instead.
DENSITY_DEGRADE_MATCHES = 10

# The widest `--context` a single-file scope may ask for before this tool
# refuses. Anything past a line or two of either side is on its way to buying
# the file, and a slice `Read` buys it once at a known price.
SINGLE_FILE_CONTEXT_LIMIT = 2

# How many merged context lines a `--context` sweep may print before it DEGRADES
# to `--files-only` on its own. `--force-context` overrides.
#
# This is the enforcement half of the two advisories above, and it exists because
# advice cannot fire before the call is made. Four consecutive sessions read the
# density rule, were warned by this tool at the moment it happened, and took the
# expensive form anyway — twice each in two of them. The note arrives *with* the
# payload, so it teaches the next call while the current one is already paid for.
#
# Keyed on PRINTED LINES rather than on scope or match count, because that is
# what the caller actually pays and the other two keys each miss a real case.
# The landed single-file clamp keys on scope, so it never fired for the worst
# measured run: a `--context 2` sweep across one crate DIRECTORY returning 71
# matches in 9 files, ~5.6k, roughly 40% of that session's entire Bash cost, and
# fired to answer a pure location question. A match-count key is closer but still
# wrong at the edges, since merged windows collapse clustered matches.
#
# Calibrated from the measured failures, which run 1.9k-5.6k: at ~12 tokens a
# line, 100 lines is ~1.2k, comfortably under the cheapest of them while leaving
# a genuine adjudication read — a handful of regions — untouched.
CONTEXT_DEGRADE_LINES = 100

# How many files a `--context` sweep may touch, at any scope, before it degrades
# to `--files-only` regardless of size. Spread — not printed lines — is what
# identifies a caller asking WHERE, and at four-plus files the windows are being
# read to locate something. Three is deliberately permissive: a genuine
# adjudication read usually lands in one or two files, and the line-count
# degrade above still catches anything merely large.
#
# Scoped sweeps used to be exempt, and that exemption was the gap: a `--dir` or
# `--glob` narrowed to one crate makes a wide context FEEL affordable, and the
# measured misses were exactly that shape — four files, under the line
# threshold, a location question, the advisory printed and the payload used.
SPREAD_DEGRADE_FILES = 3


def single_file_scope(globs, dirs) -> str | None:
    """The one file this invocation can possibly search, or ``None``.

    Detected from the **arguments**, before any file is opened. A wildcard-free
    ``--glob`` (or ``--dir``) naming one path is a scope signal available up
    front; a combination that only *resolves* to one file (``--dir X --glob
    lib.rs``) is caught after the walk instead, from the scanned count.
    """
    candidates = []
    for group in (globs, dirs):
        if group:
            candidates.extend(group)
    if len(candidates) != 1:
        return None
    only = candidates[0]
    if any(ch in only for ch in "*?"):
        return None
    return only if Path(only).is_file() else None


def print_result(
    result: dict,
    files_only: bool,
    context: int,
    notes: list[str] | None = None,
    locations: bool = False,
) -> None:
    """Emit ``grep -n``-shaped lines on stdout and one summary line on stderr.

    ``notes`` are folded into the summary line rather than written after it.
    They carry the scope decisions this tool made on the caller's behalf — the
    single-file clamp and the degrade below — and where they are printed is
    load-bearing. Emitting them as a trailing write put them *after* the
    results, so a result truncated at the harness's tool-result cap kept the
    narrowed output and lost the explanation, which is exactly backwards: the
    explanation is what says the narrowing was deliberate rather than a thin
    match set. Everything else this tool reports about scope already lives on
    the summary line, so a caller who has learned to read that line finds them
    where the rest of the metadata is.
    """
    if files_only:
        for path in result["files"]:
            print(path)
    elif locations:
        # `path:line` and nothing else — the offset a slice-read consumes, at a
        # fraction of the matched text's cost.
        for match in result["matches"]:
            print(f"{match['path']}:{match['line']}")
    elif context:
        for path, start, lines in merge_context_blocks(result["matches"]):
            for offset, line in enumerate(lines):
                print(f"{path}:{start + offset}:{clip(line)}")
            print("--")
    else:
        for match in result["matches"]:
            print(f"{match['path']}:{match['line']}:{clip(match['text'])}")

    summary = (
        f"search-source | {result['total']} match(es) in {len(result['files'])} file(s)"
    )
    # Immediately after the counts, ahead of every other field. A summary line
    # can itself be clipped, and what gets lost is the tail — so the note saying
    # this tool changed the output form has to sit at the head, not behind the
    # oversized-file list.
    for note in notes or ():
        summary += f" | {note}"
    if result["truncated"]:
        # Say it out loud: a silent cap reads as "searched everything".
        summary += (
            f" | {result['truncated']} match(es) NOT shown (raise --max to see them)"
        )
    skipped = result.get("skipped_oversized") or []
    if skipped:
        # The size cap is the other silent-cap risk, so it is announced too.
        summary += (
            f" | {len(skipped)} file(s) skipped as oversized: {', '.join(skipped)}"
        )
    if result.get("narrowed_by_default"):
        # The third silent-cap risk. It fires on **every** default-narrowed
        # run, not just an empty one: a search that finds some matches while
        # silently skipping every .md file reads as a complete answer, and a
        # non-empty result is *more* misleading than an empty one, not less —
        # an empty result at least prompts a second look. This exact shape
        # produced a wrong "referenced by nothing" conclusion about a tool that
        # three .md files reference.
        if result["total"]:
            summary += (
                " | NOTE: source set only (no --ext/--all-text), so .md and "
                "other prose was NOT searched — these matches may be partial"
            )
        else:
            summary += (
                " | NOTE: searched the source set only (no --ext/--all-text "
                "given), so .md and other prose was not looked at — retry "
                "with --ext md"
            )
    pruned = result.get("glob_pruned") or []
    if result.get("globbed") and not result.get("scanned"):
        # Distinguish the two ways a globbed run can search nothing. Blaming a
        # path typo for an extension mismatch sends the reader to the wrong fix.
        # A pruned path is reported unconditionally below, so the only job here
        # is to not *also* blame the spelling when that is already the answer.
        if not result.get("glob_hits"):
            if not pruned:
                summary += (
                    " | WARNING: --glob matched no files, so nothing was searched"
                )
        else:
            summary += (
                f" | WARNING: --glob matched {result['glob_hits']} file(s), but "
                f"--ext excluded all of them — nothing was searched"
            )
    # Deliberately NOT chained onto the branch above. Nesting it there hid it in
    # two corners at once: when another glob matched (so the run looked
    # complete), and when `--ext` filtered out everything the other globs
    # matched. Both end with a path the caller named by hand never being
    # searched and never being mentioned — the silent drop this whole
    # diagnostic exists to prevent. Emitting it independently is what makes
    # that unconditional rather than true-in-the-cases-we-thought-of.
    if pruned:
        summary += (
            f" | WARNING: {len(pruned)} --glob path(s) exist but are excluded "
            f"as a generated family or never-search tree, so they were NOT "
            f"searched: {', '.join(pruned)}"
        )
    print(summary, file=sys.stderr)


#: ``--around``'s default half-width: 31 lines, about one function.
DEFAULT_SPAN = 15


def print_around(path: str, line: int, span: int, matcher) -> int:
    """Print the window of ``path`` around ``line``, one summary on stderr.

    Returns grep's exit convention over the window: 0 when a line in it
    matched (or no pattern was given and the window is non-empty), else 1.
    """
    try:
        lines = Path(path).read_text(errors="replace").splitlines()
    except OSError as exc:
        raise SearchSourceError(f"--around cannot read {path}: {exc}") from exc
    if line > len(lines):
        raise SearchSourceError(
            f"--around {line} is past the end of {path} ({len(lines)} lines)"
        )
    first, last = max(1, line - span), min(len(lines), line + span)
    hits = 0
    for number in range(first, last + 1):
        text = lines[number - 1]
        hit = matcher is not None and matcher.search(text)
        hits += bool(hit)
        mark = ":" if hit or matcher is None else "-"
        print(f"{path}{mark}{number}{mark}{clip(text)}")
    summary = (
        f"search-source | around {line} ±{span} in {path} "
        f"(lines {first}-{last} of {len(lines)})"
    )
    if matcher is not None:
        summary += f" | {hits} match(es) in the window"
    print(summary, file=sys.stderr)
    return 0 if hits or matcher is None else 1


def run(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="search_source.py")
    parser.add_argument(
        "pattern",
        nargs="?",
        default=None,
        help="regex (or literal with --fixed); optional with --around",
    )
    parser.add_argument("--root", default=".", help="repo root (default cwd)")
    parser.add_argument(
        "--dir",
        action="append",
        default=None,
        help="roots to search; comma-separated, and repeatable — values "
        "accumulate rather than the last one winning",
    )
    parser.add_argument(
        "--glob",
        action="append",
        default=None,
        help="path globs a file must match; comma-separated, and repeatable — "
        "values accumulate. Searches every extension unless --ext/--all-text "
        "is given. Supports *, ?, segment-wise ** and {a,b} brace groups "
        "(their commas are not separators), but not [classes]",
    )
    parser.add_argument(
        "--ext",
        action="append",
        default=None,
        help="extensions, no dot; comma-separated, and repeatable — values accumulate",
    )
    parser.add_argument(
        "--all-text",
        action="store_true",
        help="search every extension, not just the source set",
    )
    parser.add_argument("--context", type=int, default=0, help="context lines")
    parser.add_argument("--files-only", action="store_true", help="print paths only")
    parser.add_argument(
        "--force-context",
        action="store_true",
        help="print the context windows even when they would degrade for size, "
        "spread or density — the escape hatch for an adjudication read where "
        "the surrounding lines ARE the question. Never lifts the single-file "
        "clamp",
    )
    parser.add_argument(
        "--force-comments",
        action="store_true",
        help="allow a comment-marker branch in an alternation — the escape hatch "
        "for deliberately searching comment lines, as opposed to writing a "
        "section map that accidentally matches them all",
    )
    parser.add_argument(
        "--force-indented",
        action="store_true",
        help="allow an indented-line branch in an anchored alternation — the "
        "escape hatch for deliberately mapping indented declarations",
    )
    parser.add_argument(
        "--locations",
        action="store_true",
        help="print path:line per match and nothing else — the narrowest answer "
        "to WHERE, and the offset a slice-read needs",
    )
    parser.add_argument(
        "--skip-frontmatter",
        action="store_true",
        help="drop matches inside a markdown file's leading YAML frontmatter, "
        "whose one-line skill descriptions make every hit there fat",
    )
    parser.add_argument("--fixed", action="store_true", help="literal, not regex")
    parser.add_argument("--ignore-case", action="store_true")
    parser.add_argument(
        "--max",
        type=int,
        default=DEFAULT_MAX,
        help=f"cap on reported matches (default {DEFAULT_MAX})",
    )
    parser.add_argument(
        "--around",
        type=int,
        default=None,
        metavar="LINE",
        help="print the window around LINE of the one file --glob / --dir "
        "names, the pattern's matches in it marked — a search and its slice "
        "in one call",
    )
    parser.add_argument(
        "--span",
        type=int,
        default=None,
        help=f"--around's half-width in lines (default {DEFAULT_SPAN})",
    )
    args = parser.parse_args(argv[1:])

    if args.around is None:
        if args.span is not None:
            raise SearchSourceError("--span widens --around, which was not given")
        if args.pattern is None:
            raise SearchSourceError("a pattern is required unless --around is given")
    else:
        span = DEFAULT_SPAN if args.span is None else args.span
        if args.around < 1 or span < 0:
            raise SearchSourceError("--around takes a line from 1, --span from 0")
        if args.files_only or args.locations or args.context:
            raise SearchSourceError(
                "--around prints its own window, so --files-only, --locations "
                "and --context are alternatives to it"
            )
        target = single_file_scope(
            accumulate_flag(args.glob), accumulate_flag(args.dir)
        )
        if target is None:
            raise SearchSourceError(
                "--around needs exactly one file, named by --glob or --dir "
                "with no wildcard"
            )
        matcher = (
            None
            if args.pattern is None
            else build_matcher(args.pattern, args.fixed, args.ignore_case)
        )
        return print_around(target, args.around, span, matcher)

    # Each of these three is repeatable, so flatten every occurrence into one
    # ordered tuple before anything reads it.
    exts = accumulate_flag(args.ext)
    # Braces expand here, before any reader: the one-file scope check, the
    # prose inference and the pruned-path warning all see the alternatives.
    globs = expand_glob_braces(accumulate_flag(args.glob))
    dirs = accumulate_flag(args.dir)

    # Key on `is not None`, NOT on truthiness: `--glob ''` flattens to an empty
    # tuple, so a truthiness test would skip the guard and silently drop the
    # filter, sweeping the whole tree — the broad, noisy result `--glob` exists
    # to prevent, delivered without a word of warning. The same silent-widening
    # trap applies to an empty `--ext` (falls back to the default set) and an
    # empty `--dir` (searches every root), so all three are refused alike.
    if exts is not None and not exts:
        raise SearchSourceError("--ext was given no extensions")
    if globs is not None and not globs:
        raise SearchSourceError("--glob was given no patterns")
    if dirs is not None and not dirs:
        raise SearchSourceError("--dir was given no roots")

    if exts and args.all_text:
        raise SearchSourceError("--ext and --all-text are alternatives")
    if args.locations and args.files_only:
        raise SearchSourceError("--locations and --files-only are alternatives")
    if args.locations and args.context:
        raise SearchSourceError(
            "--locations prints no lines, so --context has nothing to widen"
        )

    # CLAMP a wide context window once the scope is provably one file. Sweeping
    # a named file buys its matched regions at an N-line markup, and on clustered
    # matches the windows overlap toward buying the file outright — at a HIGHER
    # price than reading it. Measured on one session: a context-6 constants probe
    # (39 matches, overflowed the result cap, spilled 32KB to disk, three
    # constants actually wanted), a context-12 struct probe, and a context-40
    # single-symbol probe that is a whole-file read with extra steps — ~11.9k
    # together, roughly 60% of that session's entire Bash cost.
    #
    # Clamp rather than REFUSE, which is what this did first. A refusal keys on
    # SCOPE while the cost is a function of MATCH COUNT, so it rejected calls
    # that were genuinely cheap — a single-file `--context 3` with one hit is
    # seven lines — and turned one call into two. And a refusal is an unanswered
    # question: the caller gets no result at all and has to re-ask. Clamping
    # answers the question, caps the cost, and says on the summary line what it
    # did, so the next call is narrowed deliberately rather than by a retry.
    #
    # `--force-context` does NOT lift this one, deliberately, and the asymmetry
    # with the size degrade below is the point. This clamp fires when the caller
    # has already named a single file, and for that case a slice `Read` is
    # strictly better at the same question — so an override would buy nothing
    # but a way to pay more. The degrade fires on size alone, where the
    # surrounding lines may genuinely be the question and nothing substitutes.
    clamped_from = None
    if not args.files_only and args.context > SINGLE_FILE_CONTEXT_LIMIT:
        target = single_file_scope(globs, dirs)
        if target is not None:
            clamped_from = (args.context, target)
            args.context = SINGLE_FILE_CONTEXT_LIMIT

    if args.all_text:
        extensions = None
    elif exts:
        extensions = exts
    else:
        # Let `search` resolve it, so the CLI and the library agree on what an
        # unspecified extension set means under `--glob`.
        extensions = DEFAULT_EXTENSIONS

    # REFUSE a section map whose alternation includes a COMMENT marker.
    #
    # Refused before the search rather than warned after it, which is the whole
    # point: an advisory can only arrive *with* the payload already paid for, and
    # the payload here IS the harm — such a map comes back roughly as large as
    # the region it was meant to help choose. The same act-rather-than-advise
    # reasoning behind the single-file clamp and the size degrade above.
    #
    # The rule this enforces is written in two places already and was violated by
    # sessions that had read it, which is what moved it into the tool.
    if not args.fixed and not args.force_comments:
        prose = is_prose_scope(args.all_text, exts, globs) or (
            not exts and in_prose_roots(dirs)
        )
        offenders = comment_marker_branches(args.pattern, prose=prose)
        if offenders:
            raise SearchSourceError(
                f"pattern contains comment-marker branch(es) "
                f"{', '.join(repr(o) for o in offenders)} in an alternation — a "
                f"section map wants the DECLARATION shape only, and a marker that "
                f"introduces a declaration is not the declaration. In a "
                f"comment-dense file this matches most of the content: a "
                f"Makefile mapped this way returned every comment line for "
                f"≈5.4k. Drop those branches (for Rust: "
                f"'^fn |^pub fn |^impl |^enum |^struct |^const'; for a markdown "
                f"doc use read_result.py --headings). Pass --force-comments if you "
                f"really are searching for comment lines."
            )

    # REFUSE an indented-line branch in an anchored alternation, for the same
    # reason and with the same escape shape as the comment-marker refusal: the
    # rule ("anchor at column zero; never add a leading-space alternative") was
    # written beside that one and only that one was enforced.
    if not args.fixed and not args.force_indented:
        indented = indented_declaration_branches(args.pattern)
        if indented:
            raise SearchSourceError(
                f"pattern contains indented-line branch(es) "
                f"{', '.join(repr(b) for b in indented)} in an anchored "
                f"alternation — a section map anchors at column zero, and an "
                f"indented branch lists every method of every class (a unittest "
                f"map this way returned ~50 methods to locate ~6 classes). Drop "
                f"those branches (for Python: '^class |^def '). Pass "
                f"--force-indented if indented declarations really are the target."
            )

    def run_search(pattern, *, context=args.context, ignore_case=args.ignore_case):
        return search(
            pattern,
            Path(args.root),
            dirs=list(dirs) if dirs is not None else None,
            extensions=extensions,
            context=context,
            fixed=args.fixed,
            ignore_case=ignore_case,
            limit=args.max,
            globs=globs,
            skip_frontmatter=args.skip_frontmatter,
        )

    result = run_search(args.pattern)

    # The same clamp, for a scope that RESOLVES to one file without naming it:
    # `--dir db-schema --glob lib.rs`, or a wildcard glob selecting one file. The
    # argument check above cannot see either, and the measured miss was exactly
    # this shape — a `--context 6` sweep over one file, honoured in full, with no
    # notice at all. Only a scoped run qualifies: an unscoped sweep that happens
    # to land in one file was not aimed there, and a narrow read of it is cheap.
    if (
        clamped_from is None
        and not args.files_only
        and args.context > SINGLE_FILE_CONTEXT_LIMIT
        and (globs or dirs)
        and result["scanned"] == 1
        and result["total"]
    ):
        clamped_from = (args.context, result["files"][0])
        args.context = SINGLE_FILE_CONTEXT_LIMIT
        result = run_search(args.pattern, context=args.context)

    notes: list[str] = []
    if result["frontmatter_skipped"]:
        notes.append(
            f"NOTE: {result['frontmatter_skipped']} match(es) inside YAML "
            f"frontmatter were skipped (--skip-frontmatter)"
        )
    if clamped_from is not None:
        width, target = clamped_from
        notes.append(
            f"NOTE: --context {width} was clamped to {SINGLE_FILE_CONTEXT_LIMIT} "
            f"because the scope is the single file {target} — a wide sweep of "
            f"one named file is a whole-file read with extra steps. For more "
            f"around one match, re-run with --around <line> [--span N]."
        )

    # DEGRADE to --files-only when the windows would be large. The search itself
    # has already run; what is being decided here is only what gets *printed*,
    # which is the entire cost the caller pays. So the check is exact rather than
    # projected — merge the windows and count the lines they would emit.
    files_only = args.files_only
    context = args.context

    # DROP the context on a DENSE sweep — many matches in a handful of files —
    # and print the matched lines alone. Checked ahead of the size degrade on
    # purpose: for this shape `--files-only` would hand back only the file name
    # the caller already scoped to, while the bare match lines carry the offsets
    # a slice-read needs. `--force-context` lifts it, as with the degrades
    # below; the single-file clamp above already ran and stays in force.
    #
    # Keyed on the matches that would PRINT, and the files they sit in, not on
    # `total` / `files`: a caller who has already bounded the windows with
    # `--max` pays for that many, however many more the tree holds.
    shown = len(result["matches"])
    shown_files = len({m["path"] for m in result["matches"]})
    if (
        context
        and not files_only
        and not args.force_context
        and shown >= DENSITY_DEGRADE_MATCHES
        and shown_files <= SPREAD_DEGRADE_FILES
    ):
        where = "one file" if shown_files == 1 else f"{shown_files} files"
        notes.append(
            f"NOTE: --context {context} was DROPPED because {shown} "
            f"matches cluster in {where}, where the windows overlap toward "
            f"buying the file whole — the matched lines below give the offsets; "
            f"slice-read the region with Read offset/limit, or re-run with "
            f"--force-context."
        )
        context = 0

    if context and not files_only and result["total"]:
        # Count the block SEPARATORS too. `print_result`'s context branch emits
        # one `--` after each merged block, so summing only the content lines
        # falls short by the block count and the threshold fires marginally
        # late. Cheap to get exactly right, and "would have printed N lines"
        # should be the number the caller would actually have received.
        blocks = merge_context_blocks(result["matches"])
        printed = sum(len(lines) for _, _, lines in blocks) + len(blocks)
        if printed > CONTEXT_DEGRADE_LINES and not args.force_context:
            files_only = True
            notes.append(
                f"NOTE: --context {context} would have printed {printed} "
                f"lines across {len(result['files'])} file(s), so this DEGRADED "
                f"to --files-only — the files below are the complete answer to "
                f"WHERE. To read what the code does, slice-read the region with "
                f"Read offset/limit, or re-run with --force-context."
            )

    # DEGRADE a context sweep that SPREADS across files, at any scope.
    #
    # The degrade above is keyed on printed lines, so a first, blind `--context`
    # sweep is only caught once it is already expensive — and a location
    # question asked that way is the most recurring lever in mined sessions.
    # The rule "a pattern you have not searched before starts --files-only" is
    # documented and gets skipped, because an advisory can only arrive *with* a
    # payload already paid for.
    #
    # Keyed on SPREAD rather than on scope, deliberately. Scope on its own
    # over-fires — a narrow read of two files is cheap and may genuinely be an
    # adjudication — and under-fires once the caller has added a `--dir`, which
    # is the shape that kept slipping through. Spread is the actual signal that
    # the windows are being read to locate something.
    #
    # (The lever behind this proposed tracking first-time *patterns* per
    # session instead. That is not implementable here: this tool has no way to
    # identify its session — `CLAUDE_SESSION_ID` is not set in a Bash tool call
    # — and guessing by newest-mtime is a race under a fleet of sessions.)
    if (
        context
        and not files_only
        and result["total"]
        and not args.force_context
        and len(result["files"]) > SPREAD_DEGRADE_FILES
    ):
        files_only = True
        notes.append(
            f"NOTE: --context {context} was dropped because this sweep is "
            f"SPREAD across {len(result['files'])} files — that shape is a "
            "WHERE question, and the files below are the complete answer to "
            "it. Narrow to the file you mean and slice-read the region, or "
            "re-run with --force-context if the surrounding lines really are "
            "the question."
        )

    # A ZERO result from a pattern whose dialect may be wrong.
    #
    # This is the worst of the false-negative shapes, because it does not look
    # like one: a refusal is visibly a refusal, while this is a well-formed
    # answer with a plausible advisory attached. Measured twice — a `\|`
    # alternation returned `0 match(es) in 0 file(s)` for a symbol that existed
    # in four files, and the default-narrowed note that printed alongside blamed
    # the extension set, steering the caller toward a second wrong retry.
    #
    # It matters more than one round trip: this is how a "nothing references this
    # any more" conclusion gets reached wrongly, and that conclusion licenses
    # deletions.
    #
    # The probe re-runs ONE branch rather than guessing, so the advisory carries
    # evidence. A branch that matches proves the alternation was the problem; a
    # branch that does not leaves the zero standing, and saying nothing then is
    # correct — an advisory on every zero would be noise.
    if not result["total"] and not args.fixed:
        branch = first_alternation_branch(args.pattern)
        if branch:
            # Through `run_search`, so `--skip-frontmatter` applies here too:
            # a branch that matched only inside skipped frontmatter would
            # otherwise "prove" a broken alternation that parsed fine.
            probe = run_search(branch, context=0)
            if probe["total"]:
                notes.append(
                    f"WARNING: 0 matches, but the single branch {branch!r} "
                    f"matches — so this pattern's ALTERNATION did not parse as "
                    f"you meant, and the zero is not an absence. This tool takes "
                    f"PYTHON regex: use plain `|`, not BRE `\\|`. Re-issue as "
                    f"`{alternation_hint(args.pattern)}`."
                )

    # A SHORT bare token that is mostly a prefix of a longer word. Pattern
    # precision is a third axis beside output width and scope, and both of the
    # measured `pyth` calls were correctly scoped and one was `--files-only`, so
    # neither existing rule could fire. The probe re-runs the token anchored, so
    # the note carries the count rather than a guess.
    tokens = None if args.fixed else short_token_branches(args.pattern)
    if tokens and result["total"]:
        anchored = (
            rf"\b{tokens[0]}\b"
            if len(tokens) == 1
            else r"\b(?:" + "|".join(tokens) + r")\b"
        )
        bounded = run_search(anchored, context=0)
        partial = result["total"] - bounded["total"]
        if partial and partial * 2 >= result["total"]:
            notes.append(
                f"NOTE: {partial} of {result['total']} match(es) are the token "
                f"inside a longer word (pyth inside python is the measured "
                f"case) — anchor it: '{anchored}'"
            )

    # A LOWERCASE pattern that silently misses SCREAMING_CASE. The partial answer
    # reads exactly like a complete one, and a constant whose VALUE contains its
    # own name in lowercase defeats the obvious self-check — one lens matched
    # `SUBSTRATE_DIR`'s string literal, concluded case could not be the problem,
    # and filed a false "the tool is broken" caveat. Scoped runs only, so the
    # second walk stays bounded.
    if (
        not args.ignore_case
        and (globs or dirs)
        and case_blind_pattern(args.pattern, fixed=args.fixed)
    ):
        folded = run_search(args.pattern, context=0, ignore_case=True)
        extra = folded["total"] - result["total"]
        if extra > 0:
            notes.append(
                f"NOTE: --ignore-case matches {extra} more line(s) — a lowercase "
                f"pattern does not reach SCREAMING_CASE constants or CamelCase "
                f"types; re-run with --ignore-case or in the identifier's own case"
            )

    print_result(result, files_only, context, notes, locations=args.locations)
    # 0 when something matched, 1 when nothing did — grep's convention, so a
    # caller can branch on it.
    return 0 if result["total"] else 1


def main() -> int:
    try:
        return run(sys.argv)
    except SearchSourceError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
