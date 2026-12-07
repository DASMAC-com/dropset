"""Tests for ``true_up.py``: the record's upsert, the verdicts, the line to
paste, the drift window and each model's standing, plus the surfaces that read
the record — the digest header and the close block.

Every rate here is the fixture table's (``rates_fixture``) or a fixture bill's;
none is a real price.
"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fleet_cost as fc
import session_digest as sd
import session_metrics as sm
import true_up as tu
from tests import rates_fixture

DAY = "2026-12-05"
OPUS = "Claude Opus 5.5 (Amazon Bedrock Edition)"
# A model the fixture table carries no line for.
UNRATED = "Claude Opus 9 (Amazon Bedrock Edition)"


def setUpModule():
    rates_fixture.install()


def tearDownModule():
    rates_fixture.uninstall()


def group(service: str, tier: str, quantity: float, dollars: float) -> dict:
    return {
        "Keys": [service, f"USE1-MP:USE1_{tier}-Units"],
        "Metrics": {
            "UsageQuantity": {"Amount": str(quantity)},
            "UnblendedCost": {"Amount": str(dollars)},
        },
    }


def bill(service: str, rates: tuple[float, float, float, float]) -> list[dict]:
    """Two million tokens of each tier, billed at ``rates``."""
    tiers = (
        "input_tokens_standard",
        "output_tokens_standard",
        "cache_read_tokens_standard",
        "cache_write_tokens_1h_standard",
    )
    return [group(service, t, 2.0, 2.0 * r) for t, r in zip(tiers, rates)]


# Opus 5.5 billed with its fresh input dearer than the fixture's 4.40, and a
# model with no configured line at all.
FIXTURE_USAGE = {
    "ResultsByTime": [
        {
            "TimePeriod": {"Start": DAY},
            "Groups": bill(OPUS, (5.0, 22.0, 0.22, 8.8))
            + bill(UNRATED, (6.0, 30.0, 0.6, 12.0)),
        }
    ]
}


def rates_report() -> dict:
    """`fleet_cost.py rates --json` over the fixture bill."""
    out = io.StringIO()
    with mock.patch.object(fc, "aws", return_value=FIXTURE_USAGE):
        with contextlib.redirect_stdout(out):
            rc = fc.rates_main(DAY, as_json=True)
    assert rc == 1, rc
    return json.loads(out.getvalue())


RECONCILE = {"metered": 90.0, "billed_matched": 100.0, "drift": -0.02, "flagged": False}


def row(day: str, drift: float, flagged: bool = False, **models: str) -> dict:
    return {
        "day": day,
        "drift": drift,
        "flagged": flagged,
        "models": {m.replace("_", "-"): {"verdict": v} for m, v in models.items()},
    }


class ModelOfServiceTest(unittest.TestCase):
    def test_it_inverts_service_for_model(self) -> None:
        for model in ("claude-opus-5-5", "claude-haiku-5-5", "claude-opus-9"):
            self.assertEqual(fc.model_of_service(fc.service_for_model(model)), model)
        self.assertIsNone(fc.model_of_service("Amazon Bedrock"))


class RecordTest(unittest.TestCase):
    def test_a_day_upserted_twice_leaves_one_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = tu.record_path(Path(tmp))
            self.assertIsNone(tu.read(path))
            tu.upsert(path, row("2026-12-04", 0.01))
            tu.upsert(path, row(DAY, 0.01))
            tu.upsert(path, row(DAY, 0.03))
            rows = tu.read(path)
            self.assertEqual([r["day"] for r in rows], ["2026-12-04", DAY])
            self.assertEqual(rows[-1]["drift"], 0.03)
            self.assertEqual(len(path.read_text().splitlines()), 2)

    def test_the_fixture_bill_yields_two_parseable_lines_to_paste(self) -> None:
        built = tu.build_row(DAY, RECONCILE, rates_report())
        self.assertEqual(built["billed"], 100.0)
        verdicts = {m: e["verdict"] for m, e in built["models"].items()}
        self.assertEqual(
            verdicts, {"claude-opus-5-5": tu.MISSED, "claude-opus-9": tu.UNRATED}
        )
        lines = tu.paste_lines(built)
        self.assertEqual(len(lines), 2)
        pasted = [line.split("`")[1] for line in lines]
        parsed, refusals = sm.parse_rates("\n".join(pasted))
        self.assertEqual(refusals, [])
        self.assertEqual(parsed["claude-opus-5-5"], sm.Rates(5.0, 22.0, 0.22, 8.8))
        self.assertEqual(parsed["claude-opus-9"], sm.Rates(6.0, 30.0, 0.6, 12.0))

    def test_a_tier_not_billed_implies_no_line(self) -> None:
        built = {
            "day": DAY,
            "models": {
                "claude-opus-9": {
                    "verdict": tu.UNRATED,
                    "rates": {"input": 6.0, "output": 30.0, "cache_read": 0.6},
                }
            },
        }
        (line,) = tu.paste_lines(built)
        self.assertIn("no line to paste, cache_write_1h not billed", line)

    def test_the_verdicts(self) -> None:
        self.assertEqual(tu.verdict_of({"priced": None}), tu.UNRATED)
        self.assertEqual(tu.verdict_of({"priced": 1, "matches": None}), tu.UNJUDGED)
        self.assertEqual(tu.verdict_of({"priced": 1, "matches": True}), tu.REPRODUCED)
        self.assertEqual(tu.verdict_of({"priced": 1, "matches": False}), tu.MISSED)


class StandingTest(unittest.TestCase):
    def test_each_standing(self) -> None:
        rows = [
            row("2026-12-01", 0, claude_opus_5_5=tu.REPRODUCED),
            row("2026-12-02", 0, claude_opus_5_5=tu.UNJUDGED, claude_haiku_5_5="x"),
            row("2026-12-03", 0, claude_haiku_5_5=tu.MISSED),
        ]
        self.assertEqual(tu.standing(rows, "claude-opus-5-5"), "reproduced 2026-12-01")
        self.assertEqual(tu.standing(rows, "claude-haiku-5-5"), "missed on 2026-12-03")
        self.assertEqual(
            tu.standing(rows[:2], "claude-haiku-5-5"),
            "billed on 2026-12-02, never reproduced",
        )
        self.assertEqual(tu.standing(rows, "claude-fable-5-2"), tu.UNCHECKED)
        self.assertEqual(tu.standing(None, "claude-opus-5-5"), tu.UNCHECKED)

    def test_a_later_unjudged_day_does_not_hide_a_miss(self) -> None:
        rows = [
            row("2026-12-01", 0, claude_opus_5_5=tu.REPRODUCED),
            row("2026-12-02", 0, claude_opus_5_5=tu.MISSED),
            row("2026-12-03", 0, claude_opus_5_5=tu.UNJUDGED),
        ]
        self.assertEqual(tu.standing(rows, "claude-opus-5-5"), "missed on 2026-12-02")


class DamagedRecordTest(unittest.TestCase):
    def test_bad_bytes_and_bad_rows_read_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "true-up.jsonl"
            path.write_bytes(b"\xff\xfe not utf-8\n")
            self.assertIsNone(tu.read(path))
            path.write_text(
                '{"day": "?"}\n[1]\n"x"\n{"day": "2026-12-04", "models": [1]}\n'
                '{"day": "2026-12-05", "drift": 0.1}\n'
            )
            rows = tu.read(path)
            self.assertEqual([r["day"] for r in rows], [DAY])
            tu.drift_summary(rows)


class DriftSummaryTest(unittest.TestCase):
    def test_the_window_names_missing_days_and_a_held_flag(self) -> None:
        rows = [
            row("2026-11-20", 0.5),  # outside the window
            row("2026-11-29", -0.03),
            row("2026-12-01", 0.05),
            row("2026-12-04", 0.17, flagged=True),
            row(DAY, 0.2, flagged=True),
        ]
        text, held = tu.drift_summary(rows)
        self.assertTrue(held)
        self.assertEqual(
            text,
            "drift, 11-29 to 12-05: -3.0% to +20.0% over 4 day(s); "
            "missing 11-30, 12-02, 12-03; flagged 2 consecutive days",
        )

    def test_a_stalled_record_names_its_gap(self) -> None:
        text, _ = tu.drift_summary([row("2026-12-01", 0.01)], through=DAY)
        self.assertIn("11-29 to 12-05", text)
        self.assertIn("missing 11-29, 11-30, 12-02, 12-03, 12-04, 12-05", text)

    def test_one_flagged_day_is_not_a_held_flag(self) -> None:
        text, held = tu.drift_summary([row("2026-12-04", 0), row(DAY, 0.2, True)])
        self.assertFalse(held)
        self.assertNotIn("consecutive", text)

    def test_no_record(self) -> None:
        self.assertEqual(
            tu.drift_summary(None),
            ("drift over the last settled days: no record", False),
        )


class DigestHeaderTest(unittest.TestCase):
    def calibration(self) -> dict:
        return {"day": DAY, "reconcile": RECONCILE, "rates": rates_report()}

    def test_the_record_lines(self) -> None:
        record = [
            row("2026-12-04", 0.01, claude_opus_5_5=tu.REPRODUCED),
            row(DAY, -0.02, claude_opus_5_5=tu.MISSED),
        ]
        flags: list[str] = []
        with rates_fixture.rates("claude-opus-5-5 4.40 22.00 0.22 8.80"):
            lines = sd.calibration_lines(self.calibration(), flags, record)
        self.assertIn(
            "- drift, 11-29 to 12-05: -2.0% to +1.0% over 2 day(s); "
            "missing 11-29, 11-30, 12-01, 12-02, 12-03",
            lines,
        )
        self.assertIn("- rate standing: `claude-opus-5-5` missed on 2026-12-05", lines)
        pastes = [ln for ln in lines if "paste `" in ln]
        self.assertEqual(len(pastes), 2)
        self.assertIn("claude-opus-9 (no configured rate)", pastes[1])

    def test_an_absent_record_reads_no_record(self) -> None:
        flags: list[str] = []
        lines = sd.calibration_lines({"error": "aws down"}, flags, None)
        self.assertEqual(
            lines,
            [
                "**Rate calibration**: no reading — aws down.",
                "- drift over the last settled days: no record",
            ],
        )
        self.assertEqual(flags, [])

    def test_unread_adds_no_record_line(self) -> None:
        lines = sd.calibration_lines({"error": "aws down"}, [])
        self.assertEqual(lines, ["**Rate calibration**: no reading — aws down."])


class CloseBlockTest(unittest.TestCase):
    def test_the_standing_rides_the_first_row(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tu.upsert(tu.record_path(base), row(DAY, 0, claude_opus_5_5=tu.REPRODUCED))
            report = {
                "priced_models": ["claude-opus-5-5", "claude-haiku-5-5"],
                "cwd": f"{tmp}/.claude/worktrees/2773",
            }
            self.assertEqual(
                sm.rate_standing(report),
                "claude-opus-5-5 reproduced 2026-12-05, claude-haiku-5-5 unchecked",
            )
            # A base-repo session reads its own checkout's record.
            report["cwd"] = tmp
            self.assertIn("reproduced", sm.rate_standing(report))
        self.assertIsNone(sm.rate_standing({"priced_models": [], "cwd": "/x"}))


if __name__ == "__main__":
    unittest.main()
