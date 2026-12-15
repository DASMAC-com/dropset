#!/usr/bin/env python3
"""Unit tests for secrets_probe.py.

The properties carried hardest: an unset, rejected or unreachable credential
exits 1 so the launcher refuses, and no output line ever carries the value.

Nothing here touches the network; the opener is replaced.
"""

from __future__ import annotations

import io
import json
import os
import sys
import unittest
import urllib.error
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import secrets_probe as sp  # noqa: E402

SECRET_L = "lin_api_hunter2"
SECRET_G = "ghp_hunter2"
ENV = {"DROPSET_LINEAR_API_KEY": SECRET_L, "DROPSET_GITHUB_MCP_PAT": SECRET_G}
SECRET_B = "bedrock_hunter2"
BEDROCK_ENV = {"AWS_BEARER_TOKEN_BEDROCK": SECRET_B, "AWS_REGION": "us-west-2"}
BEDROCK_URL = sp.BEDROCK_ENDPOINT.format(region="us-west-2")


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _ok(request, timeout):
    if "linear" in request.full_url:
        return _Response(json.dumps({"data": {"viewer": {"id": "u-1"}}}).encode())
    return _Response(json.dumps({"login": "someone"}).encode())


def _http(code, body=b""):
    def opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO(body))

    return opener


def _run(argv, env, opener):
    out = io.StringIO()
    with mock.patch.object(sp._OPENER, "open", side_effect=opener):
        with redirect_stdout(out):
            rc = sp.run(argv, env)
    return rc, out.getvalue()


class SecretsProbeTest(unittest.TestCase):
    def test_both_pass(self) -> None:
        rc, out = _run([], ENV, _ok)
        self.assertEqual(rc, 0)
        self.assertEqual(out.splitlines(), ["linear: pass", "github: pass"])

    def test_an_unset_secret_fails_naming_the_variable(self) -> None:
        rc, out = _run([], {"DROPSET_GITHUB_MCP_PAT": SECRET_G}, _ok)
        self.assertEqual(rc, 1)
        self.assertIn("linear: FAIL — DROPSET_LINEAR_API_KEY unset", out)
        self.assertIn("github: pass", out)

    def test_a_rejected_token_fails_and_never_prints_the_value(self) -> None:
        rc, out = _run(["github"], ENV, _http(401))
        self.assertEqual(rc, 1)
        self.assertEqual(out.strip(), "github: FAIL — rejected (HTTP 401)")
        self.assertNotIn("hunter2", out)

    def test_a_graphql_auth_error_inside_a_200_is_a_failure(self) -> None:
        def opener(request, timeout):
            return _Response(json.dumps({"errors": [{"message": "auth"}]}).encode())

        rc, out = _run(["linear"], ENV, opener)
        self.assertEqual(rc, 1)
        self.assertIn("rejected (no identity)", out)

    def test_an_unreachable_endpoint_fails(self) -> None:
        def opener(request, timeout):
            raise urllib.error.URLError(TimeoutError())

        rc, out = _run(["linear"], ENV, opener)
        self.assertEqual(rc, 1)
        self.assertIn("unreachable (TimeoutError)", out)

    def test_each_service_sends_its_own_auth_shape(self) -> None:
        seen = {}

        def opener(request, timeout):
            seen[request.full_url] = request.get_header("Authorization")
            return _ok(request, timeout)

        _run([], ENV, opener)
        self.assertEqual(seen[sp.linear_api.ENDPOINT], SECRET_L)
        self.assertEqual(seen[sp.GITHUB_ENDPOINT], f"Bearer {SECRET_G}")

    def test_a_non_printable_value_is_refused_before_sending(self) -> None:
        opener = mock.Mock()
        rc, out = _run(["linear"], {"DROPSET_LINEAR_API_KEY": "a\nb"}, opener)
        self.assertEqual(rc, 1)
        self.assertIn("not printable ASCII", out)
        opener.assert_not_called()

    def test_a_linear_400_is_a_rejection_but_a_github_5xx_is_not(self) -> None:
        _, out = _run(["linear"], ENV, _http(400))
        self.assertIn("linear: FAIL — rejected (HTTP 400)", out)
        _, out = _run(["github"], ENV, _http(503))
        self.assertEqual(out.strip(), "github: FAIL — HTTP 503")

    def test_an_http_client_error_is_one_line_not_a_traceback(self) -> None:
        def opener(request, timeout):
            raise sp.http.client.IncompleteRead(b"")

        rc, out = _run(["github"], ENV, opener)
        self.assertEqual(rc, 1)
        self.assertEqual(out.strip(), "github: FAIL — unreachable (IncompleteRead)")

    def test_bedrock_is_probed_only_when_named(self) -> None:
        opener = mock.Mock(side_effect=_ok)
        rc, out = _run([], {**ENV, **BEDROCK_ENV}, opener)
        self.assertEqual(rc, 0)
        self.assertNotIn("bedrock", out)
        self.assertNotIn(BEDROCK_URL, [c.args[0].full_url for c in opener.mock_calls])

    def test_a_working_bedrock_token_passes_with_its_auth_shape(self) -> None:
        seen = {}

        def opener(request, timeout):
            seen[request.full_url] = request.get_header("Authorization")
            return _Response(json.dumps({"inferenceProfileSummaries": []}).encode())

        rc, out = _run(["bedrock"], BEDROCK_ENV, opener)
        self.assertEqual(rc, 0)
        self.assertEqual(out.strip(), "bedrock: pass")
        self.assertEqual(seen, {BEDROCK_URL: f"Bearer {SECRET_B}"})

    def test_a_bedrock_authentication_403_is_a_rejection(self) -> None:
        # The measured shape of a bad key: 403 `AccessDeniedException`.
        body = (
            b'{"Message":"Authentication failed: Please make sure your API Key'
            b' is valid."}'
        )
        rc, out = _run(["bedrock"], BEDROCK_ENV, _http(403, body))
        self.assertEqual(rc, 1)
        self.assertEqual(out.strip(), "bedrock: FAIL — rejected (HTTP 403)")
        self.assertNotIn("hunter2", out)
        self.assertNotIn("Authentication", out)

    def test_a_bedrock_permission_denial_is_not_a_rejection(self) -> None:
        body = (
            b'{"Message":"User: arn:aws:iam::1:user/agent is not authorized to'
            b' perform: bedrock:ListInferenceProfiles"}'
        )
        _, out = _run(["bedrock"], BEDROCK_ENV, _http(403, body))
        self.assertEqual(out.strip(), "bedrock: FAIL — HTTP 403")

    def test_a_bedrock_401_or_an_unexpected_200_is_a_rejection(self) -> None:
        _, out = _run(["bedrock"], BEDROCK_ENV, _http(401))
        self.assertEqual(out.strip(), "bedrock: FAIL — rejected (HTTP 401)")

        def opener(request, timeout):
            return _Response(json.dumps({"Message": "?"}).encode())

        _, out = _run(["bedrock"], BEDROCK_ENV, opener)
        self.assertEqual(out.strip(), "bedrock: FAIL — rejected (no identity)")

    def test_a_bedrock_probe_needs_a_valid_region_before_sending(self) -> None:
        opener = mock.Mock()
        _, out = _run(["bedrock"], {"AWS_BEARER_TOKEN_BEDROCK": SECRET_B}, opener)
        self.assertIn("bedrock: FAIL — AWS_REGION unset", out)
        bad = {**BEDROCK_ENV, "AWS_REGION": "evil.example.com/x"}
        _, out = _run(["bedrock"], bad, opener)
        self.assertIn("AWS_REGION is not a region", out)
        opener.assert_not_called()

    def test_an_unknown_service_is_a_usage_error(self) -> None:
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(sp.run(["aws"], ENV), 2)


if __name__ == "__main__":
    unittest.main()
