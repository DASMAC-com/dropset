"""Tests for operator_asks.py: the extractor and the digest section."""

from __future__ import annotations

import json
import unittest
from unittest import mock

import operator_asks as oa
import review_tier

# Built by concatenation so this file's own text trips no integrity pattern.
NOQA = "x = 1  # no" + "qa: E402"
SKIP = "@unittest." + "skip" + 'Unless(shutil.which("git"))'
STAMP = "2026-12-14T10:00:00Z"


def verdict(hits: list[dict], by_kind: dict | None = None) -> dict:
    kinds = by_kind or dict(__import__("collections").Counter(h["kind"] for h in hits))
    return {"integrity": {"count": sum(kinds.values()), "by_kind": kinds, "hits": hits}}


def hit(kind: str, text: str, path: str = "a.py", **extra) -> dict:
    return {"kind": kind, "path": path, "line": 1, "text": text, **extra}


def result(use_id: str, text: str, stamp: str = STAMP, structured=None) -> dict:
    rec = {
        "type": "user",
        "timestamp": stamp,
        "message": {
            "content": [{"type": "tool_result", "tool_use_id": use_id, "content": text}]
        },
    }
    if structured is not None:
        rec["toolUseResult"] = structured
    return rec


def call(use_id: str, name: str, tool_input: dict, stamp: str = STAMP) -> dict:
    return {
        "type": "assistant",
        "timestamp": stamp,
        "message": {
            "content": [
                {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}
            ]
        },
    }


def ask_call(use_id: str, kind: str, header: str | None = None, tag: str | None = None):
    question = f"{tag or '[integrity:' + kind + ']'} one hit: restore or keep?"
    return call(
        use_id,
        "AskUserQuestion",
        {
            "questions": [
                {
                    "header": header or review_tier.INTEGRITY_HEADER,
                    "question": question,
                    "options": [
                        {"label": label} for label, _ in review_tier.INTEGRITY_OPTIONS
                    ],
                }
            ]
        },
    )


def answer(use_id: str, kind: str, label: str) -> dict:
    question = f"[integrity:{kind}] one hit: restore or keep?"
    return result(
        use_id,
        f'User has answered your questions: "{question}"="{label}". Continue.',
    )


def run_view(hits: list[dict], by_kind: dict | None = None) -> list[dict]:
    return [
        call("v1", "Bash", {"command": "python3 .claude/tools/review_diff.py"}),
        result(
            "v1",
            "https://github.com/o/r/pull/1201\n" + json.dumps(verdict(hits, by_kind)),
        ),
    ]


class FixturePinTest(unittest.TestCase):
    """The header and tag are the wording the extractor matches on."""

    def test_header_and_tag_are_pinned(self):
        self.assertEqual(review_tier.INTEGRITY_HEADER, "Integrity")
        self.assertEqual(review_tier.INTEGRITY_TAG.format(kind="x"), "[integrity:x]")

    def test_every_kinds_tool_made_ask_matches_its_own_kind(self):
        # The emitter and the matcher share one tag format, so a kind added to
        # the tagger (gate-bypass, assertion-removed, ...) is matched at once.
        self.assertIs(oa._TAG_RE, review_tier.INTEGRITY_TAG_RE)
        for kind in review_tier.INTEGRITY_KINDS:
            with self.subTest(kind=kind):
                ask = review_tier.integrity_ask(kind, 3)
                self.assertEqual(oa.ask_kind(ask), kind)
                tag = review_tier.INTEGRITY_TAG_RE.match(ask["question"])
                self.assertEqual(tag.group(1), kind)

    def test_tool_made_ask_carries_both(self):
        ask = review_tier.integrity_ask("suppression", 2)
        self.assertEqual(ask["header"], "Integrity")
        self.assertTrue(ask["question"].startswith("[integrity:suppression] "))
        self.assertEqual(len(ask["options"]), 4)

    def test_summary_lists_one_ask_per_kind_with_hits(self):
        summary = review_tier.integrity_summary(
            [hit("suppression", NOQA), hit("placeholder", "x")]
        )
        self.assertEqual(
            [a["question"][:23] for a in summary["asks"]],
            ["[integrity:placeholder]", "[integrity:suppression]"],
        )


class SlugTest(unittest.TestCase):
    def test_suppression_slug_keeps_the_code(self):
        self.assertEqual(
            oa.shape_slug(hit("suppression", NOQA)), "suppression:noqa-e402"
        )

    def test_skip_slug_cuts_dotted_chains(self):
        self.assertEqual(
            oa.shape_slug(hit("test-skipped", SKIP)), "test-skipped:skipunless-which"
        )

    def test_literals_and_numbers_are_blanked(self):
        one = hit("relaxed-bound", 'timeout = 30  # "alpha"')
        two = hit("relaxed-bound", 'timeout = 45  # "beta"')
        self.assertEqual(oa.shape_slug(one), oa.shape_slug(two))

    def test_removal_kinds_take_whole_file_or_in_place(self):
        self.assertEqual(
            oa.shape_slug(hit("test-removed", "def test_a():", whole_file=True)),
            "test-removed:whole-file",
        )
        self.assertEqual(
            oa.shape_slug(hit("assertion-removed", "assert x")),
            "assertion-removed:in-place",
        )

    def test_fingerprint_shape(self):
        self.assertEqual(
            oa.fingerprint("suppression", "suppression:noqa-e402"),
            "ask:suppression:noqa-e402",
        )


class ScanTest(unittest.TestCase):
    def records(self, *extra):
        return [
            *run_view(
                [hit("suppression", NOQA, "p.py"), hit("suppression", NOQA, "q.py")]
            ),
            *extra,
        ]

    def test_ask_is_recorded_with_verdict_hits(self):
        scan = oa.scan_records(
            self.records(
                ask_call("a1", "suppression"),
                answer("a1", "suppression", "Keep as justified"),
            ),
            issue="ENG-1",
        )
        (ask,) = scan.asks
        self.assertEqual(ask.kind, "suppression")
        self.assertEqual(ask.answer, "keep-justified")
        self.assertEqual(ask.shapes, (("suppression:noqa-e402", 2),))
        self.assertEqual(ask.files, ("p.py", "q.py"))
        self.assertEqual((ask.issue, ask.pr, ask.day), ("ENG-1", "1201", "2026-12-14"))
        self.assertEqual(scan.unmatched, [])

    def test_hits_past_the_listing_are_unlisted(self):
        records = [
            *run_view([hit("suppression", NOQA)], {"suppression": 25}),
            ask_call("a1", "suppression"),
            answer("a1", "suppression", "Restore"),
        ]
        (ask,) = oa.scan_records(records).asks
        self.assertEqual((ask.unlisted, ask.answer), (24, "restore"))

    def test_a_replayed_ask_counts_once(self):
        records = self.records(
            ask_call("a1", "suppression"),
            answer("a1", "suppression", "Restore"),
            ask_call("a1", "suppression"),
            answer("a1", "suppression", "Restore"),
        )
        self.assertEqual(len(oa.scan_records(records).asks), 1)

    def test_a_typed_answer_is_other_with_its_note(self):
        records = self.records(
            ask_call("a1", "suppression"),
            answer("a1", "suppression", "needed for the import order"),
        )
        (ask,) = oa.scan_records(records).asks
        self.assertEqual(
            (ask.answer, ask.note), ("other", "needed for the import order")
        )

    def test_structured_answer_and_note(self):
        question = "[integrity:suppression] one hit: restore or keep?"
        records = self.records(
            ask_call("a1", "suppression"),
            result(
                "a1",
                "",
                structured={
                    "answers": {question: "Keep for another reason"},
                    "annotations": {question: {"notes": "generated file"}},
                },
            ),
        )
        (ask,) = oa.scan_records(records).asks
        self.assertEqual((ask.answer, ask.note), ("keep-other", "generated file"))

    def test_other_questions_are_not_read(self):
        records = self.records(
            call(
                "d1",
                "AskUserQuestion",
                {"questions": [{"header": "Done?", "question": "Mark it Done?"}]},
            ),
            result("d1", 'User has answered your questions: "Mark it Done?"="Yes"'),
        )
        self.assertEqual(oa.scan_records(records).asks, [])

    def test_a_drifted_header_still_matches_by_its_tag(self):
        records = self.records(
            ask_call("a1", "suppression", header="Integrity check"),
            answer("a1", "suppression", "Restore"),
        )
        scan = oa.scan_records(records)
        self.assertEqual([a.kind for a in scan.asks], ["suppression"])
        self.assertEqual(scan.unmatched, [])

    def test_a_drifted_tag_still_matches_by_its_kind_word(self):
        records = self.records(
            ask_call("a1", "suppression", tag="[integrity-kind:suppression]"),
            answer("a1", "suppression", "Restore"),
        )
        scan = oa.scan_records(records)
        self.assertEqual([a.kind for a in scan.asks], ["suppression"])
        self.assertEqual(scan.unmatched, [])

    def test_a_rewritten_ask_with_no_tag_matches_by_its_words(self):
        for header, question, kind in (
            (
                "Suppression",
                "The review's integrity probe flagged one suppression in PR 1162: "
                "keep it?",
                "suppression",
            ),
            (
                "Test skips",
                "The integrity check flagged `test-skipped` in a.rs: keep?",
                "test-skipped",
            ),
        ):
            self.assertEqual(
                oa.ask_kind({"header": header, "question": question}), kind
            )

    def test_the_marker_matches_wherever_the_reworded_ask_carries_it(self):
        for header, question in (
            ("Review", "Heads up [integrity:suppression]: 8 hits, keep any?"),
            ("Review [integrity:suppression]", "Keep the two hits?"),
            (
                "Integrity",
                "A `swallowed-exception` and a suppression came up "
                "[integrity:suppression]: keep?",
            ),
        ):
            self.assertEqual(
                oa.ask_kind({"header": header, "question": question}),
                "suppression",
            )

    def test_a_question_naming_no_kind_or_several_is_no_ask(self):
        for question in (
            "Keep the integrity scan's boilerplate asks quiet?",
            "The integrity check flagged a suppression and a placeholder: keep?",
            "Which suppression shape should we use?",
        ):
            self.assertIsNone(oa.ask_kind({"header": "Other", "question": question}))

    def test_a_tag_outside_the_known_kinds_is_no_ask(self):
        self.assertIsNone(
            oa.ask_kind({"header": "Other", "question": "[integrity:bogus] keep?"})
        )

    def test_an_ask_naming_neither_the_check_nor_a_tag_is_flagged_unmatched(self):
        records = self.records(
            call(
                "a1",
                "AskUserQuestion",
                {"questions": [{"header": "Scan", "question": "Keep the noqa?"}]},
            ),
            result("a1", "User has answered your questions: ."),
        )
        scan = oa.scan_records(records)
        self.assertEqual(scan.asks, [])
        self.assertEqual(scan.unmatched, [(STAMP.rstrip("Z"), ("suppression",))])

    def test_a_later_pr_mention_does_not_relabel_the_ask(self):
        records = self.records(
            result("m1", "see https://github.com/o/r/pull/999"),
            ask_call("a1", "suppression"),
            answer("a1", "suppression", "Restore"),
        )
        (ask,) = oa.scan_records(records).asks
        self.assertEqual(ask.pr, "1201")

    def test_one_call_with_two_questions_records_both(self):
        def question(kind):
            return {
                "header": review_tier.INTEGRITY_HEADER,
                "question": f"[integrity:{kind}] one hit: restore or keep?",
            }

        records = [
            *run_view(
                [hit("suppression", NOQA), hit("placeholder", "x")],
            ),
            call(
                "a1",
                "AskUserQuestion",
                {"questions": [question("suppression"), question("placeholder")]},
            ),
            result(
                "a1",
                "",
                structured={
                    "answers": {
                        question("suppression")["question"]: "Restore",
                        question("placeholder")["question"]: "Leave open",
                    }
                },
            ),
        ]
        scan = oa.scan_records(records)
        self.assertEqual(
            [(a.kind, a.answer, a.use_id) for a in scan.asks],
            [("suppression", "restore", "a1"), ("placeholder", "leave-open", "a1#1")],
        )
        self.assertEqual(scan.unmatched, [])

    def test_a_rerun_verdict_after_the_ask_is_no_drift(self):
        records = self.records(
            ask_call("a1", "suppression"),
            answer("a1", "suppression", "Keep as justified"),
            call("v2", "Bash", {"command": "python3 .claude/tools/review_diff.py"}),
            result("v2", json.dumps(verdict([hit("suppression", NOQA)]))),
        )
        self.assertEqual(oa.scan_records(records).unmatched, [])

    def test_a_rejected_ask_is_not_recorded(self):
        rejected = answer("a1", "suppression", "Restore")
        rejected["message"]["content"][0]["is_error"] = True
        records = self.records(ask_call("a1", "suppression"), rejected)
        self.assertEqual(oa.scan_records(records).asks, [])

    def test_note_stops_before_the_result_boilerplate(self):
        text = (
            'User has answered your questions: "q"="Restore" user notes: because. '
            "You can now continue with the user's answers in mind."
        )
        self.assertEqual(
            oa._answer("q", ["Restore"], text, None), ("restore", "because.")
        )

    def test_window_bounds_apply_to_the_ask(self):
        records = self.records(
            ask_call("a1", "suppression"), answer("a1", "suppression", "Restore")
        )
        self.assertEqual(oa.scan_records(records, since="2026-12-15T00:00:00").asks, [])


def row(pr: str, answer: str = "keep-justified", shapes=None, **extra) -> dict:
    return {
        "day": "2026-12-14",
        "use_id": f"u{pr}{answer}{extra.get('n', '')}",
        "issue": f"ENG-{pr}",
        "pr": pr,
        "kind": "suppression",
        "shapes": [["suppression:noqa-e402", 1]] if shapes is None else shapes,
        "unlisted": 0,
        "files": [],
        "answer": answer,
        "note": "",
        **{k: v for k, v in extra.items() if k != "n"},
    }


class ThresholdsTest(unittest.TestCase):
    def test_config_values_and_defaults(self):
        import dev_config

        values = {"asks.lever_asks": 5, "asks.lever_prs": None, "asks.lever_digests": 0}
        with mock.patch.object(dev_config, "get", side_effect=values.__getitem__):
            self.assertEqual(oa.thresholds_from_config(), oa.Thresholds(5, 2, 7))

    def test_unreadable_config_gives_defaults(self):
        import dev_config

        with mock.patch.object(dev_config, "get", side_effect=OSError("nope")):
            self.assertEqual(oa.thresholds_from_config(), oa.Thresholds())


class SectionTest(unittest.TestCase):
    T = oa.Thresholds(3, 2, 7)

    def test_no_ask_says_so(self):
        lines, flags = oa.digest_section([], [], [], self.T)
        self.assertEqual(lines, ["No integrity ask in the window."])
        self.assertEqual(flags, [])

    def test_lever_needs_asks_and_prs_across_digests(self):
        history = [[row("1")], [row("2")]]
        lines, _ = oa.digest_section([row("3")], history, [], self.T)
        text = "\n".join(lines)
        self.assertIn("`ask:suppression:noqa-e402` — 3 ask(s), 3 PR(s)", text)
        self.assertEqual(text.count("**lever**"), 1)  # the span, not the window

    def test_shape_line_carries_the_days_of_its_asks(self):
        lines, _ = oa.digest_section([row("1"), row("2")], [], [], self.T)
        self.assertIn("days 2026-12-14×2", "\n".join(lines))

    def test_one_pr_is_not_a_lever(self):
        rows = [row("1", n=i) for i in range(4)]
        lines, _ = oa.digest_section(rows, [], [], self.T)
        self.assertNotIn("**lever**", "\n".join(lines))

    def test_restore_is_printed_beside_the_shape(self):
        lines, _ = oa.digest_section(
            [row("1", "restore"), row("2"), row("3")], [], [], self.T
        )
        self.assertIn("restored in #1", "\n".join(lines))

    def test_digests_older_than_the_span_do_not_count(self):
        history = [[row("1")], [row("2")]] + [[] for _ in range(6)]
        lines, _ = oa.digest_section([row("3")], history, [], self.T)
        self.assertNotIn("**lever**", "\n".join(lines))

    def test_kind_with_many_asks_and_no_ranked_shape_is_still_totalled(self):
        rows = [row(str(n), shapes=[]) for n in range(4)]
        lines, _ = oa.digest_section(rows, [], [], self.T)
        text = "\n".join(lines)
        self.assertIn("`suppression` 4", text)
        self.assertIn("- none ranked", text)

    def test_unmatched_run_is_a_flagged_line(self):
        _, flags = oa.digest_section([], [], [(STAMP, ("suppression",))], self.T)
        self.assertEqual(len(flags), 1)
        self.assertIn("no matched ask", flags[0])

    def test_replayed_rows_across_digests_count_once(self):
        lines, _ = oa.digest_section([row("1")], [[row("1")]], [], self.T)
        self.assertIn("1 over the last 7 digest(s)", lines[0])


if __name__ == "__main__":
    unittest.main()
