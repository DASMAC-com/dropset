"""Tests for the node_read set-up function in infra/aws/node-database.yml.

The function is inline Lambda code (`NodeReadRoleFunction`'s `ZipFile`) that runs, as
the database's master user, the statements declaring the read-only role `node_read`,
rendered into it from `infra/aws/sql/node-database/` by `infra/aws/sql/render.py`. It
must run only the statements it holds, whatever its event carries, and the custom
resource's `CodeDigest` must track its code, or a change to the statements would deploy
without re-running them.

The code is loaded from the template with fake `boto3` / `botocore` /
`cfnresponse` modules, so nothing reaches AWS or a database.
"""

import hashlib
import os
import pathlib
import re
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[3]
TEMPLATE = ROOT / "infra" / "aws" / "node-database.yml"
ZIPFILE_LINE = "        ZipFile: |"
CODE_INDENT = " " * 10
DIGEST_RE = re.compile(r"^      CodeDigest: '([0-9a-f]{32})'$", re.MULTILINE)


def zipfile_code(text: str) -> str:
    """The `ZipFile` block scalar's value, as CloudFormation deploys it."""
    lines = text.splitlines()
    first = lines.index(ZIPFILE_LINE) + 1
    body = []
    for line in lines[first:]:
        if line and not line.startswith(CODE_INDENT):
            break
        body.append(line[len(CODE_INDENT) :])
    while body and not body[-1]:
        body.pop()
    return "\n".join(body) + "\n"


def node_read_role_block(text: str) -> str:
    """The `NodeReadRole` resource's lines, up to the next resource."""
    start = text.index("\n  NodeReadRole:\n")
    end = text.index("\n  NodeReadRoleFunction:\n", start)
    return text[start:end]


class FakeData:
    """The `rds-data` client: records every call, fails on request."""

    def __init__(self, fail_on: str | None = None):
        self.calls: list[tuple[str, dict]] = []
        self.fail_on = fail_on

    def begin_transaction(self, **kw):
        self.calls.append(("begin", kw))
        return {"transactionId": "tx-1"}

    def execute_statement(self, **kw):
        self.calls.append(("execute", kw))
        if self.fail_on is not None and self.fail_on in kw["sql"]:
            raise RuntimeError("statement failed")
        return {}

    def commit_transaction(self, **kw):
        self.calls.append(("commit", kw))

    def rollback_transaction(self, **kw):
        self.calls.append(("rollback", kw))

    def executed(self) -> list[str]:
        return [kw["sql"] for name, kw in self.calls if name == "execute"]

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


def load_function(data: FakeData, schema: str = "public"):
    """Exec the inline code as `index`, with fake clients and the stack's env."""
    sent: list[tuple] = []
    boto3 = types.ModuleType("boto3")
    boto3.client = lambda service, config=None: data
    botocore = types.ModuleType("botocore")
    config = types.ModuleType("botocore.config")
    config.Config = lambda **kw: kw
    botocore.config = config
    cfnresponse = types.ModuleType("cfnresponse")
    cfnresponse.SUCCESS = "SUCCESS"
    cfnresponse.FAILED = "FAILED"
    cfnresponse.send = lambda *args, **kw: sent.append((args, kw))
    env = {
        "CLUSTER_ARN": "cluster-arn",
        "DATABASE": "postgres",
        "READER_SCHEMA": schema,
        "READINGS_BUCKET": "readings-bucket-name",
        "AWS_REGION": "us-east-1",
        "SECRET_ARN": "secret-arn",
    }
    modules = {
        "boto3": boto3,
        "botocore": botocore,
        "botocore.config": config,
        "cfnresponse": cfnresponse,
    }
    index = types.ModuleType("index")
    code = zipfile_code(TEMPLATE.read_text())
    with mock.patch.dict(sys.modules, modules), mock.patch.dict(os.environ, env):
        exec(compile(code, "index.py", "exec"), index.__dict__)
    return index, sent


def event(request_type: str, **props) -> dict:
    return {
        "RequestType": request_type,
        "ResponseURL": "https://example.invalid/response",
        "StackId": "stack",
        "RequestId": "request",
        "LogicalResourceId": "NodeReadRole",
        "ResourceProperties": props,
    }


INJECTED = "ALTER ROLE node_read SUPERUSER"


class TestNodeReadFunction(unittest.TestCase):
    def test_code_digest_is_current(self):
        text = TEMPLATE.read_text()
        match = DIGEST_RE.search(text)
        self.assertIsNotNone(match, "NodeReadRole has no CodeDigest")
        want = hashlib.sha256(zipfile_code(text).encode()).hexdigest()[:32]
        self.assertEqual(
            match.group(1),
            want,
            "NodeReadRole's CodeDigest is stale: run "
            "python3 infra/aws/sql/render.py render",
        )

    def test_resource_passes_no_statements(self):
        block = node_read_role_block(TEMPLATE.read_text())
        self.assertNotIn("Statements", block)
        self.assertNotIn("SELECT", block)

    def test_event_sql_runs_none_of_it(self):
        for request_type in ("Create", "Update"):
            with self.subTest(request_type=request_type):
                data = FakeData()
                index, sent = load_function(data)
                index.handler(
                    event(
                        request_type,
                        Statements=[INJECTED],
                        Sql=INJECTED,
                        DatabaseName="other",
                        ReaderSchema="public'; " + INJECTED + "; --",
                    ),
                    None,
                )
                executed = data.executed()
                self.assertEqual(executed, list(index.STATEMENTS))
                databases = {kw["database"] for _, kw in data.calls if "database" in kw}
                self.assertEqual(databases, {"postgres"})
                self.assertFalse(any("SUPERUSER" in s for s in executed))
                self.assertEqual(data.names()[0], "begin")
                self.assertEqual(data.names()[-1], "commit")
                self.assertEqual(sent[0][0][2], "SUCCESS")

    def test_schema_comes_from_the_environment(self):
        index, _ = load_function(FakeData(), schema="reader")
        joined = "\n".join(index.STATEMENTS)
        self.assertNotIn("__SCHEMA__", joined)
        self.assertIn("n.nspname = 'reader'", joined)

    def test_bucket_region_and_hash_are_filled(self):
        index, _ = load_function(FakeData())
        joined = "\n".join(index.STATEMENTS)
        for mark in ("__BUCKET__", "__REGION__", "__SQL_HASH__"):
            self.assertNotIn(mark, joined)
        self.assertIn("'readings-bucket-name'", joined)
        self.assertIn("'us-east-1'", joined)

    def test_delete_and_unknown_types_run_nothing(self):
        for request_type in ("Delete", "Foo"):
            with self.subTest(request_type=request_type):
                data = FakeData()
                index, sent = load_function(data)
                index.handler(event(request_type, Statements=[INJECTED]), None)
                self.assertEqual(data.calls, [])
                self.assertEqual(sent[0][0][2], "SUCCESS")

    def test_failure_rolls_back_and_reports(self):
        data = FakeData(fail_on="GRANT rds_iam")
        index, sent = load_function(data)
        index.handler(event("Create"), None)
        self.assertEqual(data.names()[-1], "rollback")
        self.assertNotIn("commit", data.names())
        self.assertEqual(sent[0][0][2], "FAILED")
        self.assertEqual(sent[0][1]["reason"], "statement failed")


if __name__ == "__main__":
    unittest.main()
