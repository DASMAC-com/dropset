#!/usr/bin/env python3
"""Run the deterministic half of the review of agent-filed text.

Before a task brief, a design spec or a set of edges reaches the board, two
cold readers and one cross-check read it. This tool does everything around
those three sub-agents, in the order a session calls it:

``compose``
    Write the input directory (the texts, the Planning document's direction
    and rulings, the open board list, the edges) and the three briefs. Every
    argument is a path or a switch, so a brief cannot carry the session's
    reasoning, and the board and the document never enter its context.
``parse``
    Read the two readers' reports, drop findings with no evidence line, and
    write the deduplicated set for the cross-check.
``verdicts``
    Apply the cross-check's rulings and the session's answers.
``render``
    Write a plan session's change list, or the concern block for one body.
    ``--append`` adds that block to the end of the body file in the bodies
    directory instead of writing it to ``--out``, so a filer never retypes it.
``record``
    Write the pass record beside the body files.

The cross-check ends its report in a ``findings`` block too, so one loader
reads all three: ``[{"id": "F1", "ruling": "upheld", "reason": "..."}]``, with
``severity`` on a ``downgraded`` or ``raised`` ruling. A finding neither reader
raised goes in the same first file, ruled ``added``, under an id of its own and
with a reader finding's fields; it is then answered like any other. A later
round's file rules ``withdrawn`` or ``maintained`` on each contested finding,
and only a maintained one may then be accepted.

The answers file is one JSON object keyed by finding id:
``{"F1": {"answer": "accept", "reason": "...", "operator_specified": false}}``,
``answer`` being ``accept`` or ``contest``.

A report that is missing or has no block, and a finding with no ruling or no
answer, fail the step: a pass that did not finish is never a clear one.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections import Counter
from pathlib import Path

import board_batch
import lens_preamble
import linear_api
import planning_doc
import read_result
import review_summary
from scratch_path import shared_root_refusal

SKILL_DIR = Path(".claude/skills/review-filed")  # store-writes: ok (read only)
#: The role briefs, and the standing prompt each appends after the shared one.
ROLES = ("grounding", "direction", "cross-check")
READERS = ROLES[:2]
BOARD_STATES = ["Todo", "Backlog", "In Progress", "In Review"]
RECORD_NAME = "review-record.json"
RECONSIDERED = ("withdrawn", "maintained")
#: The concern block's heading, and the first line under it. The line keeps a
#: task agent from reading the block as part of its task.
CONCERN_HEADING = "## Reviewer concerns"
CONCERN_NOTICE = (
    "A reviewer's record, for the operator. The task agent does not act on it."
)
#: Outcomes that leave a finding standing.
STANDS = ("agreed", "disputed")


class ReviewError(Exception):
    """A failure worth one clean stderr line, never a traceback."""


def _file(path: str) -> Path:
    found = Path(path)
    if not found.is_file():
        raise ReviewError(f"{path!r} is not a file")
    return found.resolve()


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReviewError(f"reading {path}: {exc}") from exc


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _manifest(input_dir: Path) -> dict:
    return _read_json(input_dir / "manifest.json")


# compose


def direction_text(content: str) -> str:
    """The direction section, then the rulings, from the Planning document."""
    lines = content.splitlines()
    heads = list(read_result.iter_headings(lines))
    for k, (i, depth, text) in enumerate(heads):
        if text.strip() == planning_doc.DIRECTION:
            end = next((j for j, d, _ in heads[k + 1 :] if d <= depth), len(lines))
            break
    else:
        raise ReviewError(
            f"the Planning document has no {planning_doc.DIRECTION!r} section"
        )
    rulings = [line for _, line in planning_doc.rulings_body(content) if line.strip()]
    return "\n".join(
        [f"# {planning_doc.DIRECTION}", *lines[i + 1 : end], ""]
        + [f"# {planning_doc.RULINGS}", "", *(rulings or ["(none)"]), ""]
    )


def board_text(issues: list[dict]) -> str:
    """One line per issue: id, priority, state and title."""
    rows = [
        f"{i['identifier']} p{i.get('priority') or 0} "
        f"[{(i.get('state') or {}).get('name')}] {i['title']}"
        for i in issues
    ]
    return "\n".join(rows) + "\n"


def fetch_live() -> tuple[str, list[dict]]:
    """The Planning document's content and the open board, from Linear."""
    key = linear_api.env_var("DROPSET_LINEAR_API_KEY", error=ReviewError)
    _, content = planning_doc.fetch(key, planning_doc.planning_doc_id())
    project = linear_api.project_id(error=ReviewError)
    return content, board_batch.fetch_issues(key, project, states=BOARD_STATES)


def _inputs_section(out: Path, texts: list[str], edges: str | None, role: str) -> str:
    """What ``role`` opens, and the report shape the tool reads back."""
    lines = ["## Your inputs", "", "Texts under review:", ""]
    lines += [f"- `{out / 'texts' / name}`" for name in texts]
    lines += ["", f"- Direction and rulings: `{out / 'direction.md'}`"]
    lines += [f"- Open board list: `{out / 'board.md'}`"]
    if edges:
        lines += [f"- Proposed edges: `{out / 'texts' / edges}`"]
    if "spec.md" in texts:
        lines += ["", "This is a plan session's pass: `spec.md` is under review."]
    if role not in READERS:
        lines += [
            "",
            "Read the texts first, then the readers' findings:",
            f"`{out / 'findings.json'}`",
            "",
            "## Report format",
            "",
            "End your report with one fenced block, tagged `findings`, holding a JSON",
            "list with one ruling per finding: `id`, `ruling` and `reason`. A first",
            "ruling is `upheld`, `refuted`, `downgraded` or `raised`, the last two",
            "with the new `severity`. A finding of your own that neither reader",
            "raised goes in the same list: `ruling` `added`, an `id` of `X1`, `X2`",
            "and so on, and `file` (a text's name), `line`, `severity`, `claim`,",
            "`evidence` and `replacement`. On a contested finding sent back to you,",
            "rule `withdrawn` or `maintained`.",
        ]
        return "\n".join(lines) + "\n"
    lines += [
        "",
        "## Report format",
        "",
        "End your report with one fenced block, tagged `findings`, holding a JSON",
        "list (`[]` for none). Each finding has `file` (a text's name from the",
        "list above), `line`, `severity` (`blocking`, `warning` or `nit`),",
        "`claim`, `evidence` (a quoted line from the text and, for a claim about",
        "code, one from the code) and `replacement` (the text you propose). A",
        "finding with no `evidence` is dropped.",
    ]
    return "\n".join(lines) + "\n"


def compose(args: argparse.Namespace, root: Path) -> str:
    bodies = Path(args.bodies)
    if not bodies.is_dir():
        raise ReviewError(f"--bodies {args.bodies!r} is not a directory")
    sources = {p.name: p.resolve() for p in sorted(bodies.glob("*.md"))}
    if not sources:
        raise ReviewError(f"--bodies {args.bodies!r} holds no .md body file")
    body_names = list(sources)
    for name, value in (("spec.md", args.spec), ("edges.md", args.edges)):
        if value is None:
            continue
        if name in sources:
            raise ReviewError(f"a body file is named {name}, which is reserved")
        sources[name] = _file(value)
    out = Path(args.out).resolve()
    refusal = shared_root_refusal(str(out))
    if refusal is not None:
        raise ReviewError(refusal)
    if out.exists() and any(out.iterdir()):
        raise ReviewError(f"--out {out} is not empty; a pass starts clean")
    # An earlier pass's record must not speak for this one.
    (bodies / RECORD_NAME).unlink(missing_ok=True)
    # Checked before anything is fetched or written.
    prompts = [SKILL_DIR / f"{n}.md" for n in ("standing", *ROLES)]
    missing = [str(p) for p in prompts if not (root / p).is_file()]
    if missing:
        raise ReviewError(f"missing reader prompt(s): {', '.join(missing)}")

    content, issues = fetch_live()
    direction = direction_text(content)
    (out / "texts").mkdir(parents=True, exist_ok=True)
    (out / "briefs").mkdir(exist_ok=True)
    for name, source in sources.items():
        shutil.copyfile(source, out / "texts" / name)
    (out / "direction.md").write_text(direction, encoding="utf-8")
    (out / "board.md").write_text(board_text(issues), encoding="utf-8")
    edges = "edges.md" if args.edges else None
    for role in ROLES:
        inputs = out / "briefs" / f"inputs-{role}.md"
        section = _inputs_section(out, list(sources), edges, role)
        inputs.write_text(section, encoding="utf-8")
        brief = lens_preamble.compose(
            root,
            [inputs, SKILL_DIR / "standing.md", SKILL_DIR / f"{role}.md"],
            no_facts=True,
            no_grep_tool=not args.grep_tool,
        )
        (out / "briefs" / f"{role}.md").write_text(brief, encoding="utf-8")
    _write_json(
        out / "manifest.json",
        {
            "bodies_dir": str(bodies.resolve()),
            "bodies": body_names,
            "texts": list(sources),
        },
    )
    listing = "".join(f"\n  {out / 'briefs' / (r + '.md')}" for r in ROLES)
    return f"composed {len(sources)} text(s), {len(issues)} board row(s){listing}"


# parse


def _text(value: object, key: str) -> str:
    """A finding's quote field: a string, or a list of them, one per line."""
    if value is None:
        return ""
    parts = value if isinstance(value, list) else [value]
    if not all(isinstance(part, str) for part in parts):
        raise ReviewError(f"a finding's {key!r} is not text")
    return "\n".join(parts)


def _evidenced(row: object, texts: list[str]) -> dict | None:
    """A finding with its quotes as text; ``None`` when it cites no evidence."""
    if not isinstance(row, dict):
        raise ReviewError("a finding is not an object")
    quotes = {k: _text(row.get(k), k) for k in ("evidence", "replacement")}
    if not quotes["evidence"].strip():
        return None
    name = Path(str(row.get("file") or "")).name
    if name not in texts:
        raise ReviewError(f"finding on {row.get('file')!r}, not a reviewed text")
    return {**row, **quotes, "file": name}


def parse(input_dir: Path, reports: dict[str, str]) -> tuple[list[dict], int]:
    """``(findings, dropped)`` from the readers' reports, written to disk."""
    manifest = _manifest(input_dir)
    texts = manifest["texts"]
    (Path(manifest["bodies_dir"]) / RECORD_NAME).unlink(missing_ok=True)
    # A re-parse renumbers, so earlier rulings no longer name these findings.
    (input_dir / "findings.json").unlink(missing_ok=True)
    (input_dir / "verdicts.json").unlink(missing_ok=True)
    rows = review_summary.load_results(
        [f"{role}={_file(path)}" for role, path in reports.items()]
    )
    checked = [_evidenced(row, texts) for row in rows]
    kept = [row for row in checked if row is not None]
    dropped = len(checked) - len(kept)
    findings = [
        {"id": f"F{n}", **group}
        for n, group in enumerate(review_summary.dedup(kept), 1)
    ]
    _write_json(input_dir / "findings.json", findings)
    return findings, dropped


# verdicts


def _rulings(path: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in review_summary.load_results([str(_file(path))]):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ReviewError(f"{path}: a ruling carries no finding id")
        if row["id"] in out:
            raise ReviewError(f"{path}: two rulings on {row['id']}")
        out[row["id"]] = row
    return out


def _first_ruling(finding: dict, ruling: dict | None) -> str:
    """The severity the finding holds after the cross-check's first ruling."""
    fid, order = finding["id"], review_summary.SEVERITY
    if ruling is None:
        raise ReviewError(f"the cross-check gave no ruling on {fid}")
    kind, severity = ruling.get("ruling"), finding["severity"]
    if kind in ("upheld", "refuted", "added"):
        return severity
    if kind not in ("downgraded", "raised"):
        raise ReviewError(f"{fid}: unknown ruling {kind!r}")
    new = ruling.get("severity")
    step = 1 if kind == "raised" else -1
    if new not in order or (order.index(new) - order.index(severity)) * step <= 0:
        raise ReviewError(f"{fid}: {kind} from {severity!r} to {new!r}")
    return new


def settle(
    findings: list[dict], rounds: list[dict[str, dict]], answers: dict
) -> list[dict]:
    """Each finding with its final severity, answer and outcome.

    ``rounds`` is the first rulings, then at most two later rounds.
    """
    if not 1 <= len(rounds) <= 3:
        raise ReviewError("give the rulings, then at most two later rounds")
    ids = {f["id"] for f in findings}
    unknown = sorted(set().union(answers, *rounds) - ids)
    if unknown:
        raise ReviewError(f"unknown finding id(s): {', '.join(unknown)}")
    out, unfinished = [], []
    for finding in findings:
        fid = finding["id"]
        first = rounds[0].get(fid)
        row = {**finding, "severity": _first_ruling(finding, first)}
        row["ruling_reason"] = first.get("reason", "")
        if first["ruling"] == "refuted":
            out.append({**row, "outcome": "refuted"})
            continue
        second = None
        for later in rounds[1:]:
            if fid in later:
                second = later[fid].get("ruling")
                if second not in RECONSIDERED:
                    raise ReviewError(f"{fid}: reconsidered as {second!r}")
        answer = answers.get(fid)
        answer = answer if isinstance(answer, dict) else {}
        said, reason = answer.get("answer"), answer.get("reason")
        specified = answer.get("operator_specified", False)
        if not isinstance(specified, bool):
            raise ReviewError(f"{fid}: operator_specified is true or false")
        conceded = said == "accept" and second == "maintained"
        if second is not None and said != "contest" and not conceded:
            raise ReviewError(f"{fid} was not contested but went back")
        if said not in (None, "accept", "contest"):
            raise ReviewError(f"{fid}: answer is accept or contest")
        if said is None or not isinstance(reason, str) or not reason.strip():
            unfinished.append(f"{fid} stands and has no answer with a reason")
        elif said == "contest" and second is None:
            unfinished.append(f"{fid} is contested and the cross-check has not ruled")
        outcome = "agreed" if said == "accept" else "disputed"
        row.update(
            outcome="withdrawn" if second == "withdrawn" else outcome,
            answer=said,
            reason=reason,
            operator_specified=specified,
        )
        out.append(row)
    if unfinished:
        raise ReviewError("; ".join(unfinished))
    return out


def added_findings(
    findings: list[dict], first: dict[str, dict], texts: list[str]
) -> tuple[list[dict], dict[str, dict]]:
    """The cross-check's own findings, and the first rulings without the bare ones.

    One with no evidence line is dropped, as a reader's is.
    """
    taken = {f["id"] for f in findings}
    added, rulings = [], dict(first)
    for fid, row in first.items():
        if row.get("ruling") != "added":
            continue
        if fid in taken:
            raise ReviewError(f"{fid}: added under a reader finding's id")
        checked = _evidenced(row, texts)
        if checked is None:
            del rulings[fid]
            continue
        group = review_summary.dedup([{**checked, "lens": "cross-check"}])[0]
        added.append({"id": fid, **group})
    return added, rulings


def run_verdicts(args: argparse.Namespace) -> tuple[list[dict], int]:
    """``(settled, dropped)``, ``dropped`` counting evidence-less added ones."""
    input_dir = Path(args.input)
    (input_dir / "verdicts.json").unlink(missing_ok=True)
    findings = _read_json(input_dir / "findings.json")
    answers = _read_json(_file(args.answers))
    if not isinstance(answers, dict):
        raise ReviewError("the answers file is not a JSON object")
    rounds = [_rulings(p) for p in args.rulings]
    added, kept = added_findings(findings, rounds[0], _manifest(input_dir)["texts"])
    # An answer or later ruling on a dropped finding goes with it.
    bare = set(rounds[0]) - set(kept)
    rounds = [{i: r for i, r in one.items() if i not in bare} for one in rounds]
    answers = {i: a for i, a in answers.items() if i not in bare}
    settled = settle(findings + added, rounds, answers)
    _write_json(input_dir / "verdicts.json", settled)
    return settled, len(bare)


# render


def _place(row: dict) -> str:
    return f"{row['file']}:{row['line']} ({row['severity']}, {row['id']})"


def _line(text: str) -> str:
    """``text`` on one line, so it cannot break a list item."""
    return " ".join(text.split())


def _quoted(label: str, values: list[str]) -> list[str]:
    """A label, then each value as a quote, so a newline never breaks a list."""
    out = []
    for value in values:
        out += [f"  {label}:", ""]
        out += [f"  > {line}".rstrip() for line in value.splitlines()] + [""]
    return out


def change_list(settled: list[dict]) -> str:
    """One checkbox per standing finding, for a plan session's one ask."""
    out = ["## Change list", ""]
    for row in (r for r in settled if r["outcome"] in STANDS):
        consensus = "yes" if row["outcome"] == "agreed" else "no"
        advice = "accept" if row["answer"] == "accept" else "decline"
        out += [f"- [ ] {_place(row)}: {_line(row['claim'])}", ""]
        out += _quoted("Evidence", row["evidence"])
        out += _quoted("Change to", row.get("replacement", []))
        out += [
            f"  Consensus: {consensus}. Recommend {advice}: {_line(row['reason'])}",
            "",
        ]
    if len(out) == 2:
        out += ["No finding stands.", ""]
    return "\n".join(out)


def concern_block(settled: list[dict], name: str) -> str:
    """The block for one body; empty when nothing on it needs the operator."""
    rows = [
        r
        for r in settled
        if r["file"] == name
        and r["outcome"] in STANDS
        and (r["outcome"] == "disputed" or r["operator_specified"])
    ]
    if not rows:
        return ""
    out = [CONCERN_HEADING, "", CONCERN_NOTICE, ""]
    for row in rows:
        out += [f"- {row['severity']}: {_line(row['claim'])}", ""]
        out += _quoted("Evidence", row["evidence"])
        out += _quoted("Proposed", row.get("replacement", []))
        out += [f"  Session's answer ({row['answer']}): {_line(row['reason'])}", ""]
    return "\n".join(out)


def run_render(args: argparse.Namespace) -> str:
    input_dir = Path(args.input)
    settled = _read_json(input_dir / "verdicts.json")
    if args.append:
        return append_block(input_dir, settled, args)
    out = Path(args.out)
    if args.body is None:
        text = change_list(settled)
    else:
        name = Path(args.body).name
        if name not in _manifest(input_dir)["texts"]:
            raise ReviewError(f"{name!r} was not reviewed")
        text = concern_block(settled, name)
        if not text:
            out.unlink(missing_ok=True)
            return f"no concerns on {name}; nothing written"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return text if args.full else f"wrote {out} ({len(text.splitlines())} lines)"


def append_block(input_dir: Path, settled: list[dict], args: argparse.Namespace) -> str:
    """The concern block for one body, added to the end of that body file."""
    manifest = _manifest(input_dir)
    if args.body is None:
        raise ReviewError("--append goes with --body, not --changes")
    name = Path(args.body).name
    if name not in manifest["bodies"]:
        raise ReviewError(f"{name!r} is not a reviewed body file; use --out")
    text = concern_block(settled, name)
    if not text:
        return f"no concerns on {name}; nothing appended"
    body = _file(str(Path(manifest["bodies_dir"]) / name))
    stored = body.read_text(encoding="utf-8")
    # A brief may quote the heading inside a code fence; that is not a block.
    title = CONCERN_HEADING.lstrip("# ")
    if any(t == title for _, _, t in read_result.iter_headings(stored.splitlines())):
        raise ReviewError(f"{body} already carries a concern block")
    body.write_text(f"{stored.rstrip()}\n\n{text}", encoding="utf-8")
    return text if args.full else f"appended to {body}"


# record


def record(input_dir: Path) -> tuple[Path, dict]:
    """Write the pass record beside the bodies, complete or not."""
    manifest = _manifest(input_dir)
    done = input_dir / "verdicts.json"
    settled = _read_json(done) if done.is_file() else []
    payload = {
        "files": manifest["texts"],
        "completed": done.is_file(),
        "outcomes": dict(Counter(r["outcome"] for r in settled)),
    }
    path = Path(manifest["bodies_dir"]) / RECORD_NAME
    _write_json(path, payload)
    return path, payload


# cli


def _listing(rows: list[dict], full: bool) -> str:
    if not full:
        return ""
    return "".join(f"\n  {_place(r)}: {r['claim']}" for r in rows)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="filed_review.py", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("compose", help="write the input directory and briefs")
    cmd.add_argument("--bodies", required=True, help="directory of body .md files")
    cmd.add_argument("--spec", help="the plan session's spec file")
    cmd.add_argument("--edges", help="the proposed edges file")
    cmd.add_argument("--out", required=True, help="an empty input directory")
    cmd.add_argument("--grep-tool", action="store_true", help="brief with Grep")
    for name in ("parse", "verdicts", "render", "record"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--input", required=True, help="compose's --out")
        if name == "parse":
            for role in READERS:
                cmd.add_argument(f"--{role}", required=True, help="report file")
        if name == "verdicts":
            cmd.add_argument(
                "--rulings",
                action="append",
                required=True,
                help="cross-check report; repeat for each later round, in order",
            )
            cmd.add_argument("--answers", required=True, help="answers JSON file")
        if name == "render":
            what = cmd.add_mutually_exclusive_group(required=True)
            what.add_argument("--changes", action="store_true")
            what.add_argument(
                "--body", help="one reviewed text, spec.md and edges.md included"
            )
            where = cmd.add_mutually_exclusive_group(required=True)
            where.add_argument("--out", help="file to write")
            where.add_argument(
                "--append",
                action="store_true",
                help="with --body: add the block to that body file",
            )
        if name != "record":
            cmd.add_argument("--full", action="store_true", help="print it all")
    return parser


def run(args: argparse.Namespace) -> str:
    if args.command == "compose":
        return compose(args, Path.cwd())
    if args.command == "parse":
        reports = {role: getattr(args, role) for role in READERS}
        findings, dropped = parse(Path(args.input), reports)
        by = Counter(f["severity"] for f in findings)
        counts = ", ".join(f"{by[s]} {s}" for s in reversed(review_summary.SEVERITY))
        return (
            f"{len(findings)} finding(s): {counts}; {dropped} dropped for no "
            f"evidence -> {Path(args.input) / 'findings.json'}"
            + _listing(findings, args.full)
        )
    if args.command == "verdicts":
        settled, dropped = run_verdicts(args)
        stands = [r for r in settled if r["outcome"] in STANDS]
        by = Counter(r["outcome"] for r in settled)
        counts = ", ".join(f"{n} {k}" for k, n in sorted(by.items())) or "none"
        if dropped:
            counts += f"; {dropped} added dropped for no evidence"
        return f"{len(stands)} stand(s): {counts}" + _listing(stands, args.full)
    if args.command == "render":
        return run_render(args)
    path, payload = record(Path(args.input))
    state = "completed" if payload["completed"] else "NOT completed"
    counts = ", ".join(f"{n} {k}" for k, n in sorted(payload["outcomes"].items()))
    files = len(payload["files"])
    return f"pass {state}, {files} file(s), {counts or 'no outcomes'} -> {path}"


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        print(run(args))
    except (
        ReviewError,
        review_summary.SummaryError,
        lens_preamble.LensPreambleError,
        planning_doc.PlanningDocError,
        board_batch.BoardBatchError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
