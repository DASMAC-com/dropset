#!/usr/bin/env python3
"""Unit tests for ``models_check.py`` (stdlib ``unittest``; no pytest).

A fake runner answers the three Bedrock reads from a table, so nothing
touches AWS or the operator's dev config.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import models_check as mc
import startup

PROFILES = [
    "us.anthropic.claude-opus-5-5",
    "us.anthropic.claude-opus-5-6",
    "global.anthropic.claude-opus-5-6",
    "us.anthropic.claude-sonnet-5-5",
    "global.anthropic.claude-sonnet-5-5",
    "us.anthropic.claude-sonnet-4-5-20250929-v1:0",
]


# No test may call Bedrock: with no key the real probe gives no verdict, so the
# availability read stands in.
_NO_BEDROCK_KEY = mock.patch.dict(mc.os.environ, {"AWS_BEARER_TOKEN_BEDROCK": ""})


def setUpModule():
    _NO_BEDROCK_KEY.start()


def tearDownModule():
    _NO_BEDROCK_KEY.stop()


def probe(state: str = "callable", **by_profile):
    """A fake Converse probe: ``state`` for every profile not named."""

    def call(profile):
        return by_profile.get(profile, state), ""

    return call


NO_KEY = probe("unknown")


def runner(authorized: bool = True, offers: bool = True, agreement="AVAILABLE"):
    """A fake ``aws``; the availability reply has the shape a live read showed."""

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
                    "agreementAvailability": {"status": agreement},
                    "authorizationStatus": "AUTHORIZED"
                    if authorized
                    else "NOT_AUTHORIZED",
                    "entitlementAvailability": "AVAILABLE",
                    "regionAvailability": "AVAILABLE",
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

    def test_missing_agreement_is_not_callable(self):
        run = runner(agreement="NOT_AVAILABLE")
        out = mc.check({"executor": "claude-opus-5-5"}, run, NO_KEY)
        self.assertEqual(out["uncallable"][0]["state"], "unsubscribed")
        self.assertEqual(out["not_enabled"][0]["state"], "unsubscribed")

    def test_a_refused_call_beats_a_good_availability_read(self):
        refused = probe(**{"us.anthropic.claude-opus-5-6": "unsubscribed"})
        out = mc.check({"executor": "claude-opus-5-6[1m]"}, runner(), refused)
        self.assertEqual(out["uncallable"][0]["model"], "us.anthropic.claude-opus-5-6")

    def test_a_refused_global_profile_is_not_offered(self):
        refused = probe(**{"global.anthropic.claude-opus-5-6": "refused"})
        out = mc.check({"executor": "claude-opus-5-6"}, runner(), refused)
        self.assertEqual(out["global"], [])

    def test_a_global_profile_needs_a_live_call(self):
        out = mc.check({"executor": "claude-opus-5-6"}, runner(), NO_KEY)
        self.assertEqual(out["global"], [])
        self.assertEqual(out["uncallable"], [])

    def test_nothing_readable_is_unproven(self):
        def run(argv):
            if argv[2] == "get-foundation-model-availability":
                raise RuntimeError("AccessDenied")
            return runner()(argv)

        out = mc.check({"executor": "claude-opus-5-6"}, run, NO_KEY)
        self.assertEqual(out["unproven"][0]["tier"], "executor")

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
        self.assertEqual(out["global"], [])  # not beside a pending bump

    def test_current_tier_gets_a_global_proposal(self):
        out = mc.check({"executor": "claude-opus-5-6[1m]"}, runner(), probe())
        self.assertEqual(
            out["global"],
            [
                {
                    "tier": "executor",
                    "from": "claude-opus-5-6[1m]",
                    "to": "global.anthropic.claude-opus-5-6[1m]",
                }
            ],
        )

    def test_dated_top_profile_gives_a_bare_first_party_target(self):
        profiles = [*PROFILES, "us.anthropic.claude-sonnet-5-7-20260101-v1:0"]

        def run(argv):
            if argv[2] == "list-inference-profiles":
                return json.dumps(
                    {
                        "inferenceProfileSummaries": [
                            {"inferenceProfileId": p} for p in profiles
                        ]
                    }
                )
            return runner()(argv)

        out = mc.check({"helper": "claude-sonnet-5-5"}, run)
        self.assertEqual(out["proposals"][0]["to"], "claude-sonnet-5-7")

    def test_not_authorized_is_reported(self):
        out = mc.check({"executor": "claude-opus-5-5"}, runner(authorized=False))
        self.assertEqual(out["not_enabled"][0]["model"], "us.anthropic.claude-opus-5-6")

    def test_no_agreement_is_reported(self):
        # Authorized and entitled, yet no agreement: not callable.
        run = runner(agreement="NOT_AVAILABLE")
        out = mc.check({"executor": "claude-opus-5-5"}, run)
        self.assertEqual(out["not_enabled"][0]["model"], "us.anthropic.claude-opus-5-6")

    def test_a_dated_newer_model_is_proven_as_the_session_calls_it(self):
        dated = "us.anthropic.claude-sonnet-5-7-20260101-v1:0"

        def run(argv):
            if argv[2] == "list-inference-profiles":
                rows = [{"inferenceProfileId": p} for p in [*PROFILES, dated]]
                return json.dumps({"inferenceProfileSummaries": rows})
            return runner()(argv)

        refused = probe(**{"us.anthropic.claude-sonnet-5-7": "refused"})
        out = mc.check({"helper": "claude-sonnet-5-5"}, run, refused)
        self.assertEqual(
            out["not_enabled"][0]["model"], "us.anthropic.claude-sonnet-5-7"
        )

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


class RobustnessTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mc, "_settings", return_value=(None, "us-west-2"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_list_uses_the_real_flag(self):
        seen = []

        def run(argv):
            seen.append(list(argv))
            return runner()(argv)

        mc.list_profiles(run)
        self.assertIn("--type-equals", seen[0])

    def test_dated_first_party_id_is_not_a_failure(self):
        out = mc.check({"helper": "claude-sonnet-4-5-20250929"}, runner())
        self.assertEqual(out["failures"], [])

    def test_availability_error_reads_as_not_enabled(self):
        def run(argv):
            if argv[2] == "get-foundation-model-availability":
                raise RuntimeError("AccessDenied")
            return runner()(argv)

        out = mc.check({"executor": "claude-opus-5-5"}, run)
        self.assertEqual(len(out["not_enabled"]), 1)

    def test_exported_login_wins_over_config_profile(self):
        with mock.patch.object(mc, "_settings", return_value=("cfg", "r")):
            seen = []
            with mock.patch.dict(mc.os.environ, {"AWS_PROFILE": "admin"}):
                mc._aws(lambda a: seen.append(list(a)) or "{}", "x")
            self.assertNotIn("--profile", seen[0])


class ProbeTests(unittest.TestCase):
    def probe_with(self, code, body):
        error = mc.urllib.error.HTTPError("u", code, "m", {}, io.BytesIO(body))
        env = {"AWS_BEARER_TOKEN_BEDROCK": "k"}
        with mock.patch.object(mc, "_settings", return_value=(None, "r")):
            with mock.patch.dict(mc.os.environ, env):
                with mock.patch.object(mc.urllib.request, "urlopen", side_effect=error):
                    return mc.bedrock_probe("us.anthropic.x")[0]

    def test_refusals_are_told_apart(self):
        self.assertEqual(
            self.probe_with(403, b"aws-marketplace:Subscribe"), "unsubscribed"
        )
        self.assertEqual(
            self.probe_with(403, b"is not authorized to perform: x"), "refused"
        )
        self.assertEqual(self.probe_with(403, b"Authentication failed"), "unknown")
        self.assertEqual(self.probe_with(429, b"slow down"), "unknown")
        self.assertEqual(self.probe_with(400, b"bad model"), "refused")

    def test_success_network_and_malformed_key(self):
        env = {"AWS_BEARER_TOKEN_BEDROCK": "k"}
        cases = [
            ({"return_value": mock.MagicMock()}, "callable"),
            ({"side_effect": OSError("down")}, "unknown"),
            ({"side_effect": ValueError("Bearer k")}, "unknown"),
        ]
        with mock.patch.object(mc, "_settings", return_value=(None, "r")):
            with mock.patch.dict(mc.os.environ, env):
                for behavior, state in cases:
                    with mock.patch.object(mc.urllib.request, "urlopen", **behavior):
                        got, detail = mc.bedrock_probe("us.anthropic.x")
                    self.assertEqual(got, state)
                    self.assertNotIn("Bearer k", detail)


class MainTests(unittest.TestCase):
    def test_enable_passes_the_login_and_accept_through(self):
        keys = {"AWS_ACCESS_KEY_ID": "a", "AWS_PROFILE": "old"}
        with mock.patch.dict(mc.os.environ, keys):
            with mock.patch.object(mc, "enable", return_value=["x"]) as enable:
                with mock.patch.object(mc.sys, "stdout", io.StringIO()):
                    mc.main(["enable", "m", "--accept", "--profile", "admin"])
            self.assertEqual(mc.os.environ["AWS_PROFILE"], "admin")
            self.assertNotIn("AWS_ACCESS_KEY_ID", mc.os.environ)
        enable.assert_called_once_with("m", accept=True, login="admin")

    def test_set_dispatches_and_an_uncallable_check_exits_one(self):
        with mock.patch.object(mc, "set_tier", return_value=1) as set_tier:
            self.assertEqual(mc.main(["set", "helper", "m"]), 1)
        set_tier.assert_called_once_with("helper", "m")
        report = dict.fromkeys(
            ("failures", "unproven", "proposals", "global", "not_enabled"), []
        )
        report["uncallable"] = [{}]
        with mock.patch.object(mc, "check", return_value=report):
            with mock.patch.object(mc, "configured_ids", return_value={}):
                with mock.patch.object(mc.sys, "stdout", io.StringIO()):
                    self.assertEqual(mc.main(["check"]), 1)


class SetTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mc, "_settings", return_value=(None, "us-west-2"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_write_tier_writes_the_config_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "dev.toml"
            path.write_text('[models]\nhelper = "old"\n')
            with mock.patch.object(mc.dc, "config_path", return_value=path):
                with mock.patch.object(mc.sys, "stdout", io.StringIO()):
                    code = mc.write_tier("helper", "claude-sonnet-5-6[1m]")
            self.assertEqual(code, 0)
            self.assertIn('"claude-sonnet-5-6[1m]"', path.read_text())

    def test_an_alias_is_written_without_proof(self):
        written = []
        mc.set_tier(
            "advisor",
            "fable",
            runner(),
            probe("refused"),
            lambda *a: written.append(a) or 0,
        )
        self.assertEqual(written, [("advisor", "fable")])

    def test_an_uncallable_model_is_not_written(self):
        written = []
        with mock.patch.object(mc.sys, "stderr", io.StringIO()) as err:
            code = mc.set_tier(
                "helper",
                "claude-sonnet-5-6[1m]",
                runner(agreement="NOT_AVAILABLE"),
                probe("unsubscribed"),
                lambda *a: written.append(a),
            )
        self.assertEqual((code, written), (1, []))
        self.assertIn("enable us.anthropic.claude-sonnet-5-6", err.getvalue())

    def test_a_callable_model_is_written(self):
        written = []
        mc.set_tier(
            "helper",
            "claude-sonnet-5-6[1m]",
            runner(),
            probe(),
            lambda *a: written.append(a) or 0,
        )
        self.assertEqual(written, [("helper", "claude-sonnet-5-6[1m]")])


class StepTests(unittest.TestCase):
    def ctx(self, auth=None):
        ctx = mock.Mock()
        ctx.data = {"auth": auth or {}}
        return ctx

    def test_aws_down_is_gated(self):
        ctx = self.ctx({"aws": "no login"})
        startup.step_models(ctx)
        self.assertTrue(ctx.record.call_args.kwargs["gated"])

    def test_findings_make_the_row_attention(self):
        data = {
            "line": "l",
            "failures": [],
            "uncallable": [],
            "unproven": [],
            "proposals": [{"tier": "t"}],
            "global": [],
            "not_enabled": [],
        }
        with mock.patch.object(startup, "_json_tool", return_value=data):
            ctx = self.ctx()
            startup.step_models(ctx)
        self.assertEqual(ctx.record.call_args.kwargs["kind"], startup.ATTENTION)
        self.assertEqual(ctx.record.call_args.kwargs["cheaper"], [])
        self.assertIn(("models", startup.step_models), startup.STEPS)


class EnableTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(mc, "_settings", return_value=("admin", "us-west-2"))
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_model_with_no_agreement_has_its_offer_accepted(self):
        run = runner(agreement="NOT_AVAILABLE")
        out = mc.enable("anthropic.claude-opus-5-6", run, accept=True)
        self.assertIn("accepted the agreement for", out[0])

    def test_accepts_the_offer_only_when_told(self):
        seen = []

        def run(argv):
            seen.append(argv[2])
            return runner(authorized=False)(argv)

        out = mc.enable("anthropic.claude-opus-5-6", run)
        self.assertIn("nothing accepted", out[0])
        self.assertNotIn("create-foundation-model-agreement", seen)
        out = mc.enable("anthropic.claude-opus-5-6", run, accept=True)
        self.assertIn("accepted the agreement for", out[0])
        self.assertIn("create-foundation-model-agreement", seen)

    def test_a_missing_agreement_is_not_already_enabled(self):
        out = mc.enable("claude-opus-5-6", runner(agreement="NOT_AVAILABLE"))
        self.assertIn("agreement offer", out[0])

    def test_an_authorized_model_accepts_nothing_even_with_an_offer(self):
        # Observed live: an already-callable model still lists an offer.
        seen = []

        def run(argv):
            seen.append(argv[2])
            return runner(offers=True)(argv)

        out = mc.enable("us.anthropic.claude-opus-5-6", run)
        self.assertIn("already enabled", out[0])
        self.assertNotIn("create-foundation-model-agreement", seen)

    def test_a_failed_availability_read_still_reaches_the_offer(self):
        def run(argv):
            if argv[2] == "get-foundation-model-availability":
                raise RuntimeError("not authorized")
            return runner(authorized=False)(argv)

        out = mc.enable("anthropic.claude-opus-5-6", run, accept=True)
        self.assertIn("accepted the agreement for", out[0])

    def test_bare_first_party_id_gets_the_provider_prefix(self):
        seen = []

        def run(argv):
            seen.append(" ".join(argv))
            return runner(authorized=False)(argv)

        mc.enable("claude-opus-5-6", run, accept=True)
        self.assertTrue(all("--model-id anthropic.claude-opus-5-6" in a for a in seen))

    def test_profile_id_is_stripped_to_the_model_id(self):
        seen = []

        def run(argv):
            seen.append(list(argv))
            return runner(authorized=False)(argv)

        mc.enable("us.anthropic.claude-opus-5-6", run, accept=True)
        self.assertTrue(all("anthropic.claude-opus-5-6" in a for a in seen))
        self.assertFalse(any("us.anthropic" in " ".join(a) for a in seen))

    def test_pending_and_refused_accept_nothing(self):
        out = mc.enable("claude-opus-5-6", runner(agreement="PENDING"), accept=True)
        self.assertIn("pending", out[0])
        out = mc.enable("claude-opus-5-6", runner(), probe("refused"), accept=True)
        self.assertIn("no agreement would help", out[0])

    def test_the_terms_and_the_follow_up_command_are_printed(self):
        offer = {
            "offerToken": "tok",
            "termDetails": {
                "usageBasedPricingTerm": {
                    "rateCard": [{"description": "Input", "price": "2"}]
                },
                "legalTerm": {"url": "https://license"},
                "supportTerm": {"refundPolicyDescription": "No refunds"},
            },
        }

        def run(argv):
            if argv[2] == "list-foundation-model-agreement-offers":
                return json.dumps({"offers": [offer]})
            return runner(authorized=False)(argv)

        out = "\n".join(mc.enable("claude-opus-5-6", run, login="admin"))
        for part in ("Input: 2", "https://license", "No refunds", "--profile admin"):
            self.assertIn(part, out)

    def test_no_offer_is_said(self):
        out = mc.enable("m", runner(authorized=False, offers=False))
        self.assertIn("no agreement offer", out[0])


class StartupItemTests(unittest.TestCase):
    def test_items_write_only_through_set_and_enable(self):
        row = {
            "failures": [{"tier": "helper", "id": "claude-sonnet-9-9"}],
            "proposals": [{"tier": "executor", "from": "a", "to": "b[1m]"}],
            "not_enabled": [{"tier": "executor", "model": "us.anthropic.b"}],
            "cheaper": [{"tier": "advisor", "from": "c", "to": "global.d"}],
        }
        items = startup._models(row)
        self.assertEqual([i["kind"] for i in items], ["operator", "fix", "fix"])
        self.assertEqual(items[1]["command"][-2:], ["enable", "us.anthropic.b"])
        # No update item for a tier whose model is not yet enabled.
        self.assertFalse(any("executor" in i["command"] for i in items[1:]))

    def test_an_enabled_tier_gets_its_update(self):
        row = {"proposals": [{"tier": "executor", "from": "a", "to": "b[1m]"}]}
        items = startup._models(row)
        self.assertEqual(items[0]["command"][-3:], ["set", "executor", "b[1m]"])

    def test_unsettled_and_pending_models_ask_for_a_re_run(self):
        row = {
            "unproven": [{"tier": "helper", "id": "a", "detail": "d"}],
            "uncallable": [{"tier": "advisor", "model": "m", "state": "pending"}],
            "proposals": [{"tier": "executor", "from": "a", "to": "b"}],
            "not_enabled": [{"tier": "executor", "model": "n", "state": "unknown"}],
        }
        items = startup._models(row)
        self.assertEqual([i["kind"] for i in items], ["operator"] * 3)

    def test_an_uncallable_tier_gets_the_walk_through(self):
        row = {
            "uncallable": [
                {"tier": "helper", "model": "us.anthropic.b", "state": "unsubscribed"},
                {"tier": "advisor", "model": "us.anthropic.c", "state": "refused"},
            ]
        }
        items = startup._models(row)
        self.assertEqual([i["kind"] for i in items], ["fix", "operator"])
        self.assertEqual(items[0]["command"][-2:], ["enable", "us.anthropic.b"])


if __name__ == "__main__":
    unittest.main()
