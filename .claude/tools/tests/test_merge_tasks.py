"""Stdlib ``unittest`` tests for the merge-tasks consolidation helper.

Run via the repo's ``make tools-tests`` (discovery adds ``.claude/tools`` as
the top-level dir so the bare ``import merge_tasks`` below resolves).
"""

import io
import json
import os
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

import merge_tasks as mt

from merge_tasks import (
    MergeTasksError,
    assemble,
    build_patch_ops,
    extract_touches,
    highest_part_number,
    is_meta_glob,
    parse_token,
    plan,
    raw_touches_lines,
    run,
    strip_claude_prefix,
)


def apply_ops(body: str, ops: list[dict]) -> str:
    """Apply Linear ``patch`` ops the way the API does — in order, each anchor
    matching exactly once — so a test can assert the ops and the wholesale
    description converge on the same text.

    Only the two ops this tool emits (``replace``, ``append``) are handled; an
    unexpected op is an error rather than a silent no-op.
    """
    out = body
    for op in ops:
        kind = op["op"]
        if kind == "append":
            out += op["text"]
        elif kind == "replace":
            old = op["old_string"]
            if out.count(old) != 1:
                raise AssertionError(
                    f"anchor matched {out.count(old)} times, not once: {old!r}"
                )
            out = out.replace(old, op["new_string"])
        else:
            raise AssertionError(f"unexpected op kind: {kind}")
    return out


class ParseTests(unittest.TestCase):
    def test_parse_token_forms(self):
        self.assertEqual(parse_token("615"), 615)
        self.assertEqual(parse_token("ENG-615"), 615)
        self.assertEqual(parse_token("eng-615"), 615)
        self.assertEqual(parse_token("  ENG-7 "), 7)

    def test_parse_token_rejects_garbage(self):
        with self.assertRaises(MergeTasksError):
            parse_token("nope")

    def test_plan_dedups_and_defaults_lowest_survivor(self):
        out = plan(["622", "615", "ENG-615", "624"], None)
        self.assertEqual(out["survivor"], "ENG-615")
        self.assertEqual(out["ids"], ["ENG-615", "ENG-622", "ENG-624"])

    def test_plan_dedups_repeated(self):
        out = plan(["622", "823", "823"], None)
        self.assertEqual(out["ids"], ["ENG-622", "ENG-823"])

    def test_plan_survivor_override(self):
        out = plan(["615", "622"], 622)
        self.assertEqual(out["survivor"], "ENG-622")

    def test_plan_override_must_be_in_set(self):
        with self.assertRaises(MergeTasksError):
            plan(["615", "622"], 999)

    def test_plan_needs_two(self):
        with self.assertRaises(MergeTasksError):
            plan(["615"], None)
        with self.assertRaises(MergeTasksError):
            plan(["615", "ENG-615"], None)  # dedups to one


class TouchesTests(unittest.TestCase):
    def test_extract_touches_strips_line_and_collects_globs(self):
        body = "Intro.\n\n**Touches**: `tui/`, sdk/rs/**\n"
        clean, globs = extract_touches(body)
        self.assertNotIn("**Touches**:", clean)
        self.assertEqual(globs, ["tui/", "sdk/rs/**"])

    def test_highest_part_number_finds_the_largest_heading(self):
        body = "intro\n\n# Part 1 — a\n\n# Part 2 — b\n\n# Part 11 — c\n"
        self.assertEqual(highest_part_number(body), 11)

    def test_highest_part_number_is_zero_when_never_folded(self):
        self.assertEqual(highest_part_number("just a body\n"), 0)

    def test_highest_part_number_ignores_prose_mentions(self):
        """`Part 9` inside a sentence must not inflate the next number."""
        body = "See Part 9 for context.\n\n# Part 2 — real\n"
        self.assertEqual(highest_part_number(body), 2)

    def test_extract_touches_keeps_fingerprint(self):
        body = "**Fingerprint**: a:b\n**Touches**: x/\n"
        clean, globs = extract_touches(body)
        self.assertIn("**Fingerprint**: a:b", clean)
        self.assertEqual(globs, ["x/"])

    def test_is_meta_glob(self):
        self.assertTrue(is_meta_glob(".claude/skills/x"))
        self.assertTrue(is_meta_glob("CLAUDE.md"))
        self.assertTrue(is_meta_glob("docs/conventions/**"))
        self.assertTrue(is_meta_glob(".claude/tools/**"))
        self.assertTrue(is_meta_glob("cfg/dictionary.txt"))
        self.assertFalse(is_meta_glob("programs/dropset/src/lib.rs"))
        self.assertFalse(is_meta_glob("docs/node/model.md"))
        # the relocated build script's home is product-adjacent, not meta-work
        self.assertFalse(is_meta_glob("brand-assets/**"))

    def test_comment_fix_allowance_is_not_modeled_on_a_glob(self):
        # A glob carries no content, so the incidental comment-fix allowance
        # cannot be seen: a product path stays non-meta and a merge mixing it
        # with meta globs withholds the prefix.
        self.assertFalse(is_meta_glob("programs/dropset/src/state.rs"))
        globs = [".claude/tools/x.py", "programs/dropset/src/state.rs"]
        self.assertFalse(all(is_meta_glob(g) for g in globs))

    def test_strip_claude_prefix(self):
        self.assertEqual(strip_claude_prefix("Claude: Do x"), "Do x")
        self.assertEqual(strip_claude_prefix("Do x"), "Do x")

    def test_strip_claude_prefix_skips_a_leading_token(self):
        self.assertEqual(strip_claude_prefix("[Chore/Bedrock] Claude: Do x"), "Do x")
        self.assertEqual(strip_claude_prefix("[Architect/Anthropic] Do x"), "Do x")
        # The retired verb's token is no longer one, so it is kept.
        self.assertEqual(
            strip_claude_prefix("[Explore/Anthropic] Do x"), "[Explore/Anthropic] Do x"
        )
        self.assertEqual(strip_claude_prefix("[Operator] Grind keys"), "Grind keys")

    def test_a_non_token_bracket_word_is_kept(self):
        self.assertEqual(strip_claude_prefix("[SDK] Add y"), "[SDK] Add y")
        self.assertEqual(mt.add_claude_prefix("[SDK] Add y"), "Claude: [SDK] Add y")

    def test_extra_spaces_after_the_token_do_not_double_the_prefix(self):
        self.assertEqual(strip_claude_prefix("[Chore/Bedrock]  Claude: X"), "X")
        self.assertEqual(
            mt.add_claude_prefix("[Chore/Bedrock]  Claude: X"),
            "[Chore/Bedrock] Claude: X",
        )

    def test_a_bracket_mid_title_is_not_a_token(self):
        self.assertEqual(
            strip_claude_prefix("Claude: Fix [Chore/Bedrock] parsing"),
            "Fix [Chore/Bedrock] parsing",
        )

    def test_add_claude_prefix_goes_after_the_token_once(self):
        self.assertEqual(
            mt.add_claude_prefix("[Chore/Anthropic] Do x"),
            "[Chore/Anthropic] Claude: Do x",
        )
        self.assertEqual(
            mt.add_claude_prefix("[Chore/Anthropic] Claude: Do x"),
            "[Chore/Anthropic] Claude: Do x",
        )
        self.assertEqual(mt.add_claude_prefix("Do x"), "Claude: Do x")
        self.assertEqual(mt.add_claude_prefix("Claude: Do x"), "Claude: Do x")


class DemoteHeadingsTests(unittest.TestCase):
    """A folded body is appended UNDER an outer `# Part N`, so its own
    top-level headings must move down a level or the merged issue carries two
    interleaved series of the same section names."""

    def test_a_top_level_heading_becomes_second_level(self):
        self.assertEqual(mt.demote_headings("# Part 1 — x"), "## Part 1 — x")

    def test_every_level_moves_down_together(self):
        got = mt.demote_headings("# a\n## b\n### c")
        self.assertEqual(got, "## a\n### b\n#### c")

    def test_the_deepest_level_is_left_alone(self):
        # A seventh `#` is not a heading in markdown, it renders as text. The
        # regex now matches `######`, so this is enforced by the depth guard
        # rather than by the regex bound — mutate _MAX_HEADING_DEPTH to 7 and
        # this test goes red, which it could not do before.
        self.assertEqual(mt.demote_headings("###### deep"), "###### deep")

    def test_an_unterminated_fence_leaves_later_headings_alone(self):
        # Documents a real edge, and the direction is deliberate. `fence` is
        # sticky, so an odd number of fence lines means everything after it is
        # treated as still inside the block. That under-demotes — reproducing
        # the `# Part N` collision this function exists to prevent — but the
        # alternative over-demotes and silently edits a code sample.
        #
        # Under-demotion is chosen because it fails VISIBLY: a fold with two
        # `# Part 1` sections is obvious to the human who reviews it, whereas a
        # mutated shell comment inside a fence is not. Asserted so the choice is
        # a decision on record rather than an accident of the loop.
        got = mt.demote_headings("# before\n\n```sh\nunclosed\n\n# after")
        self.assertIn("## before", got)
        self.assertIn("\n# after", got)
        self.assertNotIn("## after", got)

    def test_a_hash_inside_a_fence_is_a_comment_not_a_heading(self):
        # The load-bearing case: demoting it would edit the code sample.
        body = "# real\n\n```sh\n# not a heading\n```\n\n# also real"
        got = mt.demote_headings(body)
        self.assertIn("# not a heading", got)
        self.assertNotIn("## not a heading", got)
        self.assertIn("## real", got)
        self.assertIn("## also real", got)

    def test_a_tilde_fence_is_honored_too(self):
        got = mt.demote_headings("~~~\n# inside\n~~~")
        self.assertIn("\n# inside\n", got)

    def test_a_hash_without_a_space_is_not_a_heading(self):
        # `#hashtag` is not a markdown heading and must not gain a level.
        self.assertEqual(mt.demote_headings("#hashtag"), "#hashtag")

    def test_ordinary_prose_is_untouched(self):
        self.assertEqual(mt.demote_headings("just words\n"), "just words\n")


class AssembleTests(unittest.TestCase):
    def _issues(self):
        return {
            "survivor": "ENG-615",
            "issues": [
                {
                    "id": "ENG-615",
                    "number": 615,
                    "title": "Refine the audit dedup",
                    "description": (
                        "Survivor intro.\n\n**Fingerprint**: audit:dedup\n"
                        "**Touches**: .claude/skills/audit/**\n"
                    ),
                },
                {
                    "id": "ENG-622",
                    "number": 622,
                    "title": "Claude: Tweak trim-context",
                    "description": (
                        "Folded body.\n\n**Fingerprint**: stage:tweak\n"
                        "**Touches**: .claude/tools/**\n"
                    ),
                },
            ],
        }

    def test_folds_as_part_section_preserving_fingerprints(self):
        out = assemble(self._issues())
        self.assertIn("# Part 1 — Tweak trim-context", out["description"])
        # both fingerprints survive
        self.assertIn("**Fingerprint**: audit:dedup", out["description"])
        self.assertIn("**Fingerprint**: stage:tweak", out["description"])
        # the folded issue's Claude: title prefix is stripped in the heading
        self.assertNotIn("# Part 1 — Claude:", out["description"])

    def test_a_second_fold_continues_the_survivors_numbering(self):
        """A survivor already carrying Parts 1-2 must gain Part 3, not a
        second Part 1 — the shape that had to be hand-corrected in practice."""
        payload = {
            "survivor": "ENG-615",
            "issues": [
                {
                    "id": "ENG-615",
                    "number": 615,
                    "title": "Survivor",
                    "description": (
                        "Intro.\n\n# Part 1 — earlier fold\n\nbody\n\n"
                        "# Part 2 — another fold\n\nbody\n\n"
                        "**Touches**: .claude/skills/audit/**\n"
                    ),
                },
                {
                    "id": "ENG-700",
                    "number": 700,
                    "title": "New fold",
                    "description": "New body.\n\n**Touches**: .claude/tools/**\n",
                },
            ],
        }
        out = assemble(payload)
        self.assertIn("# Part 3 — New fold", out["description"])
        # The pre-existing headings survive, and no duplicate Part 1 appears.
        self.assertEqual(out["description"].count("# Part 1 —"), 1)
        self.assertEqual(out["description"].count("# Part 3 —"), 1)

    def test_unions_touches_into_one_line(self):
        out = assemble(self._issues())
        self.assertEqual(
            out["touches"], [".claude/skills/audit/**", ".claude/tools/**"]
        )
        # exactly one consolidated Touches line, at the end
        self.assertEqual(out["description"].count("**Touches**:"), 1)
        self.assertTrue(
            out["description"]
            .rstrip()
            .endswith("**Touches**: .claude/skills/audit/**, .claude/tools/**")
        )

    def test_all_meta_applies_claude_prefix(self):
        out = assemble(self._issues())
        self.assertTrue(out["all_meta"])
        self.assertEqual(out["title"], "Claude: Refine the audit dedup")
        self.assertFalse(out["cross_area"])

    def test_a_tokened_folded_issue_heads_its_part_with_neither_prefix(self):
        data = self._issues()
        data["issues"][1]["title"] = "[Chore/Bedrock] Claude: Tweak trim-context"
        out = assemble(data)
        self.assertIn("# Part 1 — Tweak trim-context\n", out["description"])
        self.assertNotIn("[Chore/Bedrock]", out["description"])

    def test_a_tokened_survivor_keeps_its_token_ahead_of_the_prefix(self):
        data = self._issues()
        data["issues"][0]["title"] = "[Chore/Anthropic] Refine the audit dedup"
        out = assemble(data)
        self.assertEqual(
            out["title"], "[Chore/Anthropic] Claude: Refine the audit dedup"
        )

    def test_a_tokened_survivor_already_prefixed_is_not_prefixed_twice(self):
        data = self._issues()
        data["issues"][0]["title"] = "[Chore/Anthropic] Claude: Refine the audit dedup"
        out = assemble(data)
        self.assertEqual(
            out["title"], "[Chore/Anthropic] Claude: Refine the audit dedup"
        )

    def test_cross_area_when_mixing_meta_and_product(self):
        data = self._issues()
        data["issues"][1]["description"] = (
            "Body.\n\n**Touches**: programs/dropset/src/lib.rs\n"
        )
        out = assemble(data)
        self.assertFalse(out["all_meta"])
        self.assertTrue(out["cross_area"])
        # a non-meta union means no auto-prefix
        self.assertEqual(out["title"], "Refine the audit dedup")

    def test_no_touch_issue_withholds_prefix(self):
        # A folded issue with no **Touches**: can't be proven meta-work, so the
        # whole merge isn't all-meta and the Claude: prefix is withheld.
        data = self._issues()
        data["issues"][1]["description"] = "Folded body, no touches.\n"
        out = assemble(data)
        self.assertFalse(out["all_meta"])
        self.assertEqual(out["title"], "Refine the audit dedup")
        # not cross-area either: a no-touch issue is neither meta nor product
        self.assertFalse(out["cross_area"])

    def test_survivor_must_be_present(self):
        data = self._issues()
        data["survivor"] = "ENG-999"
        with self.assertRaises(MergeTasksError):
            assemble(data)

    def test_emits_patch_ops_alongside_the_wholesale_body(self):
        out = assemble(self._issues())
        self.assertEqual(out["patch_fallback_reason"], "")
        kinds = [op["op"] for op in out["patch_ops"]]
        # delete the survivor's Touches line, append the part, re-append the union
        self.assertEqual(kinds, ["replace", "append", "append"])

    def test_no_op_carries_the_survivors_existing_body(self):
        """The whole point: the survivor's text is never re-sent. Only its short
        Touches line may appear, as the replace anchor."""
        out = assemble(self._issues())
        for op in out["patch_ops"]:
            payload = op.get("text", "") + op.get("old_string", "")
            self.assertNotIn("Survivor intro.", payload)
            self.assertNotIn("**Fingerprint**: audit:dedup", payload)

    def test_ops_reproduce_the_wholesale_description(self):
        data = self._issues()
        out = assemble(data)
        # `rstrip` models Linear's store: the ops are applied to the body as it
        # sits server-side, not to the local copy, which may carry a trailing
        # newline the server dropped. Applying to the local copy is what let the
        # separator arithmetic look correct here while corrupting real issues.
        stored = data["issues"][0]["description"].rstrip("\n")
        self.assertEqual(
            apply_ops(stored, out["patch_ops"]).strip(),
            out["description"].strip(),
        )

    def test_ops_still_work_when_the_survivor_has_no_touches_line(self):
        """No anchor needed at all — a pure-append fold."""
        data = self._issues()
        data["issues"][0]["description"] = "Survivor with no touches.\n"
        out = assemble(data)
        self.assertEqual(out["patch_fallback_reason"], "")
        self.assertEqual([op["op"] for op in out["patch_ops"]], ["append", "append"])
        stored = data["issues"][0]["description"].rstrip("\n")
        self.assertEqual(
            apply_ops(stored, out["patch_ops"]).strip(),
            out["description"].strip(),
        )

    def test_falls_back_when_the_survivor_has_two_touches_lines(self):
        data = self._issues()
        data["issues"][0]["description"] = (
            "Survivor.\n\n**Touches**: a/\n\n**Touches**: b/\n"
        )
        out = assemble(data)
        self.assertIsNone(out["patch_ops"])
        self.assertIn("ambiguous", out["patch_fallback_reason"])
        # the wholesale body is still there to fall back on
        self.assertIn("# Part 1 —", out["description"])

    def test_falls_back_when_the_touches_anchor_carries_an_eng_tag(self):
        """Linear stores ENG-### as a mention node, so such an anchor can never
        match the stored text."""
        data = self._issues()
        data["issues"][0]["description"] = (
            "Survivor.\n\n**Touches**: docs/ENG-615-notes.md\n"
        )
        out = assemble(data)
        self.assertIsNone(out["patch_ops"])
        self.assertIn("mention node", out["patch_fallback_reason"])

    def test_a_part_heading_with_a_tag_is_appended_not_anchored(self):
        """A folded title may carry an ENG tag; that only matters for anchors,
        and no anchor is ever built from a title."""
        data = self._issues()
        data["issues"][1]["title"] = "Follow up on ENG-700 feeds"
        out = assemble(data)
        self.assertEqual(out["patch_fallback_reason"], "")
        appends = [op for op in out["patch_ops"] if op["op"] == "append"]
        self.assertTrue(any("ENG-700" in op["text"] for op in appends))
        replaces = [op for op in out["patch_ops"] if op["op"] == "replace"]
        for op in replaces:
            self.assertNotIn("ENG-700", op["old_string"])

    def test_anchor_uses_the_stored_line_verbatim_including_backticks(self):
        data = self._issues()
        data["issues"][0]["description"] = "Survivor.\n\n**Touches**: `tui/`\n"
        out = assemble(data)
        replaces = [op for op in out["patch_ops"] if op["op"] == "replace"]
        self.assertEqual(replaces[0]["old_string"], "\n**Touches**: `tui/`")


class GrowsTests(unittest.TestCase):
    """The survivor inherits every folded body's ``**Grows**:``, summed per path."""

    @staticmethod
    def _issues(survivor_grows="", other_grows=("", "")):
        def issue(n, text, grows):
            body = f"{text}\n\n**Fingerprint**: a:{n}\n"
            if grows:
                body += f"\n**Grows**: {grows}\n"
            return {
                "id": f"ENG-{n}",
                "number": n,
                "title": f"Claude: T{n}",
                "description": body,
            }

        return {
            "survivor": "ENG-1",
            "issues": [
                issue(1, "Survivor.", survivor_grows),
                issue(2, "Two.", other_grows[0]),
                issue(3, "Three.", other_grows[1]),
            ],
        }

    def _check_ops_converge(self, data, out):
        # Blank runs collapse: deleting a mid-body line leaves one extra blank
        # line, the invisible side of `build_patch_ops`'s newline asymmetry.
        def norm(text):
            return re.sub(r"\n{3,}", "\n\n", text.strip())

        stored = data["issues"][0]["description"].rstrip("\n")
        self.assertEqual(
            norm(apply_ops(stored, out["patch_ops"])), norm(out["description"])
        )

    def test_lines_sum_per_path_onto_one_survivor_line(self):
        data = self._issues(
            "./CLAUDE.md +~100",
            (".claude/skills/a/SKILL.md +~40, ./CLAUDE.md +~1,000", ""),
        )
        out = assemble(data)
        self.assertEqual(
            out["grows"], {"./CLAUDE.md": 1100, ".claude/skills/a/SKILL.md": 40}
        )
        self.assertEqual(out["description"].count("**Grows**:"), 1)
        self.assertTrue(
            out["description"].endswith(
                "**Grows**: ./CLAUDE.md +~1100, .claude/skills/a/SKILL.md +~40"
            )
        )
        self.assertEqual(out["patch_fallback_reason"], "")
        self.assertEqual(
            [op["op"] for op in out["patch_ops"]],
            ["replace", "append", "append", "append"],
        )
        self._check_ops_converge(data, out)

    def test_a_survivor_without_a_line_gets_one_by_append(self):
        data = self._issues("", ("", "./CLAUDE.md +~7"))
        out = assemble(data)
        self.assertNotIn("replace", [op["op"] for op in out["patch_ops"]])
        self.assertIn("**Grows**: ./CLAUDE.md +~7", out["description"])
        self._check_ops_converge(data, out)

    def test_no_line_anywhere_emits_none(self):
        out = assemble(self._issues())
        self.assertEqual(out["grows"], {})
        self.assertNotIn("**Grows**:", out["description"])

    def test_two_survivor_lines_fall_back_to_wholesale(self):
        data = self._issues("./CLAUDE.md +~1")
        data["issues"][0]["description"] += "\n**Grows**: ./CLAUDE.md +~2\n"
        out = assemble(data)
        self.assertIsNone(out["patch_ops"])
        self.assertIn("**Grows**: lines", out["patch_fallback_reason"])
        self.assertIn("**Grows**: ./CLAUDE.md +~3", out["description"])

    def test_a_malformed_stored_line_is_carried_verbatim_not_refused(self):
        data = self._issues("./CLAUDE.md +~5", ("CLAUDE.md +~1.2k", ""))
        out = assemble(data)
        self.assertEqual(out["grows"], {"./CLAUDE.md": 5})
        self.assertEqual(out["grows_malformed"], ["ENG-2: **Grows**: CLAUDE.md +~1.2k"])
        self.assertIn("**Grows**: CLAUDE.md +~1.2k", out["description"])
        self._check_ops_converge(data, out)

    def test_touches_and_grows_on_the_survivor_both_move_in_order(self):
        data = self._issues("./CLAUDE.md +~5", ("./CLAUDE.md +~7", ""))
        data["issues"][0]["description"] = (
            "**Touches**: a/\n\nSurvivor.\n\n**Grows**: ./CLAUDE.md +~5\n"
        )
        out = assemble(data)
        kinds = [op["op"] for op in out["patch_ops"]]
        self.assertEqual(
            kinds, ["replace", "replace", "append", "append", "append", "append"]
        )
        self.assertTrue(out["description"].endswith("**Grows**: ./CLAUDE.md +~12"))
        self._check_ops_converge(data, out)

    def test_an_eng_tag_in_the_survivors_grows_line_falls_back(self):
        data = self._issues(".claude/scratch/ENG-1.md +~5", ("./CLAUDE.md +~7", ""))
        out = assemble(data)
        self.assertIsNone(out["patch_ops"])
        self.assertIn(
            "**Grows**: line carries an ENG-###", out["patch_fallback_reason"]
        )


class EstimateTests(unittest.TestCase):
    """The survivor carries one ``**Estimate**:``, the folded bodies' sum."""

    @staticmethod
    def _data(estimates):
        issues = []
        for n, est in enumerate(estimates, start=1):
            body = f"Body {n}.\n\n**Fingerprint**: a:{n}\n"
            if est:
                body += f"\n**Estimate**: \\~{est} changed lines\n"
            issues.append(
                {"id": f"ENG-{n}", "number": n, "title": f"T{n}", "description": body}
            )
        return {"survivor": "ENG-1", "issues": issues}

    def test_estimates_sum_into_one_line(self):
        out = assemble(self._data([100, 60, 1200]))
        self.assertEqual(out["estimate"], 1360)
        self.assertEqual(out["description"].count("**Estimate**:"), 1)
        self.assertTrue(
            out["description"].endswith("**Estimate**: \\~1360 changed lines")
        )

    def test_patch_ops_replace_the_survivors_line_and_append_the_sum(self):
        out = assemble(self._data([100, 60]))
        ops = out["patch_ops"]
        self.assertEqual(ops[0]["op"], "replace")
        self.assertIn("**Estimate**: \\~100 changed lines", ops[0]["old_string"])
        self.assertEqual(ops[-1]["op"], "append")
        self.assertIn("**Estimate**: \\~160 changed lines", ops[-1]["text"])

    def test_a_malformed_estimate_line_is_reported_and_left_out_of_the_sum(self):
        data = self._data([100, 60])
        data["issues"][1]["description"] += "\n**Estimate**: about 5\n"
        out = assemble(data)
        self.assertEqual(out["estimate"], 160)
        self.assertEqual(out["estimate_malformed"], ["ENG-2: **Estimate**: about 5"])

    def test_no_estimate_anywhere_adds_no_line(self):
        out = assemble(self._data([0, 0]))
        self.assertIsNone(out["estimate"])
        self.assertNotIn("**Estimate**", out["description"])


class RawTouchesLineTests(unittest.TestCase):
    """The anchor is built from the stored line, not the parsed globs."""

    def test_returns_the_line_verbatim(self):
        body = "x\n**Touches**: `tui/`, sdk/rs/**\ny\n"
        self.assertEqual(raw_touches_lines(body), ["**Touches**: `tui/`, sdk/rs/**"])

    def test_collects_a_list_marker_line(self):
        self.assertEqual(
            raw_touches_lines("- **Touches**: a/\n"), ["- **Touches**: a/"]
        )

    def test_none_when_absent(self):
        self.assertEqual(raw_touches_lines("no fields here\n"), [])


class PatchOpCapTests(unittest.TestCase):
    """Linear caps `patch` at 50 ops; a wider fold goes wholesale rather than
    being rejected mid-merge."""

    def test_falls_back_over_the_fifty_op_cap(self):
        sections = [f"---\n\n# Part {n} — t\n\nbody" for n in range(60)]
        ops, reason = build_patch_ops("Survivor.\n", sections, ["a/"])
        self.assertIsNone(ops)
        self.assertIn("50-op cap", reason)

    def test_just_under_the_cap_is_fine(self):
        sections = [f"---\n\n# Part {n} — t\n\nbody" for n in range(48)]
        ops, reason = build_patch_ops("Survivor.\n", sections, ["a/"])
        self.assertEqual(reason, "")
        self.assertEqual(len(ops), 49)

    def test_an_empty_op_list_falls_back_with_a_reason(self):
        """`patch` requires at least one op, and a caller testing `if patch_ops:`
        would otherwise fall through to wholesale with an empty reason."""
        ops, reason = build_patch_ops("Survivor with no touches.\n", [], [])
        self.assertIsNone(ops)
        self.assertIn("no operations", reason)


class PatchOpNewlineTests(unittest.TestCase):
    """The separator before the first appended part, across every input tail.

    These used to assert an arithmetic that subtracted the body's trailing
    newlines from the separator, and applied the ops to the string as *given*.
    That is the wrong target: Linear stores a body with its trailing whitespace
    stripped, so the count the tool measured locally could exceed the count that
    actually preceded the append. When it did, the first append landed "\\n---"
    against a body ending mid-paragraph and Linear re-parsed that paragraph as a
    setext H2.

    So `_merged` now models the store, and the invariant is a flat one: whatever
    the input tail, exactly one blank line separates the survivor's last
    paragraph from the rule.

    **The rstrip is an assumption, not a measurement.** That Linear strips
    trailing whitespace when it stores a body is inferred from the observed
    corruption (a "\\n---" append landing against a paragraph), not from a
    documented contract. It is the safe assumption either way: if Linear does
    *not* strip, the ops path diverges from the wholesale path by one blank
    line, which the production comment explicitly accepts as the cheap side of
    the asymmetry.
    """

    def _merged(self, stored, sections, globs):
        ops, reason = build_patch_ops(stored, sections, globs)
        self.assertEqual(reason, "")
        # Linear strips the trailing whitespace when it stores a body, so the ops
        # are applied to the stripped text — not to the local copy the tool read.
        return apply_ops(stored.rstrip("\n"), ops)

    def _assert_single_blank_line_before_the_rule(self, stored):
        got = self._merged(stored, ["---\n\n# Part 1 — t\n\nbody"], ["a/"])
        self.assertIn("Survivor.\n\n---", got)
        # The corruption this guards: a dash rule directly under a paragraph is
        # setext heading syntax, which turns that paragraph into an H2.
        self.assertNotIn("Survivor.\n---", got)
        self.assertNotIn("Survivor.\n\n\n---", got)

    def test_no_trailing_newline(self):
        self._assert_single_blank_line_before_the_rule("Survivor.")

    def test_one_trailing_newline(self):
        self._assert_single_blank_line_before_the_rule("Survivor.\n")

    def test_two_trailing_newlines(self):
        self._assert_single_blank_line_before_the_rule("Survivor.\n\n")

    def test_many_trailing_newlines_no_longer_diverge(self):
        # Previously a documented divergence, because the clamp could not remove
        # newlines already present. Once the store is modelled, there are none to
        # remove and the case collapses into the others.
        self._assert_single_blank_line_before_the_rule("Survivor.\n\n\n\n")

    def test_a_body_ending_mid_paragraph_does_not_become_a_heading(self):
        """The reported defect, named directly.

        Observed twice in one session on real issues, each costing a follow-up
        patch write to repair.
        """
        got = self._merged(
            "Intro.\n\nA closing operational fact with no trailing blank line.",
            ["---\n\n# Part 1 — t\n\nbody"],
            ["a/"],
        )
        self.assertIn("no trailing blank line.\n\n---", got)
        self.assertNotIn("no trailing blank line.\n---", got)

    def test_a_first_line_touches_can_still_anchor(self):
        """Prefixing the anchor with a newline would leave a Touches-first body
        with no anchor at all, and misreport it as ambiguous."""
        stored = "**Touches**: a/\n\nSurvivor prose.\n"
        ops, reason = build_patch_ops(stored, ["---\n\n# Part 1 — t\n\nbody"], ["a/"])
        self.assertEqual(reason, "")
        merged = apply_ops(stored, ops)
        self.assertEqual(merged.count("**Touches**:"), 1)
        self.assertIn("Survivor prose.", merged)


class AssembleCliTests(unittest.TestCase):
    """The ``--out`` file-handoff lives in ``run()``, not ``assemble()``."""

    def _issues(self):
        return {
            "survivor": "ENG-615",
            "issues": [
                {
                    "id": "ENG-615",
                    "number": 615,
                    "title": "Refine the audit dedup",
                    "description": "Survivor.\n\n**Touches**: .claude/skills/audit/**\n",
                },
                {
                    "id": "ENG-622",
                    "number": 622,
                    "title": "Tweak trim-context",
                    "description": "Folded.\n\n**Touches**: .claude/tools/**\n",
                },
            ],
        }

    def _run_capture(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = run(argv)
        return rc, json.loads(buf.getvalue())

    def test_without_out_prints_description_inline(self):
        with tempfile.TemporaryDirectory() as d:
            issues = os.path.join(d, "issues.json")
            with open(issues, "w", encoding="utf-8") as fh:
                json.dump(self._issues(), fh)
            rc, out = self._run_capture(["merge_tasks.py", "assemble", issues])
        self.assertEqual(rc, 0)
        self.assertIn("description", out)
        self.assertNotIn("description_path", out)

    def test_out_writes_body_and_omits_it_from_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            issues = os.path.join(d, "issues.json")
            body = os.path.join(d, "body.md")
            with open(issues, "w", encoding="utf-8") as fh:
                json.dump(self._issues(), fh)
            rc, out = self._run_capture(
                ["merge_tasks.py", "assemble", issues, "--out", body]
            )
            self.assertEqual(rc, 0)
            # the large body is gone from stdout, replaced by its path
            self.assertNotIn("description", out)
            self.assertEqual(out["description_path"], body)
            # metadata still rides inline
            self.assertEqual(out["title"], "Claude: Refine the audit dedup")
            self.assertTrue(out["all_meta"])
            self.assertEqual(
                out["touches"], [".claude/skills/audit/**", ".claude/tools/**"]
            )
            # and the file holds the merged body
            with open(body, encoding="utf-8") as fh:
                written = fh.read()
            self.assertIn("# Part 1 — Tweak trim-context", written)
            self.assertTrue(written.rstrip().endswith(".claude/tools/**"))

    def test_ops_out_writes_ops_and_omits_them_from_stdout(self):
        with tempfile.TemporaryDirectory() as d:
            issues = os.path.join(d, "issues.json")
            body = os.path.join(d, "body.md")
            ops_path = os.path.join(d, "ops.json")
            with open(issues, "w", encoding="utf-8") as fh:
                json.dump(self._issues(), fh)
            rc, out = self._run_capture(
                [
                    "merge_tasks.py",
                    "assemble",
                    issues,
                    "--out",
                    body,
                    "--ops-out",
                    ops_path,
                ]
            )
            self.assertEqual(rc, 0)
            self.assertNotIn("patch_ops", out)
            self.assertEqual(out["patch_ops_path"], ops_path)
            self.assertEqual(out["patch_ops_count"], 3)
            with open(ops_path, encoding="utf-8") as fh:
                ops = json.load(fh)
            self.assertEqual([op["op"] for op in ops], ["replace", "append", "append"])

    def test_ops_out_reports_no_path_when_the_fold_must_go_wholesale(self):
        data = self._issues()
        data["issues"][0]["description"] = (
            "Survivor.\n\n**Touches**: a/\n\n**Touches**: b/\n"
        )
        with tempfile.TemporaryDirectory() as d:
            issues = os.path.join(d, "issues.json")
            ops_path = os.path.join(d, "ops.json")
            with open(issues, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            rc, out = self._run_capture(
                ["merge_tasks.py", "assemble", issues, "--ops-out", ops_path]
            )
            self.assertEqual(rc, 0)
            self.assertIsNone(out["patch_ops_path"])
            self.assertEqual(out["patch_ops_count"], 0)
            self.assertIn("ambiguous", out["patch_fallback_reason"])
            # nothing was written, so the skill can't mistake a stale file for ops
            self.assertFalse(os.path.exists(ops_path))


class FetchTests(unittest.TestCase):
    """The zero-echo half: bodies are read in-process and written to a file,
    never printed."""

    def _nodes(self, *numbers):
        return {
            "issues": {
                "nodes": [
                    {
                        "id": f"uuid-{n}",
                        "identifier": f"ENG-{n}",
                        "number": n,
                        "title": f"Issue {n}",
                        "description": f"Body of {n}\n",
                    }
                    for n in numbers
                ]
            }
        }

    def test_it_returns_the_assemble_input_shape(self):
        with mock.patch.object(mt, "_post", return_value=self._nodes(615, 620)):
            got = mt.fetch("key", 615, [615, 620])
        self.assertEqual(got["survivor"], "ENG-615")
        self.assertEqual([n["number"] for n in got["issues"]], [615, 620])
        # The shape `assemble` consumes, so the two compose without glue.
        self.assertEqual(mt.assemble(got)["title"], "Issue 615")

    def test_it_filters_on_the_number_list_in_one_call(self):
        seen = []

        def fake(api_key, query, variables):
            seen.append(variables)
            return self._nodes(615, 620)

        with mock.patch.object(mt, "_post", side_effect=fake):
            mt.fetch("key", 615, [615, 620])
        # One round trip for the whole set, not one per issue.
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]["filter"], {"number": {"in": [615, 620]}})

    def test_issues_come_back_sorted_by_number(self):
        with mock.patch.object(mt, "_post", return_value=self._nodes(620, 615)):
            got = mt.fetch("key", 615, [615, 620])
        self.assertEqual([n["number"] for n in got["issues"]], [615, 620])

    def test_a_missing_issue_is_refused_not_silently_dropped(self):
        # A short result would produce a fold that LOOKS complete while losing
        # an issue's content -- and the non-survivor is then canceled as a
        # duplicate of a survivor that never absorbed it.
        with mock.patch.object(mt, "_post", return_value=self._nodes(615)):
            with self.assertRaises(MergeTasksError) as caught:
                mt.fetch("key", 615, [615, 620])
        message = str(caught.exception)
        self.assertIn("ENG-620", message)
        self.assertIn("partial fold", message)

    def test_a_survivor_outside_the_fetched_set_is_refused(self):
        with mock.patch.object(mt, "_post", return_value=self._nodes(615, 620)):
            with self.assertRaises(MergeTasksError) as caught:
                mt.fetch("key", 999, [615, 620])
        self.assertIn("ENG-999", str(caught.exception))

    def test_a_graphql_error_is_surfaced_not_swallowed(self):
        # `_post` delegates to the shared transport, so the seam is that
        # module's opener. What is pinned here is that the delegation still
        # raises **this tool's** error class rather than the shared one — a CLI
        # that let `LinearApiError` escape would print a traceback.
        payload = {"errors": [{"message": "bad filter"}]}
        handle = mock.MagicMock()
        handle.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        with mock.patch.object(mt.linear_api, "_OPENER") as opener:
            opener.open.return_value = handle
            with self.assertRaises(MergeTasksError) as caught:
                mt._post("key", "query", {})
        self.assertIn("bad filter", str(caught.exception))

    def test_the_cli_prints_no_body_only_identifiers_and_a_byte_count(self):
        # The whole point of the mode: a body in stdout would undo it.
        with tempfile.TemporaryDirectory() as d:
            out_path = os.path.join(d, "issues.json")
            with (
                mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "k"}),
                mock.patch.object(mt, "_post", return_value=self._nodes(615, 620)),
            ):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = mt.run(
                        [
                            "merge_tasks.py",
                            "fetch",
                            "--survivor",
                            "615",
                            "--out",
                            out_path,
                            "615",
                            "ENG-620",
                        ]
                    )
            self.assertEqual(rc, 0)
            printed = buf.getvalue()
            self.assertNotIn("Body of", printed)
            parsed = json.loads(printed)
            self.assertEqual(parsed["fetched"], ["ENG-615", "ENG-620"])
            self.assertEqual(parsed["issues_json_path"], out_path)
            self.assertGreater(parsed["bytes"], 0)
            # The file holds what `assemble` needs.
            with open(out_path, encoding="utf-8") as fh:
                on_disk = json.load(fh)
            self.assertIn("Body of 620", on_disk["issues"][1]["description"])

    def test_the_cli_refuses_without_an_api_key(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": ""}):
                with self.assertRaises(MergeTasksError) as caught:
                    mt.run(
                        [
                            "merge_tasks.py",
                            "fetch",
                            "--survivor",
                            "615",
                            "--out",
                            os.path.join(d, "x.json"),
                            "615",
                        ]
                    )
        self.assertIn("DROPSET_LINEAR_API_KEY", str(caught.exception))


class HeadTests(unittest.TestCase):
    """The merge's first write moves a Todo survivor back to Backlog."""

    @staticmethod
    def _row(number, state="Backlog", milestone=None):
        return {
            "id": f"uuid-{number}",
            "identifier": f"ENG-{number}",
            "number": number,
            "title": f"T{number}",
            "state": {"name": state},
            "projectMilestone": {"name": milestone} if milestone else None,
        }

    def test_a_todo_survivor_goes_back_to_backlog(self):
        update = mt.head_update(self._row(1, "Todo"), [self._row(2)], "New", set())
        self.assertEqual(update, {"title": "New", "state": "Backlog"})

    def test_a_backlog_survivor_is_only_retitled(self):
        update = mt.head_update(self._row(1), [self._row(2, "Todo")], "New", set())
        self.assertEqual(update, {"title": "New"})

    def test_a_held_issue_anywhere_in_the_set_refuses_the_merge(self):
        cases = [
            (self._row(2, "In Progress"), set(), "ENG-2 is In Progress"),
            (self._row(2, milestone="Session pending"), set(), "Session pending"),
            (self._row(2, "Todo"), {"2"}, "ENG-2 has a live session"),
        ]
        for folded, live, why in cases:
            with self.assertRaisesRegex(MergeTasksError, why):
                mt.head_update(self._row(1, "Todo"), [folded], "New", live)

    def test_an_unreadable_process_table_writes_nothing(self):
        rows = [self._row(1, "Todo"), self._row(2)]
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "key"}),
            mock.patch.object(mt.board_batch, "linear_project", lambda: "p"),
            mock.patch.object(
                mt.board_batch, "fetch_issues_by_number", lambda *a: rows
            ),
            mock.patch.object(mt.board_batch, "apply_fields") as apply,
            mock.patch.object(
                mt.session_dispatch,
                "live_issue_numbers",
                side_effect=mt.machine_load.NoReading("no ps"),
            ),
            self.assertRaisesRegex(MergeTasksError, "which sessions are live"),
        ):
            run(["mt", "head", "--survivor", "1", "--title", "New", "2"])
        apply.assert_not_called()

    def test_the_cli_writes_the_move_and_says_so(self):
        rows = [self._row(1, "Todo"), self._row(2)]
        out = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"DROPSET_LINEAR_API_KEY": "key"}),
            mock.patch.object(mt.board_batch, "linear_project", lambda: "p"),
            mock.patch.object(
                mt.board_batch, "fetch_issues_by_number", lambda *a: rows
            ),
            mock.patch.object(mt.board_batch, "apply_fields") as apply,
            mock.patch.object(mt.session_dispatch, "live_issue_numbers", set),
            redirect_stdout(out),
        ):
            code = run(["mt", "head", "--survivor", "1", "--title", "New", "1", "2"])
        self.assertEqual(code, 0)
        self.assertEqual(
            apply.call_args.args[1], {"ENG-1": {"title": "New", "state": "Backlog"}}
        )
        self.assertIn("LEFT TODO ENG-1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
