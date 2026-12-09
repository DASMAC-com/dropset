//! `dropset-admin`: see the library's docs and `--help`.

use dropset_admin::cluster::redact;
use dropset_admin::shell::Outcome;
use std::process::ExitCode;

/// The exit code for a send whose confirmation was lost.
const UNKNOWN: u8 = 3;

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cli = match dropset_admin::parse_args(&args) {
        Ok(Some(cli)) => cli,
        Ok(None) => {
            print!("{}", dropset_admin::help());
            return ExitCode::SUCCESS;
        }
        Err(e) => {
            eprintln!("error: {e:#}");
            return ExitCode::FAILURE;
        }
    };
    match dropset_admin::launch(&cli) {
        Ok(Outcome::Confirmed(_)) => ExitCode::SUCCESS,
        Ok(Outcome::Unknown { .. }) => ExitCode::from(UNKNOWN),
        Err(e) => {
            // Every error is redacted: an RPC client's error can carry the URL.
            eprintln!("error: {}", redact(&format!("{e:#}")));
            ExitCode::FAILURE
        }
    }
}
