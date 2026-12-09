//! Resolving the config's `rpc_url`: a 1Password reference the binary reads
//! itself on mainnet, a loopback URL otherwise, never a typed mainnet URL.
//!
//! A paid provider's endpoint carries its API key in the URL, so the config
//! holds a **pointer**, an `op://<vault>/<item>/<field>` reference, and the
//! binary runs `op read` on it as a direct subprocess, then `op signout`,
//! before any plan. The resolved URL is held in memory and handed to the RPC
//! client; it is never placed in the environment, never written to a file and
//! never printed.
//!
//! The value is treated three ways ([`resolve`]): an `op://` reference is
//! dereferenced; a loopback URL is admitted untouched (rehearsal, localnet);
//! anything else is refused without being echoed. There is no fallback.

use crate::cluster::is_loopback;
use anyhow::{anyhow, bail, Result};
use std::io::{self, Read};
use std::process::{Command, Stdio};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

/// The prefix that marks a 1Password secret reference.
pub const REFERENCE_PREFIX: &str = "op://";

/// How long one `op` call may run. Long enough for the operator to answer the
/// CLI's authorization prompt, short enough that a wedged `op` refuses the
/// run rather than hanging it.
pub const OP_TIMEOUT: Duration = Duration::from_secs(120);

/// What one `op` invocation returned. Its stderr is not captured: it goes
/// straight to the terminal, so `op`'s own error is what the operator sees.
pub struct OpOutput {
    /// Whether `op` exited zero.
    pub success: bool,
    /// What `op` printed on stdout — for `op read`, the secret.
    pub stdout: Vec<u8>,
}

/// Resolve the config's `value`, refusing every value that is not safe.
///
/// `refuse_agent_shell` runs **first**, before the value is even looked at,
/// so an agent's shell can never raise a 1Password prompt. `op` runs one
/// `op` invocation (the real one is [`run_op`]); `warn` prints a non-fatal
/// line.
pub fn resolve(
    value: &str,
    account: Option<&str>,
    refuse_agent_shell: impl FnOnce() -> Result<()>,
    mut op: impl FnMut(&[&str]) -> io::Result<OpOutput>,
    mut warn: impl FnMut(&str),
) -> Result<String> {
    refuse_agent_shell()?;
    if value.starts_with(REFERENCE_PREFIX) {
        return dereference(value, account, &mut op, &mut warn);
    }
    if is_loopback(value) {
        return Ok(value.to_string());
    }
    // The value is never echoed: a stale literal is exactly the keyed URL.
    bail!(
        "rpc_url holds a literal value, refused without printing it: a remote endpoint is \
         never typed. Set it to a 1Password reference (op://<vault>/<item>/<field>); the \
         only literal admitted is a loopback URL, for rehearsal and localnet."
    )
}

/// Append `--account <account>` to `args` when an account is named.
fn with_account<'a>(mut args: Vec<&'a str>, account: Option<&'a str>) -> Vec<&'a str> {
    if let Some(account) = account {
        args.extend(["--account", account]);
    }
    args
}

/// `op read` the reference, sign out, then admit only an `https://` result.
fn dereference(
    reference: &str,
    account: Option<&str>,
    op: &mut impl FnMut(&[&str]) -> io::Result<OpOutput>,
    warn: &mut impl FnMut(&str),
) -> Result<String> {
    let read = op(&with_account(vec!["read", reference], account));
    // Sign out whenever `op` ran at all, so a failed read leaves no
    // authorization behind either.
    let spawned = !matches!(&read, Err(e) if e.kind() == io::ErrorKind::NotFound);
    if spawned {
        match op(&with_account(vec!["signout"], account)) {
            Ok(out) if out.success => {}
            _ => warn(
                "warning: `op signout` failed — the CLI's authorization idles out on its own \
                 in ten minutes",
            ),
        }
    }
    let unread = |why: String| {
        anyhow!("{why}; could not read rpc_url's 1Password reference — refusing (no fallback)")
    };
    let out = read.map_err(|e| match e.kind() {
        io::ErrorKind::NotFound => unread("`op` is not installed or not on PATH".into()),
        io::ErrorKind::TimedOut => unread(format!(
            "`op read` timed out after {} s",
            OP_TIMEOUT.as_secs()
        )),
        _ => unread(format!("`op read` could not run: {e}")),
    })?;
    if !out.success {
        return Err(unread("`op read` failed (its error is above)".into()));
    }
    let url = String::from_utf8(out.stdout)
        .ok()
        .map(|s| s.trim().to_string())
        .unwrap_or_default();
    if url.is_empty() {
        bail!("rpc_url's 1Password reference resolved to an empty value — refused");
    }
    if !url.starts_with("https://") {
        bail!(
            "rpc_url's 1Password reference resolved to something that is not an https:// URL \
             — refused, and the value is not printed"
        );
    }
    Ok(url)
}

/// Run `op` with `args` as a direct subprocess: fixed arguments, no shell, and
/// [`OP_TIMEOUT`] as the bound. Stdin and stderr are the terminal's, so the
/// CLI's prompt and its errors reach the operator; stdout is captured, since
/// for `op read` it is the secret.
pub fn run_op(args: &[&str]) -> io::Result<OpOutput> {
    let mut child = Command::new("op")
        .args(args)
        .stdin(Stdio::inherit())
        .stdout(Stdio::piped())
        .stderr(Stdio::inherit())
        .spawn()?;
    let mut stdout = child.stdout.take().expect("stdout is piped");
    // Drained on its own thread so a large write cannot block `op` on a full
    // pipe, and returned over a channel so the deadline bounds the read too: a
    // descendant of `op` can inherit the pipe and hold it open after `op`
    // itself exits.
    let (tx, rx) = mpsc::channel();
    thread::spawn(move || {
        let mut buf = Vec::new();
        let _ = tx.send(stdout.read_to_end(&mut buf).map(|_| buf));
    });
    let deadline = Instant::now() + OP_TIMEOUT;
    let timed_out = || io::Error::new(io::ErrorKind::TimedOut, "op timed out");
    let status = loop {
        let waited = child.try_wait();
        if let Ok(Some(status)) = waited {
            break status;
        }
        if waited.is_err() || Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err(waited.err().unwrap_or_else(timed_out));
        }
        thread::sleep(Duration::from_millis(50));
    };
    let remaining = deadline.saturating_duration_since(Instant::now());
    let stdout = match rx.recv_timeout(remaining) {
        Ok(read) => read?,
        Err(mpsc::RecvTimeoutError::Timeout) => return Err(timed_out()),
        Err(mpsc::RecvTimeoutError::Disconnected) => {
            return Err(io::Error::other("the op stdout reader panicked"))
        }
    };
    Ok(OpOutput {
        success: status.success(),
        stdout,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const REFERENCE: &str = "op://Vault/Item/url";
    const KEYED: &str = "https://mainnet.example-rpc.com/?api-key=SUPERSECRET";

    /// Run [`resolve`] over a scripted `op`: `read` answers the read, and the
    /// signout succeeds unless `signout_ok` is false.
    fn run(
        value: &str,
        account: Option<&str>,
        read: impl Fn() -> io::Result<OpOutput>,
        signout_ok: bool,
    ) -> (Result<String>, Vec<Vec<String>>, Vec<String>) {
        let mut calls = Vec::new();
        let mut warnings = Vec::new();
        let result = resolve(
            value,
            account,
            || Ok(()),
            |args: &[&str]| {
                calls.push(args.iter().map(|a| a.to_string()).collect());
                if args[0] == "read" {
                    read()
                } else {
                    Ok(OpOutput {
                        success: signout_ok,
                        stdout: Vec::new(),
                    })
                }
            },
            |line: &str| warnings.push(line.to_string()),
        );
        (result, calls, warnings)
    }

    fn printed(url: &str) -> impl Fn() -> io::Result<OpOutput> + '_ {
        move || {
            Ok(OpOutput {
                success: true,
                stdout: format!("{url}\n").into_bytes(),
            })
        }
    }

    fn no_op() -> io::Result<OpOutput> {
        panic!("op must not run")
    }

    #[test]
    fn a_reference_is_read_then_signed_out_with_the_account() {
        let (url, calls, warnings) = run(REFERENCE, Some("acct"), printed(KEYED), true);
        assert_eq!(url.unwrap(), KEYED);
        assert_eq!(
            calls,
            vec![
                vec!["read", REFERENCE, "--account", "acct"],
                vec!["signout", "--account", "acct"],
            ]
        );
        assert!(warnings.is_empty());
    }

    #[test]
    fn a_failed_signout_is_a_warning_not_a_refusal() {
        let (url, _, warnings) = run(REFERENCE, None, printed(KEYED), false);
        assert_eq!(url.unwrap(), KEYED);
        assert!(warnings[0].contains("op signout"), "{warnings:?}");
    }

    #[test]
    fn the_agent_shell_refusal_runs_before_anything_else() {
        for value in [REFERENCE, KEYED] {
            let err = resolve(
                value,
                None,
                || bail!("agent shell"),
                |_: &[&str]| no_op(),
                |_: &str| panic!("nothing to warn about"),
            )
            .unwrap_err();
            assert_eq!(err.to_string(), "agent shell");
        }
    }

    #[test]
    fn a_literal_url_is_refused_without_being_echoed() {
        for value in [
            KEYED,
            "http://mainnet.example-rpc.com/SUPERSECRET",
            "https://api.mainnet-beta.solana.com",
            "SUPERSECRET",
        ] {
            let (result, calls, _) = run(value, None, no_op, true);
            let err = format!("{:#}", result.unwrap_err());
            assert!(err.contains("never typed"), "{value}: {err}");
            assert!(!err.contains("SUPERSECRET"), "echoed the value: {err}");
            assert!(calls.is_empty(), "1Password is not touched for a literal");
        }
    }

    #[test]
    fn a_loopback_url_needs_no_1password() {
        for value in ["http://127.0.0.1:8899", "http://localhost:8899/"] {
            let (url, calls, _) = run(value, None, no_op, true);
            assert_eq!(url.unwrap(), value);
            assert!(calls.is_empty());
        }
    }

    #[test]
    fn every_op_failure_refuses_with_no_fallback() {
        type Read = Box<dyn Fn() -> io::Result<OpOutput>>;
        let failures: [(&str, Read); 4] = [
            (
                "exit",
                Box::new(|| {
                    Ok(OpOutput {
                        success: false,
                        stdout: Vec::new(),
                    })
                }),
            ),
            ("timeout", Box::new(|| Err(io::ErrorKind::TimedOut.into()))),
            ("missing", Box::new(|| Err(io::ErrorKind::NotFound.into()))),
            (
                "other",
                Box::new(|| Err(io::ErrorKind::PermissionDenied.into())),
            ),
        ];
        for (name, read) in failures {
            let (result, calls, _) = run(REFERENCE, None, read, true);
            let err = format!("{:#}", result.unwrap_err());
            assert!(err.contains("no fallback"), "{name}: {err}");
            let signed_out = calls.iter().any(|c| c[0] == "signout");
            assert_eq!(signed_out, name != "missing", "{name}: {calls:?}");
        }
    }

    #[test]
    fn a_non_https_or_empty_result_is_refused_without_being_printed() {
        for value in ["", "   ", "http://SUPERSECRET.example.com", "SUPERSECRET"] {
            let (result, _, _) = run(REFERENCE, None, printed(value), true);
            let err = format!("{:#}", result.unwrap_err());
            assert!(err.contains("refused"), "{value:?}: {err}");
            assert!(!err.contains("SUPERSECRET"), "printed the value: {err}");
        }
    }
}
