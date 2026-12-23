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

pub mod admin_set;
pub mod agent_shell;
pub mod agent_signer;
pub mod builders;
pub mod cancel_quote;
pub mod chain;
pub mod cluster;
pub mod config;
pub mod create_market;
pub mod create_vault;
pub mod keys;
pub mod leader_vault;
pub mod log;
pub mod mainnet_rpc;
pub mod market;
pub mod open_vault;
pub mod registry;
pub mod rotate;
pub mod shell;
pub mod vault_admin;
pub mod vault_cap;

#[cfg(test)]
mod leader_plan_tests;
#[cfg(test)]
mod plan_tests;

use anyhow::{bail, Context, Result};
use shell::{Io, Operation, Outcome, Pacing};
use solana_pubkey::Pubkey;
use solana_signer::Signer;
use std::io::IsTerminal;
use std::path::PathBuf;

/// The usage text.
pub const USAGE: &str = "usage: dropset-admin --config <path> <command> [args]

Every command reads once, prints its plan, and sends only on a typed `yes`.
The config is a TOML file of addresses and one 1Password reference; see
docs/interface/admin-tool.md, \"The admin tool\".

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
    CancelQuote {
        vault: u64,
    },
    CreateMarket {
        base_mint: Pubkey,
        quote_mint: Pubkey,
    },
    CreateVault {
        name: String,
        leader: Pubkey,
        quote: Pubkey,
        perf_fee_ppm: u32,
    },
    OpenVault {
        vault: u64,
    },
    SetLeaderShare {
        vault: u64,
        share_ppm: u32,
    },
    FreezeVault {
        vault: u64,
    },
    AddAdmin {
        address: Pubkey,
    },
    RemoveAdmin {
        address: Pubkey,
    },
    SetVaultCap {
        cap: u8,
    },
    RotateLeader {
        vault: u64,
        new_leader: Pubkey,
    },
    RotateQuote {
        vault: u64,
        new_quote: Pubkey,
    },
    CloseVault {
        vault: u64,
    },
    LeaderDeposit {
        vault: u64,
        quote_atoms: u64,
    },
    LeaderWithdraw {
        vault: u64,
        percent: u64,
    },
}

impl Command {
    fn operation(&self) -> Box<dyn Operation> {
        match self.clone() {
            Self::CancelQuote { vault } => Box::new(cancel_quote::CancelQuote { vault }),
            Self::CreateMarket {
                base_mint,
                quote_mint,
            } => Box::new(create_market::CreateMarket {
                base_mint,
                quote_mint,
            }),
            Self::CreateVault {
                name,
                leader,
                quote,
                perf_fee_ppm,
            } => Box::new(create_vault::CreateVault {
                name,
                leader,
                quote_authority: quote,
                perf_fee_ppm,
            }),
            Self::OpenVault { vault } => Box::new(open_vault::OpenVault { vault }),
            Self::SetLeaderShare { vault, share_ppm } => {
                Box::new(vault_admin::SetLeaderShare { vault, share_ppm })
            }
            Self::FreezeVault { vault } => Box::new(vault_admin::FreezeVault { vault }),
            Self::AddAdmin { address } => Box::new(admin_set::AddAdmin { address }),
            Self::RemoveAdmin { address } => Box::new(admin_set::RemoveAdmin { address }),
            Self::SetVaultCap { cap } => Box::new(vault_cap::SetVaultCap { cap }),
            Self::RotateLeader { vault, new_leader } => {
                Box::new(rotate::RotateLeader { vault, new_leader })
            }
            Self::RotateQuote { vault, new_quote } => {
                Box::new(rotate::RotateQuote { vault, new_quote })
            }
            Self::CloseVault { vault } => Box::new(leader_vault::CloseVault { vault }),
            Self::LeaderDeposit { vault, quote_atoms } => {
                Box::new(leader_vault::LeaderDeposit { vault, quote_atoms })
            }
            Self::LeaderWithdraw { vault, percent } => {
                Box::new(leader_vault::LeaderWithdraw { vault, percent })
            }
        }
    }
}

/// Every command's name.
const COMMANDS: [&str; 14] = [
    "create-market",
    "create-vault",
    "open-vault",
    "set-leader-share",
    "freeze-vault",
    "add-admin",
    "remove-admin",
    "set-vault-cap",
    "rotate-leader",
    "rotate-quote",
    "close-vault",
    "leader-deposit",
    "leader-withdraw",
    "cancel-quote",
];

/// Every value-taking flag but `--config`.
const FLAGS: [&str; 14] = [
    "--vault",
    "--base-mint",
    "--quote-mint",
    "--name",
    "--leader",
    "--quote",
    "--perf-fee-ppm",
    "--share-ppm",
    "--address",
    "--new-leader",
    "--new-quote",
    "--quote-atoms",
    "--percent",
    "--cap",
];

/// The full help text.
pub fn help() -> String {
    let lines = [
        create_market::HELP,
        create_vault::HELP,
        open_vault::HELP,
        vault_admin::SET_LEADER_SHARE_HELP,
        vault_admin::FREEZE_VAULT_HELP,
        admin_set::ADD_ADMIN_HELP,
        admin_set::REMOVE_ADMIN_HELP,
        vault_cap::HELP,
        rotate::ROTATE_LEADER_HELP,
        rotate::ROTATE_QUOTE_HELP,
        leader_vault::CLOSE_VAULT_HELP,
        leader_vault::LEADER_DEPOSIT_HELP,
        leader_vault::LEADER_WITHDRAW_HELP,
        cancel_quote::HELP,
    ];
    format!("{USAGE}{}\n", lines.join("\n  "))
}

/// A command's flags, each taken once by the command that reads it.
struct Flags(Vec<(&'static str, String)>);

impl Flags {
    fn take(&mut self, command: &str, flag: &str, what: &str) -> Result<String> {
        let at = self
            .0
            .iter()
            .position(|(f, _)| *f == flag)
            .with_context(|| format!("{command} needs {flag} <{what}>"))?;
        Ok(self.0.remove(at).1)
    }

    fn number<T: std::str::FromStr>(&mut self, command: &str, flag: &str, what: &str) -> Result<T> {
        let raw = self.take(command, flag, what)?;
        raw.parse()
            .ok()
            // The value is not echoed: a pasted secret is the one wrong
            // input whose text must not reach the terminal.
            .with_context(|| format!("{flag} takes a {what} (value not shown)"))
    }

    fn address(&mut self, command: &str, flag: &str) -> Result<Pubkey> {
        let raw = self.take(command, flag, "pubkey")?;
        keys::parse_address(&raw, flag.trim_start_matches("--"))
    }

    fn vault(&mut self, command: &str) -> Result<u64> {
        self.number(command, "--vault", "vault number")
    }
}

/// Parse the arguments after the binary name; `Ok(None)` asks for the help.
pub fn parse_args(args: &[String]) -> Result<Option<Cli>> {
    let mut config = None;
    let mut command = None;
    let mut flags = Flags(Vec::new());
    let mut it = args.iter();
    while let Some(arg) = it.next() {
        let mut value = |flag: &str| {
            it.next()
                .cloned()
                .with_context(|| format!("{flag} needs a value"))
        };
        let arg = arg.as_str();
        match arg {
            "-h" | "--help" | "help" => return Ok(None),
            "--config" => config = Some(PathBuf::from(value("--config")?)),
            _ => {
                if let Some(flag) = FLAGS.iter().find(|f| **f == arg) {
                    if flags.0.iter().any(|(f, _)| f == flag) {
                        bail!("{flag} is given twice");
                    }
                    let v = value(flag)?;
                    flags.0.push((flag, v));
                } else if let Some(name) = COMMANDS.iter().find(|c| **c == arg) {
                    if command.is_some() {
                        bail!("unexpected argument `{arg}` — one command per run");
                    }
                    command = Some(*name);
                } else {
                    bail!("unexpected argument `{arg}` — see --help");
                }
            }
        }
    }
    let Some(config) = config else {
        bail!("--config <path> is required: there is no default config");
    };
    let Some(name) = command else {
        bail!("no command given — see --help");
    };
    let f = &mut flags;
    let command = match name {
        "cancel-quote" => Command::CancelQuote {
            vault: f.vault(name)?,
        },
        "create-market" => Command::CreateMarket {
            base_mint: f.address(name, "--base-mint")?,
            quote_mint: f.address(name, "--quote-mint")?,
        },
        "create-vault" => Command::CreateVault {
            name: f.take(name, "--name", "name")?,
            leader: f.address(name, "--leader")?,
            quote: f.address(name, "--quote")?,
            perf_fee_ppm: f.number(name, "--perf-fee-ppm", "fee in parts per million")?,
        },
        "open-vault" => Command::OpenVault {
            vault: f.vault(name)?,
        },
        "set-leader-share" => Command::SetLeaderShare {
            vault: f.vault(name)?,
            share_ppm: f.number(name, "--share-ppm", "share in parts per million")?,
        },
        "freeze-vault" => Command::FreezeVault {
            vault: f.vault(name)?,
        },
        "add-admin" => Command::AddAdmin {
            address: f.address(name, "--address")?,
        },
        "remove-admin" => Command::RemoveAdmin {
            address: f.address(name, "--address")?,
        },
        "set-vault-cap" => Command::SetVaultCap {
            cap: f.number(name, "--cap", "vault count")?,
        },
        "rotate-leader" => Command::RotateLeader {
            vault: f.vault(name)?,
            new_leader: f.address(name, "--new-leader")?,
        },
        "rotate-quote" => Command::RotateQuote {
            vault: f.vault(name)?,
            new_quote: f.address(name, "--new-quote")?,
        },
        "close-vault" => Command::CloseVault {
            vault: f.vault(name)?,
        },
        "leader-deposit" => Command::LeaderDeposit {
            vault: f.vault(name)?,
            quote_atoms: f.number(name, "--quote-atoms", "count of quote atoms")?,
        },
        "leader-withdraw" => Command::LeaderWithdraw {
            vault: f.vault(name)?,
            percent: f.number(name, "--percent", "whole percent")?,
        },
        _ => unreachable!("every name in COMMANDS has an arm"),
    };
    if let Some((flag, _)) = flags.0.first() {
        bail!("{name} takes no {flag} — see --help");
    }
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
        for name in COMMANDS {
            assert!(help.contains(&format!("\n  {name} ")), "{name}\n{help}");
        }
        assert!(help.contains("cancel-quote --vault <n>"), "{help}");
        assert!(help.contains("will quote again"), "{help}");
        assert!(help.contains("PERMANENT: there is no unfreeze"), "{help}");
        assert!(
            help.contains("needs neither the leader nor the quote key"),
            "{help}"
        );
    }

    #[test]
    fn parses_every_admin_signed_command() {
        let (a, b) = (Pubkey::new_unique(), Pubkey::new_unique());
        let parsed = |line: String| parse_args(&args(&line)).unwrap().unwrap().command;
        assert_eq!(
            parsed(format!(
                "--config c create-market --base-mint {a} --quote-mint {b}"
            )),
            Command::CreateMarket {
                base_mint: a,
                quote_mint: b
            }
        );
        assert_eq!(
            parsed(format!(
                "create-vault --leader {a} --quote {b} --name Desk --perf-fee-ppm 2000 --config c"
            )),
            Command::CreateVault {
                name: "Desk".into(),
                leader: a,
                quote: b,
                perf_fee_ppm: 2_000
            }
        );
        assert_eq!(
            parsed("--config c open-vault --vault 2".into()),
            Command::OpenVault { vault: 2 }
        );
        assert_eq!(
            parsed("--config c set-leader-share --vault 2 --share-ppm 5".into()),
            Command::SetLeaderShare {
                vault: 2,
                share_ppm: 5
            }
        );
        assert_eq!(
            parsed("--config c freeze-vault --vault 4".into()),
            Command::FreezeVault { vault: 4 }
        );
        assert_eq!(
            parsed(format!("--config c add-admin --address {a}")),
            Command::AddAdmin { address: a }
        );
        assert_eq!(
            parsed(format!("--config c remove-admin --address {b}")),
            Command::RemoveAdmin { address: b }
        );
        assert_eq!(
            parsed("--config c set-vault-cap --cap 4".into()),
            Command::SetVaultCap { cap: 4 }
        );
    }

    #[test]
    fn parses_every_leader_signed_command() {
        let a = Pubkey::new_unique();
        let parsed = |line: String| parse_args(&args(&line)).unwrap().unwrap().command;
        assert_eq!(
            parsed(format!(
                "--config c rotate-leader --vault 2 --new-leader {a}"
            )),
            Command::RotateLeader {
                vault: 2,
                new_leader: a
            }
        );
        assert_eq!(
            parsed(format!("--config c rotate-quote --new-quote {a} --vault 3")),
            Command::RotateQuote {
                vault: 3,
                new_quote: a
            }
        );
        assert_eq!(
            parsed("--config c close-vault --vault 4".into()),
            Command::CloseVault { vault: 4 }
        );
        assert_eq!(
            parsed("--config c leader-deposit --vault 1 --quote-atoms 500".into()),
            Command::LeaderDeposit {
                vault: 1,
                quote_atoms: 500
            }
        );
        assert_eq!(
            parsed("--config c leader-withdraw --vault 1 --percent 100".into()),
            Command::LeaderWithdraw {
                vault: 1,
                percent: 100
            }
        );
        let help = help();
        assert!(
            help.contains("A lost leader key cannot be rotated away"),
            "{help}"
        );
        assert!(
            help.contains("cancel-quote and freeze-vault are the stops that still work"),
            "{help}"
        );
        assert!(help.contains("the old quote key is not needed"), "{help}");
        assert!(help.contains("leader key. PERMANENT"), "{help}");
        assert!(
            help.contains("PERMANENT: undoing it needs the new key"),
            "{help}"
        );
        assert!(help.contains("The program has no pause"), "{help}");
        assert!(
            help.contains("Matching skips it; leader-withdraw --percent 100"),
            "{help}"
        );
        assert!(help.contains("set `quote` in the config"), "{help}");
        assert!(help.contains("set `leader` in the config"), "{help}");
    }

    #[test]
    fn refuses_a_missing_or_foreign_or_repeated_flag() {
        let refusal = |line: &str| format!("{:#}", parse_args(&args(line)).unwrap_err());
        assert!(refusal("--config c freeze-vault --vault 1 --share-ppm 2")
            .contains("freeze-vault takes no --share-ppm"));
        assert!(refusal("--config c set-leader-share --vault 1").contains("--share-ppm"));
        assert!(refusal("--config c freeze-vault --vault 1 --vault 2").contains("twice"));
        assert!(refusal("--config c add-admin --address nope").contains("value not shown"));
        assert!(refusal("--config c freeze-vault open-vault --vault 1").contains("one command"));
    }
}
