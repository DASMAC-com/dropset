# cspell:word whoami
"""The ``issue`` verb's grammar as ONE case table, read by both of its sides.

The shell's ``issue`` (``.claude/shell/init.zsh``) and
``session_dispatch.validate`` each parse the words after ``issue``. Two
mirrored fixture lists let them drift. This table is the only list: each row
names the words and the verdict expected from EACH side, and
``test_shell_launcher`` and ``test_session_dispatch`` both run every row, so
a form one side starts accepting fails the other side's row. The table pins
only the forms it lists: a change that teaches either side a NEW form adds
its row here in the same change.

The sides may disagree in one direction only, the one
``validate``'s docstring names as cheap: a form the shell takes that the
dispatcher refuses costs a hand-typed launch. The reverse, a form the
dispatcher types that the shell refuses, opens a tab onto an error, so no row
may say ``shell=False, dispatch=True`` (``test_no_issue_form_is_dispatch_only``).

An accepted row also names ``tag``, the number the shell hands its start (``""``
for the picker, which takes none), so a normalization change fails its row.
"""

from __future__ import annotations

from typing import NamedTuple


class Case(NamedTuple):
    words: tuple[str, ...]
    shell: bool
    dispatch: bool
    tag: str = ""


def both(*words: str, tag: str) -> Case:
    return Case(words, True, True, tag)


def neither(*words: str) -> Case:
    return Case(words, False, False)


def shell_only(*words: str, tag: str) -> Case:
    return Case(words, True, False, tag)


#: The configured MCP server names both sides' tests stand up for the rows.
SERVERS: tuple[str, ...] = ("aws-docs", "linear")

CASES: tuple[Case, ...] = (
    both("1234", tag="1234"),
    both("eng-1234", tag="1234"),
    # Padding is base ten on the shell side (`10#`), not octal.
    both("0123", tag="123"),
    both("eng-0123", tag="123"),
    # The picker.
    both("resume", tag=""),
    neither(),
    # Zero-like: not a Linear issue number.
    neither("0"),
    neither("00"),
    neither("eng-0"),
    neither("eng-00"),
    # Worded tags.
    neither("my-thing"),
    neither("main"),
    neither("eng-"),
    neither("-1"),
    # No role or substrate word, no `fresh`, no number after `resume`.
    neither("bedrock", "1234"),
    neither("1234", "anthropic"),
    neither("1234", "fresh"),
    neither("resume", "88"),
    neither("issue", "1234"),
    # Shapes `\Z` and `re.ASCII` exist to refuse. The shell takes the
    # newline-ended one only because `$(_dropset_tag_of …)` strips the newline, so
    # it launches 1234, the number the words name.
    shell_only("1234\n", tag="1234"),
    neither("١٢٣"),
    neither("1234; echo pwned"),
    neither("$(whoami)"),
    # Trailing server words, over the configured names in `SERVERS`: `+` adds,
    # `-` removes; an unknown or dotted name, a bare sign, a word that is not
    # last, or one after `resume` is no form.
    both("1234", "+aws-docs", tag="1234"),
    both("eng-1234", "+aws-docs", "+linear", tag="1234"),
    both("1234", "+aws-docs", "-aws-docs", tag="1234"),
    neither("1234", "+nope"),
    neither("1234", "-nope"),
    neither("1234", "+aws.docs"),
    neither("1234", "+"),
    neither("1234", "aws-docs"),
    neither("+aws-docs", "1234"),
    neither("+aws-docs"),
    neither("resume", "+aws-docs"),
    # The shell lowercases and strips the pre-rename prefixes, so it reaches
    # an old worktree a hand-typed reopen names; the dispatcher never types one.
    shell_only("ENG-1234", tag="1234"),
    shell_only("ceo-1234", tag="1234"),
    shell_only("exp-1234", tag="1234"),
)
