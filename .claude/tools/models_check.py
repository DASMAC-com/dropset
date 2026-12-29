"""Compare the dev config's model ids with what a session can call on Bedrock.

``models_check.py check [--json]`` lists the account's Anthropic inference
profiles and, per role tier in ``[models]`` (advisor, executor, helper,
background), reports:

* ``failures``: a configured id no listed profile matches (a first-party
  ``claude-<family>-<version>`` id is read as its ``us.anthropic.`` profile);
* ``uncallable``: a listed, configured id a session cannot call;
* ``unproven``: one no read could settle either way;
* ``proposals``: a newer version in the same family, the window suffix kept;
* ``global``: a tier on a geography profile whose current model also answers
  on its ``global.`` profile. AWS documents the global profile as about 10%
  cheaper ("Choosing between Geographic and Global cross-Region inference"),
  but the id is then Bedrock-form and no longer portable to the subscription,
  so it is its own proposal, never folded into a version bump;
* ``not_enabled``: a proposal whose model is not proven callable.

The proof is a one-token Converse call with the session's Bedrock key. Where
that gives no verdict (no key, a network or credential error), the
availability read stands in, and must show the agreement too.

``set TIER MODEL_ID`` writes ``models.<tier>`` only for a proven model.
``enable MODEL_ID`` prints the model's agreement offer (price, license) and
accepts nothing; ``--accept`` subscribes the whole account, after the
operator's yes, under the admin login (``--profile``). Standard library only;
tests in ``tests/test_models_check.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Callable, Sequence

import dev_config as dc
import dev_config_set

TIERS = ("advisor", "executor", "helper", "background")
Runner = Callable[[Sequence[str]], str]
# Profile id -> (state, detail); the states are ``prove``'s.
Probe = Callable[[str], "tuple[str, str]"]
PROVEN = ("callable", "subscribed")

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


def foundation_id(model_id: str) -> str:
    """The id the availability and agreement calls take: no geography or
    window, the provider named."""
    bare = re.sub(r"^[a-z]+\.(?=anthropic\.)", "", split_window(model_id)[0])
    return f"anthropic.{bare}" if bare.startswith("claude-") else bare


def profile_id(model_id: str) -> str:
    """The profile a session calls for this id, as the launcher maps it."""
    base = split_window(model_id)[0]
    if base.startswith(("claude-", "anthropic.")):
        return "us." + foundation_id(base)
    return base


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


def bedrock_probe(profile: str) -> tuple[str, str]:
    """One one-token Converse call with the session's own Bedrock key."""
    token = os.environ.get("AWS_BEARER_TOKEN_BEDROCK", "").strip()
    region = _settings()[1]
    if not token or not region:
        return "unknown", "no Bedrock key or region in this shell"
    body = {
        "messages": [{"role": "user", "content": [{"text": "ok"}]}],
        "inferenceConfig": {"maxTokens": 1},
    }
    request = urllib.request.Request(
        f"https://bedrock-runtime.{region}.amazonaws.com/model/{profile}/converse",
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30):
            return "callable", ""
    except urllib.error.HTTPError as e:
        text = e.read().decode(errors="replace")
        detail = f"HTTP {e.code}: {text[:200]}"
        if "marketplace" in text.lower():
            return "unsubscribed", detail
        # A policy refusal or a bad id. Any other 403 is the key's own trouble
        # (expired, say), which says nothing about the model.
        if e.code in (400, 404) or "is not authorized to perform" in text:
            return "refused", detail
        return "unknown", detail
    except OSError as e:
        return "unknown", str(e)
    except ValueError:
        # A malformed header value: the message would carry the key.
        return "unknown", "the Bedrock key or region is malformed"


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


def availability(run: Runner, profile: str) -> str:
    """``subscribed``, ``pending`` or ``unsubscribed``, by the control plane.
    Authorized and entitled both read as true without an agreement, and none of
    the three says what the session's policy allows."""
    data = _aws(
        run, "get-foundation-model-availability", "--model-id", foundation_id(profile)
    )
    agreement = (data.get("agreementAvailability") or {}).get("status")
    if agreement == "PENDING":
        return "pending"
    good = (
        agreement == "AVAILABLE"
        and data.get("authorizationStatus") == "AUTHORIZED"
        and data.get("entitlementAvailability") == "AVAILABLE"
    )
    return "subscribed" if good else "unsubscribed"


def prove(run: Runner, probe: Probe, profile: str) -> tuple[str, str]:
    """``(state, detail)``: ``callable`` (a call answered), ``subscribed`` (no
    verdict from a call, but the agreement is in place), ``pending``,
    ``unsubscribed``, ``refused`` or ``unknown``."""
    state, detail = probe(profile)
    if state in ("callable", "refused"):
        return state, detail
    # A subscription says nothing about a global id the policy may refuse.
    if state == "unknown" and prefix(profile) == "global":
        return state, detail
    try:
        read = availability(run, profile)
    except (RuntimeError, ValueError):
        return state, detail
    if state == "unsubscribed":
        return ("pending" if read == "pending" else state), detail
    return read, detail


def check(
    configured: dict[str, str], run: Runner = aws_run, probe: Probe = bedrock_probe
) -> dict:
    profiles = list_profiles(run)
    failures, uncallable, unproven = [], [], []
    proposals, glob, not_enabled = [], [], []
    seen: dict[str, tuple[str, str]] = {}

    def state_of(pid: str) -> tuple[str, str]:
        if pid not in seen:
            seen[pid] = prove(run, probe, pid)
        return seen[pid]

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
        state, detail = state_of(profile_id(cur))
        if state not in PROVEN:
            row = {"tier": tier, "id": cur, "model": profile_id(cur)}
            row.update(state=state, detail=detail)
            (unproven if state == "unknown" else uncallable).append(row)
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
            # Prove the id the session would call, which `set` proves too: a
            # dated listed id is not what a first-party target maps to.
            called = profile_id(target)
            called_state = state_of(called)[0]
            if called_state not in PROVEN:
                not_enabled.append({**row, "model": called, "state": called_state})
        # Only a tier with no version bump pending: a global move beside a bump
        # would drop the bump. The day after it is applied, the move is offered.
        if geo != "global" and target == cur:
            g = newest(profiles, parsed[0], "global")
            if g and parse(g)[1] == parsed[1] and state_of(g)[0] == "callable":
                glob.append({"tier": tier, "from": cur, "to": g + suffix})
    return {
        "failures": failures,
        "uncallable": uncallable,
        "unproven": unproven,
        "proposals": proposals,
        "global": glob,
        "not_enabled": not_enabled,
    }


def _terms(offer: dict) -> list[str]:
    """The offer's price, license and refund terms, for the operator to read."""
    terms = offer.get("termDetails") or {}
    card = (terms.get("usageBasedPricingTerm") or {}).get("rateCard") or []
    out = [f"  {r.get('description')}: {r.get('price')}" for r in card]
    out.append(f"license: {(terms.get('legalTerm') or {}).get('url')}")
    refund = (terms.get("supportTerm") or {}).get("refundPolicyDescription")
    out.append(f"refunds: {refund}")
    return out


def enable(
    model_id: str,
    run: Runner = aws_run,
    probe: Probe = bedrock_probe,
    accept: bool = False,
    login: str | None = None,
) -> list[str]:
    """Show the model's agreement offer, or with ``accept`` take it; the lines
    it prints."""
    model = foundation_id(model_id)
    # A live account returns an offer even for a callable model, so the offer
    # list cannot say "already enabled": the proof does.
    state, detail = prove(run, probe, profile_id(model_id))
    if state in PROVEN:
        return [f"{model} is already enabled; nothing accepted"]
    if state == "pending":
        return [f"{model}: the agreement is pending; wait about 4 minutes"]
    if state == "refused":
        return [f"{model}: refused, and no agreement would help ({detail})"]
    offers = _aws(
        run, "list-foundation-model-agreement-offers", "--model-id", model
    ).get("offers", [])
    if not offers:
        return [f"no agreement offer for {model}: already enabled or unavailable"]
    if not accept:
        under = f" --profile {login}" if login else ""
        return [
            f"{model}: agreement offer (nothing accepted)",
            *_terms(offers[0]),
            "Accepting subscribes the whole account. After the operator's yes,"
            f" run: models_check.py enable {model_id} --accept{under}",
        ]
    _aws(
        run,
        "create-foundation-model-agreement",
        "--model-id",
        model,
        "--offer-token",
        offers[0]["offerToken"],
    )
    return [
        f"accepted the agreement for {model}; it reads PENDING, and calls are"
        " still refused, for about 4 minutes. Then re-run the check"
    ]


def write_tier(tier: str, value: str) -> int:
    args = argparse.Namespace(
        key=f"models.{tier}",
        value=dc.toml_value(value),
        file=None,
        dry_run=False,
        manifest=None,
    )
    return dev_config_set.run(args)


def set_tier(
    tier: str,
    model_id: str,
    run: Runner = aws_run,
    probe: Probe = bedrock_probe,
    write: Callable[[str, str], int] = write_tier,
) -> int:
    """Write ``models.<tier>``, refusing a model not proven callable."""
    if parse(model_id):  # an alias is Claude Code's to resolve
        pid = profile_id(model_id)
        state, detail = prove(run, probe, pid)
        if state not in PROVEN:
            why = f"{model_id} is {state}. {detail}".strip()
            print(
                f"models-check: models.{tier} NOT written: {why}",
                file=sys.stderr,
            )
            if state == "unsubscribed":
                print(f"enable it: models_check.py enable {pid}", file=sys.stderr)
            elif state in ("unknown", "pending"):
                print("re-run once it can be proven", file=sys.stderr)
            return 1
        if state == "subscribed":
            print(
                f"models-check: no call verdict for {model_id}; written on the"
                " agreement alone",
                file=sys.stderr,
            )
    return write(tier, model_id)


def line(report: dict) -> str:
    keys = ("failures", "uncallable", "unproven", "proposals", "global")
    n = [len(report[k]) for k in (*keys, "not_enabled")]
    return (
        "{} unreachable, {} uncallable, {} unproven, {} newer, {} cheaper"
        " profile, {} not enabled"
    ).format(*n)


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
    en.add_argument("--accept", action="store_true")
    en.add_argument("--profile", help="the AWS login to run under")
    st = sub.add_parser("set")
    st.add_argument("tier", choices=TIERS)
    st.add_argument("model_id")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "enable":
            if args.profile:
                os.environ["AWS_PROFILE"] = args.profile
                # Exported static keys would beat the profile the operator
                # named for an account-wide subscription.
                for name in (
                    "AWS_ACCESS_KEY_ID",
                    "AWS_SECRET_ACCESS_KEY",
                    "AWS_SESSION_TOKEN",
                ):
                    os.environ.pop(name, None)
            lines = enable(args.model_id, accept=args.accept, login=args.profile)
            print("\n".join(lines))
            return 0
        if args.cmd == "set":
            return set_tier(args.tier, args.model_id)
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
    return 1 if report["failures"] or report["uncallable"] else 0


if __name__ == "__main__":
    sys.exit(main())
