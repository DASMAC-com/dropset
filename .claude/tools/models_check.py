"""Compare the dev config's model ids with what the Bedrock account can call.

``models_check.py check [--json]`` lists the account's Anthropic inference
profiles and, per role tier in ``[models]`` (advisor, executor, helper,
background), reports:

* ``failures``: a configured id no listed profile matches (a first-party
  ``claude-<family>-<version>`` id is read as its ``us.anthropic.`` profile);
* ``proposals``: a newer version in the same family, as one
  ``dev_config.py set models.<tier> <value>`` per tier, the window suffix kept;
* ``global``: a tier on a geography profile whose newer-or-current model also
  has a ``global.`` profile. AWS documents the global profile as about 10%
  cheaper ("Choosing between Geographic and Global cross-Region inference"),
  but the id is then Bedrock-form and no longer portable to the subscription,
  so it is its own proposal, never folded into a version bump;
* ``not_enabled``: a proposal whose model the account is not authorized for, or
  holds no agreement for. ``models_check.py enable MODEL_ID`` accepts that
  model's agreement offer under the admin login the operator holds in the
  terminal.

Nothing is written here: a proposal is applied only by a ticked
``dev_config.py set``. Standard library only; tests in
``tests/test_models_check.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Callable, Sequence

import dev_config as dc

TIERS = ("advisor", "executor", "helper", "background")
Runner = Callable[[Sequence[str]], str]

# claude-opus-5-6, claude-sonnet-4-5-20250929-v1:0, claude-3-5-sonnet-20241022-v2:0
_NEW = re.compile(r"claude-(?P<family>[a-z]+)-(?P<ver>\d+(?:-\d{1,2})?)(?![\d])")
_OLD = re.compile(r"claude-(?P<ver>\d+(?:-\d{1,2})?)-(?P<family>[a-z]+)")
_WINDOW = re.compile(r"\[[^\]]*\]$")


def split_window(model_id: str) -> tuple[str, str]:
    """``(id, suffix)``: the ``[1m]`` window suffix apart from the id."""
    m = _WINDOW.search(model_id)
    return (model_id[: m.start()], m.group(0)) if m else (model_id, "")


def parse(model_id: str) -> tuple[str, tuple[int, ...]] | None:
    """``(family, version)`` of a Claude id, or ``None`` for anything else."""
    base = re.sub(r"-\d{8}.*$|-v\d+:\d+$", "", split_window(model_id)[0])
    m = _NEW.search(base) or _OLD.search(base)
    if not m:
        return None
    return m["family"], tuple(int(p) for p in m["ver"].split("-"))


def prefix(model_id: str) -> str:
    """The profile geography: ``us``, ``eu``, ``global`` ... A first-party id
    (no ``.anthropic.``) is the ``us`` profile, as the launcher maps it."""
    head = split_window(model_id)[0].partition(".anthropic.")
    return head[0] if head[1] else "us"


def aws_run(argv: Sequence[str]) -> str:
    env = {k: v for k, v in os.environ.items() if k != "AWS_BEARER_TOKEN_BEDROCK"}
    done = subprocess.run(
        list(argv), capture_output=True, text=True, timeout=60, env=env, check=False
    )
    if done.returncode:
        lines = done.stderr.strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "aws failed")
    return done.stdout


def _aws(run: Runner, *args: str) -> dict:
    argv = ["aws", "bedrock", *args, "--output", "json"]
    profile, region = _settings()
    # A login the operator exported for this shell (an admin one, should the
    # shell's own lack a permission) wins over the config's profile.
    if profile and not os.environ.get("AWS_PROFILE"):
        argv += ["--profile", profile]
    if region:
        argv += ["--region", region]
    return json.loads(run(argv))


def _settings() -> tuple[str | None, str | None]:
    # The pinned `bedrock.region` is the launcher's alone to read, so the
    # region is the shell's (`AWS_REGION`) or else the profile's own.
    region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
    return dc.DevConfig().get("aws.profile"), region


def list_profiles(run: Runner) -> list[str]:
    """Every Anthropic system-defined inference profile id the region lists."""
    data = _aws(run, "list-inference-profiles", "--type-equals", "SYSTEM_DEFINED")
    ids = (p["inferenceProfileId"] for p in data.get("inferenceProfileSummaries", []))
    return sorted(i for i in ids if ".anthropic." in i)


def newest(profiles: list[str], family: str, geo: str) -> str | None:
    """The highest-version profile id of ``family`` in ``geo``, else ``None``."""
    best = None
    for pid in profiles:
        parsed = parse(pid)
        if prefix(pid) == geo and parsed and parsed[0] == family:
            if best is None or parsed[1] > best[0]:
                best = (parsed[1], pid)
    return best[1] if best else None


def authorized(run: Runner, profile_id: str) -> bool:
    """Whether the account is authorized to call the profile's model and holds
    its agreement: the other two fields read as available without one."""
    model = re.sub(r"^[a-z]+\.(?=anthropic\.)", "", profile_id)
    data = _aws(run, "get-foundation-model-availability", "--model-id", model)
    return (
        data.get("authorizationStatus") == "AUTHORIZED"
        and data.get("entitlementAvailability") == "AVAILABLE"
        and data.get("agreementAvailability", {}).get("status") == "AVAILABLE"
    )


def check(configured: dict[str, str], run: Runner = aws_run) -> dict:
    profiles = list_profiles(run)
    failures, proposals, glob, not_enabled = [], [], [], []
    for tier in TIERS:
        cur = configured.get(tier)
        parsed = parse(cur) if cur else None
        if not cur or not parsed:
            continue  # an alias or an unset tier: Claude Code's to resolve
        geo, suffix = prefix(cur), split_window(cur)[1]
        # Match on geography, family and version: a profile id's date and
        # `-v1:0` tail are not part of a configured first-party id.
        if not any(prefix(p) == geo and parse(p) == parsed for p in profiles):
            failures.append({"tier": tier, "id": cur})
            continue
        top = newest(profiles, parsed[0], geo)
        target = cur
        if top and parse(top)[1] > parsed[1]:
            # Keep the configured spelling: first-party stays first-party.
            if ".anthropic." in split_window(cur)[0]:
                target = top + suffix
            else:  # first-party: no geography, date or `-v1:0` tail
                bare = top[len("us.anthropic.") :]
                target = re.sub(r"-\d{8}.*$|-v\d+:\d+$", "", bare) + suffix
            row = {"tier": tier, "from": cur, "to": target}
            proposals.append(row)
            try:
                callable_now = authorized(run, top)
            except (RuntimeError, ValueError):
                callable_now = False  # unknown reads as not enabled: offer the step
            if not callable_now:
                not_enabled.append({**row, "model": top})
        # Only a tier with no version bump pending: a global move beside a bump
        # would write the bump unchecked and skip its enable step. The day
        # after the bump is applied, the move is offered.
        if geo != "global" and target == cur:
            g = newest(profiles, parsed[0], "global")
            if g and parse(g)[1] == parsed[1]:
                glob.append({"tier": tier, "from": cur, "to": g + suffix})
    return {
        "failures": failures,
        "proposals": proposals,
        "global": glob,
        "not_enabled": not_enabled,
    }


def enable(model_id: str, run: Runner = aws_run) -> list[str]:
    """Accept the model's agreement offer; the lines it prints. The agreement
    calls take the foundation-model id, so a profile id loses its geography."""
    model_id = re.sub(r"^[a-z]+\.(?=anthropic\.)", "", model_id)
    if model_id.startswith("claude-"):
        model_id = f"anthropic.{model_id}"
    # A live account returns an offer even for a callable model, so the offer
    # list cannot say "already enabled": the availability read does.
    try:
        callable_now = authorized(run, model_id)
    except (RuntimeError, ValueError):
        callable_now = False  # unknown reads as not enabled, as in `check`
    if callable_now:
        return [f"{model_id} is already enabled; nothing accepted"]
    offers = _aws(
        run, "list-foundation-model-agreement-offers", "--model-id", model_id
    ).get("offers", [])
    if not offers:
        return [f"no agreement offer for {model_id}: already enabled or unavailable"]
    _aws(
        run,
        "create-foundation-model-agreement",
        "--model-id",
        model_id,
        "--offer-token",
        offers[0]["offerToken"],
    )
    return [f"accepted the agreement for {model_id}; re-run the check"]


def line(report: dict) -> str:
    n = [len(report[k]) for k in ("failures", "proposals", "global", "not_enabled")]
    return "{} unreachable, {} newer, {} cheaper profile, {} not enabled".format(*n)


def configured_ids() -> dict[str, str]:
    cfg = dc.DevConfig()
    return {t: v for t in TIERS if (v := cfg.get(f"models.{t}"))}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    chk = sub.add_parser("check")
    chk.add_argument("--json", action="store_true")
    en = sub.add_parser("enable")
    en.add_argument("model_id")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "enable":
            print("\n".join(enable(args.model_id)))
            return 0
        report = check(configured_ids())
    except (
        RuntimeError,
        json.JSONDecodeError,
        KeyError,
        TypeError,
        OSError,
        subprocess.SubprocessError,
    ) as e:
        print(f"models-check: {e}", file=sys.stderr)
        return 2
    report["line"] = line(report)
    print(json.dumps(report) if args.json else report["line"])
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
