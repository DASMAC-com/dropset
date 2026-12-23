"""Tests for deps_audit.py — run with `make tools-test T=test_deps_audit`."""

# cspell:word ECONNREFUSED

from __future__ import annotations

import contextlib
import http.client
import io
import json
import tempfile
import unittest
import unittest.mock
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

import deps_audit
from deps_audit import (
    band,
    cvss3_score,
    parse_cargo,
    parse_ignores,
    parse_pnpm,
    render,
    run_audit,
    summarize,
)

# A trimmed `cargo audit --json`: one scored vulnerability, one with no CVSS,
# an unsound warning and a yanked crate (which has no advisory).
CARGO = {
    "vulnerabilities": {
        "found": True,
        "count": 2,
        "list": [
            {
                "advisory": {
                    "id": "RUSTSEC-2026-0185",
                    "package": "quinn-proto",
                    "title": "Remote memory exhaustion",
                    "cvss": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H",
                },
                "versions": {"patched": [">=0.11.15"], "unaffected": []},
                "package": {"name": "quinn-proto", "version": "0.11.14"},
            },
            {
                "advisory": {
                    "id": "RUSTSEC-2025-0111",
                    "package": "tokio-tar",
                    "title": "PAX headers",
                    "cvss": None,
                },
                "versions": {"patched": [], "unaffected": []},
                "package": {"name": "tokio-tar", "version": "0.3.1"},
            },
        ],
    },
    "warnings": {
        "unsound": [
            {
                "kind": "unsound",
                "package": {"name": "lru", "version": "0.12.5"},
                "advisory": {"id": "RUSTSEC-2026-0002", "title": "IterMut"},
                "versions": {"patched": [">=0.16.3"]},
            }
        ],
        "yanked": [
            {
                "kind": "yanked",
                "package": {"name": "spin", "version": "0.9.8"},
                "advisory": None,
                "versions": None,
            }
        ],
    },
}

# A trimmed `pnpm audit --json`: two advisories, keyed by npm's numeric id.
PNPM = {
    "actions": [],
    "advisories": {
        "1089867": {
            "findings": [
                {"version": "0.0.1", "paths": ["decks>spectacle>remark-parse>trim"]}
            ],
            "id": 1089867,
            "title": "ReDoS in trim",
            "severity": "high",
            "module_name": "trim",
            "github_advisory_id": "GHSA-w5p7-h5w8-2hfq",
            "patched_versions": ">=0.0.3",
        },
        "1200000": {
            "findings": [
                {"version": "1.9.0", "paths": ["a>shell-quote"]},
                {"version": "1.9.1", "paths": ["b>shell-quote"]},
            ],
            "id": 1200000,
            "title": "quote() command injection",
            "severity": "critical",
            "module_name": "shell-quote",
            "github_advisory_id": "GHSA-pqg4-j6r4-53mv",
            "patched_versions": ">=1.11.0",
        },
    },
    "metadata": {"vulnerabilities": {"high": 1, "critical": 1}},
}

IGNORES = """\
[advisories]
ignore = [
  "RUSTSEC-2025-0111", # until 2027-01-01: no fix upstream; dev-only via testcontainers
  # a comment line is not an entry
  "RUSTSEC-2099-0001", # until 2027-01-01: matches nothing, so it is stale
]
"""


# What `pnpm audit --prod --json` really prints, at exit 1, when the registry
# is unreachable — the shape that must not read as an all-clear.
PNPM_ERROR = {
    "error": {
        "code": "ECONNREFUSED",
        "message": "request to http://127.0.0.1:9/-/npm/v1/security/audits/quick"
        " failed, reason: connect ECONNREFUSED 127.0.0.1:9",
    }
}


def write_ignores(tmp, name, text):
    """Put one list in the ignore store under the test root."""
    store = deps_audit.store_dir(Path(tmp))
    store.mkdir(parents=True, exist_ok=True)
    (store / name).write_text(text)


def fake_run(
    cargo_rc=1,
    pnpm_rc=1,
    installed=True,
    install_rc=0,
    cargo_out=CARGO,
    pnpm_out=PNPM,
):
    calls = []

    def run(cmd, timeout, cwd=None):
        calls.append(cmd)
        if cmd[:3] == ["cargo", "audit", "--version"]:
            return (0, "cargo-audit 0.22.2", "") if installed else (101, "", "no such")
        if cmd[:2] == ["cargo", "install"]:
            return install_rc, "", "error: failed to compile" if install_rc else ""
        if cmd[:2] == ["cargo", "audit"]:
            return cargo_rc, json.dumps(cargo_out), ""
        if cmd[:2] == ["pnpm", "audit"]:
            return pnpm_rc, json.dumps(pnpm_out), "ERR" if pnpm_rc > 1 else ""
        return 127, "", "unexpected"

    run.calls = calls
    return run


class CvssTests(unittest.TestCase):
    def test_known_vectors_score_to_their_published_base_scores(self):
        cases = {
            "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H": 7.5,
            "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H": 9.8,
            "CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N": 6.1,
            "CVSS:3.0/AV:L/AC:H/PR:L/UI:N/S:U/C:L/I:N/A:N": 2.5,
            "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N": 0.0,
        }
        for vector, score in cases.items():
            with self.subTest(vector=vector):
                self.assertEqual(cvss3_score(vector), score)

    def test_a_vector_it_cannot_score_is_unrated(self):
        self.assertIsNone(cvss3_score("CVSS:4.0/AV:N/AC:L/AT:N/PR:N/UI:N"))
        self.assertIsNone(cvss3_score("CVSS:3.1/AV:Q"))
        self.assertIsNone(cvss3_score(""))
        self.assertEqual(band(None), "unrated")

    def test_bands_follow_the_cvss_rating_scale(self):
        self.assertEqual(
            [band(s) for s in (9.0, 7.0, 6.9, 4.0, 0.1, 0.0)],
            ["critical", "high", "moderate", "moderate", "low", "info"],
        )


class ParseTests(unittest.TestCase):
    def test_cargo_vulnerabilities_and_warnings(self):
        found = {f["id"]: f for f in parse_cargo(CARGO)}
        self.assertEqual(found["RUSTSEC-2026-0185"]["severity"], "high")
        self.assertEqual(found["RUSTSEC-2026-0185"]["fixed"], ">=0.11.15")
        self.assertEqual(found["RUSTSEC-2025-0111"]["severity"], "unrated")
        self.assertEqual(found["RUSTSEC-2025-0111"]["fixed"], "no fix")
        self.assertEqual(found["RUSTSEC-2026-0002"]["severity"], "warning")
        self.assertIn("unsound", found["RUSTSEC-2026-0002"]["title"])
        self.assertIn("yanked:spin@0.9.8", found)
        # A yanked crate is fixed by `cargo update`, never left as no fix.
        self.assertEqual(found["yanked:spin@0.9.8"]["fixed"], deps_audit.YANK_FIX)
        # A warning's own patched range still wins.
        self.assertEqual(found["RUSTSEC-2026-0002"]["fixed"], ">=0.16.3")

    def test_the_default_json_view_is_the_actionable_set(self):
        reasons, _ = parse_ignores(IGNORES)
        s = summarize(parse_cargo(CARGO) + parse_pnpm(PNPM), reasons, None, [])
        view = deps_audit.actionable(s)
        self.assertNotIn("findings", view)
        self.assertNotIn("ignored", view)
        self.assertTrue(all(not a["ignored"] for a in view["advisories"]))
        self.assertEqual(view["ignored_count"], len(s["ignored"]))
        live = {a["id"] for a in view["advisories"]}
        self.assertEqual(set(view["fixed_ids"]) | set(view["unfixed_ids"]), live)
        self.assertIn("yanked:spin@0.9.8", view["fixed_ids"])
        self.assertLess(len(json.dumps(view)), len(json.dumps(s)))

    def test_pnpm_keys_by_ghsa_and_folds_findings(self):
        found = {f["id"]: f for f in parse_pnpm(PNPM)}
        self.assertEqual(set(found), {"GHSA-w5p7-h5w8-2hfq", "GHSA-pqg4-j6r4-53mv"})
        quote = found["GHSA-pqg4-j6r4-53mv"]
        self.assertEqual(quote["version"], "1.9.0, 1.9.1")
        self.assertEqual(quote["paths"], ["a>shell-quote", "b>shell-quote"])
        self.assertEqual(quote["severity"], "critical")

    def test_an_npm_unpatched_range_is_no_fix(self):
        unpatched = json.loads(json.dumps(PNPM))
        unpatched["advisories"]["1200000"]["patched_versions"] = "<0.0.0"
        found = {f["id"]: f for f in parse_pnpm(unpatched)}
        self.assertEqual(found["GHSA-pqg4-j6r4-53mv"]["fixed"], deps_audit.NO_FIX)
        s = summarize(parse_pnpm(unpatched), {}, None, [])
        # Never filed: a critical with no patched release awaits a fix.
        self.assertEqual(s["awaiting_fix"], ["GHSA-pqg4-j6r4-53mv"])
        row = next(a for a in s["advisories"] if a["id"] == "GHSA-pqg4-j6r4-53mv")
        self.assertIsNone(row["fixed"])


class IgnoreTests(unittest.TestCase):
    def test_reasons_parse_and_comment_lines_are_skipped(self):
        reasons, unreasoned = parse_ignores(IGNORES)
        self.assertEqual(set(reasons), {"RUSTSEC-2025-0111", "RUSTSEC-2099-0001"})
        self.assertEqual(
            reasons["RUSTSEC-2025-0111"],
            {
                "reason": "no fix upstream; dev-only via testcontainers",
                "expires": "2027-01-01",
            },
        )
        self.assertEqual(unreasoned, [])

    def test_an_ignore_without_a_reason_is_named(self):
        reasons, unreasoned = parse_ignores(
            'ignore = [\n  "RUSTSEC-1",\n  "RUSTSEC-2", #   \n'
            '  "RUSTSEC-3", # until 2027-01-01:\n]\n'
        )
        self.assertEqual(
            unreasoned,
            [
                "line 2: RUSTSEC-1: no reason",
                "line 3: RUSTSEC-2: no reason",
                "line 4: RUSTSEC-3: no reason",
            ],
        )
        self.assertEqual(reasons, {})

    def test_an_ignore_without_an_expiry_is_named_but_still_ignored(self):
        reasons, unreasoned = parse_ignores(
            'ignore = [\n  "RUSTSEC-1", # no date\n'
            '  "RUSTSEC-2", # until someday: a malformed date\n]\n'
        )
        self.assertEqual(
            unreasoned,
            ["line 2: RUSTSEC-1: no expiry", "line 3: RUSTSEC-2: no expiry"],
        )
        self.assertEqual(reasons["RUSTSEC-1"], {"reason": "no date", "expires": None})
        self.assertIsNone(reasons["RUSTSEC-2"]["expires"])

    def test_check_ignores_fails_on_a_dateless_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_ignores(
                tmp,
                deps_audit.CARGO_IGNORES,
                'ignore = [\n  "RUSTSEC-1", # a reason, no date\n]\n',
            )
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(deps_audit.check_ignores(Path(tmp)), 1)
            self.assertIn("line 2: RUSTSEC-1: no expiry", out.getvalue())

    def test_an_inline_list_hides_whose_reason_is_whose(self):
        _reasons, unreasoned = parse_ignores('ignore = ["A", "B"] # both\n')
        self.assertEqual(len(unreasoned), 1)

    def test_a_well_formed_fixture_store_passes_the_shape_check(self):
        # The standing-exception rule over an embedded fixture, no local file.
        with tempfile.TemporaryDirectory() as tmp:
            for name in deps_audit.IGNORE_FILES:
                write_ignores(tmp, name, IGNORES)
            self.assertEqual(deps_audit.check_ignores(Path(tmp)), 0)


class StoreWriteTests(unittest.TestCase):
    def store(self, tmp):
        return Path(tmp) / "store"

    def test_add_writes_a_parseable_entry_and_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            say = deps_audit.add_entry(
                store, "cargo", "RUSTSEC-1", "2027-01-01", "why", dry_run=True
            )
            self.assertIn("would add", say)
            self.assertFalse(store.exists())
            deps_audit.add_entry(
                store, "cargo", "RUSTSEC-1", "2027-01-01", "why", dry_run=False
            )
            reasons, problems = deps_audit.load_ignores(store, deps_audit.CARGO_IGNORES)
            self.assertEqual(
                reasons["RUSTSEC-1"], {"reason": "why", "expires": "2027-01-01"}
            )
            self.assertEqual(problems, [])

    def test_add_refuses_no_reason_no_date_a_bad_id_and_a_duplicate(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            for ident, until, reason in (
                ("RUSTSEC-1", "2027-01-01", ""),
                ("RUSTSEC-1", "2027-01-01", "  "),
                ("RUSTSEC-1", "", "why"),
                ("RUSTSEC-1", "soon", "why"),
                ('X", "Y', "2027-01-01", "why"),
                ("RUSTSEC-1\n", "2027-01-01", "why"),
                ("RUSTSEC-1", "2027-01-01", "a\rb"),
                ("RUSTSEC-1", "2027-01-01", "a b"),
                ("RUSTSEC-1", "2027-01-01", "a b"),
            ):
                with self.subTest(ident=ident, until=until, reason=reason):
                    with self.assertRaises(ValueError):
                        deps_audit.add_entry(
                            store, "cargo", ident, until, reason, False
                        )
            self.assertFalse(store.exists())
            deps_audit.add_entry(
                store, "cargo", "RUSTSEC-1", "2027-01-01", "why", False
            )
            with self.assertRaises(ValueError):
                deps_audit.add_entry(
                    store, "cargo", "RUSTSEC-1", "2027-02-02", "again", False
                )

    def test_add_writes_the_date_in_the_form_the_parser_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            deps_audit.add_entry(store, "cargo", "RUSTSEC-1", "20270101", "why", False)
            reasons, problems = deps_audit.load_ignores(store, "audit.toml")
            self.assertEqual(reasons["RUSTSEC-1"]["expires"], "2027-01-01")
            self.assertEqual(problems, [])

    def test_the_cli_remove_and_import_reach_the_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = ["--root", str(Path(tmp))]
            source = Path(tmp) / "old.toml"
            source.write_text(IGNORES)
            argv = ["import", *root, "--ecosystem", "cargo", "--file", str(source)]
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(deps_audit.main(argv), 0)
                rm = ["remove", *root, "--id", "RUSTSEC-2025-0111"]
                self.assertEqual(deps_audit.main(rm), 0)
            store = deps_audit.store_dir(Path(tmp))
            left = deps_audit.load_ignores(store, "audit.toml")[0]
            self.assertEqual(list(left), ["RUSTSEC-2099-0001"])
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    deps_audit.main(["import", *root])

    def test_remove_drops_one_entry_and_keeps_the_rest(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            for ident in ("RUSTSEC-1", "RUSTSEC-2"):
                deps_audit.add_entry(store, "cargo", ident, "2027-01-01", "why", False)
            self.assertIn(
                "would remove", deps_audit.remove_entry(store, "RUSTSEC-1", None, True)
            )
            self.assertEqual(len(deps_audit.load_ignores(store, "audit.toml")[0]), 2)
            deps_audit.remove_entry(store, "RUSTSEC-1", "cargo", False)
            self.assertEqual(
                list(deps_audit.load_ignores(store, "audit.toml")[0]), ["RUSTSEC-2"]
            )
            with self.assertRaises(ValueError):
                deps_audit.remove_entry(store, "RUSTSEC-1", None, False)

    def test_list_ranks_by_expiry_and_summarizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            deps_audit.add_entry(
                store, "cargo", "RUSTSEC-late", "2028-01-01", "x", False
            )
            deps_audit.add_entry(store, "pnpm", "GHSA-soon", "2026-12-01", "x", False)
            deps_audit.add_entry(
                store, "cargo", "RUSTSEC-mid", "2027-06-01", "x", False
            )
            text = deps_audit.list_entries(store, full=False, top=2)
            lines = text.splitlines()
            self.assertIn("3 ignore(s): 2 cargo, 1 pnpm, 0 actions", lines[0])
            self.assertIn("GHSA-soon", lines[1])
            self.assertIn("RUSTSEC-mid", lines[2])
            self.assertNotIn("RUSTSEC-late", text)
            self.assertIn("1 more", lines[3])
            self.assertIn("RUSTSEC-late", deps_audit.list_entries(store, True, 2))

    def test_import_skips_and_counts_ids_already_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            source = Path(tmp) / "old.toml"
            source.write_text(IGNORES)
            deps_audit.add_entry(
                store, "cargo", "RUSTSEC-2025-0111", "2030-01-01", "mine", False
            )
            say = deps_audit.import_entries(store, "cargo", source, dry_run=True)
            self.assertEqual(
                say, "would import 1 into audit.toml, skipped 1 already present"
            )
            self.assertEqual(len(deps_audit.load_ignores(store, "audit.toml")[0]), 1)
            deps_audit.import_entries(store, "cargo", source, dry_run=False)
            reasons, problems = deps_audit.load_ignores(store, "audit.toml")
            self.assertEqual(
                sorted(reasons), ["RUSTSEC-2025-0111", "RUSTSEC-2099-0001"]
            )
            # The existing entry is kept as it was, never duplicated or replaced.
            self.assertEqual(reasons["RUSTSEC-2025-0111"]["reason"], "mine")
            self.assertEqual(problems, [])
            again = deps_audit.import_entries(store, "cargo", source, dry_run=False)
            self.assertIn("imported 0", again)
            self.assertIn("skipped 2", again)

    def test_import_of_a_malformed_source_imports_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.store(tmp)
            source = Path(tmp) / "bad.toml"
            source.write_text('ignore = [\n  "A", # no date\n]\n')
            with self.assertRaises(ValueError):
                deps_audit.import_entries(store, "cargo", source, False)
            self.assertFalse(store.exists())

    def test_the_cli_subcommands_reach_the_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = ["--root", str(Path(tmp))]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                rc = deps_audit.main(
                    [
                        "add",
                        *root,
                        "--id",
                        "RUSTSEC-1",
                        "--ecosystem",
                        "cargo",
                        "--until",
                        "2027-01-01",
                        "--reason",
                        "why",
                        "--dry-run",
                    ]
                )
            self.assertEqual((rc, "would add" in out.getvalue()), (0, True))
            self.assertFalse(deps_audit.store_dir(Path(tmp)).exists())
            with contextlib.redirect_stderr(io.StringIO()) as err:
                rc = deps_audit.main(
                    [
                        "add",
                        *root,
                        "--id",
                        "RUSTSEC-1",
                        "--ecosystem",
                        "cargo",
                        "--until",
                        "2027-01-01",
                    ]
                )
            self.assertEqual(rc, 1)
            self.assertIn("refused", err.getvalue())


class SummaryTests(unittest.TestCase):
    def findings(self):
        return parse_cargo(CARGO) + parse_pnpm(PNPM)

    def test_ranking_counts_and_ignores(self):
        reasons, _ = parse_ignores(IGNORES)
        s = summarize(self.findings(), reasons, None, [], top=2)
        self.assertEqual(s["total"], 5)
        self.assertEqual(s["counts"], {"critical": 1, "high": 2, "warning": 2})
        self.assertEqual(
            [f["id"] for f in s["top"]], ["GHSA-pqg4-j6r4-53mv", "GHSA-w5p7-h5w8-2hfq"]
        )
        self.assertEqual(s["ignored"], ["RUSTSEC-2025-0111"])
        self.assertEqual(s["stale_ignores"], ["RUSTSEC-2099-0001"])
        self.assertIn("no previous run", s["line"])
        self.assertIn("1 ignored", s["line"])
        self.assertIn("stale ignores: RUSTSEC-2099-0001", s["line"])
        # The startup report lists the parts under the head, one per line.
        self.assertEqual(s["head"], "5 advisories (1 critical, 2 high, 2 warning)")
        self.assertEqual(
            s["parts"],
            ["no previous run", "1 ignored", "stale ignores: RUSTSEC-2099-0001"],
        )
        self.assertEqual(s["line"], "; ".join([s["head"], *s["parts"]]))

    def test_delta_against_the_previous_ids(self):
        previous = ["GHSA-w5p7-h5w8-2hfq", "RUSTSEC-2000-0001"]
        s = summarize(self.findings(), {}, previous, [])
        self.assertEqual(s["delta"]["resolved"], ["RUSTSEC-2000-0001"])
        self.assertNotIn("GHSA-w5p7-h5w8-2hfq", s["delta"]["new"])
        self.assertEqual(len(s["delta"]["new"]), 5)
        self.assertIn("5 new / 1 resolved since the last run", s["line"])

    def test_zero_when_only_ignored_remain(self):
        ids = {f["id"]: "known" for f in self.findings()}
        s = summarize(self.findings(), ids, [], [])
        self.assertEqual(s["total"], 0)
        self.assertTrue(s["line"].startswith("0 advisories (none); 0 new / 0 resolved"))

    def test_the_advisory_list_carries_the_six_fields(self):
        reasons, _ = parse_ignores(IGNORES)
        s = summarize(self.findings(), reasons, None, [])
        rows = {a["id"]: a for a in s["advisories"]}
        # Every finding, ignored ones included, most severe first.
        self.assertEqual(len(rows), 6)
        self.assertEqual(s["advisories"][0]["id"], "GHSA-pqg4-j6r4-53mv")
        self.assertEqual(
            {k: rows["RUSTSEC-2026-0185"][k] for k in deps_audit.ADVISORY_FIELDS},
            {
                "id": "RUSTSEC-2026-0185",
                "ecosystem": "rust",
                "severity": "high",
                "package": "quinn-proto",
                "fixed": ">=0.11.15",
                "ignored": False,
            },
        )
        self.assertEqual(rows["GHSA-pqg4-j6r4-53mv"]["ecosystem"], "javascript")
        # No patched release reads null, never the display text.
        self.assertIsNone(rows["RUSTSEC-2025-0111"]["fixed"])
        self.assertTrue(rows["RUSTSEC-2025-0111"]["ignored"])

    def test_an_expired_ignore_is_due_and_counted_live(self):
        reasons, _ = parse_ignores(IGNORES)
        before = summarize(self.findings(), reasons, None, [], today=date(2026, 12, 31))
        self.assertEqual(before["due_ignores"], [])
        # The expiry day itself still ignores: due means PAST the date.
        on_the_day = summarize(
            self.findings(), reasons, None, [], today=date(2027, 1, 1)
        )
        self.assertEqual(on_the_day["due_ignores"], [])
        after = summarize(self.findings(), reasons, None, [], today=date(2027, 1, 2))
        self.assertEqual(after["due_ignores"], ["RUSTSEC-2025-0111"])
        self.assertEqual(after["total"], before["total"] + 1)
        self.assertIn("due (ignore expired): RUSTSEC-2025-0111", after["parts"])
        row = next(a for a in after["advisories"] if a["id"] == "RUSTSEC-2025-0111")
        self.assertFalse(row["ignored"])
        # An expired ignore that matches nothing is stale, not due.
        self.assertEqual(after["stale_ignores"], ["RUSTSEC-2099-0001"])

    def test_a_filed_band_advisory_with_no_fix_is_awaiting_a_fix(self):
        findings = self.findings()
        for f in findings:
            if f["id"] == "RUSTSEC-2026-0185":
                f["fixed"] = deps_audit.NO_FIX
        s = summarize(findings, {}, None, [])
        # The unrated no-fix advisory stays out: only the filed bands list.
        self.assertEqual(s["awaiting_fix"], ["RUSTSEC-2026-0185"])
        self.assertIn("awaiting a fix: RUSTSEC-2026-0185", s["parts"])

    def test_default_render_is_bounded_and_full_lists_paths(self):
        s = summarize(self.findings(), {}, None, [], top=2)
        short = render(s, full=False)
        self.assertEqual(len(short.splitlines()), 4)
        self.assertIn("4 more (--full lists them)", short)
        full = render(s, full=True)
        self.assertIn("via decks>spectacle>remark-parse>trim", full)
        self.assertNotIn("--full lists them", full)


class RunTests(unittest.TestCase):
    def run_in(self, tmp, install=False, **kw):
        state = Path(tmp) / "state.json"
        run = fake_run(**kw)
        s = run_audit(
            Path(tmp),
            run=run,
            state=state,
            now=datetime(2026, 10, 29, tzinfo=timezone.utc),
            install=install,
        )
        return s, state, run

    def test_state_round_trips_into_the_next_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, state, _ = self.run_in(tmp)
            self.assertIsNone(first["delta"])
            self.assertEqual(json.loads(state.read_text())["ids"], first["ids"])
            second, _, _ = self.run_in(tmp)
            self.assertEqual(second["delta"], {"new": [], "resolved": []})

    def test_a_failed_scanner_keeps_the_baseline_and_the_other_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_in(tmp)
            baseline = Path(tmp, "state.json").read_text()
            s, state, _ = self.run_in(tmp, pnpm_rc=2)
            self.assertEqual(s["errors"][0][:5], "pnpm:")
            self.assertTrue(all(f["source"] == "cargo" for f in s["findings"]))
            self.assertEqual(state.read_text(), baseline)
            self.assertIsNone(s["delta"])
            self.assertIn("no delta over a partial run", s["line"])
            self.assertIn("FAILED", s["line"])

    def test_a_failed_scanner_reports_no_stale_ignores(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_ignores(tmp, deps_audit.CARGO_IGNORES, IGNORES)
            s, _state, _ = self.run_in(tmp, installed=False)
            self.assertEqual(s["stale_ignores"], [])
            self.assertNotIn("stale ignores", s["line"])

    def test_a_pnpm_error_object_at_exit_1_is_a_failure_not_an_all_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_in(tmp)
            baseline = Path(tmp, "state.json").read_text()
            s, state, _ = self.run_in(tmp, pnpm_out=PNPM_ERROR)
            self.assertEqual(len(s["errors"]), 1)
            self.assertIn("ECONNREFUSED", s["errors"][0])
            self.assertEqual(state.read_text(), baseline)

    def test_cargo_json_without_its_findings_key_is_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, state, _ = self.run_in(tmp, cargo_out={"database": {}})
            self.assertEqual(
                s["errors"][0], "cargo: no 'vulnerabilities' in the audit's JSON"
            )
            self.assertFalse(state.exists())

    def test_an_unexpected_shape_is_one_scanners_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _state, _ = self.run_in(tmp, pnpm_out={"advisories": {"1": "x"}})
            self.assertEqual(s["errors"][0][:5], "pnpm:")
            self.assertTrue(any(f["source"] == "cargo" for f in s["findings"]))

    def test_cargo_audit_is_installed_pinned_only_under_install(self):
        pinned = [
            "cargo",
            "install",
            "cargo-audit",
            "--version",
            deps_audit.CARGO_AUDIT_VERSION,
            "--locked",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            _s, _state, run = self.run_in(tmp, installed=False, install=True)
            self.assertIn(pinned, run.calls)
            _s, _state, run = self.run_in(tmp, install=True)
            self.assertFalse(any(c[:2] == ["cargo", "install"] for c in run.calls))

    def test_without_install_an_absent_cargo_audit_is_a_failed_scanner(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _state, run = self.run_in(tmp, installed=False)
            self.assertFalse(any(c[:2] == ["cargo", "install"] for c in run.calls))
            self.assertIn("make deps-audit", s["errors"][0])

    def test_a_failed_install_is_a_failed_scanner(self):
        with tempfile.TemporaryDirectory() as tmp:
            s, _state, _ = self.run_in(
                tmp, installed=False, install=True, install_rc=101
            )
            self.assertIn("install failed: error: failed to compile", s["errors"][0])

    def test_ignores_are_read_from_the_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_ignores(tmp, deps_audit.CARGO_IGNORES, IGNORES)
            write_ignores(
                tmp,
                deps_audit.PNPM_IGNORES,
                'ignore = [\n  "GHSA-w5p7-h5w8-2hfq", # until 2027-01-01: decks only\n]\n',
            )
            s, _state, _run = self.run_in(tmp)
            self.assertEqual(s["ignored"], ["GHSA-w5p7-h5w8-2hfq", "RUSTSEC-2025-0111"])
            self.assertFalse(s["store_absent"])

    def test_an_absent_store_is_reported_and_files_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "advisories.json"
            s = run_audit(
                Path(tmp),
                run=fake_run(),
                now=datetime(2026, 10, 29, tzinfo=timezone.utc),
                advisories_out=out,
            )
            self.assertTrue(s["store_absent"])
            self.assertEqual(s["ignored"], [])
            self.assertIn("ignore store absent", s["line"])
            # Every advisory is listed live ...
            self.assertTrue(s["total"] > 0)
            # ... and the list tells the filer to propose nothing.
            self.assertTrue(json.loads(out.read_text())["store_absent"])

    def test_an_empty_store_is_not_an_absent_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            deps_audit.store_dir(Path(tmp)).mkdir(parents=True)
            s, _state, _run = self.run_in(tmp)
            self.assertFalse(s["store_absent"])
            self.assertNotIn("store absent", s["line"])

    def test_a_malformed_entry_fails_the_audit_naming_the_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_ignores(
                tmp,
                deps_audit.CARGO_IGNORES,
                'ignore = [\n  "RUSTSEC-2025-0111", # until 2027-01-01: fine\n'
                '  "RUSTSEC-2099-0001", # no date\n]\n',
            )
            s, _state, _run = self.run_in(tmp)
            self.assertEqual(len(s["errors"]), 1)
            self.assertIn(
                "audit.toml: line 3: RUSTSEC-2099-0001: no expiry", s["errors"][0]
            )
            self.assertIn("FAILED", s["line"])

    def test_a_worktree_and_the_base_checkout_resolve_the_same_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve() / "base"
            git = base / ".git"
            (git / "worktrees" / "wt").mkdir(parents=True)
            tree = base / ".claude" / "worktrees" / "wt"
            tree.mkdir(parents=True)
            (tree / ".git").write_text(f"gitdir: {git / 'worktrees' / 'wt'}\n")
            (git / "worktrees" / "wt" / "commondir").write_text("../..\n")
            self.assertEqual(deps_audit.store_dir(tree), deps_audit.store_dir(base))
            self.assertEqual(
                deps_audit.store_dir(base),
                base.resolve() / ".claude" / deps_audit.STORE_DIRNAME,
            )

    def test_a_newly_ignored_id_is_not_counted_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_in(tmp)
            write_ignores(tmp, deps_audit.CARGO_IGNORES, IGNORES)
            s, _state, _run = self.run_in(tmp)
            self.assertEqual(s["delta"], {"new": [], "resolved": []})

    def test_check_ignores_fails_on_a_reasonless_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_ignores(tmp, deps_audit.PNPM_IGNORES, 'ignore = [\n  "GHSA-x",\n]\n')
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(deps_audit.check_ignores(Path(tmp)), 1)
            self.assertIn("GHSA-x", out.getvalue())

    def test_the_advisory_list_is_written_even_over_a_partial_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "advisories.json"
            s = run_audit(
                Path(tmp),
                run=fake_run(pnpm_rc=2),
                now=datetime(2026, 10, 29, tzinfo=timezone.utc),
                advisories_out=out,
            )
            written = json.loads(out.read_text())
            self.assertEqual(written["advisories"], s["advisories"])
            self.assertEqual(written["errors"], s["errors"])
            self.assertTrue(written["ran_at"].startswith("2026-10-29"))
            self.assertEqual({a["ecosystem"] for a in written["advisories"]}, {"rust"})

    def test_read_state_drops_non_string_ids(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(json.dumps({"ids": ["A", [1], 2]}))
            self.assertEqual(deps_audit.read_state(path), ["A"])


CHECKOUT = "a" * 40
CHANGED = "b" * 40
CACHE = "c" * 40
MOVED = "d" * 40

# A workflow in both pin shapes, a local action, and a pin whose comment is
# not a full version; and a composite action pinning the same checkout.
WORKFLOW = f"""\
jobs:
  build:
    steps:
      - uses: >- # v6.0.1
          actions/checkout@{CHECKOUT}
      - uses: 'tj-actions/changed-files@{CHANGED}' # v44.0.0
      - uses: ./.github/actions/setup
      - uses: 'actions/cache@{CACHE}' # v4
"""
COMPOSITE = f"""\
runs:
  using: composite
  steps:
    - uses: 'actions/checkout@{CHECKOUT}' # v6.0.1
"""

# A trimmed answer from the advisory database: one live advisory with a fix,
# one with none, one withdrawn, and one naming an action not pinned here.
ADVISORIES = [
    {
        "ghsa_id": "GHSA-ac00-0000-0001",
        "summary": "changed-files leaks secrets in its logs",
        "severity": "high",
        "withdrawn_at": None,
        "vulnerabilities": [
            {
                "package": {"ecosystem": "actions", "name": "tj-actions/changed-files"},
                "first_patched_version": "46.0.1",
            },
            {
                "package": {"ecosystem": "actions", "name": "someone/else"},
                "first_patched_version": "2.0.0",
            },
        ],
    },
    {
        "ghsa_id": "GHSA-aaaa-bbbb-cccc",
        "summary": "checkout: an unfixed flaw",
        "severity": "medium",
        "vulnerabilities": [
            {
                "package": {"ecosystem": "actions", "name": "actions/checkout"},
                "first_patched_version": None,
            }
        ],
    },
    {
        "ghsa_id": "GHSA-wwww-xxxx-yyyy",
        "summary": "withdrawn",
        "severity": "critical",
        "withdrawn_at": "2026-01-01T00:00:00Z",
        "vulnerabilities": [
            {
                "package": {"ecosystem": "actions", "name": "actions/checkout"},
                "first_patched_version": "7.0.0",
            }
        ],
    },
]


def write_pins(tmp: str) -> Path:
    root = Path(tmp)
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text(WORKFLOW)
    (root / ".github/actions/setup").mkdir(parents=True)
    (root / ".github/actions/setup/action.yml").write_text(COMPOSITE)
    return root


def fake_fetch(status=200, body=None):
    urls = []

    def fetch(url, timeout):
        urls.append(url)
        return status, json.dumps(ADVISORIES if body is None else body)

    fetch.urls = urls
    return fetch


def tags_run(tags=None, rc=0, **kw):
    """``fake_run`` answering ``git ls-remote`` from ``tags`` (repo -> lines),
    every pin matching its tag by default."""
    inner = fake_run(**kw)
    tags = tags or {
        "actions/checkout": f"{CHECKOUT}\trefs/tags/v6.0.1",
        "tj-actions/changed-files": (
            f"{'e' * 40}\trefs/tags/v44.0.0\n{CHANGED}\trefs/tags/v44.0.0^{{}}"
        ),
    }

    def run(cmd, timeout, cwd=None):
        if "ls-remote" in cmd:
            inner.calls.append(cmd)
            repo = cmd[cmd.index("--tags") + 1].removeprefix("https://github.com/")
            out = tags.get(repo.removesuffix(".git"), "")
            return rc, out if rc == 0 else "", "fatal: unable to access" if rc else ""
        return inner(cmd, timeout, cwd)

    run.calls = inner.calls
    return run


class ActionsTests(unittest.TestCase):
    def test_pins_are_read_from_workflows_and_actions(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins, unchecked = deps_audit.read_pins(write_pins(tmp))
        self.assertEqual(
            [(p["repo"], p["version"], p["where"]) for p in pins],
            [
                ("actions/checkout", "6.0.1", ".github/workflows/ci.yml:4"),
                ("tj-actions/changed-files", "44.0.0", ".github/workflows/ci.yml:6"),
                ("actions/checkout", "6.0.1", ".github/actions/setup/action.yml:4"),
            ],
        )
        self.assertEqual(unchecked, [".github/workflows/ci.yml:8"])

    def test_one_request_lists_each_pinned_version_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins, _ = deps_audit.read_pins(write_pins(tmp))
        fetch = fake_fetch()
        deps_audit.audit_actions(fetch, pins)
        self.assertEqual(len(fetch.urls), 1)
        query = deps_audit.urllib.parse.parse_qs(fetch.urls[0].split("?", 1)[1])
        self.assertEqual(query["ecosystem"], ["actions"])
        self.assertEqual(
            query["affects"],
            ["actions/checkout@6.0.1,tj-actions/changed-files@44.0.0"],
        )

    def test_no_pin_makes_no_request(self):
        fetch = fake_fetch()
        self.assertEqual(deps_audit.audit_actions(fetch, []), [])
        self.assertEqual(fetch.urls, [])

    def test_advisories_parse_into_the_shared_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins, _ = deps_audit.read_pins(write_pins(tmp))
        found = {f["id"]: f for f in deps_audit.parse_actions(ADVISORIES, pins)}
        self.assertEqual(set(found), {"GHSA-ac00-0000-0001", "GHSA-aaaa-bbbb-cccc"})
        leak = found["GHSA-ac00-0000-0001"]
        self.assertEqual(
            (leak["package"], leak["version"], leak["severity"], leak["fixed"]),
            ("tj-actions/changed-files", "44.0.0", "high", "46.0.1"),
        )
        unfixed = found["GHSA-aaaa-bbbb-cccc"]
        self.assertEqual(
            (unfixed["severity"], unfixed["fixed"]), ("moderate", "no fix")
        )
        self.assertEqual(len(unfixed["paths"]), 2)

    def test_the_older_patched_version_shape_is_read(self):
        vuln = {"first_patched_version": {"identifier": "1.2.3"}}
        self.assertEqual(deps_audit._patched(vuln), "1.2.3")

    def test_a_failed_or_odd_answer_raises(self):
        for fetch, needle in (
            (fake_fetch(status=403), "answered 403"),
            (fake_fetch(status=0, body="timed out"), "failed"),
            (fake_fetch(body={"message": "x"}), "not a list"),
            (fake_fetch(body=[{}] * deps_audit.ADVISORY_PAGE), "page"),
        ):
            pin = {"repo": "a/b", "version": "1.0.0"}
            with self.subTest(needle=needle):
                with self.assertRaisesRegex((RuntimeError, ValueError), needle):
                    deps_audit.audit_actions(fetch, [pin])

    def test_a_tag_resolves_peeled_and_a_moved_or_missing_tag_mismatches(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins, _ = deps_audit.read_pins(write_pins(tmp))
        self.assertEqual(deps_audit.check_pins(tags_run(), pins), ([], []))
        moved = tags_run(tags={"actions/checkout": f"{MOVED}\trefs/tags/v6.0.1"})
        mismatched, errors = deps_audit.check_pins(moved, pins)
        self.assertEqual(errors, [])
        self.assertEqual(
            mismatched,
            [
                ".github/workflows/ci.yml:4 (v6.0.1 is dddddddddddd)",
                ".github/workflows/ci.yml:6 (no tag v44.0.0)",
                ".github/actions/setup/action.yml:4 (v6.0.1 is dddddddddddd)",
            ],
        )
        # Each repository's tag is looked up once, however many pins share it.
        self.assertEqual(sum("ls-remote" in c for c in moved.calls), 2)

    def test_a_failed_tag_lookup_is_one_failed_scanner_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            pins, _ = deps_audit.read_pins(write_pins(tmp))
        mismatched, errors = deps_audit.check_pins(tags_run(rc=128), pins)
        self.assertEqual(mismatched, [])
        self.assertEqual(len(errors), 1)
        self.assertIn("2 lookup(s) failed", errors[0])

    def run_in(self, tmp, fetch, run, state=None):
        return run_audit(
            Path(tmp),
            run=run,
            fetch=fetch,
            state=state,
            now=datetime(2026, 10, 29, tzinfo=timezone.utc),
        )

    def test_an_actions_advisory_joins_the_list_and_pins_are_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_pins(tmp)
            s = self.run_in(tmp, fake_fetch(), tags_run())
        self.assertEqual(s["errors"], [])
        rows = {a["id"]: a for a in s["advisories"]}
        self.assertEqual(rows["GHSA-ac00-0000-0001"]["ecosystem"], "actions")
        self.assertEqual(rows["GHSA-ac00-0000-0001"]["fixed"], "46.0.1")
        self.assertIsNone(rows["GHSA-aaaa-bbbb-cccc"]["fixed"])
        self.assertEqual(s["unchecked_pins"], [".github/workflows/ci.yml:8"])
        self.assertIn("unchecked pin", s["line"])
        self.assertEqual(s["pins_checked"], 3)

    def test_an_actions_ignore_hides_its_advisory(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_pins(tmp)
            write_ignores(
                tmp,
                deps_audit.ACTIONS_IGNORES,
                'ignore = [\n  "GHSA-ac00-0000-0001", # until 2027-01-01: test\n]\n',
            )
            s = self.run_in(tmp, fake_fetch(), tags_run())
        self.assertEqual(s["ignored"], ["GHSA-ac00-0000-0001"])

    def test_a_rate_limit_is_a_failed_scanner_that_keeps_the_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_pins(tmp)
            state = Path(tmp) / "state.json"
            self.run_in(tmp, fake_fetch(), tags_run(), state)
            baseline = state.read_text()
            s = self.run_in(tmp, fake_fetch(status=403), tags_run(), state)
            self.assertEqual(state.read_text(), baseline)
        self.assertEqual(s["errors"][0][:8], "actions:")
        self.assertIsNone(s["delta"])
        self.assertTrue(any(f["source"] == "cargo" for f in s["findings"]))
        self.assertFalse(any(f["source"] == "actions" for f in s["findings"]))


class ActionsEdgeTests(unittest.TestCase):
    """The review's gaps: the lint's file set, subpath advisories, the exit
    code, and failures that must stay a failed-scanner line."""

    def audit(self, tmp, fetch=None, run=None, state=None):
        return run_audit(
            Path(tmp),
            run=run or tags_run(),
            fetch=fetch or fake_fetch(),
            state=state,
            now=datetime(2026, 10, 29, tzinfo=timezone.utc),
        )

    def test_yaml_suffixes_are_read_as_the_lint_reads_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_pins(tmp)
            (root / ".github/workflows/ci.yml").rename(
                root / ".github/workflows/ci.yaml"
            )
            (root / ".github/workflows/notes.txt").write_text(WORKFLOW)
            (root / ".github/actions/setup/action.yml").rename(
                root / ".github/actions/setup/action.yaml"
            )
            files = [p.name for p in deps_audit.pin_files(root)]
        self.assertEqual(files, ["ci.yaml", "action.yaml"])

    def test_an_advisory_naming_a_repo_and_its_subpath_is_one_finding(self):
        pin = {
            "repo": "super-linter/super-linter",
            "action": "super-linter/super-linter/slim",
            "version": "6.0.0",
            "where": "w:1",
        }
        vuln = {"first_patched_version": "7.0.0"}
        advisory = {
            "ghsa_id": "GHSA-sub0-0000-0002",
            "severity": "high",
            "vulnerabilities": [
                {**vuln, "package": {"ecosystem": "actions", "name": pin["repo"]}},
                {**vuln, "package": {"ecosystem": "actions", "name": pin["action"]}},
            ],
        }
        self.assertEqual(len(deps_audit.parse_actions([advisory], [pin])), 1)

    def test_a_subpath_action_is_asked_and_matched_by_its_full_name(self):
        pin = {
            "repo": "super-linter/super-linter",
            "action": "super-linter/super-linter/slim",
            "version": "6.0.0",
            "where": "w:1",
        }
        fetch = fake_fetch()
        deps_audit.audit_actions(fetch, [pin])
        query = deps_audit.urllib.parse.parse_qs(fetch.urls[0].split("?", 1)[1])
        self.assertEqual(
            query["affects"],
            ["super-linter/super-linter/slim@6.0.0,super-linter/super-linter@6.0.0"],
        )
        advisory = {
            "ghsa_id": "GHSA-sub0-0000-0001",
            "severity": "high",
            "vulnerabilities": [
                {
                    "package": {
                        "ecosystem": "actions",
                        "name": "Super-Linter/Super-Linter/Slim",
                    },
                    "first_patched_version": "7.0.0",
                },
                {
                    # Another ecosystem's package of the same name is no hit.
                    "package": {
                        "ecosystem": "npm",
                        "name": "super-linter/super-linter",
                    },
                    "first_patched_version": "1.0.0",
                },
            ],
        }
        (found,) = deps_audit.parse_actions([advisory], [pin])
        self.assertEqual(found["package"], "Super-Linter/Super-Linter/Slim")
        self.assertEqual(found["fixed"], "7.0.0")

    def test_an_unknown_severity_is_unrated(self):
        pin = {"repo": "a/b", "action": "a/b", "version": "1.0.0", "where": "w:1"}
        advisory = {
            "ghsa_id": "GHSA-unk0-0000-0001",
            "severity": "unknown",
            "vulnerabilities": [{"package": {"ecosystem": "actions", "name": "a/b"}}],
        }
        (found,) = deps_audit.parse_actions([advisory], [pin])
        self.assertEqual((found["severity"], found["fixed"]), ("unrated", "no fix"))

    def test_a_mismatched_pin_is_a_part_of_the_line(self):
        moved = tags_run(tags={"actions/checkout": f"{MOVED}\trefs/tags/v6.0.1"})
        with tempfile.TemporaryDirectory() as tmp:
            write_pins(tmp)
            s = self.audit(tmp, run=moved)
        self.assertIn("pin mismatch: .github/workflows/ci.yml:4", s["line"])
        self.assertEqual(s["errors"], [])

    def test_a_failed_tag_lookup_keeps_the_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_pins(tmp)
            state = Path(tmp) / "state.json"
            self.audit(tmp, state=state)
            baseline = state.read_text()
            s = self.audit(tmp, run=tags_run(rc=128), state=state)
            self.assertEqual(state.read_text(), baseline)
        self.assertIn("actions tags: 2 lookup(s) failed", s["errors"][0])
        self.assertIsNone(s["delta"])

    def test_a_workflow_that_is_not_utf8_is_a_failed_scanner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = write_pins(tmp)
            (root / ".github/workflows/bad.yml").write_bytes(b"uses: \xff\xfe\n")
            s = self.audit(tmp)
        self.assertEqual(s["errors"][0][:8], "actions:")
        self.assertEqual(s["pins_checked"], 0)

    def test_a_non_json_answer_is_a_failed_scanner(self):
        pin = {"repo": "a/b", "action": "a/b", "version": "1.0.0"}

        def fetch(url, timeout):
            return 200, "<html>busy</html>"

        with self.assertRaises(ValueError):
            deps_audit.audit_actions(fetch, [pin])

    def test_a_pin_problem_alone_exits_1(self):
        clean = {"errors": [], "total": 0, "line": "x", "findings": []}
        for extra, code in (
            ({"mismatched_pins": [], "unchecked_pins": []}, 0),
            ({"mismatched_pins": ["w:4"], "unchecked_pins": []}, 1),
            ({"mismatched_pins": [], "unchecked_pins": ["w:8"]}, 1),
        ):
            summary = {**clean, **extra}
            with self.subTest(extra=extra):
                with unittest.mock.patch.object(
                    deps_audit, "run_audit", return_value=summary
                ):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(deps_audit.main(["--json"]), code)

    def test_a_truncated_response_is_status_0_not_a_traceback(self):
        truncated = http.client.IncompleteRead(b"[")
        with unittest.mock.patch.object(
            deps_audit.urllib.request, "urlopen", side_effect=truncated
        ):
            status, body = deps_audit.real_fetch("https://example.invalid", 1)
        self.assertEqual(status, 0)
        self.assertTrue(body)

    def test_an_http_error_carries_the_api_message(self):
        error = urllib.error.HTTPError(
            "https://example.invalid",
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"message": "API rate limit exceeded"}'),
        )
        with unittest.mock.patch.object(
            deps_audit.urllib.request, "urlopen", side_effect=error
        ):
            status, body = deps_audit.real_fetch("https://example.invalid", 1)
        self.assertEqual((status, body), (403, "API rate limit exceeded"))

    def test_the_tag_lookup_never_prompts_for_credentials(self):
        run = tags_run()
        deps_audit.tag_commit(run, "actions/checkout", "v6.0.1")
        self.assertEqual(run.calls[0][:2], ["env", "GIT_TERMINAL_PROMPT=0"])


# --- base images -------------------------------------------------------------

RUST_PIN = "sha256:" + "1" * 64
RUST_NOW = "sha256:" + "2" * 64
DEBIAN_PIN = "sha256:" + "3" * 64
DOCKERFILE = f"""\
# syntax=docker/dockerfile:1
FROM rust:1-bookworm@{RUST_PIN} AS chef
FROM chef AS planner
FROM chef AS cook
FROM debian:bookworm-20261123-slim@{DEBIAN_PIN} AS runtime
"""
HUB = deps_audit.DOCKER_HUB_API
DEBIAN_TAGS = f"{HUB}/library/debian/tags"
RUST_TAG = f"{HUB}/library/rust/tags/1-bookworm"


def write_dockerfile(tmp: str, text: str = DOCKERFILE) -> Path:
    root = Path(tmp)
    (root / "node").mkdir(exist_ok=True)
    (root / deps_audit.DOCKERFILE).write_text(text)
    return root


def tag_row(name: str) -> dict:
    return {"name": name, "digest": "sha256:" + "9" * 64, "images": []}


def hub_fetch(debian_pages=None, rust=None, status=200, debian_digest=DEBIAN_PIN):
    """A Docker Hub fake: the Debian tag list as ``debian_pages`` (each a list
    of tag names, chained by ``next``), a Debian tag's digest as
    ``debian_digest``, the Rust tag's reply as ``rust``."""
    pages = debian_pages or [["bookworm-20261123-slim", "bookworm-20261109-slim"]]
    rust = {"name": "1-bookworm", "digest": RUST_PIN} if rust is None else rust
    urls = []

    def fetch(url, timeout):
        urls.append(url)
        if status != 200:
            return status, "Too Many Requests"
        if url.startswith(RUST_TAG):
            return 200, json.dumps(rust)
        if url.startswith(f"{DEBIAN_TAGS}/"):
            tag = url.rsplit("/", 1)[1]
            return 200, json.dumps({"name": tag, "digest": debian_digest})
        page = int(
            deps_audit.urllib.parse.parse_qs(url.split("?", 1)[1]).get("page", ["1"])[0]
        )
        nxt = f"{DEBIAN_TAGS}?page={page + 1}" if page < len(pages) else None
        rows = [tag_row(n) for n in pages[page - 1]]
        return 200, json.dumps({"count": 0, "next": nxt, "results": rows})

    fetch.urls = urls
    return fetch


class ImageTests(unittest.TestCase):
    def images(self, text=DOCKERFILE):
        with tempfile.TemporaryDirectory() as tmp:
            return deps_audit.read_images(write_dockerfile(tmp, text))

    def test_the_external_bases_are_read_and_stages_skipped(self):
        self.assertEqual(
            [(i["image"], i["tag"], i["where"]) for i in self.images()],
            [
                ("rust", "1-bookworm", "node/Dockerfile:2"),
                ("debian", "bookworm-20261123-slim", "node/Dockerfile:5"),
            ],
        )

    def test_no_dockerfile_is_no_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(deps_audit.read_images(Path(tmp)), [])

    def test_an_uncheckable_reference_raises(self):
        for ref in ("debian:bookworm-slim", f"ghcr.io/a/b:1@{RUST_PIN}"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.images(f"FROM {ref} AS x\n")

    def test_current_pins_report_nothing(self):
        stale, errors = deps_audit.check_images(hub_fetch(), self.images())
        self.assertEqual((stale, errors), ([], []))

    def test_a_newer_dated_release_is_stale(self):
        pages = [
            ["bookworm-20261123-slim", "bookworm-20261207"],
            ["bookworm-20261207-slim", "bookworm-20261201-slim"],
        ]
        fetch = hub_fetch(debian_pages=pages)
        stale, errors = deps_audit.check_images(fetch, self.images())
        self.assertEqual(errors, [])
        self.assertEqual(
            stale,
            [
                "debian:bookworm-20261123-slim -> bookworm-20261207-slim"
                " (node/Dockerfile:5)"
            ],
        )
        query = deps_audit.urllib.parse.parse_qs(fetch.urls[1].split("?", 1)[1])
        self.assertEqual(query["name"], ["bookworm-20"])

    def test_a_pin_pruned_from_the_registry_is_still_stale(self):
        fetch = hub_fetch(debian_pages=[["bookworm-20261201-slim"]])
        stale, errors = deps_audit.check_images(fetch, self.images())
        self.assertEqual(errors, [])
        self.assertIn("-> bookworm-20261201-slim", stale[0])

    def test_a_dated_tag_raised_without_its_digest_is_stale(self):
        fetch = hub_fetch(debian_digest=RUST_NOW)
        stale, errors = deps_audit.check_images(fetch, self.images())
        self.assertEqual(errors, [])
        self.assertEqual(
            stale,
            [
                "debian:bookworm-20261123-slim@333333333333 -> @222222222222"
                " (node/Dockerfile:5)"
            ],
        )

    def test_a_moved_digest_is_stale(self):
        fetch = hub_fetch(rust={"name": "1-bookworm", "digest": RUST_NOW})
        stale, _ = deps_audit.check_images(fetch, self.images())
        self.assertEqual(
            stale,
            ["rust:1-bookworm@111111111111 -> @222222222222 (node/Dockerfile:2)"],
        )

    def test_an_unreachable_registry_is_one_failed_scanner_line(self):
        for fetch, needle in (
            (hub_fetch(status=429), "answered 429"),
            (hub_fetch(status=0), "Docker Hub failed"),
            (hub_fetch(rust={"name": "1-bookworm"}), "no digest"),
        ):
            with self.subTest(needle=needle):
                stale, errors = deps_audit.check_images(fetch, self.images())
                self.assertEqual(len(errors), 1)
                self.assertTrue(errors[0].startswith("images: "))
                self.assertIn(needle, errors[0])

    def test_a_malformed_tag_list_is_a_failed_scanner_never_a_pass(self):
        rust = json.dumps({"name": "1-bookworm", "digest": RUST_PIN})
        rows = [tag_row("bookworm-20261123-slim")]
        for reply, needle in (
            # A list that never names the pin: a broken filter, not current.
            ({"next": None, "results": [tag_row("bookworm-slim")]}, "no tag"),
            ({"next": None}, "has no 'results'"),
            ({"next": 2, "results": rows}, "paged off"),
            ({"next": "https://example.invalid/x", "results": rows}, "paged off"),
        ):

            def fetch(url, timeout, reply=reply):
                return 200, rust if url.startswith(RUST_TAG) else json.dumps(reply)

            with self.subTest(needle=needle):
                stale, errors = deps_audit.check_images(fetch, self.images())
                self.assertEqual(stale, [])
                self.assertEqual(len(errors), 1)
                self.assertIn(needle, errors[0])

    def test_a_runaway_tag_list_fails(self):
        pages = [["bookworm-20261123-slim"]] * (deps_audit.HUB_PAGES + 1)
        _, errors = deps_audit.check_images(hub_fetch(pages), self.images())
        self.assertIn("pages", errors[0])

    def test_the_audit_reports_stale_images_and_exits_1(self):
        fetch = hub_fetch(rust={"name": "1-bookworm", "digest": RUST_NOW})
        with tempfile.TemporaryDirectory() as tmp:
            s = deps_audit.run_audit(
                write_dockerfile(tmp),
                run=fake_run(),
                fetch=fetch,
                now=datetime(2026, 12, 9, tzinfo=timezone.utc),
            )
        self.assertEqual(s["images_checked"], 2)
        self.assertEqual(s["errors"], [])
        self.assertIn("stale base image: rust:1-bookworm@", s["line"])
        with unittest.mock.patch.object(deps_audit, "run_audit", return_value=s):
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(deps_audit.main(["--json"]), 1)

    def test_an_unpinned_from_fails_the_scanner_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            s = deps_audit.run_audit(
                write_dockerfile(tmp, "FROM debian:bookworm-slim\n"),
                run=fake_run(),
                fetch=hub_fetch(),
            )
        self.assertTrue(any(e.startswith("images: ") for e in s["errors"]))
        self.assertEqual(s["images_checked"], 0)


if __name__ == "__main__":
    unittest.main()
