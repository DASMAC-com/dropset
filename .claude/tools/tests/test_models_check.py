#!/usr/bin/env python3
"""Unit tests for ``models_check.py`` (stdlib ``unittest``; no pytest).

A fake runner answers the three Bedrock reads from a table, so nothing
touches AWS or the operator's dev config.
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

import models_check as mc
import upkeep

PROFILES = [
    "us.anthropic.claude-opus-5-5",
    "us.anthropic.claude-opus-5-6",
    "global.anthropic.claude-opus-5-6",
    "us.anthropic.claude-sonnet-5-5",
    "global.anthropic.claude-sonnet-5-5",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
]


def runner(authorized: bool = True, offers: bool = True):
    def run(argv):
        verb = argv[2]
        if verb == "list-inference-profiles":
            return json.dumps(
                {
                    "inferenceProfileSummaries": [
                        {"inferenceProfileId": p} for p in PROFILES
                    ]
                }
            )
        if verb == "get-foundation-model-availability":
            return json.dumps(
                {
                    "authorizationStatus": "AUTHORIZED"
                    if authorized
                    else "NOT_AUTHORIZED",
                    "entitlementAvailability": "AVAILABLE",
                }
            )
        if verb == "list-foundation-model-agreement-offers":
            return json.dumps({"offers": [{"offerToken": "tok"}] if offers else []})
        return "{}"

    return run


class ParseTests(unittest.TestCase):
    def test_parse_both_namings(self):
        self.assertEqual(mc.parse("claude-opus-5-6[1m]"), ("opus", (5, 6)))
        self.assertEqual(
            mc.parse("us.anthropic.claude-sonnet-4-5-20250929-v1:0"), ("sonnet", (4, 5))
        )
        self.assertEqual(
            mc.parse("claude-3-5-sonnet-20241022-v2:0"), ("sonnet", (3, 5))
        )
        self.assertIsNone(mc.parse("opus"))

    def test_prefix(self):
        self.assertEqual(mc.prefix("claude-opus-5-5[1m]"), "us")
        self.assertEqual(mc.prefix("global.anthropic.claude-opus-5-5"), "global")
        self.assertEqual(mc.prefix("eu.anthropic.claude-opus-5-5"), "eu")


class CheckTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mc, "_settings", return_value=(None, "us-west-2"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_newer_version_keeps_first_party_spelling_and_window(self):
        out = mc.check({"executor": "claude-opus-5-5[1m]"}, runner())
        self.assertEqual(
            out["proposals"],
            [
                {
                    "tier": "executor",
                    "from": "claude-opus-5-5[1m]",
                    "to": "claude-opus-5-6[1m]",
                }
            ],
        )
        self.assertEqual(out["not_enabled"], [])
        self.assertEqual(out["global"][0]["to"], "global.anthropic.claude-opus-5-6[1m]")

    def test_not_authorized_is_reported(self):
        out = mc.check({"executor": "claude-opus-5-5"}, runner(authorized=False))
        self.assertEqual(out["not_enabled"][0]["model"], "us.anthropic.claude-opus-5-6")

    def test_unlisted_id_fails(self):
        out = mc.check({"helper": "claude-sonnet-9-9"}, runner())
        self.assertEqual(
            out["failures"], [{"tier": "helper", "id": "claude-sonnet-9-9"}]
        )
        self.assertEqual(out["proposals"], [])

    def test_current_and_alias_propose_nothing_newer(self):
        out = mc.check({"executor": "claude-opus-5-6", "advisor": "fable"}, runner())
        self.assertEqual(out["proposals"], [])
        self.assertEqual(out["failures"], [])

    def test_global_tier_gets_no_global_proposal(self):
        out = mc.check({"executor": "global.anthropic.claude-opus-5-6"}, runner())
        self.assertEqual(out["global"], [])


class EnableTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mc, "_settings", return_value=("admin", "us-west-2"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_accepts_the_offer(self):
        self.assertIn("accepted", mc.enable("anthropic.claude-opus-5-6", runner())[0])

    def test_no_offer_is_said(self):
        self.assertIn("no agreement offer", mc.enable("m", runner(offers=False))[0])


class UpkeepItemTests(unittest.TestCase):
    def test_items_write_only_through_set_and_enable(self):
        row = {
            "failures": [{"tier": "helper", "id": "claude-sonnet-9-9"}],
            "proposals": [{"tier": "executor", "from": "a", "to": "b[1m]"}],
            "not_enabled": [{"tier": "executor", "model": "us.anthropic.b"}],
            "cheaper": [{"tier": "advisor", "from": "c", "to": "global.d"}],
        }
        items = upkeep._models(row)
        self.assertEqual([i["kind"] for i in items], ["operator", "fix", "fix", "fix"])
        self.assertEqual(items[1]["command"][-2:], ["enable", "us.anthropic.b"])
        self.assertEqual(
            items[2]["command"][-3:], ["set", "models.executor", '"b[1m]"']
        )


if __name__ == "__main__":
    unittest.main()
