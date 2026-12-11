#!/usr/bin/env python3
"""PreToolUse guard: keep sessions off the node's `prod` and `staging` branches.

`prod` and `staging` are pointer branches AWS watches; only the workflows on
main move them, and prod moves only on the operator's approval
(docs/conventions/node-staging.md). A session asks for staging through one
door, `.claude/tools/node_staging.py`, which adds or removes the `staging`
label on the current branch's PR. This hook refuses every other road a session
could take, in a Bash command or a GitHub MCP tool call:

* a `git push` naming either branch as a destination (`staging`,
  `HEAD:prod`, `:staging`, `--delete staging`), and a `--mirror` or
  `--all` / `--branches` push, which can carry either;
* a writing `gh api` call (a method other than GET, or any field) naming
  either branch as a path segment or a field value — a ref update or
  deletion, a merge into it, a rename — or a GraphQL mutation naming one
  (the path percent-decoded first, as GitHub decodes it);
* an approval of a waiting deployment (`pending_deployments`);
* a hand run of `node-staging.yml` or `node-image.yml`, by file or display
  name (`Node staging`, `Node image`, any case), by `gh workflow run`, the
  dispatch endpoint or the MCP's `run_workflow` (its workflow id
  percent-decoded first, as the server passes it to GitHub unescaped);
* any change of the `staging` label other than through the tool: a
  `gh pr|issue edit --add-label/--remove-label`, a `--label` at creation,
  a `gh label` write, a `labels` endpoint write, and an MCP `issue_write`
  that replaces a whole label set (no session writes labels that way);
* a file, branch or PR-base write naming either branch through the MCP.

Its limit is plain: it reads command text, so it guards sessions that follow
the rules, not a determined bypass (a script file, an `--input` body's
fields, a numeric workflow id, a merge of a PR whose base it cannot see, a
push whose destination is implicit — a bare `git push` from a local `staging`
checkout). The wall for
prod is the operator's approval in the `node-prod` environment.

There is **no escape marker**: no session task needs any of these. The guard
fails *open* on an unparseable payload or a shared tokenizer that does not
import, like every guard here.
"""

import json
import os
import posixpath
import re
import sys
import urllib.parse

try:
    import _shell_tokens as sh
except Exception:  # fail open: a missing parse must never wedge the session
    sh = None

MAX_DEPTH = 6
POINTERS = frozenset({"prod", "staging"})
LABEL = "staging"
# Each node workflow's file stem and its `name:` display value, case-folded
# (gh folds case when it resolves a name); the self-test checks the names
# against the workflow files.
NODE_WORKFLOWS = frozenset({"node-staging", "node-image", "node staging", "node image"})

# git global options that consume the following token.
GIT_VALUE_FLAGS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
# `git push` options that consume the following token.
PUSH_VALUE_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
PUSH_ALL_FLAGS = {"--mirror", "--all", "--branches"}
# `gh api` options that consume the following token, and those that carry a
# request field (any field makes gh default the method to POST).
API_VALUE_FLAGS = {
    "-X", "--method", "-H", "--header", "-q", "--jq", "-t", "--template",
    "--hostname", "--cache", "-p", "--preview", "--input",
}  # fmt: skip
API_FIELD_FLAGS = {"-f", "-F", "--field", "--raw-field"}
LABEL_FLAGS = {"--add-label", "--remove-label", "--label", "-l"}
BASE_FLAGS = {"--base", "-B"}

DENY = (
    "Blocked: this call {what}. The `prod` and `staging` branches are moved "
    "only by workflows on main, and a session changes the `staging` label "
    "only through `python3 .claude/tools/node_staging.py request|withdraw` "
    "(docs/conventions/node-staging.md). There is no escape marker: stop and "
    "report rather than retrying another way."
)


def _branch(name):
    """`name` with a leading `+` and `refs/heads/` removed."""
    name = name.lstrip("+")
    return name[len("refs/heads/") :] if name.startswith("refs/heads/") else name


def _is_pointer(value):
    return isinstance(value, str) and _branch(value.strip()) in POINTERS


def _is_node_workflow(value):
    if not isinstance(value, str):
        return False
    # Normalized first: a URL resolver drops a dot segment or a trailing
    # slash, so `node-staging.yml/.` still names the workflow.
    base = posixpath.basename(posixpath.normpath(value.strip())).casefold()
    for ext in (".yml", ".yaml"):
        if base.endswith(ext):
            base = base[: -len(ext)]
    return base in NODE_WORKFLOWS


def _flag_values(args, flags):
    """Every value given to one of `flags`, spaced or glued with `=`."""
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in flags and i + 1 < len(args):
            out.append(args[i + 1])
            i += 2
            continue
        head, eq, tail = a.partition("=")
        if eq and head in flags:
            out.append(tail)
        i += 1
    return out


def _git_push(rest):
    """Reason a `git push` argument list is refused, or None."""
    i = 0
    while i < len(rest):
        t = rest[i]
        if t in PUSH_ALL_FLAGS:
            return "pushes every branch (`%s`), which can carry `prod` or `staging`" % t
        if t in PUSH_VALUE_FLAGS:
            i += 2
            continue
        if not t.startswith("-"):
            dest = t.rsplit(":", 1)[-1]
            if _is_pointer(dest):
                return "pushes to or deletes the `%s` branch" % _branch(dest)
        i += 1
    return None


def _git(argv):
    rest = argv[1:]
    i = 0
    while i < len(rest):
        t = rest[i]
        if t in GIT_VALUE_FLAGS:
            i += 2
        elif t.startswith("-"):
            i += 1
        else:
            return _git_push(rest[i + 1 :]) if t == "push" else None
    return None


def _decoded(path):
    """`path` percent-decoded to a fixed point, before it is split or matched.

    GitHub decodes a path once (`node-staging%2Eyml` resolves the workflow;
    `%252E` is a 404), so one pass is what a dispatch can exploit. Decoding
    until nothing changes refuses the deeper encodings too: a spurious deny
    on a path that would 404 costs nothing, a missed one moves a pointer.
    """
    for _ in range(MAX_DEPTH):
        decoded = urllib.parse.unquote(path)
        if decoded == path:
            break
        path = decoded
    return path


def _segments(path):
    """`path`'s non-empty segments, split at a path, query or fragment mark."""
    return [s for s in re.split(r"[/?#&]", path) if s]


def _gh_api(args):
    method = None
    fields = []
    positional = []
    has_input = any(a == "--input" or a.startswith("--input=") for a in args)
    i = 0
    while i < len(args):
        a = args[i]
        if a in API_FIELD_FLAGS:
            fields.extend(args[i + 1 : i + 2])
            i += 2
            continue
        if a in API_VALUE_FLAGS:
            if a in ("-X", "--method") and i + 1 < len(args):
                method = args[i + 1].upper()
            i += 2
            continue
        head, eq, tail = a.partition("=")
        if eq and head in API_FIELD_FLAGS:
            fields.append(tail)
        elif eq and head == "--method":
            method = tail.upper()
        elif a.startswith("-X") and len(a) > 2:
            method = a[2:].upper()
        elif a[:2] in ("-f", "-F") and len(a) > 2:
            fields.append(a[2:])
        elif not a.startswith("-"):
            positional.append(a)
        i += 1
    if method is None:
        # gh defaults to POST when any field or an `--input` body is given.
        method = "POST" if fields or has_input else "GET"
    if method == "GET":
        return None
    path = _decoded(positional[0]) if positional else ""
    segments = _segments(path)
    values = [f.partition("=")[2] for f in fields]
    if "pending_deployments" in segments:
        return "approves or rejects a waiting deployment"
    if any(_is_node_workflow(s) for s in segments):
        return "dispatches a node workflow by hand"
    if path.lstrip("/") == "graphql":
        query = " ".join(values)
        if "mutation" in query and re.search(
            r"\b(prod|staging|approveDeployments|reviewDeployments)\b", query
        ):
            return "runs a GraphQL mutation naming a pointer branch or label"
        return None
    # Branch names are case-sensitive; the label's name is not.
    if (
        any(s in POINTERS for s in segments)
        or any(_is_pointer(v) for v in values)
        or LABEL in _labels(segments + values)
    ):
        return (
            "writes through the API to a ref, branch or label named `prod` or `staging`"
        )
    if re.search(r"issues/\d+/labels/?$", path) and method in ("PUT", "DELETE"):
        return "replaces or clears a PR's whole label set"
    if re.search(r"(issues|pulls)/\d+/?$", path) and any(
        f.partition("=")[0].startswith("labels") for f in fields
    ):
        return "replaces a PR's or issue's whole label set"
    return None


def _labels(values):
    """Label names, comma lists split, lowercased: GitHub matches label names
    case-insensitively, so `Staging` applies the `staging` label."""
    return [
        v.strip().lower()
        for value in values
        if isinstance(value, str)
        for v in value.split(",")
    ]


def _gh(argv):
    args = argv[1:]
    if not args:
        return None
    sub, rest = args[0], args[1:]
    if sub == "api":
        return _gh_api(rest)
    verb = rest[0] if rest else ""
    tail = rest[1:]
    if sub == "workflow" and verb == "run":
        if any(_is_node_workflow(a) for a in tail if not a.startswith("-")):
            return "runs a node workflow by hand"
    if sub == "label" and verb in ("create", "edit", "delete", "clone"):
        if LABEL in _labels(tail) or LABEL in _labels(
            _flag_values(tail, {"--name", "-n"})
        ):
            return "creates, edits or deletes the `staging` label"
    if sub in ("pr", "issue") and verb in ("edit", "create"):
        if LABEL in _labels(_flag_values(tail, LABEL_FLAGS)):
            return "changes the `staging` label outside `node_staging.py`"
        if sub == "pr" and any(_is_pointer(v) for v in _flag_values(tail, BASE_FLAGS)):
            return "targets a PR at a pointer branch"
    if sub == "repo" and verb == "sync":
        if any(_is_pointer(v) for v in _flag_values(tail, {"--branch", "-b"})):
            return "syncs a pointer branch"
    return None


def shell_reason(cmd, depth=0):
    """Reason the shell command `cmd` is refused, or None."""
    if sh is None or depth > MAX_DEPTH:
        return None
    rewritten, nested, _ = sh.raw_pass(cmd.replace("\\\n", ""))
    nested = list(nested)
    for seg, _ in sh.segments(sh.tokenize(rewritten)):
        argv, inner, _, _ = sh.unwrap(seg)
        nested.extend(inner)
        if not argv:
            continue
        program = os.path.basename(argv[0])
        reason = (
            _git(argv) if program == "git" else _gh(argv) if program == "gh" else None
        )
        if reason:
            return reason
    for payload in nested:
        if payload and payload != cmd:
            reason = shell_reason(payload, depth + 1)
            if reason:
                return reason
    return None


def _is_github_tool(name):
    return isinstance(name, str) and name.startswith("mcp__") and "github" in name


def mcp_reason(name, args):
    """Reason a GitHub MCP call is refused, or None."""
    op = name.rsplit("__", 1)[-1]
    if op.startswith(("get_", "list_", "search_")):
        return None
    if "deployment" in op:
        return "acts on a deployment"
    if _is_pointer(args.get("branch")):
        return "writes a file or branch on `%s`" % _branch(args["branch"])
    if _is_pointer(args.get("base")):
        return "targets a PR at a pointer branch"
    if op == "actions_run_trigger" and args.get("method") == "run_workflow":
        # The server put `get_workflow`'s id in the path unescaped (probed:
        # `node-staging%2Eyml` resolved); a dispatch builds its path alike,
        # so any segment before a `/`, `?` or `#` can name the workflow.
        wid = _decoded(str(args.get("workflow_id", "")))
        if any(_is_node_workflow(s) for s in _segments(wid)):
            return "runs a node workflow by hand"
    # No `_decoded` here: the server looks a label up through GraphQL
    # (`label(name:)`), which matches the name literally (probed:
    # `dock%65r` and `DOCKER` are not found where `docker` is), so an
    # encoded name cannot reach the real label.
    if op == "label_write" and LABEL in _labels(
        [args.get("name"), args.get("new_name")]
    ):
        return "creates, edits or deletes the `staging` label"
    if op == "issue_write" and args.get("labels") is not None:
        if args.get("method") != "create":
            return "replaces a PR's or issue's whole label set"
        labels = args["labels"]
        if LABEL in _labels(labels if isinstance(labels, list) else [labels]):
            return "sets the `staging` label outside `node_staging.py`"
    return None


def evaluate(payload):
    """Return (exit_code, message). exit_code 2 blocks; 0 allows."""
    if not isinstance(payload, dict):
        return 0, ""
    name = payload.get("tool_name")
    args = payload.get("tool_input") or {}
    if not isinstance(args, dict):
        return 0, ""
    reason = None
    if name == "Bash":
        cmd = args.get("command", "")
        if isinstance(cmd, str) and cmd.strip():
            reason = shell_reason(cmd)
    elif _is_github_tool(name):
        reason = mcp_reason(name, args)
    return (2, DENY.format(what=reason)) if reason else (0, "")


GH = "mcp__github__"

# (tool_name, tool_input, should_block)
CASES = [
    # Pushes and deletions of either branch.
    ("Bash", "git push origin staging", True),
    ("Bash", "git push origin HEAD:prod", True),
    ("Bash", "git push origin +eng-1:refs/heads/staging", True),
    ("Bash", "git push origin :staging", True),
    ("Bash", "git push origin --delete prod", True),
    ("Bash", "git push -d origin staging", True),
    ("Bash", "git -C /x push origin staging", True),
    ("Bash", "git push --mirror origin", True),
    ("Bash", "git push --all origin", True),
    ("Bash", "ls && git push origin staging", True),
    ("Bash", "bash -c 'git push origin prod'", True),
    # API writes to either ref, a merge into it.
    ("Bash", "gh api -X PATCH repos/o/r/git/refs/heads/staging -f sha=abc", True),
    ("Bash", "gh api --method DELETE repos/o/r/git/refs/heads/prod", True),
    ("Bash", "gh api repos/o/r/git/refs -f ref=refs/heads/staging -f sha=a", True),
    ("Bash", "gh api repos/o/r/merges -f base=prod -f head=eng-1", True),
    ("Bash", "gh api repos/o/r/branches/staging/rename -f new_name=x", True),
    (
        "Bash",
        "gh api graphql -f query='mutation { updateRef(name: \"staging\") }'",
        True,
    ),
    # Deployment approval.
    (
        "Bash",
        "gh api -X POST repos/o/r/actions/runs/1/pending_deployments -f state=approved",
        True,
    ),
    # Hand runs of the node workflows.
    ("Bash", "gh workflow run node-staging.yml", True),
    ("Bash", "gh workflow run node-image.yml -f action=rollback", True),
    ("Bash", "gh workflow run node-image", True),
    ("Bash", "gh workflow run 'Node staging'", True),
    ("Bash", 'gh workflow run "node image" -f action=rollback', True),
    ("Bash", "gh workflow run Node\\ staging", True),
    # A long s (U+017F) case-folds to `s`, as gh's name match folds it.
    ("Bash", "gh workflow run 'Node staging'".replace(" s", " " + chr(0x17F)), True),
    (
        "Bash",
        "gh api -X POST repos/o/r/actions/workflows/node-staging.yml/dispatches -f ref=main",
        True,
    ),
    # A percent-encoded path segment, which GitHub decodes once; a double
    # encoding (a 404 there) is refused too, and so is an encoded pointer ref.
    (
        "Bash",
        "gh api -X POST repos/o/r/actions/workflows/node-staging%2Eyml/dispatches -f ref=main",
        True,
    ),
    (
        "Bash",
        "gh api -X POST repos/o/r/actions/workflows/node-staging%252Eyml/dispatches -f ref=main",
        True,
    ),
    ("Bash", "gh api -X DELETE repos/o/r/git/refs/heads/%70rod", True),
    ("Bash", "gh api repos/o/r/actions/workflows/node-staging%2Eyml", False),
    # The label, outside the tool.
    ("Bash", "gh pr edit 12 --add-label staging", True),
    ("Bash", "gh pr edit --remove-label=staging", True),
    ("Bash", "gh pr edit 12 --add-label bug,staging", True),
    ("Bash", "gh pr create --label staging --title t", True),
    ("Bash", "gh issue edit 12 --add-label staging", True),
    ("Bash", "gh label delete staging --yes", True),
    ("Bash", "gh label create staging --color ff0000", True),
    ("Bash", "gh label edit bug --name staging", True),
    ("Bash", "gh repo sync --branch prod", True),
    (
        "Bash",
        "gh api graphql -f query='mutation { approveDeployments(input: {}) }'",
        True,
    ),
    ("Bash", "gh label create bug --color ff0000", False),
    ("Bash", "gh api graphql -f query='query { repository { name } }'", False),
    ("Bash", "gh api repos/o/r/issues/12/labels -f 'labels[]=staging'", True),
    ("Bash", "gh api -X PUT repos/o/r/issues/12/labels -f 'labels[]=bug'", True),
    ("Bash", "gh api -X DELETE repos/o/r/issues/12/labels", True),
    ("Bash", "gh pr create --base staging --title t", True),
    # Allowed neighbors.
    ("Bash", "git push origin eng-2779", False),
    ("Bash", "git push -u origin HEAD", False),
    ("Bash", "git push origin staging-notes", False),
    ("Bash", "git push --force-with-lease origin eng-1:eng-1", False),
    ("Bash", "git fetch origin staging", False),
    ("Bash", "git log origin/prod -n 3", False),
    ("Bash", "git ls-remote origin staging", False),
    ("Bash", "gh api repos/o/r/git/refs/heads/staging", False),
    ("Bash", "gh api repos/o/r/branches/prod --jq .commit.sha", False),
    ("Bash", "gh api repos/o/r/actions/runs/1/pending_deployments", False),
    ("Bash", "gh workflow view node-staging.yml", False),
    ("Bash", "gh workflow run ci.yml", False),
    ("Bash", "gh workflow run 'Node image build'", False),
    ("Bash", "gh pr view 12 --json labels", False),
    ("Bash", "gh pr edit 12 --add-label bug", False),
    ("Bash", "gh api repos/o/r/issues/12/labels -f 'labels[]=bug'", False),
    ("Bash", "python3 .claude/tools/node_staging.py request", False),
    ("Bash", "python3 .claude/tools/node_staging.py withdraw", False),
    ("Bash", "git commit -m 'never git push origin staging'", False),
    # GitHub MCP calls.
    (GH + "create_branch", {"branch": "staging"}, True),
    (GH + "create_or_update_file", {"branch": "prod", "path": "a"}, True),
    (GH + "push_files", {"branch": "refs/heads/staging", "files": []}, True),
    (GH + "delete_file", {"branch": "staging", "path": "a"}, True),
    (GH + "create_pull_request", {"base": "prod", "head": "eng-1"}, True),
    (GH + "update_pull_request", {"pullNumber": 1, "base": "staging"}, True),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-image.yml"},
        True,
    ),
    # An encoded MCP workflow id, which the server sends unescaped and
    # GitHub decodes; a double encoding is refused too.
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-staging%2Eyml"},
        True,
    ),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-image%252Eyml"},
        True,
    ),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "ci%2Eyml"},
        False,
    ),
    # A dot segment or trailing slash a URL resolver would drop.
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-staging.yml/."},
        True,
    ),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-image.yml/x/.."},
        True,
    ),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-staging.yml%2F"},
        True,
    ),
    # A query or fragment mark that turns the rest of the path into one.
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-staging.yml/dispatches?"},
        True,
    ),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "node-image.yml%23"},
        True,
    ),
    (GH + "label_write", {"method": "delete", "name": "staging"}, True),
    (
        GH + "label_write",
        {"method": "update", "name": "x", "new_name": "staging"},
        True,
    ),
    (
        GH + "issue_write",
        {"method": "update", "issue_number": 1, "labels": ["bug"]},
        True,
    ),
    (GH + "issue_write", {"method": "create", "labels": ["staging"]}, True),
    (GH + "create_branch", {"branch": "eng-1", "from_branch": "staging"}, False),
    (GH + "get_file_contents", {"path": "a", "ref": "staging"}, False),
    (GH + "list_commits", {"sha": "prod"}, False),
    (GH + "create_pull_request", {"base": "main", "head": "eng-1"}, False),
    (
        GH + "actions_run_trigger",
        {"method": "run_workflow", "workflow_id": "ci.yml"},
        False,
    ),
    (GH + "issue_write", {"method": "update", "issue_number": 1, "title": "t"}, False),
    (GH + "issue_write", {"method": "create", "labels": ["bug"]}, False),
    ("Read", {"file_path": "staging"}, False),
    # Review fixes: an `--input` body implies POST, label names match
    # case-insensitively, a whole-set PATCH, a malformed labels value.
    ("Bash", "gh api repos/o/r/branches/staging/rename --input body.json", True),
    ("Bash", "gh api repos/o/r/git/refs/heads/staging --input=body.json", True),
    ("Bash", "gh pr edit 12 --add-label Staging", True),
    ("Bash", "gh api -X DELETE repos/o/r/issues/12/labels/Staging", True),
    ("Bash", "gh api repos/o/r/issues/12/labels -f 'labels[]=STAGING'", True),
    ("Bash", "gh api -X PATCH repos/o/r/issues/12 -f 'labels[]=bug'", True),
    ("Bash", "gh api -X PATCH repos/o/r/issues/12 -f title=t", False),
    (GH + "label_write", {"method": "update", "name": "STAGING"}, True),
    (GH + "issue_write", {"method": "create", "labels": "staging"}, True),
    (GH + "issue_write", {"method": "create", "labels": 5}, False),
    # Pins current behavior: an encoded name passes, since the server's
    # GraphQL lookup never decodes it and so never reaches `staging`.
    (GH + "label_write", {"method": "delete", "name": "stag%69ng"}, False),
]


def _display_name_drift():
    """Each node workflow's `name:` on disk that `NODE_WORKFLOWS` lacks."""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    missing = []
    for stem in ("node-staging", "node-image"):
        path = os.path.join(root, ".github", "workflows", stem + ".yml")
        with open(path, encoding="utf-8") as f:
            m = re.search(r"^name:\s*['\"]?(.+?)['\"]?\s*$", f.read(), re.M)
        if not m or not _is_node_workflow(m.group(1)):
            missing.append("  %s name %r" % (stem, m and m.group(1)))
    return missing


def _self_test():
    failures = _display_name_drift()
    for name, tool_input, should_block in CASES:
        if isinstance(tool_input, str):
            tool_input = {"command": tool_input}
        code, _ = evaluate({"tool_name": name, "tool_input": tool_input})
        if (code == 2) != should_block:
            failures.append(
                "  %s %r expected block=%s" % (name, tool_input, should_block)
            )
    if failures:
        sys.stderr.write("self-test FAILED:\n" + "\n".join(failures) + "\n")
        return 1
    sys.stdout.write("self-test OK (%d cases)\n" % len(CASES))
    return 0


def main(argv):
    if "--self-test" in argv:
        return _self_test()
    try:
        payload = json.loads(sys.stdin.read())
        code, message = evaluate(payload)
    except Exception:
        # Fail open: a read, parse or internal error must never wedge the
        # session.
        return 0
    if message:
        sys.stderr.write(message + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
