#!/usr/bin/env python3
"""Verify that the session secrets WORK, not merely that they are set.

A session launch reads ``LINEAR_API_KEY`` and ``GITHUB_MCP_PAT`` from
1Password, and both MCP servers take them from the launch environment. A read
that returns nothing (an approval prompt nobody was at the machine to answer)
or a value that no longer authenticates (a token rotated since the tab read
it) used to start a keyless session whose first symptom was a 401 mid-task.
The launcher's secrets gate (``_ds_secrets_gate`` in ``.claude/shell/init.zsh``)
runs this before every launch and refuses on a non-zero exit.

Each service gets **one cheap authenticated call**: Linear's GraphQL
``viewer { id }`` (the key sent bare, as that API takes it) and GitHub's
``GET /user`` (the PAT as ``Bearer``). The calls run concurrently.

Usage::

    secrets_probe.py [linear] [github]

With no service named, both are probed. One line per service,
``<service>: pass`` or ``<service>: FAIL — <reason>``, where the reason is
``<VAR> unset``, ``<VAR> is not printable ASCII``, ``rejected (HTTP <n>)`` or
``rejected (no identity)`` (the credential was refused — the one family the
launcher re-reads), another ``HTTP <n>``, or ``unreachable (<error class>)``. **No line ever carries a credential's value** — nor a response
body, which is server-controlled. Exits **0** when every probed service
passes, **1** when any fails, **2** on a usage error.

Stdlib only, and deliberately **not** a Cargo workspace member — see
``docs/conventions/skill-tooling.md``. Tests live in
``tests/test_secrets_probe.py``, run via ``make tools-tests``.
"""

from __future__ import annotations

import http.client
import json
import os
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import linear_api

#: A launch waits on this, so it is short; a hung endpoint fails the probe.
TIMEOUT = 10

GITHUB_ENDPOINT = "https://api.github.com/user"

#: service -> the variable its credential is read from.
SERVICES = {"linear": "LINEAR_API_KEY", "github": "GITHUB_MCP_PAT"}

_VIEWER = "query Probe { viewer { id } }"

#: The statuses that mean "this credential was refused", which the launcher
#: answers with a re-read; any other status or a transport error says nothing
#: about the value. Linear answers a bad key with a 400 or a 401 (or a 200
#: carrying `errors`, caught as `no identity`); GitHub with a 401.
_REJECTED = {"linear": (400, 401, 403), "github": (401,)}

EXIT_FAIL = 1
EXIT_USAGE = 2

# The no-redirect opener: a redirect must never re-send a credential to a new
# host, and here it surfaces as an HTTP 3xx failure.
_OPENER = linear_api.build_opener()


def _request(service: str, value: str) -> urllib.request.Request:
    if service == "linear":
        return urllib.request.Request(
            linear_api.ENDPOINT,
            data=json.dumps({"query": _VIEWER}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": value},
            method="POST",
        )
    return urllib.request.Request(
        GITHUB_ENDPOINT,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {value}",
            "User-Agent": "dropset-secrets-probe",
        },
        method="GET",
    )


def _authenticated(service: str, body: bytes) -> bool:
    """Whether a 2xx body is a real authenticated answer."""
    try:
        parsed = json.loads(body.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return False
    if not isinstance(parsed, dict):
        return False
    if service == "linear":
        # GraphQL reports an auth failure as `errors` inside a 200.
        viewer = (parsed.get("data") or {}).get("viewer") or {}
        return isinstance(viewer, dict) and bool(viewer.get("id"))
    return bool(parsed.get("login"))


def probe(service: str, env: dict[str, str] | None = None) -> str:
    """``pass``, or the reason the service failed — never the value."""
    var = SERVICES[service]
    value = (os.environ if env is None else env).get(var, "").strip()
    if not value:
        return f"{var} unset"
    # The leak guard `linear_api.env_var` documents: a non-printable value
    # makes `http.client` raise an error QUOTING the header.
    if not (value.isascii() and value.isprintable()):
        return f"{var} is not printable ASCII"
    try:
        with _OPENER.open(_request(service, value), timeout=TIMEOUT) as response:
            body = response.read()
        authenticated = _authenticated(service, body)
    except urllib.error.HTTPError as exc:
        if exc.code in _REJECTED[service]:
            return f"rejected (HTTP {exc.code})"
        return f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        return f"unreachable ({type(exc.reason).__name__})"
    # `http.client.HTTPException` (a bad status line, a short read) is neither
    # an OSError nor a URLError; `RecursionError` is a pathologically nested
    # body. Each would otherwise escape as a traceback, not one line.
    except (OSError, ValueError, http.client.HTTPException, RecursionError) as exc:
        return f"unreachable ({type(exc).__name__})"
    return "pass" if authenticated else "rejected (no identity)"


def run(argv: list[str], env: dict[str, str] | None = None) -> int:
    services = argv or list(SERVICES)
    unknown = [s for s in services if s not in SERVICES]
    if unknown:
        print(
            f"secrets_probe: unknown service {unknown[0]!r} "
            f"(expected {' / '.join(SERVICES)})",
            file=sys.stderr,
        )
        return EXIT_USAGE
    with ThreadPoolExecutor(max_workers=len(services)) as pool:
        results = list(pool.map(lambda s: probe(s, env), services))
    failed = False
    for service, result in zip(services, results):
        if result == "pass":
            print(f"{service}: pass")
        else:
            failed = True
            print(f"{service}: FAIL — {result}")
    return EXIT_FAIL if failed else 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
