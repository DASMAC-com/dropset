#!/usr/bin/env python3
"""PreToolUse guard: block a file edit aimed at the base repo from a worktree.

In a worktree session the build, tests, and `cargo`/`pnpm` all run against
the *worktree* checkout. Editing a file through its **base-repo absolute
path** (`/…/dropset/foo.rs`) instead of the worktree path
(`/…/dropset/.claude/worktrees/<tag>/foo.rs`) writes to a copy the worktree
build never sees — so a new test "doesn't appear," a fix "doesn't take," and
the mistake is only caught after a wasted rebuild (the recurring
worktree edit-path pitfall). This guard catches it at the tool call.

It fires only when the active checkout *is* a worktree (its root contains
`/.claude/worktrees/`), and blocks only the file-mutating tools (`Edit`,
`Write`, `MultiEdit`, `NotebookEdit`). On a match it exits 2 with a reason on
stderr — which Claude Code feeds back to the model — naming the
worktree-local path to use instead.

A `Read` of a base path is wasteful, not corrupting, so it gets an
**advisory** tier, never a block: when the worktree holds the same file, the
guard exits 0 and prints a one-line "read the worktree copy" note as the
hook's `additionalContext`. A deliberate read of the base copy is sometimes
the point. The slip it catches costs both copies: a session that reads the
base path and then edits pays for the worktree copy again once the Edit is
refused, and the first read can silently diverge from the file it edits.

Two carve-outs let the legitimate base writes through:

* the base `.claude/settings.json` / `settings.local.json` —
  `allowlist.py add` writes the base allowlist on purpose; and
* the env escape `ALLOW_BASE_REPO_EDITS`, for a rare deliberate base edit.
  It requires an **explicit affirmative** (`1` / `true` / `yes` / `on`).
  Testing the variable for mere truthiness disabled the guard for `0`,
  `false` and `no` — the spellings someone reaches for believing they are
  turning the escape *off*.

The guard fails *open*: any missing field or parse problem returns 0 rather
than wedging the session.

A `~`-prefixed path is **expanded before the worktree-root join**. It used
to fail `os.path.isabs` and so fell into the relative-path allowance, while
the harness itself expands `~` and happily performs the edit — so a
tilde-spelled base-repo path was both accepted by `Edit` and waved through
by the guard, landing exactly the slip this exists to stop. A relative
path is then joined to the worktree root and classified like any other:
allowed inside the worktree, blocked when it resolves into the base
checkout (`../../../CLAUDE.md`). `..` resolves lexically, so a symlinked
spelling still slips.

Run the built-in cases with `--self-test` (no stdin needed).
"""

import json
import os
import sys

# The tools that write a file — the only ones whose base-path target corrupts
# the worktree build, and so the only ones blocked.
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")

# The tools whose base-path target is wasteful, not corrupting: advised, never
# blocked.
ADVISORY_TOOLS = ("Read",)

# Marker in the checkout root that identifies a worktree checkout.
WORKTREE_MARKER = os.sep + os.path.join(".claude", "worktrees") + os.sep

# Env var that disables the guard for a deliberate base edit, and the only
# values that count as turning it on. A bare truthiness test would honor `0`,
# `false` and `no` as "escape enabled", which inverts the operator's intent.
ESCAPE_ENV = "ALLOW_BASE_REPO_EDITS"
ESCAPE_AFFIRMATIVE = frozenset({"1", "true", "yes", "on"})


def _escape_enabled(env):
    """True only for an explicit affirmative spelling of the escape var."""
    value = env.get(ESCAPE_ENV)
    if not isinstance(value, str):
        return False
    return value.strip().lower() in ESCAPE_AFFIRMATIVE


DENY_MESSAGE = (
    "Blocked: this edit targets the base-repo path\n"
    "  {target}\n"
    "but this is a worktree session rooted at\n"
    "  {worktree}\n"
    "Edits to the base checkout are invisible to this worktree's "
    "cargo/pnpm/test runs, so the change won't take and you'll rebuild for "
    "nothing (the worktree edit-path pitfall). Edit the worktree copy "
    "instead:\n"
    "  {suggested}\n\n"
    "If you truly mean to write the base checkout, set "
    "{escape}=1 in the environment to bypass this guard (only `1`, `true`, "
    "`yes` or `on` enable it)."
)

# A sibling worktree has no sensible worktree-local equivalent path, so its
# deny message names the target without a (would-be-nonsense) "edit this
# instead" suggestion.
SIBLING_DENY_MESSAGE = (
    "Blocked: this edit targets another worktree's path\n"
    "  {target}\n"
    "from the worktree session rooted at\n"
    "  {worktree}\n"
    "Edits to a sibling worktree are invisible to this one's build. Make the "
    "edit from a session rooted in that worktree instead.\n\n"
    "If you truly mean to write it from here, set "
    "{escape}=1 in the environment to bypass this guard (only `1`, `true`, "
    "`yes` or `on` enable it)."
)

# One line, so the advice costs less than the read it redirects.
READ_ADVICE_MESSAGE = (
    "Note: this Read targets the base-checkout path {target} from a worktree "
    "session; the worktree copy is {suggested}. Read that one unless the base "
    "copy is the point: an Edit is refused at the base path, and the base copy "
    "can differ from the file you edit."
)


def _base_repo_of(worktree_root):
    """Return the base-repo root for a worktree checkout, or None.

    The worktree root is `<base>/.claude/worktrees/<tag>`; the base is the
    segment before the `/.claude/worktrees/` marker. Returns None when the
    root is not a worktree checkout (so the guard is a no-op).
    """
    marker_at = worktree_root.find(WORKTREE_MARKER)
    if marker_at == -1:
        return None
    return worktree_root[:marker_at]


def _target_path(payload):
    """Pull the file path a mutating tool would write, or None."""
    tool_input = payload.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return None
    # Edit/Write/MultiEdit use file_path; NotebookEdit uses notebook_path.
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    return path if isinstance(path, str) and path else None


def _is_allowed_base_settings(target, base):
    """True for the base `.claude/settings*.json` files a firming write targets."""
    claude_dir = os.path.join(base, ".claude")
    allowed = (
        os.path.join(claude_dir, "settings.json"),
        os.path.join(claude_dir, "settings.local.json"),
    )
    return target in allowed


def evaluate(payload, project_dir, env, exists=os.path.exists):
    """Return (exit_code, message). 2 blocks; 0 allows.

    A 0 with a non-empty message is the advisory tier: the message is context
    for the model, not a reason to refuse. `project_dir` is the active
    checkout root (from `$CLAUDE_PROJECT_DIR`, falling back to cwd); `env` is
    the process environment mapping; `exists` tests whether the worktree copy
    of an advised Read's target is there (injected for the self-test).
    """
    if not isinstance(payload, dict):
        return 0, ""
    tool = payload.get("tool_name")
    advisory = tool in ADVISORY_TOOLS
    if tool not in EDIT_TOOLS and not advisory:
        return 0, ""
    if _escape_enabled(env):
        return 0, ""
    if not project_dir:
        return 0, ""

    worktree_root = os.path.normpath(project_dir)
    base = _base_repo_of(worktree_root + os.sep)
    if base is None:
        # Not a worktree checkout — nothing to guard.
        return 0, ""

    target = _target_path(payload)
    if target is None:
        return 0, ""
    # Expand `~` FIRST. A tilde path is not `isabs`, so it used to fall into
    # the relative-path allowance below — while the harness expands it and
    # performs the edit, making it a live hole rather than a theoretical one.
    target = os.path.expanduser(target)

    # Then RESOLVE a relative path against the worktree root rather than
    # allowing it. This used to early-return on `not os.path.isabs(target)`,
    # with the comment "a genuinely relative path resolves against the worktree
    # cwd, so it can't be a stray base edit" — which is false for the one
    # relative spelling that matters. A worktree sits exactly three levels under
    # the base (`.claude/worktrees/<name>`), so
    #
    #     ../../../CLAUDE.md
    #
    # is the BASE checkout's file, is not `isabs`, and was allowed through — the
    # identical slip the guard exists to stop, in a spelling shorter than the
    # absolute one it does block.
    #
    # Joining first and classifying afterwards keeps the allowance without
    # asserting it: a genuinely relative `foo.py` becomes `<worktree>/foo.py`,
    # which the inside-worktree test below returns 0 on anyway. The allowance
    # now falls out of the classifier rather than bypassing it, which is why
    # this ordering is the fix and not merely a reshuffle.
    #
    # `normpath`, not `realpath`: `..` is resolved lexically, with no stat cost
    # and no symlink following. A symlinked spelling therefore still slips, and
    # that bound is deliberate — see the module docstring.
    target = os.path.normpath(os.path.join(worktree_root, target))

    # Editing inside this worktree is exactly right.
    if target == worktree_root or target.startswith(worktree_root + os.sep):
        return 0, ""

    # Outside this worktree but inside the base tree → a base-repo (or
    # sibling-worktree) edit, which the worktree build won't see.
    if target == base or target.startswith(base + os.sep):
        if _is_allowed_base_settings(target, base):
            return 0, ""
        if advisory:
            # Advise only where there is a worktree copy to point at: a sibling
            # worktree has none, and a base-only file (ignored, untracked) is
            # read at the base path because that is the only copy.
            if target.startswith(base + WORKTREE_MARKER):
                return 0, ""
            suggested = os.path.join(worktree_root, os.path.relpath(target, base))
            if not exists(suggested):
                return 0, ""
            return 0, READ_ADVICE_MESSAGE.format(target=target, suggested=suggested)
        # A target under base's worktrees dir (but not this worktree, excluded
        # above) is a *sibling* worktree — there is no worktree-local copy of
        # it to point at, so use the suggestion-free message.
        if target.startswith(base + WORKTREE_MARKER):
            return 2, SIBLING_DENY_MESSAGE.format(
                target=target,
                worktree=worktree_root,
                escape=ESCAPE_ENV,
            )
        suggested = os.path.join(worktree_root, os.path.relpath(target, base))
        return 2, DENY_MESSAGE.format(
            target=target,
            worktree=worktree_root,
            suggested=suggested,
            escape=ESCAPE_ENV,
        )

    # Somewhere else entirely (another repo, /tmp, …) — not our concern.
    return 0, ""


def _self_test():
    """Built-in cases, run with `--self-test` so it needs no piped stdin."""
    base = "/Users/x/repos/dropset"
    wt = base + "/.claude/worktrees/eng-690"

    def payload(tool, path, key="file_path"):
        return {"tool_name": tool, "tool_input": {key: path}}

    # (payload, project_dir, env, should_block)
    cases = [
        # Base-path edit from a worktree → blocked.
        (payload("Edit", base + "/program/src/lib.rs"), wt, {}, True),
        (payload("Write", base + "/README.md"), wt, {}, True),
        (payload("MultiEdit", base + "/a.rs"), wt, {}, True),
        (payload("NotebookEdit", base + "/n.ipynb", "notebook_path"), wt, {}, True),
        # A sibling worktree is also invisible to this build → blocked.
        (payload("Edit", base + "/.claude/worktrees/eng-1/x.rs"), wt, {}, True),
        # Editing inside this worktree → allowed.
        (payload("Edit", wt + "/program/src/lib.rs"), wt, {}, False),
        # Base settings files a firming write targets → allowed.
        (payload("Write", base + "/.claude/settings.local.json"), wt, {}, False),
        (payload("Write", base + "/.claude/settings.json"), wt, {}, False),
        # Relative path joined to the worktree root, stays inside → allowed.
        (payload("Edit", "program/src/lib.rs"), wt, {}, False),
        # Escape env set affirmatively → allowed even for a base path.
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "1"}, False),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "true"}, False),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "YES"}, False),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: " on "}, False),
        # A NEGATIVE spelling must not enable the escape — someone writing
        # `0` / `false` / `no` means the guard stays on.
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "0"}, True),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "false"}, True),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "no"}, True),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: "off"}, True),
        (payload("Edit", base + "/a.rs"), wt, {ESCAPE_ENV: ""}, True),
        # Not a worktree checkout (base session) → guard is a no-op.
        (payload("Edit", base + "/a.rs"), base, {}, False),
        # A Read of a base path is never blocked (the advisory tier is below).
        (payload("Read", base + "/a.rs"), wt, {}, False),
        # An unrelated absolute path → allowed.
        (payload("Edit", "/tmp/scratch.txt"), wt, {}, False),
    ]
    failures = []
    for pl, pd, env, should_block in cases:
        code, _ = evaluate(pl, pd, env)
        blocked = code == 2
        if blocked != should_block:
            failures.append(
                "  %-50s expected block=%s got block=%s"
                % (_target_path(pl), should_block, blocked)
            )

    # Tilde paths. These need a home-derived base so `expanduser` actually
    # lands on it — the synthetic `/Users/x/...` base above cannot express a
    # `~` case, which is part of why this hole survived the first self-test.
    home = os.path.expanduser("~")
    home_base = os.path.join(home, "repos", "dropset")
    home_wt = os.path.join(home_base, ".claude", "worktrees", "eng-690")
    tilde_cases = [
        # A tilde-spelled base-repo path is the hole: blocked now.
        ("~/repos/dropset/program/src/lib.rs", True),
        ("~/repos/dropset/README.md", True),
        # A tilde path inside THIS worktree is still exactly right.
        ("~/repos/dropset/.claude/worktrees/eng-690/a.rs", False),
        # A tilde path outside the base tree is not our concern.
        ("~/other-repo/a.rs", False),
    ]
    for spelled, should_block in tilde_cases:
        code, _ = evaluate(
            {"tool_name": "Edit", "tool_input": {"file_path": spelled}},
            home_wt,
            {},
        )
        if (code == 2) != should_block:
            failures.append(
                "  %-50s expected block=%s got block=%s"
                % (spelled, should_block, code == 2)
            )

    # Dot-dot escapes. A worktree is exactly three levels under the base, so
    # `../../../<path>` reaches the base checkout without ever being `isabs` —
    # the shortest spelling of the slip this guard exists to stop, and one the
    # early relative-path allowance waved straight through.
    relative_cases = [
        ("../../../CLAUDE.md", True),
        ("../../../program/src/lib.rs", True),
        ("../../../docs/conventions/shell-commands.md", True),
        # A sibling worktree reached the same way.
        ("../eng-999/a.rs", True),
        # ...while an ordinary relative path is still fine, which is the whole
        # point of resolving instead of early-returning: it lands inside the
        # worktree and the inside-worktree test allows it.
        ("a.rs", False),
        ("./a.rs", False),
        (".claude/tools/hook_wiring.py", False),
        ("src/../src/lib.rs", False),
        # Up and back down inside the worktree is still inside it.
        (".claude/../a.rs", False),
        # Out of the base tree entirely is not this guard's concern.
        ("../../../../other-repo/a.rs", False),
    ]
    for spelled, should_block in relative_cases:
        code, _ = evaluate(
            {"tool_name": "Edit", "tool_input": {"file_path": spelled}},
            wt,
            {},
        )
        if (code == 2) != should_block:
            failures.append(
                "  %-50s expected block=%s got block=%s"
                % (spelled, should_block, code == 2)
            )

    # Message-body checks. A base-repo target's message names the
    # worktree-local path to use; a sibling-worktree target's message does not
    # carry a (nonsensical) nested suggestion.
    _, base_msg = evaluate(payload("Edit", base + "/program/src/lib.rs"), wt, {})
    if wt + "/program/src/lib.rs" not in base_msg:
        failures.append("  base-repo deny message lacks the worktree suggestion")
    _, sib_msg = evaluate(
        payload("Edit", base + "/.claude/worktrees/eng-1/x.rs"), wt, {}
    )
    if (
        "another worktree" not in sib_msg
        or "eng-690/.claude/worktrees/eng-1" in sib_msg
    ):
        failures.append("  sibling deny message is wrong or has a bogus suggestion")

    # The Read advisory tier: never a block, and a note only when the worktree
    # holds the same file. `exists` is injected so no real tree is needed.
    # The sibling's would-be suggestion is present too, so that case is
    # silenced by the sibling check alone, not by a missing copy.
    present = {
        wt + "/a.rs",
        wt + "/.claude/settings.local.json",
        wt + "/.claude/worktrees/eng-1/a.rs",
    }

    def in_worktree(path):
        return path in present

    # (path, project_dir, env, should_advise)
    advisory_cases = [
        # A base path whose worktree copy exists → advised.
        (base + "/a.rs", wt, {}, True),
        # The `../../../` spelling of the same base file → advised.
        ("../../../a.rs", wt, {}, True),
        # No worktree copy (an ignored, base-only file) → silent.
        (base + "/only-in-base.txt", wt, {}, False),
        # The shared base settings file is read there on purpose → silent.
        (base + "/.claude/settings.local.json", wt, {}, False),
        # A sibling worktree has no worktree-local copy → silent.
        (base + "/.claude/worktrees/eng-1/a.rs", wt, {}, False),
        # Reading inside this worktree is exactly right → silent.
        (wt + "/a.rs", wt, {}, False),
        # A base session has nothing to redirect to → silent.
        (base + "/a.rs", base, {}, False),
        # The escape silences the note as it lifts the block.
        (base + "/a.rs", wt, {ESCAPE_ENV: "1"}, False),
    ]
    for spelled, pd, env, should_advise in advisory_cases:
        code, message = evaluate(payload("Read", spelled), pd, env, in_worktree)
        if code != 0 or bool(message) != should_advise:
            failures.append(
                "  Read %-45s expected advise=%s got code=%s advise=%s"
                % (spelled, should_advise, code, bool(message))
            )
    _, advice = evaluate(payload("Read", base + "/a.rs"), wt, {}, in_worktree)
    if wt + "/a.rs" not in advice or "\n" in advice:
        failures.append("  Read advice lacks the worktree path or is not one line")

    # Output routing: a block to stderr, advice to stdout as the PreToolUse
    # `additionalContext` JSON, and a plain allow writes nothing.
    stream, text = _route(*evaluate(payload("Edit", base + "/a.rs"), wt, {}))
    if stream != "stderr" or "Blocked" not in text:
        failures.append("  a block is not routed to stderr")
    stream, text = _route(0, advice)
    try:
        routed = json.loads(text)["hookSpecificOutput"]
    except (ValueError, KeyError, TypeError):
        routed = {}
    if stream != "stdout" or routed != {
        "hookEventName": "PreToolUse",
        "additionalContext": advice,
    }:
        failures.append("  Read advice is not routed as additionalContext JSON")
    if _route(0, "") != (None, ""):
        failures.append("  a plain allow writes output")

    if failures:
        sys.stderr.write("self-test FAILED:\n" + "\n".join(failures) + "\n")
        return 1
    total = len(cases) + len(tilde_cases) + len(relative_cases) + len(advisory_cases)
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
    project_dir = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    code, message = evaluate(payload, project_dir, os.environ)
    stream, text = _route(code, message)
    if stream == "stderr":
        sys.stderr.write(text)
    elif stream == "stdout":
        sys.stdout.write(text)
    return code


def _route(code, message):
    """Return (stream, text) for an `evaluate` result: where the hook writes.

    A block (2) goes to stderr, which Claude Code feeds back on exit 2. An
    advisory message (0 plus text) goes to stdout as the PreToolUse
    `additionalContext` JSON, since exit-0 stderr never reaches the model.
    Anything else writes nothing: `(None, "")`.
    """
    if code == 2:
        return "stderr", message + "\n"
    if message:
        output = {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": message,
            }
        }
        return "stdout", json.dumps(output) + "\n"
    return None, ""


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
