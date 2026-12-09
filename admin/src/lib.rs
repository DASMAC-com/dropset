//! `dropset-admin`: the commands-only tool for the admin work done to the
//! mainnet program by hand.
//!
//! It never holds a role's private key: each role is an address in the
//! config ([`config`]) and the SSH agent signs for it ([`agent_signer`]), one
//! 1Password prompt per signature. It talks to one RPC endpoint, the SSH agent
//! and the `op` CLI (to read the URL), and nothing else. Every command runs the same shape
//! ([`shell`]): read once, print a plan, take a typed `yes`, re-read, send,
//! confirm, log. Each command is a plan function with no terminal in it, so a
//! screen can be laid over them later.

pub mod agent_shell;
pub mod agent_signer;
pub mod cancel_quote;
pub mod chain;
pub mod cluster;
pub mod config;
pub mod keys;
pub mod log;
pub mod mainnet_rpc;
pub mod market;
pub mod shell;

use anyhow::{bail, Context, Result};
use shell::{Io, Operation, Outcome, Pacing};
use solana_signer::Signer;
use std::io::IsTerminal;
use std::path::PathBuf;

/// The usage text.
pub const USAGE: &str = "usage: dropset-admin --config <path> <command> [args]

Every command reads once, prints its plan, and sends only on a typed `yes`.
The config is a TOML file of addresses and one 1Password reference; see
docs/interface.md, \"The admin tool\".

commands:
  ";

/// A parsed command line.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Cli {
    pub config: PathBuf,
    pub command: Command,
}

/// The commands.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Command {
    CancelQuote { vault: u64 },
}

impl Command {
    fn operation(&self) -> Box<dyn Operation> {
        match self {
            Self::CancelQuote { vault } => Box::new(cancel_quote::CancelQuote { vault: *vault }),
        }
    }
}

/// The full help text.
pub fn help() -> String {
    format!("{USAGE}{}\n", cancel_quote::HELP)
}

/// Parse the arguments after the binary name; `Ok(None)` asks for the help.
pub fn parse_args(args: &[String]) -> Result<Option<Cli>> {
    let mut config = None;
    let mut vault = None;
    let mut command = None;
    let mut it = args.iter();
    while let Some(arg) = it.next() {
        let mut value = |flag: &str| {
            it.next()
                .cloned()
                .with_context(|| format!("{flag} needs a value"))
        };
        match arg.as_str() {
            "-h" | "--help" | "help" => return Ok(None),
            "--config" => config = Some(PathBuf::from(value("--config")?)),
            "--vault" => {
                let raw = value("--vault")?;
                vault = Some(
                    raw.parse::<u64>()
                        .with_context(|| format!("--vault takes a vault number, not `{raw}`"))?,
                );
            }
            "cancel-quote" if command.is_none() => command = Some(arg.as_str()),
            other => bail!("unexpected argument `{other}` — see --help"),
        }
    }
    let Some(config) = config else {
        bail!("--config <path> is required: there is no default config");
    };
    let command = match command {
        Some("cancel-quote") => Command::CancelQuote {
            vault: vault.context("cancel-quote needs --vault <n>")?,
        },
        _ => bail!("no command given — see --help"),
    };
    Ok(Some(Cli { config, command }))
}

/// Run `cli` from the operator's terminal: the agent-shell refusal, the
/// config, the RPC URL, the SSH agent keys, then the command's shell.
pub fn launch(cli: &Cli) -> Result<Outcome> {
    agent_shell::refuse_agent_shell()?;
    if !std::io::stdin().is_terminal() {
        bail!("refusing to run on a non-interactive stdin — the `yes` is typed by hand");
    }
    let config = config::Config::load(&cli.config)?;
    let url = mainnet_rpc::resolve(
        &config.rpc_url,
        config.op_account.as_deref(),
        agent_shell::refuse_agent_shell,
        mainnet_rpc::run_op,
        |line| eprintln!("{line}"),
    )?;
    cluster::register_rpc_url(&url);
    let client = chain::rpc(&url);
    let log = log::SendLog::open(&config.log, config.cluster)?;
    let op = cli.command.operation();
    let keys = op
        .roles(&config)
        .into_iter()
        .map(|(role, address)| keys::agent_key(address, role, config.ssh_sock.as_deref()))
        .collect::<Result<Vec<_>>>()?;
    let signers: Vec<&dyn Signer> = keys.iter().map(|k| k as &dyn Signer).collect();
    let stdin = std::io::stdin();
    let mut input = stdin.lock();
    let mut out = std::io::stdout();
    let mut io = Io {
        chain: &client,
        signers: &signers,
        input: &mut input,
        out: &mut out,
        log: &log,
        pacing: Pacing::default(),
    };
    shell::run(op.as_ref(), &config, &mut io)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(s: &str) -> Vec<String> {
        s.split_whitespace().map(str::to_string).collect()
    }

    #[test]
    fn parses_cancel_quote_in_any_order() {
        let want = Cli {
            config: "/tmp/a.toml".into(),
            command: Command::CancelQuote { vault: 3 },
        };
        for line in [
            "--config /tmp/a.toml cancel-quote --vault 3",
            "cancel-quote --vault 3 --config /tmp/a.toml",
        ] {
            assert_eq!(parse_args(&args(line)).unwrap(), Some(want.clone()));
        }
        assert_eq!(parse_args(&args("--help")).unwrap(), None);
    }

    #[test]
    fn refuses_a_missing_config_vault_or_command_and_any_skip_flag() {
        let refusal = |line: &str| format!("{:#}", parse_args(&args(line)).unwrap_err());
        assert!(refusal("cancel-quote --vault 1").contains("no default config"));
        assert!(refusal("--config c cancel-quote").contains("--vault"));
        assert!(refusal("--config c").contains("no command"));
        assert!(refusal("--config c cancel-quote --vault x").contains("vault number"));
        // There is no flag that skips the typed `yes`.
        assert!(refusal("--config c cancel-quote --vault 1 --yes").contains("`--yes`"));
    }

    #[test]
    fn the_help_names_every_command_and_the_quote_again() {
        let help = help();
        assert!(help.contains("cancel-quote --vault <n>"), "{help}");
        assert!(help.contains("will quote again"), "{help}");
    }
}
