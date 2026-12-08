//! The agent-shell refusal every `dropset-admin` command runs first.
//!
//! Claude Code sets `CLAUDECODE=1` in every tool shell it opens, sub-agents
//! included, and an operator's own terminal never carries it — so its
//! presence is the mark of an agent's shell. Admin operations are the
//! operator's alone, run from their own terminal; the refusal says so in
//! plain words rather than exiting with a bare code. The tool refuses on
//! every cluster, localnet included, so an agent cannot reach mainnet by
//! naming a different config.

use anyhow::{bail, Result};
use std::ffi::OsString;

/// The variable Claude Code sets in every tool shell it opens.
pub const AGENT_SHELL_VAR: &str = "CLAUDECODE";

/// The refusal, stating the rule.
pub const REFUSAL: &str = "Refused: CLAUDECODE is set, which marks this as an agent's shell \
     (Claude Code sets it in every shell it opens). An agent shell, sub-agents included, \
     never runs admin operations. Do not run this from a sub-agent or an agent session: \
     the operator runs dropset-admin in their own terminal.";

/// Refuse when this process runs in an agent's shell.
pub fn refuse_agent_shell() -> Result<()> {
    refuse_if_marked(std::env::var_os(AGENT_SHELL_VAR))
}

/// Refuse on a non-empty value; an empty one reads as unset.
pub fn refuse_if_marked(value: Option<OsString>) -> Result<()> {
    match value {
        Some(v) if !v.is_empty() => bail!("{REFUSAL}"),
        _ => Ok(()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refuses_a_marked_shell_with_the_rule() {
        let err = refuse_if_marked(Some("1".into())).unwrap_err().to_string();
        assert!(err.contains(AGENT_SHELL_VAR), "names the variable: {err}");
        assert!(
            err.contains("sub-agents included"),
            "covers sub-agents: {err}"
        );
        assert!(
            err.contains("never runs admin operations"),
            "states the rule: {err}"
        );
        assert!(
            err.contains("their own terminal"),
            "says who runs it: {err}"
        );
    }

    #[test]
    fn allows_an_unmarked_shell() {
        assert!(refuse_if_marked(None).is_ok());
        assert!(refuse_if_marked(Some("".into())).is_ok());
    }
}
