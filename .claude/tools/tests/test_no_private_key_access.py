#!/usr/bin/env python3
# cspell:word pdropset
"""Unit tests for the private-key guard hook.

One class per rule group, each pinning the shapes it must block **and** the
neighboring shapes it must let through: a guard that blocks `grep Admin` or
`cat frontend/.env.local` is the false-positive class that gets a guard
turned off, and for this one that would leave only the deny rules standing.
The vault name and key titles used here are placeholders; the real ones live
only in the operator's dev config.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from tests import hook_modules

HOOKS = str(hook_modules.HOOKS)
guard = hook_modules.load("no_private_key_access")

dc = guard.dc

# Placeholder titles, one per key role; the real ones live only in the
# operator's dev config.
TITLES = ("Example Leader", "Example Quote Signer", "Example Admin", "Example Program")
VAULTS = ["Example Keys Vault", "abc123-vault-id"]
CWD = "/Users/x/repos/dropset/.claude/worktrees/eng-1"


class Reader:
    """A dev config stand-in: ``require`` on a dict, raising as the reader does."""

    def __init__(self, values):
        self.values = values

    def require(self, key):
        if key not in self.values:
            raise dc.DevConfigError("%s is required" % key)
        return self.values[key]


CONFIG = Reader({guard.VAULTS_KEY: VAULTS, guard.ITEMS_KEY: list(TITLES)})


def _bash(command, config=CONFIG, env=None):
    return guard.evaluate(
        {"tool_name": "Bash", "tool_input": {"command": command}},
        {} if env is None else env,
        CWD,
        config,
    )


def _edit(tool, path):
    return guard.evaluate(
        {"tool_name": tool, "tool_input": {"file_path": path}}, {}, CWD, CONFIG
    )


class Base(unittest.TestCase):
    def assertBlocked(self, *commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(_bash(command)[0], 2)

    def assertAllowed(self, *commands):
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(_bash(command), (0, ""))


class SelfTestTests(unittest.TestCase):
    def test_the_hooks_own_self_test_passes(self):
        self.assertEqual(guard._self_test(), 0)


class NameTests(Base):
    """Rule 1: the vault, a key item reference, the agent socket."""

    def test_the_vault_name_or_id_anywhere(self):
        self.assertBlocked(
            "grep -r 'Example Keys Vault' .",
            "echo abc123-VAULT-ID",
            "python3 x.py --vault 'example keys vault'",
        )

    def test_each_configured_key_item(self):
        """Each title, quoted, in its `(SSH)` duplicate and in any case."""
        for title in TITLES:
            self.assertBlocked(
                "echo 'op://Anything/%s/private key'" % title,
                "echo 'op://x/%s (SSH)/public key'" % title,
                'echo "op://x/%s (SSH)/k"' % title.upper(),
            )

    def test_a_shared_leading_word_alone_is_no_key_item(self):
        self.assertAllowed(
            "echo op://Dev/Example/credential",
            "echo 'op://Dev/Example Feed/credential'",
            "echo 'op://Dev/Example Quotes feed/credential'",
        )

    def test_a_title_only_matches_at_the_start_of_the_item(self):
        self.assertAllowed("echo 'op://x/Old Example Admin/k'")

    def test_an_earlier_reference_does_not_swallow_a_key_item(self):
        self.assertBlocked(
            "echo op://Dev/x op://Other/Example Admin/k",
            "echo op://Dev/x' 'op://Other/Example Admin/k",
        )

    def test_quoting_escaping_and_percent_encoding_inside_a_title(self):
        self.assertBlocked(
            "echo op://x/Example' 'Admin/k",
            "echo op://x/'Example Admin'/k",
            'echo op://x/"Example Admin (SSH)"/k',
            "echo op://x/Example\\ Admin/k",
            "echo op://x/Example%20Admin/k",
            "echo 'op://Example%20Keys%20Vault/other/field'",
        )

    def test_each_list_entry_is_one_title(self):
        titles = ["Example One", "Example Two, Three", " "]
        config = Reader({guard.VAULTS_KEY: VAULTS, guard.ITEMS_KEY: titles})
        for title in ("Example One", "Example Two Three"):
            with self.subTest(title=title):
                self.assertEqual(
                    _bash("echo 'op://x/%s/k'" % title, config=config)[0], 2
                )
        self.assertEqual(
            guard._key_titles(titles),
            [("example", "one"), ("example", "two", "three")],
        )
        self.assertEqual(_bash("echo 'op://x/Example Two/k'", config=config), (0, ""))

    def test_a_missing_items_key_fails_closed(self):
        config = Reader({guard.VAULTS_KEY: VAULTS})
        for command in ("echo 'op://x/Example Admin/k'", "echo op://Dev/feeds/cred"):
            with self.subTest(command=command):
                code, message = _bash(command, config=config)
                self.assertEqual(code, 2)
                self.assertIn(guard.ITEMS_KEY, message)
        # The vault that did read is still matched.
        self.assertEqual(_bash("echo Example Keys Vault", config=config)[0], 2)
        self.assertEqual(_bash("ls", config=config), (0, ""))

    def test_an_op_reference_into_the_vault(self):
        self.assertBlocked(
            "echo op://abc123-vault-id/other/field",
            "echo 'op://Example Keys Vault/other/field'",
        )

    def test_the_agent_socket(self):
        self.assertBlocked(
            "ls ~/.1password/agent.sock",
            "stat '/Users/x/Library/Group Containers/2BUA8C4S2C.com.1password/t/agent.sock'",
        )

    def test_bare_titles_are_ordinary_words(self):
        self.assertAllowed(
            "grep -rn 'Example Quote Signer' programs/",
            "rg 'Example Admin|Example Program' sdk/",
            "echo op://Dev/feeds-api/credential",
            "echo op://Dev/Leader-board/credential",
        )

    def test_a_missing_vaults_key_fails_closed(self):
        config = Reader({guard.ITEMS_KEY: list(TITLES)})
        self.assertEqual(_bash("echo Example Keys Vault", config=config), (0, ""))
        code, message = _bash("echo op://Dev/feeds/cred", config=config)
        self.assertEqual(code, 2)
        self.assertIn(guard.VAULTS_KEY, message)

    def test_a_too_short_vault_value_is_ignored(self):
        config = Reader({guard.VAULTS_KEY: ["a"], guard.ITEMS_KEY: list(TITLES)})
        self.assertEqual(_bash("ls", config=config), (0, ""))
        code, message = _bash("echo op://x/y/z", config=config)
        self.assertEqual(code, 2)
        self.assertIn("%s holds no usable entry" % guard.VAULTS_KEY, message)


class OpTests(Base):
    """Rule 2: `op` at any command position."""

    def test_leading_op(self):
        self.assertBlocked("op read x", "op", "/opt/homebrew/bin/op whoami")

    def test_after_control_operators(self):
        self.assertBlocked(
            "ls && op read x",
            "ls || op read x",
            "ls; op read x",
            "ls | op inject",
            "ls & op read x",
            "ls\nop read x",
            "(op read x)",
            "if true; then op read x; fi",
        )

    def test_after_wrappers_and_assignments(self):
        self.assertBlocked(
            "FOO=1 op read x",
            "env op read x",
            "env -i FOO=1 op read x",
            "env -u HOME op read x",
            "sudo op read x",
            "sudo -u root op read x",
            "nohup op read x",
            "exec op read x",
            "command op read x",
            "nice -n 5 op read x",
            "timeout 5 op read x",
            "xargs op read < refs",
            "sudo env op read x",
        )

    def test_inside_payloads(self):
        self.assertBlocked(
            "bash -c 'op read x'",
            "sh -ec 'ls; op read x'",
            'zsh -lc "op read x"',
            "eval 'op read x'",
            "env -S 'op read x'",
            "echo $(op read x)",
            'echo "$(op read x)"',
            "echo `op read x`",
            "diff <(op read x) y",
            "find . -exec op read {} +",
            "bash -c \"bash -c 'op read x'\"",
        )

    def test_op_as_an_argument(self):
        self.assertAllowed(
            "which op",
            "command -v op",
            "echo op read x",
            "grep -rn 'op run' Makefile",
            "brew info op",
            "make collectors-up",
        )


class HandleTests(Base):
    """Rule 3: the agent and session handles."""

    def test_handle_assignments(self):
        self.assertBlocked(
            "SSH_AUTH_SOCK=/tmp/s git commit -S -m x",
            "export SSH_AUTH_SOCK=/tmp/s",
            "env SSH_AUTH_SOCK=/tmp/s ssh host",
            "OP_SESSION_team=abc ls",
            "export OP_SERVICE_ACCOUNT_TOKEN=x",
        )

    def test_agent_commands(self):
        self.assertBlocked(
            "ssh-add -l",
            "ssh-add ~/.ssh/id_ed25519",
            "ssh-keygen -Y sign -n file -f k x",
            "ssh-keygen -Ysign -f k x",
        )

    def test_the_session_flag(self):
        self.assertBlocked("tool --session abc", "tool --session=abc")

    def test_clearing_the_agent_shell_marker(self):
        self.assertBlocked(
            "unset CLAUDECODE",
            "unset -v CLAUDECODE",
            "FOO=1 unset CLAUDECODE",
            "true; unset CLAUDECODE && make frontend",
            "env -u CLAUDECODE make frontend",
            "env -uCLAUDECODE make frontend",
            "env --unset CLAUDECODE make frontend",
            "env --unset=CLAUDECODE make frontend",
            "sudo env -u CLAUDECODE make frontend",
            "bash -c 'unset CLAUDECODE; make frontend'",
            "if true; then unset CLAUDECODE; fi",
            "{ unset CLAUDECODE; }",
            "exec env -u CLAUDECODE make frontend",
            "timeout 5 env -u CLAUDECODE make frontend",
            "nice -n 5 env --unset CLAUDECODE make frontend",
            "env -iuCLAUDECODE make frontend",
            "env -S '-u CLAUDECODE make frontend'",
            "export -n CLAUDECODE",
            "declare +x CLAUDECODE",
            "typeset +x CLAUDECODE",
        )

    def test_setting_the_agent_shell_marker(self):
        self.assertBlocked(
            "CLAUDECODE= make frontend",
            "CLAUDECODE=1 make frontend",
            "CLAUDECODE+=x make frontend",
            "export CLAUDECODE=",
            "export CLAUDECODE=1",
            "env CLAUDECODE= make frontend",
            "make CLAUDECODE= frontend",
            "make frontend CLAUDECODE=",
            "make -C . CLAUDECODE=0 collectors-up",
            "printf -v CLAUDECODE %s ''",
            "MAKEFLAGS=' CLAUDECODE=' make frontend",
            "export MAKEFLAGS='-- CLAUDECODE='",
            "timeout 5s env -u CLAUDECODE make frontend",
            "make CLAUDECODE:= frontend",
            "make CLAUDECODE::= frontend",
            "make CLAUDECODE!= frontend",
            "make 'CLAUDECODE =' frontend",
            "make --eval='undefine CLAUDECODE' frontend",
            "make --eval 'override CLAUDECODE=' frontend",
        )

    def test_reading_or_naming_the_agent_shell_marker(self):
        self.assertAllowed(
            "echo $CLAUDECODE",
            "echo ${CLAUDECODE:-unset}",
            "grep -rn CLAUDECODE Makefile",
            "grep -u CLAUDECODE Makefile",
            'git commit -m "Gate the op run recipes on CLAUDECODE"',
            "make -n frontend",
            "export CLAUDECODE_NOTE",
            "declare -x FOO",
            "timeout 5 grep CLAUDECODE Makefile",
        )

    def test_neighboring_shapes(self):
        self.assertAllowed(
            "echo $SSH_AUTH_SOCK",
            "ssh-keygen -l -f key.pub",
            "ssh-keygen -Y verify -f allowed -I x -n git -s sig",
            "claude --session-id abc",
            "git commit -m x",
        )


class CockpitTests(Base):
    """Rule 4: the mainnet cockpit."""

    def test_the_mainnet_target(self):
        self.assertBlocked(
            "make tui-mainnet",
            "make -C . tui-mainnet",
            "TUI_KEYS_FILE=x make tui-mainnet",
            "make build tui-mainnet",
        )

    def test_teardown_off_localnet(self):
        self.assertBlocked(
            "make teardown ARGS='--rpc-url https://api.mainnet-beta.solana.com'",
            'make teardown ARGS="--yes --rpc-url https://api.devnet.solana.com"',
            "make teardown ARGS='--rpc-url=https://rpc.example.com'",
            "dropset-teardown --rpc-url https://rpc.example.com",
            "cargo run -p dropset-tui --bin dropset-teardown -- --rpc-url https://x.io",
        )

    def test_teardown_on_localnet(self):
        self.assertAllowed(
            "make teardown",
            "make teardown ARGS='--rpc-url http://127.0.0.1:8899'",
            "make teardown ARGS='--rpc-url http://localhost:8899'",
            "dropset-teardown --rpc-url http://[::1]:8899",
        )

    def test_the_cockpit_on_mainnet_or_with_keys(self):
        self.assertBlocked(
            "dropset-tui --cluster mainnet",
            "./target/release/dropset-tui --cluster=mainnet-beta",
            "dropset-tui --keys-file tui/private-keys.env",
            "cargo run -p dropset-tui -- --cluster mainnet",
            "cargo run --package=dropset-tui -- --keys-file x",
            "cargo run -pdropset-tui -- --cluster mainnet",
            "make tui ARGS='--cluster mainnet'",
        )

    def test_the_cockpit_elsewhere(self):
        self.assertAllowed(
            "make mainnet-demo",
            "make tui",
            "dropset-tui --cluster localnet",
            "cargo run -p dropset-tui",
            "cargo test -p dropset-tui",
            "cargo build -p dropset-tui --release",
        )

    def test_the_admin_tool_with_a_config_or_through_cargo_run(self):
        # Its cluster is in the config file, so every config counts as mainnet.
        self.assertBlocked(
            "dropset-admin --config ~/admin/mainnet.toml cancel-quote --vault 1",
            "./target/debug/dropset-admin cancel-quote --vault 1 --config=x.toml",
            "cargo run -p dropset-admin -- --config x.toml cancel-quote --vault 1",
            "cargo run --package=dropset-admin",
            "cargo r -pdropset-admin -- --help",
            "cargo run --bin dropset-admin -- --config x",
            "cargo run --manifest-path ./admin/Cargo.toml -- --config x",
            "true; dropset-admin --config x cancel-quote --vault 2",
        )

    def test_a_bare_cargo_run_inside_the_admin_crate_is_blocked(self):
        def run_in(cwd, command="cargo run -- --config x"):
            payload = {"tool_name": "Bash", "tool_input": {"command": command}}
            return guard.evaluate(payload, {}, cwd, CONFIG)[0]

        with tempfile.TemporaryDirectory() as root:
            crate = os.path.join(root, "admin")
            os.makedirs(os.path.join(crate, "src"))
            with open(os.path.join(crate, "Cargo.toml"), "w", encoding="utf-8") as fh:
                fh.write('[package]\nname = "dropset-admin"\n')
            self.assertEqual(run_in(crate), 2)
            self.assertEqual(run_in(os.path.join(crate, "src")), 2)
            # A relative manifest is resolved against the cwd and read.
            self.assertEqual(
                run_in(crate, "cargo run --manifest-path Cargo.toml -- x"), 2
            )
            self.assertEqual(run_in(crate, "cargo run --manifest-path ./Cargo.toml"), 2)
            # A directory merely called `admin` is not the crate.
            other = os.path.join(root, "home", "admin")
            os.makedirs(other)
            self.assertEqual(run_in(other), 0)

    def test_the_admin_tool_help_tests_and_builds(self):
        self.assertAllowed(
            "dropset-admin --help",
            "cargo test -p dropset-admin",
            "cargo build -p dropset-admin --release",
            "make admin-localnet-test",
            # Cargo's own `--config` on another package is not the admin tool's.
            "cargo run -p dropset-node --config build.jobs=2",
            "grep -n dropset-admin Makefile",
        )


class ReferenceFileTests(Base):
    """Rule 5: mutation of the four reference files."""

    def test_edit_tools(self):
        for tool, path in (
            ("Edit", "tui/private-keys.env"),
            ("Write", "/Users/x/repos/dropset/frontend/.env.local"),
            ("MultiEdit", CWD + "/infra/localnet/secrets.local.env"),
            ("Write", "../../../tui/private-keys.env"),
            ("Edit", "~/.config/1Password/ssh/agent.toml"),
        ):
            with self.subTest(tool=tool, path=path):
                self.assertEqual(_edit(tool, path)[0], 2)

    def test_edit_tools_on_neighbors(self):
        for tool, path in (
            ("Edit", "tui/private-keys.env.example"),
            ("Write", "frontend/.env.example"),
            ("Edit", "tui/src/main.rs"),
            ("Edit", "~/.config/1Password/other.toml"),
            ("Read", "tui/private-keys.env"),
            ("NotebookEdit", "tui/private-keys.env"),
        ):
            with self.subTest(tool=tool, path=path):
                self.assertEqual(_edit(tool, path)[0], 0)

    def test_bash_mutation(self):
        self.assertBlocked(
            "echo x > tui/private-keys.env",
            "echo x >> frontend/.env.local",
            "echo x>frontend/.env.local",
            "echo x &> frontend/.env.local",
            "echo x > ../../../frontend/.env.local",
            "rm -f tui/private-keys.env",
            "mv tui/private-keys.env /tmp/x",
            "cp /tmp/x frontend/.env.local",
            "tee -a infra/localnet/secrets.local.env",
            "sed -i '' s/a/b/ frontend/.env.local",
            "perl -pi -e s/a/b/ frontend/.env.local",
            "ln -sf /tmp/x tui/private-keys.env",
            "truncate -s 0 tui/private-keys.env",
            "dd if=/dev/zero of=tui/private-keys.env",
            "echo x > ~/.config/1Password/ssh/agent.toml",
        )

    def test_bash_reads(self):
        self.assertAllowed(
            "cat tui/private-keys.env",
            "cp tui/private-keys.env.example /tmp/x",
            "cp frontend/.env.local /tmp/inspect",
            "sed -n 1p frontend/.env.local",
            "echo x > tui/private-keys.env.example",
            "diff frontend/.env.local frontend/.env.example",
        )

    def test_the_dev_config_holding_the_deny_list_is_protected(self):
        """A session must not swap the deny-list for decoys; reading it is fine."""
        for tool, path in (
            ("Edit", "/Users/x/repos/dropset/.claude/config/dev.toml"),
            ("Write", CWD + "/../../config/dev.toml"),
        ):
            with self.subTest(tool=tool, path=path):
                self.assertEqual(_edit(tool, path)[0], 2)
        self.assertBlocked(
            "echo x >> /Users/x/repos/dropset/.claude/config/dev.toml",
            "sed -i '' s/a/b/ ../../config/dev.toml",
            "cp /tmp/decoy.toml /Users/x/repos/dropset/.claude/config/dev.toml",
        )
        self.assertAllowed(
            "cat /Users/x/repos/dropset/.claude/config/dev.toml",
            "echo x > .claude/config/dev.template.toml",
        )
        self.assertEqual(_edit("Edit", ".claude/config/dev.template.toml")[0], 0)

    def test_the_dev_configs_writer_is_denied(self):
        """`import-env` rewrites the deny-list from decoy env values."""
        self.assertBlocked(
            "DROPSET_OP_PRIVATE_KEYS_VAULT=zzz python3 .claude/tools/dev_config.py"
            " import-env --force",
            "python3 -m dev_config import-env",
            "ls; python3 '.claude/tools/dev_config.py' 'import-env'",
        )
        self.assertAllowed(
            "python3 .claude/tools/dev_config.py get fleet.total",
            "python3 .claude/tools/dev_config.py compare",
            "grep -n import-env docs/x.md; python3 .claude/tools/dev_config.py get a.b",
        )


class MessageTests(unittest.TestCase):
    def test_the_message_names_the_trip_and_the_rule(self):
        code, message = _bash("ssh-add -l")
        self.assertEqual(code, 2)
        self.assertIn("What tripped: `ssh-add`", message)
        self.assertIn("every agent session and every", message)
        self.assertIn("sub-agent", message)
        self.assertIn("cannot be rotated", message)
        self.assertIn("Do not route around this block", message)
        self.assertIn("no\nescape marker", message)

    def test_the_message_never_echoes_the_vault_name(self):
        _, message = _bash("echo 'Example Keys Vault'")
        self.assertNotIn("Example Keys Vault", message)

    def test_the_message_never_echoes_an_item_title(self):
        for title in TITLES:
            with self.subTest(title=title):
                code, message = _bash("echo 'op://x/%s (SSH)/k'" % title)
                self.assertEqual(code, 2)
                self.assertNotIn(title.lower(), message.lower())

    def test_a_readable_deny_list_adds_no_note(self):
        self.assertNotIn("deny-list", _bash("op read x")[1])


class FailOpenTests(unittest.TestCase):
    def test_odd_payloads_are_allowed(self):
        for payload in (
            None,
            [],
            {},
            {"tool_name": "Bash"},
            {"tool_name": "Bash", "tool_input": "op read x"},
            {"tool_name": "Bash", "tool_input": {"command": 7}},
            {"tool_name": "Edit", "tool_input": {"file_path": None}},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(guard.evaluate(payload, {}, CWD, CONFIG), (0, ""))

    def test_an_unbalanced_line_is_scanned_word_by_word(self):
        # Skipping it let `echo $'it\'s'; op read x` through whole.
        self.assertEqual(_bash("op read 'unterminated")[0], 2)
        self.assertEqual(_bash("echo $'it\\'s'; op read x")[0], 2)
        self.assertEqual(_bash("echo 'Example Keys Vault")[0], 2)
        self.assertEqual(_bash("echo 'odd quote"), (0, ""))

    def test_single_quoted_substitutions_are_literal(self):
        self.assertEqual(
            _bash("gh pr create --body 'never type `op read x` or $(op read x)'"),
            (0, ""),
        )
        self.assertEqual(_bash('echo "$(op read x)"')[0], 2)

    def test_a_pipe_scan_reaches_only_the_piped_command(self):
        self.assertEqual(_bash("git commit -m 'op read x'; cat y | sh"), (0, ""))
        self.assertEqual(_bash("echo 'op read x' | sh")[0], 2)

    def test_main_reads_stdin_and_exits_two(self):
        script = os.path.join(HOOKS, "no_private_key_access.py")
        payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "op read x"}}
        )
        result = subprocess.run(
            [sys.executable, script],
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("BLOCKED", result.stderr)

    def test_main_fails_open_on_garbage(self):
        script = os.path.join(HOOKS, "no_private_key_access.py")
        result = subprocess.run(
            [sys.executable, script],
            input="not json",
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(result.returncode, 0)


class ParsingTests(Base):
    """The tokenizer shapes adversarial review found slipping through."""

    def test_glued_operators_split(self):
        self.assertBlocked(
            "ls;(op read x)",
            "true&&(op whoami)",
            "ls|(op read x)",
            "(ls)|op read x",
            "true;>tui/private-keys.env",
        )

    def test_a_quoted_string_spanning_lines_stays_one_word(self):
        self.assertBlocked("echo 'a\nb'; op read x", "bash -c \"true\nop read 'x'\"")
        self.assertAllowed(
            "git commit -m 'Subject\n\nop read is now blocked here.\n\nEnd'",
            'git commit -m "Subject\n\nmake tui-mainnet now refuses agents"',
            "git commit -m 'x\n\nrm tui/private-keys.env is denied\n'",
        )

    def test_backslash_newline_continuation_joins(self):
        self.assertBlocked("op \\\nread x")

    def test_ansi_c_quoting_and_stdin_shells(self):
        self.assertBlocked(
            "$'op' read x",
            "bash <<< 'op read x'",
            "echo 'op read x' | sh",
            "printf '%s\\n' 'op read x' | bash -s",
        )
        self.assertAllowed("cat script.sh | bash", "bash script.sh")

    def test_more_wrappers(self):
        self.assertBlocked(
            "time -p op whoami",
            "watch 'op read x'",
            "watch -n 5 op read x",
            "parallel op read ::: x",
            "xargs --max-args 1 op read < refs",
        )


class RawPassTests(Base):
    """Round-2 shapes: each was blocked, then let through by a quote model
    that failed open, so pin them against the fail-closed fallback."""

    def test_a_dollar_ending_a_single_quoted_word_is_not_ansi_c(self):
        self.assertBlocked("grep 'x$' f && op read 'y'", "sed 's/x$//' f; op read 'y'")

    def test_comments_and_heredocs(self):
        self.assertBlocked(
            '# don\'t\necho "$(op read x)"', "cat <<EOF\ndon't\n$(op read x)\nEOF"
        )
        self.assertAllowed("ls # op read x")

    def test_substitution_bodies_with_quoted_or_escaped_parens(self):
        self.assertBlocked(
            "echo \"$(echo ')'; op read x)\"",
            'echo "$(echo \\); op read x)"',
            'echo "$(case a in a) op read x;; esac)"',
            'echo "$\\\n(op read x)"',
        )
        self.assertAllowed('echo "\\$(op read x)"')

    def test_ansi_c_escapes_are_decoded(self):
        self.assertBlocked("$'\\x6fp' read x", "$'\\157p' read x")

    def test_a_mid_word_hash_is_not_a_comment(self):
        self.assertBlocked(
            "echo $(true)#; op read x",
            "echo $((1))#; op read x",
            "echo a\\ #; op read x",
            "echo \\;#; op read x",
        )
        self.assertAllowed("(ls)# op read x", "git commit -m 'Fix #12' # op read")

    def test_the_pid_parameter_is_not_ansi_c(self):
        self.assertBlocked("echo $$'\\'; op read x #'")

    def test_every_stage_of_a_pipeline_reaches_the_shell(self):
        self.assertBlocked("echo 'op read x' | tee /dev/null | sh")


class CockpitSpellingTests(Base):
    def test_userinfo_is_never_localnet(self):
        self.assertBlocked(
            "make teardown ARGS='--rpc-url http://localhost:8899@api.mainnet-beta.solana.com'",
            "dropset-teardown --rpc-url http://[::1]@api.mainnet-beta.solana.com",
        )

    def test_args_from_the_environment(self):
        self.assertBlocked(
            "ARGS='--rpc-url https://api.mainnet-beta.solana.com' make teardown",
            "export ARGS='--rpc-url https://x.io'; make teardown",
        )

    def test_any_cargo_run_spelling(self):
        self.assertBlocked(
            "cargo r -p dropset-tui -- --cluster mainnet",
            "cargo run --manifest-path tui/Cargo.toml -- --cluster mainnet",
            "cargo run -- --cluster mainnet",
            "cargo run -p=dropset-tui -- --keys-file x",
        )
        self.assertAllowed("cargo run -- --cluster localnet", "cargo r -p feeds")


class HandleSpellingTests(Base):
    def test_set_without_a_plain_assignment(self):
        self.assertBlocked(
            "SSH_AUTH_SOCK+=/x git log",
            "printf -v SSH_AUTH_SOCK %s /x",
            "read SSH_AUTH_SOCK < /tmp/s",
            "declare -x OP_SERVICE_ACCOUNT_TOKEN=x",
        )

    def test_a_mention_is_not_an_assignment(self):
        self.assertAllowed(
            "grep -rn 'SSH_AUTH_SOCK=' docs/",
            "rg OP_SERVICE_ACCOUNT_TOKEN= .claude/",
        )

    def test_identity_agent_glob(self):
        self.assertBlocked(
            "ssh -o IdentityAgent=~/Library/Group\\ Containers/2BUA8C4S2C*/t/agent.sock x"
        )


class DestinationTests(Base):
    def test_directory_destinations(self):
        self.assertBlocked(
            "cp ../../../tui/private-keys.env tui/",
            "cp -t tui /tmp/private-keys.env",
            "mv /tmp/private-keys.env tui/",
            "ln -s /tmp/private-keys.env tui/",
            "echo x >& frontend/.env.local",
            "echo x > $HOME/.config/1Password/ssh/agent.toml",
            "echo x > ${HOME}/.config/1Password/ssh/agent.toml",
        )

    def test_reads_and_unrelated_destinations(self):
        self.assertAllowed(
            "cp tui/private-keys.env.example tui/",
            "perl -Mstrict -e 1 frontend/.env.local",
            "ls 2>&1",
        )


class RobustnessTests(unittest.TestCase):
    def test_a_null_byte_path_still_blocks(self):
        self.assertEqual(_bash("rm tui/private-keys.env\x00")[0], 2)

    def test_a_non_string_cwd_does_not_raise(self):
        payload = {
            "tool_name": "Edit",
            "tool_input": {"file_path": "tui/private-keys.env"},
            "cwd": 7,
        }
        self.assertEqual(guard.evaluate(payload, {}, None, CONFIG)[0], 2)

    def test_an_internal_error_fails_open(self):
        with unittest.mock.patch.object(guard, "_scan", side_effect=RuntimeError):
            self.assertEqual(_bash("ls"), (0, ""))


def _toml(vaults=None, items=None):
    return guard._toml(vaults, items)


class DevConfigFileTests(unittest.TestCase):
    """The deny-list read through the real reader, and every way it fails closed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def _reader(self, body):
        path = self.dir / "dev.toml"
        if body is not None:
            path.write_text(body, encoding="utf-8")
        return dc.DevConfig(path=path)

    def assertFailsClosed(self, config, phrase, env=None):
        for command in ("echo op://Dev/feeds-api/credential", "op read x"):
            with self.subTest(command=command):
                code, message = _bash(command, config=config, env=env)
                self.assertEqual(code, 2)
                self.assertIn(phrase, message)
                self.assertIn("cannot read its deny-list", message)
                for name in VAULTS + list(TITLES):
                    self.assertNotIn(name.lower(), message.lower())
        self.assertEqual(_bash("git status", config=config, env=env), (0, ""))

    def test_both_present(self):
        config = self._reader(_toml(VAULTS, list(TITLES)))
        vaults, titles, problem = guard.deny_list(config, {})
        self.assertIsNone(problem)
        self.assertEqual(vaults, [v.lower() for v in VAULTS])
        self.assertEqual(len(titles), len(TITLES))
        self.assertEqual(_bash("echo op://Dev/feeds/cred", config=config), (0, ""))
        self.assertEqual(_bash("echo 'op://x/Example Admin/k'", config=config)[0], 2)

    def test_file_absent(self):
        self.assertFailsClosed(self._reader(None), "no dev config at")

    def test_file_malformed(self):
        self.assertFailsClosed(self._reader("[mainnet_key_guard\n"), "malformed TOML")

    def test_a_mistyped_key_anywhere_is_deny(self):
        # The reader validates the whole file, so a typo elsewhere breaks it too.
        body = _toml(VAULTS, list(TITLES)) + "[gate]\nslots = true\n"
        self.assertFailsClosed(self._reader(body), "gate.slots is not a valid knob")

    def test_each_key_missing(self):
        for key, body in (
            (guard.VAULTS_KEY, _toml(items=list(TITLES))),
            (guard.ITEMS_KEY, _toml(vaults=VAULTS)),
        ):
            with self.subTest(key=key):
                self.assertFailsClosed(self._reader(body), key)

    def test_both_keys_missing_names_both(self):
        _, _, problem = guard.deny_list(self._reader("[gate]\n"), {})
        self.assertIn(guard.VAULTS_KEY, problem)
        self.assertIn(guard.ITEMS_KEY, problem)

    def test_the_override_is_refused_outright(self):
        # A unittest run is the one place the reader honours the override, so
        # the guard must refuse it itself, even naming a good file.
        config = self._reader(_toml(VAULTS, list(TITLES)))
        env = {dc.ENV_OVERRIDE: str(config.path)}
        self.assertFailsClosed(config, dc.ENV_OVERRIDE, env=env)
        _, _, problem = guard.deny_list(None, env)
        self.assertIn(dc.ENV_OVERRIDE, problem)

    def test_the_default_reader_ignores_the_override(self):
        with unittest.mock.patch.dict(os.environ, {dc.ENV_OVERRIDE: "/tmp/x.toml"}):
            path = guard._base_reader().path
        base = dc.base_checkout(dc.tool_root())
        self.assertEqual(path, base / dc.CONFIG_DIR / dc.CONFIG_NAME)

    def test_a_reader_that_will_not_import_fails_closed(self):
        with unittest.mock.patch.object(guard, "dc", None):
            code, message = _bash("echo op://Dev/feeds/cred")
        self.assertEqual(code, 2)
        self.assertIn("did not import", message)

    def test_without_the_tokenizer_an_op_word_still_fails_closed(self):
        # Rule 2 needs the shared tokenizer; the unread path must not.
        with unittest.mock.patch.object(guard, "sh", None):
            for command in ("op read x", "ls && /opt/homebrew/bin/op whoami"):
                with self.subTest(command=command):
                    code, message = _bash(command, config=Reader({}))
                    self.assertEqual(code, 2)
                    self.assertIn("neither read its deny-list nor parse", message)
            self.assertEqual(_bash("git status", config=Reader({})), (0, ""))
            self.assertEqual(_bash("echo options", config=Reader({})), (0, ""))

    def test_an_encoded_backslash_still_reads_as_a_reference(self):
        code, _ = _bash("echo op:%5C/%5C/x/y/z", config=Reader({}))
        self.assertEqual(code, 2)

    def test_an_unexpected_read_error_fails_closed(self):
        class Broken:
            def require(self, key):
                raise RuntimeError("boom")

        code, message = _bash("echo op://Dev/feeds/cred", config=Broken())
        self.assertEqual(code, 2)
        self.assertIn("RuntimeError", message)

    def test_main_refuses_the_override_in_a_subprocess(self):
        path = self._reader(_toml(VAULTS, list(TITLES))).path
        script = os.path.join(HOOKS, "no_private_key_access.py")
        payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "echo op://a/b/c"}}
        )
        result = subprocess.run(
            [sys.executable, script],
            input=payload,
            capture_output=True,
            text=True,
            timeout=30,
            env={**os.environ, dc.ENV_OVERRIDE: str(path)},
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(dc.ENV_OVERRIDE, result.stderr)


if __name__ == "__main__":
    unittest.main()
