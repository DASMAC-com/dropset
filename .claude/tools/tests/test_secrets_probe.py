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
ENV = {"LINEAR_API_KEY": SECRET_L, "GITHUB_MCP_PAT": SECRET_G}


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _ok(request, timeout):
    if "linear" in request.full_url:
        return _Response(json.dumps({"data": {"viewer": {"id": "u-1"}}}).encode())
    return _Response(json.dumps({"login": "someone"}).encode())


def _http(code):
    def opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO())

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
        rc, out = _run([], {"GITHUB_MCP_PAT": SECRET_G}, _ok)
        self.assertEqual(rc, 1)
        self.assertIn("linear: FAIL — LINEAR_API_KEY unset", out)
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
        rc, out = _run(["linear"], {"LINEAR_API_KEY": "a\nb"}, opener)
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

    def test_an_unknown_service_is_a_usage_error(self) -> None:
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(sp.run(["aws"], ENV), 2)


if __name__ == "__main__":
    unittest.main()
