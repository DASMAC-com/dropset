//! Application state and the synchronous event loop.
//!
//! The loop mirrors the `anchor debugger`'s: draw, then service input with a
//! burst-drain so a held key collapses into one render. On top of that it
//! also drains background-job events and re-polls on-chain state on a timer
//! (or immediately when a job signals a change), so the panel tracks the
//! validator without a blocking read. A `TerminalGuard` restores the
//! terminal on the way out; the owned [`Validator`] kills the child and
//! wipes its temp ledger on `Drop`, so quitting leaves no orphan.

// cspell:word bootstrappable
// cspell:word pasteable
// cspell:word RAII

use crate::accounts::{self, ChainState, Liveness};
use crate::action::{self, Action, JobContext};
use crate::bot::{self, BotManager};
use crate::chain;
use crate::cluster::{Cluster, Identity};
use crate::explorer;
use crate::fair;
use crate::fills;
use crate::job::{JobEvent, Logger};
use crate::leader::{self, LeaderOp, Ticket};
use crate::market;
use crate::naming;
use crate::passive;
use crate::rotate;
use crate::ui;
use crate::validator::Validator;
use anyhow::Result;
use crossterm::{
    event::{
        self, DisableMouseCapture, EnableMouseCapture, Event, KeyCode, KeyEvent, KeyEventKind,
        KeyModifiers, MouseButton, MouseEvent, MouseEventKind,
    },
    execute,
    terminal::{disable_raw_mode, enable_raw_mode, EnterAlternateScreen, LeaveAlternateScreen},
};
use dropset_sdk::matching::SwapSide;
use dropset_sdk::types::FillEvent;
use ratatui::{
    backend::CrosstermBackend,
    layout::{Position, Rect},
    widgets::ListState,
    Terminal,
};
use solana_client::rpc_client::RpcClient;
use solana_native_token::LAMPORTS_PER_SOL;
use solana_pubkey::Pubkey;
use solana_signer::Signer;
use std::collections::{BTreeSet, VecDeque};
use std::fs::File;
use std::io::{self, Write};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::mpsc::{self, Receiver, Sender};
use std::time::{Duration, Instant};

/// Re-poll on-chain state at least this often, even with no job activity.
const REFRESH_INTERVAL: Duration = Duration::from_millis(700);
/// The interval poll on mainnet, where one poll (a program scan among it)
/// outlasts [`REFRESH_INTERVAL`] and freezes the keys while it runs.
const MAINNET_REFRESH_INTERVAL: Duration = Duration::from_secs(30);

/// Whether this tick runs the chain poll — see [`App::maybe_refresh`].
///
/// Off mainnet a forced poll runs at once and the interval is
/// [`REFRESH_INTERVAL`], whatever else is going on. On mainnet the poll runs
/// on the UI thread and is slow, so it waits out an open prompt and the tick a
/// job's `Done` was drained on (the result line is drawn first), holds a
/// forced poll while a job runs (its `Done` forces the one poll it costs), and
/// otherwise runs every [`MAINNET_REFRESH_INTERVAL`]. A held poll is never
/// dropped: `forced` stays set until a poll runs.
fn poll_due(
    cluster: Cluster,
    forced: bool,
    elapsed: Duration,
    prompt_open: bool,
    job_running: bool,
    job_just_finished: bool,
) -> bool {
    if !cluster.is_mainnet() {
        return forced || elapsed >= REFRESH_INTERVAL;
    }
    if prompt_open || job_just_finished {
        return false;
    }
    (forced && !job_running) || elapsed >= MAINNET_REFRESH_INTERVAL
}

/// Keep the last good market list when a mainnet poll comes back with none —
/// a failed program scan reads as an empty list, which would blank the panes
/// and make `c` refuse with no market selected. Only when `previous` had
/// markets: with no good list yet there is nothing to keep. Returns whether
/// `next` now carries a stale list.
fn carry_markets(
    cluster: Cluster,
    previous: Vec<accounts::MarketView>,
    next: &mut ChainState,
) -> bool {
    if !cluster.is_mainnet() || !next.markets.is_empty() || previous.is_empty() {
        return false;
    }
    next.markets = previous;
    true
}

/// The status-line note on the snapshot's age, and whether its market list
/// is a stale carry (see [`carry_markets`]). Empty before the first poll.
fn snapshot_label(age: Option<Duration>, stale: bool) -> String {
    let Some(age) = age else {
        return String::new();
    };
    // Short, so a narrow terminal's title cut does not drop it.
    let stale = if stale {
        " · STALE markets (last scan empty)"
    } else {
        ""
    };
    format!(" · snapshot {}s old{stale} ", age.as_secs())
}
/// How many log lines to retain.
const LOG_CAPACITY: usize = 1_000;
/// How many recent fills to retain across all markets — the fills pane shows a
/// per-market slice of this ring, newest first.
const FILLS_CAPACITY: usize = 500;
/// Longest swap-amount the taker can type, in digits — bounded so the entered
/// value always parses as a `u64` (its max is 20 digits).
const MAX_AMOUNT_DIGITS: usize = 18;
/// eCLOB widen / tighten step, in bps of bid-ask spread — `w` adds it, `n`
/// subtracts it, rebuilding the ladder at the new spread.
const SPREAD_STEP_BPS: u32 = 5;
/// Clamp on the manually-stepped spread so it stays a sane, encodable book.
const MIN_SPREAD_BPS: u32 = 5;
const MAX_SPREAD_BPS: u32 = 1_000;

/// Kind of a log line — drives its color.
#[derive(Clone, Copy)]
pub enum LogKind {
    Info,
    Ok,
    Err,
}

/// One compute-units row: the operation label, its latest measured cost, the
/// signature of the transaction that produced it (the explorer link), and when
/// it was recorded (`HH:MM:SS`).
pub(crate) struct CuRow {
    pub(crate) label: String,
    pub(crate) units: u64,
    pub(crate) signature: String,
    pub(crate) time: String,
}

/// One recent fill for the fills pane: when the TUI observed it (`HH:MM:SS`),
/// the signature of the swap that produced it (the explorer link), and the
/// decoded event.
pub(crate) struct FillRow {
    pub(crate) time: String,
    pub(crate) signature: String,
    pub(crate) event: FillEvent,
}

/// The open leader deposit / withdraw prompt (see [`crate::leader`]).
///
/// Two stages, and the second is the gate: nothing is sent until the operator
/// has seen the sized ticket — fresh amounts, bounds and signer — and typed the
/// whole word `yes` over it, on localnet too, so the flow practiced on the
/// demo is the one that runs on mainnet. In-panel rather than the launch gate's
/// stdin read, which cannot run once the alternate screen owns the terminal.
pub enum LeaderPrompt {
    /// Typing the amount — whole quote units, or a percentage of the stake.
    Amount { op: LeaderOp, buf: String },
    /// The sized ticket on screen; typing the confirmation word.
    Confirm { ticket: Box<Ticket>, buf: String },
}

/// The open passive-ladder prompt (see [`crate::passive`]) — the same two
/// stages as [`LeaderPrompt`], with a parameter form in place of the amount.
pub enum PassivePrompt {
    /// Editing the ladder and its center.
    Form(passive::Form),
    /// The previewed ticket on screen; typing the confirmation word.
    Confirm {
        ticket: Box<passive::Ticket>,
        buf: String,
    },
}

/// The open name prompt (see [`crate::naming`]) — the same two stages as
/// [`LeaderPrompt`], with the name form in place of the amount. The create
/// name has no confirm stage of its own: on mainnet the ceremony plan,
/// which names the vault, is its confirmation; on localnet the step runs.
pub enum NamePrompt {
    /// Editing the name (and, for the override, the vault and the lock).
    Form(naming::Form),
    /// The sized rename or override on screen; typing the confirmation word.
    Confirm {
        ticket: Box<naming::Ticket>,
        buf: String,
    },
}

/// The open leader-rotation prompt (see [`crate::rotate`]) — the same two
/// stages as [`LeaderPrompt`], with the incoming key in place of the amount.
pub enum RotatePrompt {
    /// Typing the new leader's key.
    Form(rotate::Form),
    /// The sized rotation on screen; typing the confirmation word.
    Confirm {
        ticket: Box<rotate::Ticket>,
        buf: String,
    },
}

/// The open ceremony prompt: a mainnet ceremony step's plan — its dry run,
/// read fresh from the chain — under the typed-`yes` line. One per step, so a
/// publish, an init and each roster pass are each confirmed on their own.
pub struct CeremonyPrompt {
    pub action: Action,
    pub plan: Vec<String>,
    /// An emergency action's vaults, as `plan` lists them — all its job may
    /// touch, once confirmed, on every market the plan read.
    pub planned: Option<crate::emergency::Planned>,
    /// The create-vault step's typed name, which its job is sent with.
    pub vault_name: Option<String>,
    pub buf: String,
}

/// The longest confirmation word the prompt accepts — room for `yes` and a
/// typo, not for a paste.
const MAX_CONFIRM_CHARS: usize = 8;

/// Whether the loop should keep running.
#[derive(PartialEq, Eq, Debug)]
enum Flow {
    Continue,
    Quit,
    /// A quit held back by a warning the operator has not yet seen.
    Held,
}

/// How long after a held quit settles a quit press still counts as the held
/// key's auto-repeat. Without keyboard-enhancement flags a held `q` repeats
/// as plain presses, the first one after the terminal's initial repeat delay:
/// a few hundred ms by default, X11's 660 ms the longest common default. One
/// second clears that with margin, and a deliberate second press, made after
/// reading the warning, comes later anyway.
const QUIT_HOLD_OFF: Duration = Duration::from_secs(1);

/// The longest pause between two quit presses that still reads as repeat.
/// Default repeat rates send one every 30–50 ms, and 150 ms is three times
/// the slowest. A repeat press restarts it, so a key held for any length
/// never confirms; the confirmation is the first press after a pause this
/// long. A repeat rate set slower than this can still slip through.
const QUIT_REPEAT_GAP: Duration = Duration::from_millis(150);

/// The two-press quit: a quit with a warning to give is held once, and the
/// next quit — with no other event between, and not the held key's
/// auto-repeat (see [`QUIT_HOLD_OFF`] and [`QUIT_REPEAT_GAP`]) — exits anyway.
#[derive(Default)]
struct QuitGuard {
    held: Option<HeldQuit>,
}

/// The instants a held quit reads a repeat by.
struct HeldQuit {
    /// When the hold settled: its warning read and the burst behind it
    /// dropped.
    since: Instant,
    /// The latest quit press the hold has seen, or `since` when none.
    last: Instant,
}

impl QuitGuard {
    /// The warning this quit is held back with, or `None` to exit. `warning`
    /// runs only on a first quit, never on the second press.
    fn quit(&mut self, now: Instant, warning: impl FnOnce() -> Option<String>) -> Option<String> {
        if self.held.take().is_some() {
            return None;
        }
        let held = warning();
        if held.is_some() {
            self.held = Some(HeldQuit {
                since: now,
                last: now,
            });
        }
        held
    }

    /// Restart a held quit's clocks at `now`, once its warning's balance
    /// reads have finished and the burst buffered behind them is dropped:
    /// the gaps count from the end of what the loop discarded.
    fn settle(&mut self, now: Instant) {
        if let Some(h) = &mut self.held {
            h.since = now;
            h.last = now;
        }
    }

    /// Discount `busy` — time the loop spent drawing or polling the chain
    /// rather than reading keys — from a held quit's repeat gap. A repeat
    /// buffered behind a slow refresh is read late, and would otherwise
    /// look like a fresh press after a pause; the gap counts listening time
    /// only.
    fn pause(&mut self, busy: Duration) {
        if let Some(h) = &mut self.held {
            h.last += busy;
        }
    }

    /// Re-arm the warning: an event other than quit came between.
    fn stand_down(&mut self) {
        self.held = None;
    }

    /// Classify `ev` (see [`classify_quit`]) at `now` and stand a held quit
    /// down on anything but a quit or an ignored event. A quit press inside
    /// the hold-off or the repeat gap is the held key repeating: ignored, and
    /// the gap restarts from it. `in_prompt` is whether a prompt owns the
    /// keys.
    fn on_event(&mut self, ev: &Event, in_prompt: bool, now: Instant) -> QuitEvent {
        let class = classify_quit(ev, in_prompt, self.held.is_some());
        if class == QuitEvent::Other {
            self.stand_down();
        } else if let (QuitEvent::Quit, Some(h)) = (&class, &mut self.held) {
            let repeat = now.saturating_duration_since(h.since) < QUIT_HOLD_OFF
                || now.saturating_duration_since(h.last) < QUIT_REPEAT_GAP;
            h.last = now;
            if repeat {
                return QuitEvent::Ignore;
            }
        }
        class
    }
}

/// What an event means to the [`QuitGuard`].
#[derive(PartialEq, Eq, Debug)]
enum QuitEvent {
    /// Neither quits nor re-arms. A key release or repeat — only reported
    /// once keyboard-enhancement flags are on, where a release would
    /// otherwise count as the second press — a mouse event other than a
    /// button press (with mouse capture on, a pointer nudge between the two
    /// presses would otherwise re-arm the hold), or a held quit's own
    /// auto-repeat, which arrives as a plain press without those flags.
    Ignore,
    /// A quit press on the dashboard.
    Quit,
    /// Anything else — a prompt's keys, the dashboard's other keys, a click,
    /// a resize or focus event — which re-arms a held quit.
    Other,
}

/// Classify `ev` for the quit guard. `in_prompt` is whether a prompt owns the
/// keys (there `q` and Esc edit or cancel it, never quit); `held` is whether
/// a quit is held. Esc on a held quit cancels it rather than counting as the
/// second press, so only `q` or Ctrl-C exits with a kept writer's lamports.
fn classify_quit(ev: &Event, in_prompt: bool, held: bool) -> QuitEvent {
    let k = match ev {
        Event::Key(k) => k,
        Event::Mouse(m) if !matches!(m.kind, MouseEventKind::Down(_)) => {
            return QuitEvent::Ignore;
        }
        _ => return QuitEvent::Other,
    };
    if k.kind != KeyEventKind::Press {
        return QuitEvent::Ignore;
    }
    let ctrl_c = k.modifiers.contains(KeyModifiers::CONTROL) && k.code == KeyCode::Char('c');
    let quit = match k.code {
        KeyCode::Char('q') => true,
        KeyCode::Esc => !held,
        _ => ctrl_c,
    };
    if quit && !in_prompt {
        QuitEvent::Quit
    } else {
        QuitEvent::Other
    }
}

/// The whole TUI.
pub struct App {
    pub(crate) ctx: JobContext,
    /// The spawned `solana-test-validator` — `None` in mainnet mode, where
    /// this process connects to a chain it does not own. Optional rather than
    /// a second `App` type because everything else about the panel is
    /// identical, and the compiler then forces every use through a `match`
    /// (spawn, wipe, drop) instead of leaving a validator call reachable on a
    /// path that has none.
    pub(crate) validator: Option<Validator>,
    pub(crate) client: RpcClient,
    pub(crate) chain: ChainState,
    pub(crate) menu: ListState,
    pub(crate) log: VecDeque<(LogKind, String)>,
    pub(crate) job_running: bool,
    /// Measured compute-unit cost per operation, in first-seen order — one row
    /// per `label`, updated in place when an operation runs again. Each row also
    /// carries the signature and timestamp of the latest transaction for that
    /// operation, which the CU pane links to the explorer (so re-running e.g. a
    /// repeg refreshes the link to the newest `set_reference_price` tx). Drives
    /// the CU pane.
    pub(crate) cu: Vec<CuRow>,
    /// Path the log is mirrored to on disk (shown in the log pane title).
    pub(crate) log_path: PathBuf,
    /// The swapper / taker (`FFFF`) pubkey, resolved once at startup, so each
    /// poll can read its holdings for the accounts pane. `None` if the role
    /// key can't be loaded.
    swapper: Option<Pubkey>,
    /// Known mint → ticker, resolved once at startup from the cluster's
    /// roster (localnet keypairs or mainnet addresses), so the accounts pane
    /// can name a discovered market's coins (the chain scan only yields mint
    /// pubkeys).
    pub(crate) mint_symbols: Vec<(Pubkey, &'static str)>,
    /// The roster's market PDAs, resolved once at startup and stamped onto
    /// every poll so the phase measures progress against what should exist.
    roster_markets: Vec<Pubkey>,
    /// The session's vault leader (localnet's committed role key, or the
    /// operator's), stamped onto every poll beside `roster_markets` so the
    /// vault phases count only this leader's vaults. Every roster pair shares
    /// one leader on both clusters, so the first pair's answers for all.
    /// `None` when the session has no leader key (a watch-only mainnet
    /// launch) — see [`App::session_leader`].
    roster_leader: Option<Pubkey>,
    /// The session's vault quote authority (localnet's committed leader, or
    /// the operator's quote key): the passive ladder finds and signs for its
    /// vault by it. `None` on a watch-only mainnet session.
    roster_quote: Option<Pubkey>,
    /// The fair-price database a blank passive center seeds from, when
    /// [`fair::DATABASE_URL_ENV`] names one.
    fair_db: Option<fair::FairDb>,
    /// Which chain is behind the endpoint. A mainnet session starts
    /// [`Identity::Verified`] (its genesis was checked at launch); a localnet
    /// one starts [`Identity::Unchecked`] and is classified on the first poll
    /// that reaches a chain. Writes are refused until it is verified.
    pub(crate) identity: Identity,
    /// Index into [`ChainState::markets`] of the market whose order book and
    /// accounts are shown — the "which bot's book am I looking at" selection,
    /// moved with `[` / `]`.
    pub(crate) selected_market: usize,
    /// Whether the selection still follows the launch default
    /// ([`market::DEFAULT_MARKET_SYMBOL`]). While it does, every refresh
    /// re-resolves that market's index, because the selection is an index into
    /// an alphabetical list: a bootstrap brings the markets up one at a time,
    /// and each one that sorts ahead of the default shifts it. Dropped only
    /// when the operator moves the selection, so it never overrides a pick.
    follow_default_market: bool,
    /// Whole units of the input token a probe swap spends — quote units on a
    /// Buy, base units on a Sell — editable by the taker via the amount input
    /// (`a`). Seeded from [`action::DEFAULT_PROBE_UNITS`].
    pub(crate) swap_units: u64,
    /// Which side a probe swap (`s`) takes: `Buy` pays quote and receives base,
    /// `Sell` pays base and receives quote. Flipped with `S`; defaults to `Buy`.
    pub(crate) swap_side: SwapSide,
    /// When set, the taker is typing a new swap amount — the digits entered so
    /// far. While it is `Some`, keystrokes edit this buffer and the normal
    /// keybinds are suppressed, so a digit types a number rather than firing a
    /// menu action; Enter commits it to `swap_units`, Esc cancels.
    pub(crate) amount_input: Option<String>,
    /// The open leader deposit / withdraw prompt, if any. Like
    /// `amount_input`, it takes every keystroke while open.
    pub(crate) leader_prompt: Option<LeaderPrompt>,
    /// The open passive-ladder prompt, if any — takes every keystroke while
    /// open.
    pub(crate) passive_prompt: Option<PassivePrompt>,
    /// The open name prompt, if any — takes every keystroke while open.
    pub(crate) name_prompt: Option<NamePrompt>,
    /// The open leader-rotation prompt, if any — takes every keystroke while
    /// open.
    pub(crate) rotate_prompt: Option<RotatePrompt>,
    /// The open ceremony prompt, if any — takes every keystroke while open.
    pub(crate) ceremony_prompt: Option<CeremonyPrompt>,
    /// The kept-writer warning's hold on the quit (see [`App::request_quit`]).
    quit: QuitGuard,
    /// Each market's posture: an active one is seeded for and run by its
    /// maker bot, a passive one is seeded with the passive book and never
    /// spawns one. `P` flips the selected market's.
    pub(crate) postures: market::Postures,
    /// The per-market maker-bot child processes the operator starts and stops.
    pub(crate) bots: BotManager,
    /// The per-market taker-bot child processes — opt-in, off by default. The
    /// operator flips one on to give the selected book organic flow during a
    /// walkthrough; keyed by symbol like [`App::bots`], so a market's maker and
    /// taker are tracked independently.
    pub(crate) takers: BotManager,
    /// Address click targets for the accounts pane, rebuilt by [`ui::draw`]
    /// each frame: a left-click inside one of these rectangles opens that
    /// account in the explorer.
    pub(crate) click_targets: Vec<(Rect, Pubkey)>,
    /// Transaction click targets for the CU and fills panes, rebuilt by
    /// [`ui::draw`] each frame: a left-click inside one of these rectangles
    /// opens that transaction in the explorer.
    pub(crate) tx_targets: Vec<(Rect, String)>,
    /// Recent decoded fills across every market (newest at the back), fed by
    /// the [`fills`] subscription thread. The fills pane renders the slice for
    /// the selected market; the ring is trimmed to [`FILLS_CAPACITY`].
    pub(crate) fills: VecDeque<FillRow>,
    tx: Sender<JobEvent>,
    rx: Receiver<JobEvent>,
    /// Append handle for the on-disk log mirror, if it opened.
    log_file: Option<File>,
    last_refresh: Instant,
    /// When the shown snapshot was polled; `None` before the first poll.
    snapshot_at: Option<Instant>,
    /// The shown market list is a carry from an earlier poll, the latest scan
    /// having found none (see [`carry_markets`]).
    snapshot_stale: bool,
    dirty: bool,
    /// Markets the maker reported as quoting on a **pinned** basis — no
    /// independent source prices the token, so the mid rests on the FX anchor
    /// alone. A standing advisory, not a fault.
    pub(crate) unverified_markets: BTreeSet<String>,
    /// Markets whose *first* observed basis fell outside the sane band, which
    /// points at a feed/config mismatch rather than a peg event.
    pub(crate) basis_config_suspects: BTreeSet<String>,
    /// The current eCLOB manual bid-ask spread (bps) the widen / tighten
    /// controls step. Seeded at the default; `w` / `n` step it by
    /// [`SPREAD_STEP_BPS`] and rebuild the ladder at the new spread.
    spread_bps: u32,
    /// One-shot: when set (via `run`'s `auto_bootstrap`, the turnkey `make demo`
    /// path), the loop fires "Bootstrap all" once as soon as the fresh localnet
    /// is ready, then clears it — so a later wipe / teardown does *not*
    /// re-bootstrap on its own; the operator re-runs it by hand.
    auto_bootstrap: bool,
}

impl App {
    /// Build the app, spawning a validator only when this session owns one.
    ///
    /// On localnet a `solana-test-validator` is spawned and `ctx.rpc_url` is
    /// overwritten with its URL — the panel drives a ledger it created. On
    /// mainnet nothing is spawned and `ctx.rpc_url` is left exactly as the
    /// caller resolved it, because that endpoint has already been verified
    /// against the expected genesis hash and must not be second-guessed here.
    pub fn new(mut ctx: JobContext) -> Result<Self> {
        // Ahead of the validator, so a misconfigured URL fails the launch
        // before anything is spawned.
        let fair_db = fair::FairDb::from_env()?;
        let validator = match ctx.cluster {
            Cluster::Localnet => {
                let v = Validator::spawn()?;
                ctx.rpc_url = v.rpc_url().to_string();
                Some(v)
            }
            Cluster::Mainnet => None,
        };
        let client = chain::rpc(&ctx.rpc_url);
        let (tx, rx) = mpsc::channel();
        let mut menu = ListState::default();
        menu.select(Some(0));
        // Mirror the log to a fresh file so the full (untruncated) output —
        // RPC errors included — survives outside the scrollback.
        let log_path = std::env::temp_dir().join("dropset-tui.log");
        let log_file = File::create(&log_path).ok();
        // Resolve the swapper (FFFF) once — used to read its holdings each poll.
        let swapper = market::taker(&ctx.repo_root).ok().map(|k| k.pubkey());
        // Resolve the known mint tickers once — used to label the accounts pane.
        let mint_symbols = market::mint_symbols(&ctx.repo_root, ctx.cluster);
        let roster_markets = market::roster_markets(&ctx.repo_root, ctx.cluster);
        let roster = market::roster(ctx.cluster).first();
        let roster_leader = roster
            .and_then(|c| market::leader(&ctx.repo_root, c, ctx.leader.as_ref()).ok())
            .map(|k| k.pubkey());
        let roster_quote = roster
            .and_then(|c| market::quote_authority(&ctx.repo_root, c, ctx.quote.as_ref()).ok())
            .map(|k| k.pubkey());
        let identity = if ctx.cluster.is_mainnet() {
            Identity::Verified
        } else {
            Identity::Unchecked
        };
        let postures = market::Postures::for_roster(ctx.cluster);
        Ok(Self {
            ctx,
            validator,
            client,
            chain: ChainState::default(),
            menu,
            log: VecDeque::new(),
            job_running: false,
            cu: Vec::new(),
            log_path,
            swapper,
            mint_symbols,
            roster_markets,
            roster_leader,
            roster_quote,
            fair_db,
            identity,
            selected_market: 0,
            follow_default_market: true,
            swap_units: action::DEFAULT_PROBE_UNITS,
            swap_side: SwapSide::Buy,
            amount_input: None,
            leader_prompt: None,
            passive_prompt: None,
            name_prompt: None,
            rotate_prompt: None,
            ceremony_prompt: None,
            quit: QuitGuard::default(),
            postures,
            bots: BotManager::new(),
            takers: BotManager::new(),
            click_targets: Vec::new(),
            tx_targets: Vec::new(),
            fills: VecDeque::new(),
            tx,
            rx,
            log_file,
            // Force an immediate first poll.
            last_refresh: Instant::now() - REFRESH_INTERVAL,
            snapshot_at: None,
            snapshot_stale: false,
            dirty: true,
            unverified_markets: BTreeSet::new(),
            basis_config_suspects: BTreeSet::new(),
            spread_bps: market::DEFAULT_SPREAD_BPS,
            auto_bootstrap: false,
        })
    }

    /// Run the event loop until the user quits. `auto_bootstrap` fires
    /// "Bootstrap all" once, as soon as the fresh localnet is ready — the
    /// turnkey `make demo` path; a plain `make tui` leaves it `false` so the
    /// operator drives the numbered steps by hand.
    pub fn run(&mut self, auto_bootstrap: bool) -> Result<()> {
        self.auto_bootstrap = auto_bootstrap;
        // Mainnet skips the validator log line, the explorer container and the
        // airdrops. The airdrop in particular is not merely useless there — it
        // would hammer the endpoint with faucet requests that can only fail,
        // and `chain::airdrop` retries each one past a rate-limit window.
        //
        // The fills subscription below is deliberately NOT skipped: it is
        // read-only and a live fills pane is worth having on mainnet. Be honest
        // about its limit, though, since the reasoning above half applies to it
        // too — its endpoint is derived by swapping the http scheme for ws,
        // which is often not a paid provider's websocket host, and its
        // reconnect loop discards every error. So on mainnet it may retry
        // silently forever and leave the pane empty. Surfacing that first
        // failure belongs with the rest of the mainnet observability work.
        if self.ctx.cluster.is_mainnet() {
            self.log(
                LogKind::Info,
                format!(
                    "Connected to {} — no validator spawned; the menu runs the \
                     existence-checked ceremony only.",
                    self.ctx.cluster.label()
                ),
            );
        } else {
            self.log(LogKind::Info, "Starting solana-test-validator…".to_string());
            self.start_explorer();
            self.start_airdrops();
        }
        // Watch the program's fills so the recent-fills pane fills in as swaps
        // land — survives a wipe by reconnecting to the respawned validator.
        fills::spawn(self.ctx.rpc_url.clone(), self.ctx.cluster, self.tx.clone());
        let backend = CrosstermBackend::new(io::stdout());
        let terminal = Terminal::new(backend)?;
        let mut guard = TerminalGuard::new(terminal);

        let mut busy_since = Instant::now();
        loop {
            guard.term.draw(|f| ui::draw(f, self))?;
            // The draw and the last tick's work — a synchronous chain poll
            // among it — read no keys, so a held quit's repeat gap skips them.
            self.quit.pause(busy_since.elapsed());

            if event::poll(Duration::from_millis(100))? {
                // Block for the first event, then drain the burst crossterm
                // buffered (held j/k) so it collapses into one render.
                let mut flow = self.handle_event(event::read()?, Instant::now());
                let mut drained = 0;
                while flow == Flow::Continue && drained < 256 && event::poll(Duration::ZERO)? {
                    flow = self.handle_event(event::read()?, Instant::now());
                    drained += 1;
                }
                if flow == Flow::Quit {
                    break;
                }
                // Drop the rest of a burst a warning held the quit in — a
                // second `q` typed during the balance reads must not exit
                // before the warning is drawn — and start the hold's repeat
                // gaps from here, so a held `q` still repeating past the
                // drain is discarded too.
                if flow == Flow::Held {
                    while event::poll(Duration::ZERO)? {
                        event::read()?;
                    }
                    self.quit.settle(Instant::now());
                }
            }

            busy_since = Instant::now();
            let job_finished = self.drain_jobs();
            self.maybe_refresh(job_finished);
            self.maybe_auto_bootstrap();
        }
        Ok(())
    }

    /// Fire "Bootstrap all" once when the turnkey `auto_bootstrap` is armed and
    /// the fresh localnet is ready for it (validator up, nothing yet deployed).
    /// Clears the flag on the first fire, so a later wipe / teardown — which
    /// returns to a bootstrappable phase — does not silently re-bootstrap; the
    /// operator re-runs it by hand. Waits out the `job_running` slot and the
    /// pre-validator phase by simply retrying on the next tick.
    fn maybe_auto_bootstrap(&mut self) {
        // The cluster gate is checked here as well as at launch: "disabled by
        // construction" has to mean the loop cannot fire it, not merely that
        // the entry point refuses to arm it. Two cheap checks are worth more
        // than one, for a path that would deploy a program with real funds.
        // Waits for the identity check too, rather than firing into its
        // refusal: the flag is cleared on the first fire, so a fire that a
        // still-unverified identity refused would lose the turnkey bootstrap
        // for the whole session.
        if self.auto_bootstrap
            && !self.job_running
            && self.identity == Identity::Verified
            && Action::BootstrapAll.available_on(self.ctx.cluster)
            && Action::BootstrapAll.enabled(self.chain.phase(), self.ctx.cluster)
        {
            self.auto_bootstrap = false;
            self.run_action(Action::BootstrapAll);
        }
    }

    /// Bring the local explorer container up on a background thread, so it is
    /// serving by the time the operator opens it. Streams its output into the
    /// log without occupying the single-job slot, so bootstrapping stays
    /// available while the (first-time) image builds.
    fn start_explorer(&self) {
        let log = Logger::new(self.tx.clone());
        let repo_root = self.ctx.repo_root.clone();
        let status = self.ctx.explorer_state.clone();
        let lock = self.ctx.explorer_lock.clone();
        std::thread::spawn(move || {
            explorer::start_in_background(&log, &repo_root, &status, &lock);
        });
    }

    /// Pre-fund the admin (every bootstrap tx's fee payer) and the taker
    /// (`FFFF`, the probe swap's signer) with a working SOL balance on a
    /// background thread at launch, so neither the first bootstrap step nor the
    /// first swap stalls waiting on an airdrop. Best-effort: a failure is
    /// logged, and the per-job `ensure_funded` still covers anything this
    /// misses (e.g. the validator not yet accepting requests at launch).
    fn start_airdrops(&self) {
        let log = Logger::new(self.tx.clone());
        let rpc_url = self.ctx.rpc_url.clone();
        let admin = self.ctx.wallet.pubkey();
        let taker = self.swapper;
        std::thread::spawn(move || {
            let client = chain::rpc(&rpc_url);
            for (label, who) in [("admin", Some(admin)), ("taker", taker)] {
                let Some(who) = who else { continue };
                if client.get_balance(&who).unwrap_or(0) >= LAMPORTS_PER_SOL {
                    continue;
                }
                log.log(format!("Pre-funding the {label} wallet…"));
                // `chain::airdrop` retries the request past the faucet's
                // start-up rate-limit window; the per-job `ensure_funded` is the
                // final fallback if every attempt is throttled.
                if let Err(e) = chain::airdrop(&client, &who, 100 * LAMPORTS_PER_SOL) {
                    log.log(format!("{label} airdrop warning: {e:#}"));
                }
            }
        });
    }

    /// Handle `ev`, read at `now` (the quit guard's repeat clock).
    fn handle_event(&mut self, ev: Event, now: Instant) -> Flow {
        // Every other event stands a held quit down — prompt keys and
        // non-key events included — so only two quits in a row exit.
        let in_prompt = self.in_prompt();
        match self.quit.on_event(&ev, in_prompt, now) {
            QuitEvent::Ignore => return Flow::Continue,
            QuitEvent::Quit => return self.request_quit(now),
            QuitEvent::Other => {}
        }
        match ev {
            Event::Key(k) => self.handle_key(k),
            Event::Mouse(m) => {
                self.handle_mouse(m);
                Flow::Continue
            }
            _ => Flow::Continue,
        }
    }

    /// Handle a mouse event: a left-click on an account row opens that account
    /// in the explorer; a click on a CU row opens that operation's latest
    /// transaction in the explorer; everything else is ignored.
    fn handle_mouse(&mut self, m: MouseEvent) {
        if !matches!(m.kind, MouseEventKind::Down(MouseButton::Left)) {
            return;
        }
        if let Some(addr) = self.address_at(m.column, m.row) {
            self.open_in_explorer(addr);
        } else if let Some(sig) = self.signature_at(m.column, m.row) {
            self.open_tx_in_explorer(&sig);
        }
    }

    /// The account address whose click-target rect contains `(col, row)`, if
    /// any.
    fn address_at(&self, col: u16, row: u16) -> Option<Pubkey> {
        hit_target(&self.click_targets, col, row)
    }

    /// The transaction signature whose CU click-target rect contains
    /// `(col, row)`, if any.
    fn signature_at(&self, col: u16, row: u16) -> Option<String> {
        hit_target(&self.tx_targets, col, row)
    }

    /// Whether the local explorer is serving, logging a hint before a hosted
    /// fallback so a click that lands on explorer.solana.com isn't a silent
    /// surprise. The hint only fires while the container is still coming up or
    /// after it failed — the two cases where the local explorer *would* have
    /// served; a no-Docker host has no local explorer to wait on, so it falls
    /// back quietly.
    fn explorer_ready(&mut self) -> bool {
        match self.ctx.explorer_state.load(Ordering::SeqCst) {
            explorer::state::READY => true,
            explorer::state::STARTING => {
                self.log(
                    LogKind::Info,
                    "Local explorer not ready yet (still starting) — \
                     opening the hosted explorer, which may not reach localnet."
                        .to_string(),
                );
                false
            }
            explorer::state::FAILED => {
                self.log(
                    LogKind::Info,
                    "Local explorer failed to start — opening the hosted \
                     explorer, which may not reach localnet."
                        .to_string(),
                );
                false
            }
            _ => false,
        }
    }

    /// Open `address` in the explorer — the local container when it's ready,
    /// else the hosted explorer as a fallback (which can't reach the localnet
    /// in some browsers; see [`explorer`]). Best-effort: a launch failure is
    /// logged, not fatal.
    fn open_in_explorer(&mut self, address: Pubkey) {
        // Ask the one owner of the rule rather than choosing here — this used to
        // be a local branch, and `action::dispatch` had a second copy that did
        // not learn about mainnet.
        // `explorer_ready` takes `&mut self`, so resolve it before borrowing
        // `ctx` for the call.
        let ready = self.explorer_ready();
        let url = explorer::account_url_for(self.ctx.cluster, &address, &self.ctx.rpc_url, ready);
        self.log(LogKind::Info, format!("Opening {address} in the explorer…"));
        if let Err(e) = open::that(&url) {
            self.log(LogKind::Err, format!("open explorer: {e:#}"));
        }
    }

    /// Open transaction `signature` in the explorer — the local container when
    /// ready, else the hosted explorer (same browser caveat as
    /// [`App::open_in_explorer`]). Best-effort: a launch failure is logged.
    fn open_tx_in_explorer(&mut self, signature: &str) {
        // Same one owner as `App::open_in_explorer`.
        let ready = self.explorer_ready();
        let url = explorer::tx_url_for(self.ctx.cluster, signature, &self.ctx.rpc_url, ready);
        self.log(
            LogKind::Info,
            format!("Opening tx {signature} in the explorer…"),
        );
        if let Err(e) = open::that(&url) {
            self.log(LogKind::Err, format!("open explorer: {e:#}"));
        }
    }

    /// The control plane's note on the snapshot's age (see
    /// [`snapshot_label`]) — mainnet only, where the interval poll is
    /// [`MAINNET_REFRESH_INTERVAL`] and a prompt or a job holds it.
    pub(crate) fn snapshot_status(&self) -> String {
        if !self.ctx.cluster.is_mainnet() {
            return String::new();
        }
        snapshot_label(self.snapshot_at.map(|t| t.elapsed()), self.snapshot_stale)
    }

    /// Whether a prompt owns the keys, so `q` and Esc edit or cancel it
    /// rather than quit.
    fn in_prompt(&self) -> bool {
        self.amount_input.is_some()
            || self.leader_prompt.is_some()
            || self.passive_prompt.is_some()
            || self.name_prompt.is_some()
            || self.rotate_prompt.is_some()
            || self.ceremony_prompt.is_some()
    }

    fn handle_key(&mut self, k: KeyEvent) -> Flow {
        // While entering a swap amount, keystrokes edit the buffer instead of
        // driving the dashboard — this must come before the normal keybinds so
        // a digit types a number (and Esc cancels rather than quitting).
        if self.amount_input.is_some() {
            self.handle_amount_key(k);
            return Flow::Continue;
        }
        if self.leader_prompt.is_some() {
            self.handle_leader_key(k);
            return Flow::Continue;
        }
        if self.passive_prompt.is_some() {
            self.handle_passive_key(k);
            return Flow::Continue;
        }
        if self.name_prompt.is_some() {
            self.handle_name_key(k);
            return Flow::Continue;
        }
        if self.rotate_prompt.is_some() {
            self.handle_rotate_key(k);
            return Flow::Continue;
        }
        if self.ceremony_prompt.is_some() {
            self.handle_ceremony_key(k);
            return Flow::Continue;
        }
        // A quit never reaches here: `handle_event` routes it through the
        // guard first. Esc on a held quit does, as a cancel, and falls
        // through to no arm below.
        match k.code {
            KeyCode::Char('j') | KeyCode::Down => self.menu_step(1),
            KeyCode::Char('k') | KeyCode::Up => self.menu_step(-1),
            // Book selector — cycle which market's book and accounts show.
            KeyCode::Char('[') | KeyCode::BackTab => self.select_market(-1),
            KeyCode::Char(']') | KeyCode::Tab => self.select_market(1),
            // Per-bot control, makers and takers symmetric: lower-case toggles
            // the selected market's bot, upper-case toggles every market's (start
            // all if none are running, else stop them all). The taker is opt-in
            // (off by default), so `t` / `T` only ever start or stop flow, never
            // quote. Makers live on `m` / `M` (not `s` / `S`) so `s` is free for
            // the swap; eCLOB tighten is on `n` (narrow) to free `t`.
            KeyCode::Char('m') => self.toggle_selected_bot(),
            KeyCode::Char('M') => self.toggle_all_bots(),
            KeyCode::Char('t') => self.toggle_selected_taker(),
            KeyCode::Char('T') => self.toggle_all_takers(),
            KeyCode::Char('x') => self.stop_all_bots(),
            KeyCode::Char('r') => self.dirty = true,
            // Swap on the selected market: `s` dispatches the probe at the
            // current amount / side, `S` flips the side (Buy ⇄ Sell).
            KeyCode::Char('s') => self.run_action(Action::ProbeSwap),
            KeyCode::Char('S') => self.flip_swap_side(),
            // Open the swap-amount input — subsequent keys edit the amount.
            KeyCode::Char('a') => self.begin_amount_input(),
            // The leader's own vault on the selected market — the runtime
            // pane's `vault` group; the stake commands open the amount →
            // typed-`yes` prompt, the rename its name → typed-`yes` one, the
            // rotation its key → typed-`yes` one.
            KeyCode::Char('+') => self.run_action(Action::LeaderDeposit),
            KeyCode::Char('-') => self.run_action(Action::LeaderWithdraw),
            KeyCode::Char('N') => self.run_action(Action::RenameVault),
            KeyCode::Char('L') => self.run_action(Action::RotateLeader),
            KeyCode::Char('%') => self.run_action(Action::SetPerfFee),
            // Open it to outside depositors — localnet only; the cluster
            // gate in `run_action` refuses it on mainnet with the reason.
            KeyCode::Char('O') => self.run_action(Action::OpenVault),
            // The passive ladder on the selected market — post one, or
            // re-center the one resting; each opens its form → typed-`yes`
            // prompt, and the same entries are in the menu.
            KeyCode::Char('p') => self.run_action(Action::PassiveLadder),
            KeyCode::Char('c') => self.run_action(Action::PassiveRecenter),
            // The selected market's posture: active (maker-run) or passive.
            KeyCode::Char('P') => self.toggle_posture(),
            // The kill switch, one keystroke from its typed-`yes` prompt.
            // Mainnet only: localnet runs its writes without a prompt, so
            // there a stray `K` would zero every demo ladder on the spot.
            KeyCode::Char('K') if self.ctx.cluster.is_mainnet() => {
                self.run_action(Action::KillLadders)
            }
            // eCLOB demo (selected market): reprice the anchor (whole-book
            // shift) vs reshape the ladder (shape change at a fixed peg).
            KeyCode::Char('>') | KeyCode::Char('.') => self.run_action(Action::RepegUp),
            KeyCode::Char('<') | KeyCode::Char(',') => self.run_action(Action::RepegDown),
            KeyCode::Char('w') => self.step_spread(Action::WidenSpread),
            KeyCode::Char('n') => self.step_spread(Action::TightenSpread),
            KeyCode::Char('f') => self.run_action(Action::ThinFarSide),
            KeyCode::Char('g') => {
                self.spread_bps = market::DEFAULT_SPREAD_BPS;
                self.run_action(Action::ResetLadder);
            }
            // Broadcast reset: return every market's ladder to the default
            // shape at once (re-arm the whole demo after nudging several books).
            KeyCode::Char('G') => {
                self.spread_bps = market::DEFAULT_SPREAD_BPS;
                self.run_action(Action::ResetAllLadders);
            }
            KeyCode::Enter => self.run_selected(),
            KeyCode::Char(d @ '1'..='9') => {
                let idx = (d as usize) - ('1' as usize);
                if idx < self.menu_entries().len() {
                    self.menu.select(Some(idx));
                    self.run_selected();
                }
            }
            _ => {}
        }
        Flow::Continue
    }

    /// Quit — unless a writer kept after a failed handoff still holds
    /// lamports and this is the first quit since. Then warn with its balance,
    /// select "Close stranded buffers" so Enter retries the sweep, and stay; a
    /// second quit in a row exits anyway. Exiting drops the writer's key, the
    /// only one that can move what it holds. A writer mid-retry counts too.
    /// The balance reads block, at most the client's 2 s timeout each.
    fn request_quit(&mut self, now: Instant) -> Flow {
        let (stranded, client) = (&self.ctx.stranded, &self.client);
        let held = self.quit.quit(now, || {
            let writers: Vec<_> = stranded
                .addresses()
                .into_iter()
                .map(|(_, writer)| (writer, client.get_balance(&writer).ok()))
                .collect();
            crate::publish::exit_warning(&writers, stranded.retrying())
        });
        let Some(warning) = held else {
            return Flow::Quit;
        };
        if let Some(i) = self
            .menu_entries()
            .iter()
            .position(|a| *a == Action::CloseBuffers)
        {
            self.menu.select(Some(i));
        }
        self.log(LogKind::Err, warning);
        Flow::Held
    }

    /// Move the market selection by `delta`, wrapping across the discovered
    /// markets. A no-op until any market exists. Forces a re-poll so the
    /// accounts pane's participant holdings track the newly selected market.
    fn select_market(&mut self, delta: isize) {
        let n = self.chain.markets.len();
        if n == 0 {
            return;
        }
        let cur = self.selected_market.min(n - 1) as isize;
        self.selected_market = (cur + delta).rem_euclid(n as isize) as usize;
        self.follow_default_market = false;
        self.dirty = true;
    }

    /// The ticker of the currently selected market, from its base mint via the
    /// known-mint map — `None` before any market exists, or for a market minted
    /// outside the bootstrap (no known symbol, so no bot to drive).
    /// Refuse a localnet-only shortcut on mainnet, logging why. Returns whether
    /// the caller should stop.
    ///
    /// The bot toggles are **not** `Action`s, so they never reach
    /// [`Action::available_on`] and `run_action` is not on their path — they
    /// spawn maker/taker subprocesses pointed straight at `ctx.rpc_url`, which
    /// on mainnet means real quotes and real takes signed by committed localnet
    /// role keys.
    ///
    /// This refusal is the **only** thing keeping them off mainnet. All four
    /// resolve a symbol by matching a discovered market's base mint against
    /// `mint_symbols`, and since mainnet mint addressing that map names the
    /// real roster mints — so on mainnet they would now resolve a symbol and
    /// launch. They used to be inert there by accident, when the map held only
    /// localnet `keys/` mints; that accident is gone, and this check is not
    /// incidental.
    ///
    /// The same reasoning covers a localnet session whose chain identity is not
    /// yet verified (see [`Identity`]): a bot pointed at a tunnelled mainnet
    /// would quote real funds just the same.
    fn refuse_on_mainnet(&mut self, what: &str) -> bool {
        if self.ctx.cluster.is_mainnet() {
            self.log(
                LogKind::Err,
                format!(
                    "{what} — localnet only: the bots quote and take with committed \
                     role keys ({})",
                    self.ctx.cluster.label()
                ),
            );
            return true;
        }
        if let Some(reason) = self.identity.write_refusal() {
            self.log(LogKind::Err, format!("{what} — {reason}"));
            return true;
        }
        false
    }

    fn selected_symbol(&self) -> Option<&'static str> {
        let market = self.chain.selected_market(self.selected_market)?;
        self.mint_symbols
            .iter()
            .find(|(m, _)| *m == market.base_mint)
            .map(|(_, s)| *s)
    }

    /// Toggle the selected market's maker bot — start it if stopped (flash
    /// liquidity), stop it if running.
    fn toggle_selected_bot(&mut self) {
        if self.refuse_on_mainnet("Maker bot") {
            return;
        }
        let Some(symbol) = self.selected_symbol() else {
            self.log(
                LogKind::Err,
                "No market selected to drive a bot.".to_string(),
            );
            return;
        };
        if self.bots.is_running(symbol) {
            self.bots.stop(symbol);
            self.log(
                LogKind::Info,
                format!("[{symbol}] bot stopping — pulling its liquidity…"),
            );
        } else if self.bots.is_stopping(symbol) {
            self.log(
                LogKind::Info,
                format!("[{symbol}] bot still stopping — start it once it exits"),
            );
        } else if self.postures.of(symbol) == market::Posture::Passive {
            self.log(
                LogKind::Err,
                format!("[{symbol}] is passive — no maker; re-center with c, or P for active"),
            );
        } else {
            let log = Logger::new(self.tx.clone());
            let cmd = bot::maker_command(&self.ctx.repo_root, symbol, &self.ctx.rpc_url);
            if let Err(e) = self.bots.start(symbol, cmd, &log) {
                self.log(LogKind::Err, format!("[{symbol}] start failed: {e:#}"));
            }
        }
        self.dirty = true;
    }

    /// Toggle the selected market's taker bot — start it against that exact
    /// market to give the book organic flow, or stop it to leave the market
    /// quiet. Off by default: nothing runs a taker until the operator flips it
    /// on here. Needs the selected market's address (the taker is scoped by
    /// PDA), so it is a no-op before a market exists.
    fn toggle_selected_taker(&mut self) {
        if self.refuse_on_mainnet("Taker bot") {
            return;
        }
        let Some(symbol) = self.selected_symbol() else {
            self.log(
                LogKind::Err,
                "No market selected to drive a taker.".to_string(),
            );
            return;
        };
        if self.takers.is_running(symbol) {
            self.takers.stop(symbol);
            self.log(LogKind::Info, format!("[{symbol}] taker stopping…"));
        } else {
            // Unreachable in practice: `selected_symbol()` above already
            // resolved from this same selected market, so it exists — the guard
            // is just defensive against a race the single-threaded UI can't hit.
            let Some(address) = self
                .chain
                .selected_market(self.selected_market)
                .map(|m| m.address)
            else {
                return;
            };
            let log = Logger::new(self.tx.clone());
            let cmd = bot::taker_command(&self.ctx.repo_root, &address, &self.ctx.rpc_url);
            if let Err(e) = self.takers.start(symbol, cmd, &log) {
                self.log(
                    LogKind::Err,
                    format!("[{symbol}] taker start failed: {e:#}"),
                );
            }
        }
        self.dirty = true;
    }

    /// Flip the selected market's [`market::Posture`]. The roster default
    /// picks the ladder the bootstrap seeds (tGBP passive, the rest active),
    /// and a deposit reads the flipped one. On a market already seeded, going
    /// passive stops its maker — post the passive book with `p` — and going
    /// active leaves the resting book for its maker's first quote to replace.
    ///
    /// Localnet only, like the bot toggles: a mainnet vault is seeded through
    /// the ceremony, and a flip here would change what that deposit writes
    /// without the plan ever saying so.
    fn toggle_posture(&mut self) {
        if self.refuse_on_mainnet("Posture") {
            return;
        }
        let Some(symbol) = self.selected_symbol() else {
            self.log(LogKind::Err, "No market selected.".to_string());
            return;
        };
        let Some(posture) = self.postures.toggle(symbol) else {
            self.log(
                LogKind::Err,
                format!("[{symbol}] is not on this cluster's roster"),
            );
            return;
        };
        if posture == market::Posture::Passive && self.bots.is_running(symbol) {
            self.bots.stop(symbol);
            self.log(
                LogKind::Info,
                format!("[{symbol}] bot stopping — post the passive book with p once it exits"),
            );
        }
        self.log(
            LogKind::Ok,
            format!("[{symbol}] posture {}", posture.label()),
        );
        self.dirty = true;
    }

    /// Toggle every market's maker bot at once (the "flash liquidity across the
    /// board" control): if any maker is running, stop them all; otherwise start
    /// one per discovered active market that isn't already running — a
    /// passive market never gets one.
    fn toggle_all_bots(&mut self) {
        if self.refuse_on_mainnet("Maker bots") {
            return;
        }
        if self.bots.running_count() > 0 {
            let n = self.bots.running_count();
            self.bots.stop_all();
            self.log(LogKind::Info, format!("Stopping {n} maker bot(s)…"));
            self.dirty = true;
            return;
        }
        let symbols: Vec<&'static str> = self
            .chain
            .markets
            .iter()
            .filter_map(|m| {
                self.mint_symbols
                    .iter()
                    .find(|(mint, _)| *mint == m.base_mint)
                    .map(|(_, s)| *s)
            })
            .filter(|s| self.postures.of(s) == market::Posture::Active)
            .collect();
        let log = Logger::new(self.tx.clone());
        for symbol in symbols {
            if !self.bots.is_running(symbol) {
                let cmd = bot::maker_command(&self.ctx.repo_root, symbol, &self.ctx.rpc_url);
                if let Err(e) = self.bots.start(symbol, cmd, &log) {
                    self.log(LogKind::Err, format!("[{symbol}] start failed: {e:#}"));
                }
            }
        }
        self.dirty = true;
    }

    /// Toggle every market's taker bot at once, mirroring
    /// [`Self::toggle_all_bots`]:
    /// if any taker is running, stop them all; otherwise start one per
    /// discovered market (each scoped to its book by PDA). Opt-in like the
    /// per-market taker — nothing runs a taker until the operator presses `T`.
    fn toggle_all_takers(&mut self) {
        if self.refuse_on_mainnet("Taker bots") {
            return;
        }
        if self.takers.running_count() > 0 {
            let n = self.takers.running_count();
            self.takers.stop_all();
            self.log(LogKind::Info, format!("Stopping {n} taker bot(s)…"));
            self.dirty = true;
            return;
        }
        let targets: Vec<(&'static str, Pubkey)> = self
            .chain
            .markets
            .iter()
            .filter_map(|m| {
                self.mint_symbols
                    .iter()
                    .find(|(mint, _)| *mint == m.base_mint)
                    .map(|(_, s)| (*s, m.address))
            })
            .collect();
        let log = Logger::new(self.tx.clone());
        for (symbol, address) in targets {
            if !self.takers.is_running(symbol) {
                let cmd = bot::taker_command(&self.ctx.repo_root, &address, &self.ctx.rpc_url);
                if let Err(e) = self.takers.start(symbol, cmd, &log) {
                    self.log(
                        LogKind::Err,
                        format!("[{symbol}] taker start failed: {e:#}"),
                    );
                }
            }
        }
        self.dirty = true;
    }

    /// Stop every running bot — makers and takers alike, so `x` quiets the
    /// whole demo in one keystroke.
    fn stop_all_bots(&mut self) {
        let n = self.bots.running_count() + self.takers.running_count();
        if n == 0 {
            self.log(LogKind::Info, "No bots running.".to_string());
            return;
        }
        self.bots.stop_all();
        self.takers.stop_all();
        self.log(LogKind::Info, format!("Stopping {n} bot(s)…"));
        self.dirty = true;
    }

    /// Flip which side the probe swap takes (Buy ⇄ Sell) and force a redraw so
    /// the status bar and actions pane reflect it. The next `s` dispatches on
    /// the new side.
    fn flip_swap_side(&mut self) {
        self.swap_side = match self.swap_side {
            SwapSide::Buy => SwapSide::Sell,
            SwapSide::Sell => SwapSide::Buy,
        };
        self.log(
            LogKind::Info,
            format!("Swap side set to {}.", swap_side_label(self.swap_side)),
        );
        self.dirty = true;
    }

    /// Enter swap-amount input mode with an empty buffer. Subsequent keys edit
    /// the buffer (see [`App::handle_amount_key`]) until Enter or Esc.
    fn begin_amount_input(&mut self) {
        self.amount_input = Some(String::new());
    }

    /// Edit the swap-amount buffer while in input mode: digits append (capped at
    /// [`MAX_AMOUNT_DIGITS`]), Backspace deletes, Enter commits, Esc cancels.
    fn handle_amount_key(&mut self, k: KeyEvent) {
        let Some(buf) = self.amount_input.as_mut() else {
            return;
        };
        match k.code {
            KeyCode::Char(d @ '0'..='9') => {
                if buf.len() < MAX_AMOUNT_DIGITS {
                    buf.push(d);
                }
            }
            KeyCode::Backspace => {
                buf.pop();
            }
            KeyCode::Enter => self.commit_amount_input(),
            KeyCode::Esc => {
                self.amount_input = None;
                self.log(LogKind::Info, "Swap-amount entry cancelled.".to_string());
            }
            _ => {}
        }
    }

    /// Leave input mode, applying the typed buffer to `swap_units` when it
    /// is a positive integer — an empty, zero, or non-numeric buffer is rejected
    /// and the current amount kept.
    fn commit_amount_input(&mut self) {
        let buf = self.amount_input.take().unwrap_or_default();
        match parse_positive_amount(&buf) {
            Some(units) => {
                self.swap_units = units;
                self.log(LogKind::Ok, format!("Swap amount set to {units} units."));
            }
            None => self.log(
                LogKind::Err,
                format!("Invalid swap amount — keeping {} units.", self.swap_units),
            ),
        }
    }

    /// Edit the open leader prompt. On the amount stage, digits type and Enter
    /// sizes the ticket from a fresh read; on the confirm stage, Enter sends
    /// only on the exact word `yes`. Esc — or any refusal along the way —
    /// closes the prompt with nothing sent.
    fn handle_leader_key(&mut self, k: KeyEvent) {
        let Some(prompt) = self.leader_prompt.as_mut() else {
            return;
        };
        let (buf, cap, confirming) = match prompt {
            LeaderPrompt::Amount { buf, .. } => (buf, MAX_AMOUNT_DIGITS, false),
            LeaderPrompt::Confirm { buf, .. } => (buf, MAX_CONFIRM_CHARS, true),
        };
        match k.code {
            KeyCode::Esc => {
                self.leader_prompt = None;
                self.log(
                    LogKind::Info,
                    "Leader prompt cancelled — nothing sent.".to_string(),
                );
            }
            KeyCode::Backspace => {
                buf.pop();
            }
            KeyCode::Enter => match self.leader_prompt.take() {
                Some(LeaderPrompt::Amount { op, buf }) => self.size_leader_ticket(op, &buf),
                Some(LeaderPrompt::Confirm { ticket, buf }) => self.confirm_leader(*ticket, &buf),
                None => {}
            },
            // The amount stage is digits only; the confirm word is free text,
            // so a mistyped word is refused at Enter rather than swallowed.
            KeyCode::Char(c) if buf.len() < cap && (c.is_ascii_digit() || confirming) => {
                buf.push(c);
            }
            _ => {}
        }
    }

    /// Size the leader ticket for `buf` against the selected market, reading
    /// its vault fresh, and move the prompt to the confirm stage.
    fn size_leader_ticket(&mut self, op: LeaderOp, buf: &str) {
        let Some(amount) = op.parse_amount(buf) else {
            self.log(
                LogKind::Err,
                format!("{} — enter {}", op.label(), op.amount_hint()),
            );
            return;
        };
        let leader = match self.session_leader() {
            Ok(leader) => leader,
            Err(e) => {
                self.log(LogKind::Err, format!("{} — {e:#}", op.label()));
                return;
            }
        };
        let Some(market) = self.chain.selected_market(self.selected_market).cloned() else {
            self.log(LogKind::Err, format!("{} — no market selected", op.label()));
            return;
        };
        let sized = leader::prepare(
            &self.client,
            &self.ctx.repo_root,
            self.ctx.cluster,
            &market,
            &leader,
            op,
            amount,
        );
        match sized {
            Ok(ticket) => {
                self.leader_prompt = Some(LeaderPrompt::Confirm {
                    ticket: Box::new(ticket),
                    buf: String::new(),
                });
            }
            Err(e) => self.log(LogKind::Err, format!("{} — {e:#}", op.label())),
        }
    }

    /// Send `ticket` if `word` is exactly `yes`, re-checking the gates a
    /// prompt left open could have outlived (the chain identity, a job
    /// started meanwhile).
    fn confirm_leader(&mut self, ticket: Ticket, word: &str) {
        let label = ticket.op.label();
        if !is_confirmation(word) {
            self.log(
                LogKind::Err,
                format!("{label} — not confirmed; nothing sent"),
            );
            return;
        }
        if let Some(reason) = self.identity.write_refusal() {
            self.log(LogKind::Err, format!("{label} — {reason}"));
            return;
        }
        // The same last-moment proof of chain the ceremony prompt takes.
        if let Err(e) = self
            .ctx
            .cluster
            .verify_genesis(&self.client, self.ctx.rehearsal_loopback)
        {
            self.log(LogKind::Err, format!("{label} — {e:#}"));
            return;
        }
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        self.job_running = true;
        self.log(LogKind::Info, format!("\u{25b6} {label}"));
        action::dispatch_leader(&self.ctx, ticket, self.tx.clone());
    }

    /// Edit the open passive prompt. On the form, `↑`/`↓` pick a line, `←`/`→`
    /// step it, digits type the price, and Enter builds the ticket from a fresh
    /// read; on the confirm stage, Enter sends only on the exact word `yes`.
    /// Esc, or a confirmation that is not `yes`, closes it with nothing sent;
    /// a refusal while building the ticket keeps the form open.
    fn handle_passive_key(&mut self, k: KeyEvent) {
        let Some(prompt) = self.passive_prompt.as_mut() else {
            return;
        };
        if k.code == KeyCode::Esc {
            self.passive_prompt = None;
            self.log(
                LogKind::Info,
                "Passive prompt cancelled — nothing sent.".to_string(),
            );
            return;
        }
        match prompt {
            PassivePrompt::Form(form) => match k.code {
                KeyCode::Up => form.move_cursor(-1),
                KeyCode::Down => form.move_cursor(1),
                KeyCode::Left => form.step(-1),
                KeyCode::Right => form.step(1),
                KeyCode::Backspace => form.backspace(),
                KeyCode::Char(c) => form.type_char(c),
                KeyCode::Enter => {
                    if let Some(PassivePrompt::Form(form)) = self.passive_prompt.take() {
                        self.build_passive_ticket(form);
                    }
                }
                _ => {}
            },
            PassivePrompt::Confirm { buf, .. } => match k.code {
                KeyCode::Backspace => {
                    buf.pop();
                }
                KeyCode::Char(c) if buf.len() < MAX_CONFIRM_CHARS => buf.push(c),
                KeyCode::Enter => {
                    if let Some(PassivePrompt::Confirm { ticket, buf }) = self.passive_prompt.take()
                    {
                        self.confirm_passive(*ticket, &buf);
                    }
                }
                _ => {}
            },
        }
    }

    /// The session's leader pubkey — an error naming the missing key when the
    /// session has none.
    fn session_leader(&mut self) -> anyhow::Result<Pubkey> {
        if let Some(leader) = self.roster_leader {
            return Ok(leader);
        }
        let config = market::roster(self.ctx.cluster)
            .first()
            .ok_or_else(|| anyhow::anyhow!("this cluster has no roster"))?;
        let leader =
            market::leader(&self.ctx.repo_root, config, self.ctx.leader.as_ref())?.pubkey();
        self.roster_leader = Some(leader);
        Ok(leader)
    }

    /// Build the passive ticket `form` describes against the selected market,
    /// reading the quote key's vault fresh, and move the prompt to the confirm
    /// stage. A refusal keeps the form open so the operator can fix the field.
    fn build_passive_ticket(&mut self, mut form: passive::Form) {
        let label = form.op.label();
        // The fresh reads, so a refusal reopens the form showing what refused.
        let mut fresh = None;
        let prepared = match (
            self.roster_quote,
            self.chain.selected_market(self.selected_market).cloned(),
        ) {
            (None, _) => Err(anyhow::anyhow!(
                "no quote key; relaunch with its address in the keys file or --quote"
            )),
            (_, None) => Err(anyhow::anyhow!("no market selected")),
            (Some(quote), Some(market)) => {
                let fair = self.read_fair(&market);
                let spot = self.read_spot(&market, &fair);
                let prepared = passive::prepare(
                    &self.client,
                    &self.ctx.repo_root,
                    self.ctx.cluster,
                    &market,
                    &quote,
                    &form,
                    &fair,
                    spot,
                );
                fresh = Some((fair, spot));
                prepared
            }
        };
        match prepared {
            Ok(ticket) => {
                self.passive_prompt = Some(PassivePrompt::Confirm {
                    ticket: Box::new(ticket),
                    buf: String::new(),
                });
            }
            Err(e) => {
                self.log(LogKind::Err, format!("{label} — {e:#}"));
                if let Some((fair, spot)) = fresh {
                    form.refresh_sources(fair, spot);
                }
                self.passive_prompt = Some(PassivePrompt::Form(form));
            }
        }
    }

    /// The estimator's fair for `market`, read now — [`fair::Fair::Off`] with
    /// no database configured, or when the market is off this cluster's
    /// roster (nothing to join a product on).
    fn read_fair(&self, market: &accounts::MarketView) -> fair::Fair {
        let Some(db) = &self.fair_db else {
            return fair::Fair::Off;
        };
        match market::config_for(&self.ctx.repo_root, self.ctx.cluster, &market.base_mint) {
            Some(config) => db.read(config.base.symbol),
            None => fair::Fair::Off,
        }
    }

    /// The on-chain spot print for `market`, read now — only when `fair`
    /// shows the database answered, so an unreachable one costs the form a
    /// single timeout rather than two. A stale, paused or missing fair still
    /// answered, and the pool is then the chooser's one live source.
    fn read_spot(&self, market: &accounts::MarketView, fair: &fair::Fair) -> Option<fair::Spot> {
        if matches!(
            fair,
            fair::Fair::Off | fair::Fair::Unpublished | fair::Fair::Unread(_)
        ) {
            return None;
        }
        let config = market::config_for(&self.ctx.repo_root, self.ctx.cluster, &market.base_mint)?;
        self.fair_db.as_ref()?.spot(config.base.symbol)
    }

    /// Send `ticket` if `word` is exactly `yes`, re-checking the same gates
    /// [`App::confirm_leader`] does.
    fn confirm_passive(&mut self, ticket: passive::Ticket, word: &str) {
        let label = ticket.op.label();
        if !is_confirmation(word) {
            self.log(
                LogKind::Err,
                format!("{label} — not confirmed; nothing sent"),
            );
            return;
        }
        if let Some(reason) = self.identity.write_refusal() {
            self.log(LogKind::Err, format!("{label} — {reason}"));
            return;
        }
        if let Err(e) = self
            .ctx
            .cluster
            .verify_genesis(&self.client, self.ctx.rehearsal_loopback)
        {
            self.log(LogKind::Err, format!("{label} — {e:#}"));
            return;
        }
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        self.job_running = true;
        self.log(LogKind::Info, format!("\u{25b6} {label}"));
        action::dispatch_passive(&self.ctx, ticket, self.tx.clone());
    }

    /// Edit the open ceremony prompt: Enter sends only on the exact word `yes`,
    /// Esc closes it with nothing sent.
    fn handle_ceremony_key(&mut self, k: KeyEvent) {
        let Some(prompt) = self.ceremony_prompt.as_mut() else {
            return;
        };
        match k.code {
            KeyCode::Esc => {
                let label = prompt.action.label();
                self.ceremony_prompt = None;
                self.log(LogKind::Info, format!("{label} cancelled — nothing sent."));
            }
            KeyCode::Backspace => {
                prompt.buf.pop();
            }
            KeyCode::Enter => {
                if let Some(prompt) = self.ceremony_prompt.take() {
                    self.confirm_ceremony(
                        prompt.action,
                        prompt.planned,
                        prompt.vault_name,
                        &prompt.buf,
                    );
                }
            }
            KeyCode::Char(c) if prompt.buf.len() < MAX_CONFIRM_CHARS => prompt.buf.push(c),
            _ => {}
        }
    }

    /// Start `action` if `word` is exactly `yes`, re-checking what an open
    /// prompt could have outlived — and the chain's genesis hash itself, read
    /// again now, so the last thing before a mainnet write is proof of which
    /// chain it goes to. An emergency action's job is confined to the
    /// `planned` vaults the operator just read, on every market the plan read;
    /// the create-vault step's is sent with the `vault_name` its plan showed.
    fn confirm_ceremony(
        &mut self,
        action: Action,
        planned: Option<crate::emergency::Planned>,
        vault_name: Option<String>,
        word: &str,
    ) {
        let label = action.label();
        if !is_confirmation(word) {
            self.log(
                LogKind::Err,
                format!("{label} — not confirmed; nothing sent"),
            );
            return;
        }
        if let Some(reason) = self.identity.write_refusal() {
            self.log(LogKind::Err, format!("{label} — {reason}"));
            return;
        }
        if let Err(e) = self
            .ctx
            .cluster
            .verify_genesis(&self.client, self.ctx.rehearsal_loopback)
        {
            self.log(LogKind::Err, format!("{label} — {e:#}"));
            return;
        }
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        match (planned, vault_name) {
            (Some(planned), _) => {
                self.job_running = true;
                self.log(LogKind::Info, format!("\u{25b6} {label}"));
                action::dispatch_emergency(&self.ctx, action, Some(planned), self.tx.clone());
            }
            (None, Some(name)) => self.start_create_vault(name),
            (None, None) => self.start_job(action),
        }
    }

    /// The active cluster's menu — what the panel draws and what the number
    /// keys index. Mainnet's is shorter, so every bound must come from here
    /// rather than from the localnet menu's length.
    pub(crate) fn menu_entries(&self) -> &'static [Action] {
        action::menu_for(self.ctx.cluster)
    }

    /// Move the menu selection by `delta`, clamped to the menu bounds.
    fn menu_step(&mut self, delta: isize) {
        let len = self.menu_entries().len() as isize;
        let cur = self.menu.selected().unwrap_or(0) as isize;
        let next = (cur + delta).clamp(0, (len - 1).max(0)) as usize;
        self.menu.select(Some(next));
    }

    /// Run the highlighted menu action.
    fn run_selected(&mut self) {
        let entries = self.menu_entries();
        // The selection is clamped on every move, but the menu it indexes is
        // chosen per cluster — so read defensively rather than indexing and
        // trusting that the two agree.
        let Some(&action) = entries.get(self.menu.selected().unwrap_or(0)) else {
            return;
        };
        self.run_action(action);
    }

    /// Step the manual eCLOB spread by ±[`SPREAD_STEP_BPS`] (widen adds, tighten
    /// subtracts), clamp it, then reshape the selected market's ladder to the
    /// new spread. `action` is the widen / tighten variant driving the sign.
    fn step_spread(&mut self, action: Action) {
        self.spread_bps = match action {
            Action::WidenSpread => (self.spread_bps + SPREAD_STEP_BPS).min(MAX_SPREAD_BPS),
            _ => self
                .spread_bps
                .saturating_sub(SPREAD_STEP_BPS)
                .max(MIN_SPREAD_BPS),
        };
        self.run_action(action);
    }

    /// Run `action` — a [`Action::Wipe`] is executed inline (it mutates the
    /// owned validator), everything else is dispatched to a background job.
    /// Shared by the numbered action menu and the eCLOB demo keybinds.
    fn run_action(&mut self, action: Action) {
        // The cluster gate comes first, and reports a different thing: a phase
        // gate is a "not yet" that resolves as the chain moves, this is a "not
        // here" that never will. Checked at this one choke point so the menu
        // and every shortcut that maps to an `Action` are covered by one test.
        //
        // The bound matters: the maker/taker bot toggles are not `Action`s, so
        // they do not pass through here at all and are gated by
        // `App::refuse_on_mainnet` instead. An earlier version of this comment
        // claimed "all keybinds", which was false.
        if !action.available_on(self.ctx.cluster) {
            self.log(
                LogKind::Err,
                format!(
                    "{} — {} ({})",
                    action.label(),
                    action.unavailable_reason(self.ctx.cluster),
                    self.ctx.cluster.label()
                ),
            );
            return;
        }
        // Every write waits on a verified chain identity; see
        // `Action::needs_verified_chain` for the two exemptions.
        if action.needs_verified_chain() {
            if let Some(reason) = self.identity.write_refusal() {
                self.log(LogKind::Err, format!("{} — {reason}", action.label()));
                return;
            }
        }
        let phase = self.chain.phase();
        if !action.enabled(phase, self.ctx.cluster) {
            self.log(
                LogKind::Err,
                format!(
                    "{} — {}",
                    action.label(),
                    action.disabled_reason(phase, self.ctx.cluster)
                ),
            );
            return;
        }
        if action == Action::Wipe {
            self.wipe();
            return;
        }
        if let Some(op) = action.leader_op() {
            // Refuse before the operator types a ticket a running job would
            // only throw away at the confirm step.
            if self.job_running {
                self.log(LogKind::Err, "A job is already running.".to_string());
                return;
            }
            self.leader_prompt = Some(LeaderPrompt::Amount {
                op,
                buf: String::new(),
            });
            return;
        }
        if let Some(op) = action.passive_op() {
            if self.job_running {
                self.log(LogKind::Err, "A job is already running.".to_string());
                return;
            }
            // A stopping maker is still zeroing this market's profile, and a
            // passive book posted now would race that take-off.
            if let Some(symbol) = self.selected_symbol().filter(|s| self.bots.is_stopping(s)) {
                self.log(
                    LogKind::Err,
                    format!(
                        "{} — [{symbol}] maker still stopping; post once it exits",
                        action.label()
                    ),
                );
                return;
            }
            let mut form = passive::Form::new(op);
            if let Some(market) = self.chain.selected_market(self.selected_market).cloned() {
                let fair = self.read_fair(&market);
                let spot = self.read_spot(&market, &fair);
                form.vault = match self.roster_quote {
                    None => vec!["no quote key — the vault view needs one".to_string()],
                    Some(quote) => passive::vault_lines(
                        &self.client,
                        &self.ctx.repo_root,
                        self.ctx.cluster,
                        &market,
                        &quote,
                        &fair,
                        spot,
                    )
                    .unwrap_or_else(|e| {
                        vec![crate::cluster::redact(&format!("vault view — {e:#}"))]
                    }),
                };
                form.set_sources(fair, spot);
            }
            self.passive_prompt = Some(PassivePrompt::Form(form));
            return;
        }
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        if let Some(op) = action.name_op() {
            self.name_prompt = Some(NamePrompt::Form(naming::Form::new(op)));
            return;
        }
        if action == Action::RotateLeader {
            self.rotate_prompt = Some(RotatePrompt::Form(rotate::Form::default()));
            return;
        }
        self.open_ceremony_or_start(action, None);
    }

    /// Open `action`'s ceremony prompt when it needs one, else start it.
    /// `vault_name` is the create-vault step's typed name.
    fn open_ceremony_or_start(&mut self, action: Action, vault_name: Option<String>) {
        if action.needs_ceremony_confirm(self.ctx.cluster) {
            // Planning reads the chain on this thread, as sizing a leader
            // ticket does: the operator is about to read the result, and a
            // frame that waits is better than a prompt over a stale plan.
            let name = vault_name.as_deref().unwrap_or("");
            // The prompt is modal, so the selection index cannot move before
            // the confirmed job resolves it again; and the mainnet roster is
            // one pair, so a later scan cannot swap in another market the open
            // would accept (`config_for` refuses any outside the roster).
            let selected = self
                .chain
                .selected_market(self.selected_market)
                .map(|m| (m.address, m.base_mint));
            match action::ceremony_plan(action, &self.ctx, name, selected) {
                Ok((plan, planned)) => {
                    self.ceremony_prompt = Some(CeremonyPrompt {
                        action,
                        plan,
                        planned,
                        vault_name,
                        buf: String::new(),
                    })
                }
                Err(e) => {
                    self.log(LogKind::Err, format!("{} — {e:#}", action.label()));
                    // A refused create plan (a taken name, say) re-opens the
                    // name form with the name kept, as a refused ticket does.
                    if let Some(name) = vault_name {
                        let mut form = naming::Form::new(naming::NameOp::Create);
                        form.name = name;
                        self.name_prompt = Some(NamePrompt::Form(form));
                    }
                }
            }
            return;
        }
        match vault_name {
            Some(name) => self.start_create_vault(name),
            None => self.start_job(action),
        }
    }

    /// Mark a job running and start the create-vault step with `name`.
    fn start_create_vault(&mut self, name: String) {
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        self.job_running = true;
        self.log(
            LogKind::Info,
            format!("\u{25b6} {} \"{name}\"", Action::CreateVault.label()),
        );
        action::dispatch_create_vault(&self.ctx, name, self.tx.clone());
    }

    /// Edit the open name prompt. On the form, `↑`/`↓` pick a line, `←`/`→`
    /// or space flip the lock, and Enter submits; on the confirm stage,
    /// Enter sends only on the exact word `yes`. Esc closes it, nothing sent;
    /// a refusal at submit keeps the form open.
    fn handle_name_key(&mut self, k: KeyEvent) {
        let Some(prompt) = self.name_prompt.as_mut() else {
            return;
        };
        if k.code == KeyCode::Esc {
            self.name_prompt = None;
            self.log(
                LogKind::Info,
                "Name prompt cancelled — nothing sent.".to_string(),
            );
            return;
        }
        match prompt {
            NamePrompt::Form(form) => match k.code {
                KeyCode::Up => form.move_cursor(-1),
                KeyCode::Down => form.move_cursor(1),
                KeyCode::Left | KeyCode::Right => form.toggle(),
                KeyCode::Backspace => form.backspace(),
                KeyCode::Char(c) => form.type_char(c),
                KeyCode::Enter => {
                    if let Some(NamePrompt::Form(form)) = self.name_prompt.take() {
                        self.submit_name_form(form);
                    }
                }
                _ => {}
            },
            NamePrompt::Confirm { buf, .. } => match k.code {
                KeyCode::Backspace => {
                    buf.pop();
                }
                KeyCode::Char(c) if buf.len() < MAX_CONFIRM_CHARS => buf.push(c),
                KeyCode::Enter => {
                    if let Some(NamePrompt::Confirm { ticket, buf }) = self.name_prompt.take() {
                        self.confirm_name(*ticket, &buf);
                    }
                }
                _ => {}
            },
        }
    }

    /// Submit the name `form`: the create name goes on to its step; a rename
    /// or override is sized against the selected market, read fresh, and
    /// moves to the confirm stage. A refusal keeps the form open.
    fn submit_name_form(&mut self, form: naming::Form) {
        let label = form.op.label();
        let prepared = match form.op {
            naming::NameOp::Create => {
                if let Some(reason) = naming::create_refusal(&form.name, self.ctx.cluster) {
                    Err(anyhow::anyhow!(reason))
                } else {
                    self.open_ceremony_or_start(Action::CreateVault, Some(form.name));
                    return;
                }
            }
            naming::NameOp::Rename | naming::NameOp::Override => self.size_name_ticket(&form),
        };
        match prepared {
            Ok(ticket) => {
                self.name_prompt = Some(NamePrompt::Confirm {
                    ticket: Box::new(ticket),
                    buf: String::new(),
                });
            }
            Err(e) => {
                self.log(LogKind::Err, format!("{label} — {e:#}"));
                self.name_prompt = Some(NamePrompt::Form(form));
            }
        }
    }

    /// Size a rename (signed by the session's leader) or an override (by
    /// the admin wallet) against the selected market.
    fn size_name_ticket(&mut self, form: &naming::Form) -> anyhow::Result<naming::Ticket> {
        let signer = match form.op {
            naming::NameOp::Override => self.ctx.wallet.pubkey(),
            _ => self.session_leader()?,
        };
        let market = self
            .chain
            .selected_market(self.selected_market)
            .cloned()
            .ok_or_else(|| anyhow::anyhow!("no market selected"))?;
        let symbol = market::config_for(&self.ctx.repo_root, self.ctx.cluster, &market.base_mint)
            .map(|c| c.base.symbol)
            .ok_or_else(|| {
                anyhow::anyhow!("the selected market is not in this cluster's roster")
            })?;
        naming::prepare(
            &self.client,
            self.ctx.cluster,
            &market,
            symbol,
            &signer,
            form,
        )
    }

    /// Send `ticket` if `word` is exactly `yes`, re-checking the same gates
    /// [`App::confirm_leader`] does.
    fn confirm_name(&mut self, ticket: naming::Ticket, word: &str) {
        let label = ticket.op.label();
        if !is_confirmation(word) {
            self.log(
                LogKind::Err,
                format!("{label} — not confirmed; nothing sent"),
            );
            return;
        }
        if let Some(reason) = self.identity.write_refusal() {
            self.log(LogKind::Err, format!("{label} — {reason}"));
            return;
        }
        if let Err(e) = self
            .ctx
            .cluster
            .verify_genesis(&self.client, self.ctx.rehearsal_loopback)
        {
            self.log(LogKind::Err, format!("{label} — {e:#}"));
            return;
        }
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        self.job_running = true;
        self.log(LogKind::Info, format!("\u{25b6} {label}"));
        action::dispatch_name(&self.ctx, ticket, self.tx.clone());
    }

    /// Edit the open rotation prompt: on the form, type the new leader's key
    /// and Enter sizes it; on the confirm stage, Enter sends only on the
    /// exact word `yes`. Esc closes it, nothing sent; a refusal at submit
    /// keeps the form open with the key kept.
    fn handle_rotate_key(&mut self, k: KeyEvent) {
        let Some(prompt) = self.rotate_prompt.as_mut() else {
            return;
        };
        if k.code == KeyCode::Esc {
            self.rotate_prompt = None;
            self.log(
                LogKind::Info,
                "Rotation prompt cancelled — nothing sent.".to_string(),
            );
            return;
        }
        match prompt {
            RotatePrompt::Form(form) => match k.code {
                KeyCode::Backspace => form.backspace(),
                KeyCode::Char(c) => form.type_char(c),
                KeyCode::Enter => {
                    if let Some(RotatePrompt::Form(form)) = self.rotate_prompt.take() {
                        self.submit_rotate_form(form);
                    }
                }
                _ => {}
            },
            RotatePrompt::Confirm { buf, .. } => match k.code {
                KeyCode::Backspace => {
                    buf.pop();
                }
                KeyCode::Char(c) if buf.len() < MAX_CONFIRM_CHARS => buf.push(c),
                KeyCode::Enter => {
                    if let Some(RotatePrompt::Confirm { ticket, buf }) = self.rotate_prompt.take() {
                        self.confirm_rotate(*ticket, &buf);
                    }
                }
                _ => {}
            },
        }
    }

    /// Size the rotation `form` names against the session leader's vault on
    /// the selected market, read fresh, and move to the confirm stage.
    fn submit_rotate_form(&mut self, form: rotate::Form) {
        let sized = (|| {
            let leader = self.session_leader()?;
            let market = self
                .chain
                .selected_market(self.selected_market)
                .cloned()
                .ok_or_else(|| anyhow::anyhow!("no market selected"))?;
            let symbol =
                market::config_for(&self.ctx.repo_root, self.ctx.cluster, &market.base_mint)
                    .map(|c| c.base.symbol)
                    .ok_or_else(|| {
                        anyhow::anyhow!("the selected market is not in this cluster's roster")
                    })?;
            rotate::prepare(
                &self.client,
                self.ctx.cluster,
                &self.ctx.repo_root,
                &market,
                symbol,
                &leader,
                &form,
            )
        })();
        match sized {
            Ok(ticket) => {
                self.rotate_prompt = Some(RotatePrompt::Confirm {
                    ticket: Box::new(ticket),
                    buf: String::new(),
                });
            }
            Err(e) => {
                self.log(LogKind::Err, format!("{} — {e:#}", rotate::LABEL));
                self.rotate_prompt = Some(RotatePrompt::Form(form));
            }
        }
    }

    /// Send `ticket` if `word` is exactly `yes`, re-checking the same gates
    /// [`App::confirm_name`] does.
    fn confirm_rotate(&mut self, ticket: rotate::Ticket, word: &str) {
        let label = rotate::LABEL;
        if !is_confirmation(word) {
            self.log(
                LogKind::Err,
                format!("{label} — not confirmed; nothing sent"),
            );
            return;
        }
        if let Some(reason) = self.identity.write_refusal() {
            self.log(LogKind::Err, format!("{label} — {reason}"));
            return;
        }
        if let Err(e) = self
            .ctx
            .cluster
            .verify_genesis(&self.client, self.ctx.rehearsal_loopback)
        {
            self.log(LogKind::Err, format!("{label} — {e:#}"));
            return;
        }
        if self.job_running {
            self.log(LogKind::Err, "A job is already running.".to_string());
            return;
        }
        self.job_running = true;
        self.log(LogKind::Info, format!("\u{25b6} {label}"));
        action::dispatch_rotate(&self.ctx, ticket, self.tx.clone());
    }

    /// Mark a job running and dispatch `action` to it.
    fn start_job(&mut self, action: Action) {
        self.job_running = true;
        self.log(LogKind::Info, format!("\u{25b6} {}", action.label()));
        action::dispatch(
            action,
            &self.ctx,
            &self.chain,
            self.tx.clone(),
            self.selected_market,
            self.swap_units,
            self.swap_side,
            self.spread_bps,
            &self.postures,
        );
    }

    /// Kill the validator, wipe its temp ledger, and respawn — then point a
    /// fresh client at it and force a re-poll.
    fn wipe(&mut self) {
        // Unreachable through `run_action`'s cluster gate; handled rather than
        // unwrapped because the alternative is a panic in a terminal that has
        // taken over the screen, and the honest report costs one line.
        if self.validator.is_none() {
            self.log(
                LogKind::Err,
                "No validator to wipe — this session does not own one.".to_string(),
            );
            return;
        }
        self.log(LogKind::Info, "Wiping localnet…".to_string());
        // The bots quote against the ledger being wiped — stop them so none
        // keeps sending doomed txns at the fresh, empty validator. Killed, not
        // signalled: the take-off would write to the ledger being destroyed.
        self.bots.kill_all();
        // Confine the validator borrow to this expression, resolving the fresh
        // URL inside it, so the arms below are free to touch `self` again.
        //
        // `map` rather than a `match` with a `None => return` arm: presence was
        // established above, so that arm was unreachable, and it sat *after*
        // `kill_all()` — so were it ever reachable it would leave the bots
        // stopped with no wipe and no log line. Falling through cannot.
        let respawned = self
            .validator
            .as_mut()
            .map(|v| v.wipe_and_respawn().map(|()| v.rpc_url().to_string()));
        match respawned {
            None => {}
            Some(Err(e)) => self.log(LogKind::Err, format!("wipe failed: {e:#}")),
            Some(Ok(rpc_url)) => {
                self.client = chain::rpc(&rpc_url);
                // The fresh ledger has no history, so the measured CU costs
                // and the recent fills from the wiped one are stale — clear
                // both panes with it.
                self.cu.clear();
                self.fills.clear();
                self.unverified_markets.clear();
                self.basis_config_suspects.clear();
                // A respawned validator has a fresh genesis, so whatever was
                // verified was verified about a ledger that no longer exists.
                self.identity = Identity::Unchecked;
                self.dirty = true;
                self.log(
                    LogKind::Ok,
                    "Localnet wiped — validator restarting.".to_string(),
                );
            }
        }
    }

    /// Drain everything the running jobs have queued since the last tick.
    /// Returns whether a job's `Done` was among it.
    fn drain_jobs(&mut self) -> bool {
        let mut finished = false;
        while let Ok(ev) = self.rx.try_recv() {
            match ev {
                JobEvent::Log(s) => {
                    self.note_basis_state(&s);
                    self.log(LogKind::Info, s);
                }
                JobEvent::AccountsChanged => self.dirty = true,
                JobEvent::Cu {
                    label,
                    units,
                    signature,
                } => self.record_cu(label, units, signature),
                JobEvent::Fill { signature, event } => self.record_fill(signature, *event),
                JobEvent::Done { ok, summary } => {
                    self.job_running = false;
                    self.dirty = true;
                    finished = true;
                    self.log(if ok { LogKind::Ok } else { LogKind::Err }, summary);
                }
            }
        }
        finished
    }

    /// Classify the chain behind a localnet session's endpoint, once, on the
    /// first poll that reaches one.
    ///
    /// Lazy because the validator is still booting at launch, and one-shot
    /// because the answer cannot change until a wipe replaces the ledger
    /// (which resets it). A failed read leaves it [`Identity::Unchecked`] to
    /// be asked again next poll. Logged loudly when the answer is mainnet,
    /// since every write the panel offers is then refused.
    fn check_identity(&mut self) {
        if self.identity != Identity::Unchecked || !self.chain.validator_up {
            return;
        }
        self.identity = Identity::of_local(&chain::genesis_hash(&self.client));
        match self.identity {
            Identity::Mainnet => {
                if let Some(reason) = self.identity.write_refusal() {
                    self.log(LogKind::Err, format!("\u{26a0} {reason}"));
                }
            }
            Identity::Verified => {
                self.log(
                    LogKind::Info,
                    "Chain identity verified — a local ledger, not mainnet.".to_string(),
                );
            }
            Identity::Unchecked => {}
        }
    }

    /// Re-poll on-chain state if forced (`dirty`) or the interval elapsed, as
    /// [`poll_due`] gates it — `job_finished` is whether this tick drained a
    /// job's `Done`. Also reaps any maker bot that exited on its own, so the
    /// per-market status reflects a crashed or orphaned bot, and clamps the
    /// selection to the current market count (a wipe can drop the markets out
    /// from under it).
    fn maybe_refresh(&mut self, job_finished: bool) {
        if poll_due(
            self.ctx.cluster,
            self.dirty,
            self.last_refresh.elapsed(),
            self.in_prompt(),
            self.job_running,
            job_finished,
        ) {
            let previous = std::mem::take(&mut self.chain.markets);
            self.chain = accounts::poll(
                &self.client,
                self.ctx.cluster,
                &self.ctx.wallet.pubkey(),
                self.swapper.as_ref(),
                self.selected_market,
                &self.mint_symbols,
            );
            self.snapshot_stale = carry_markets(self.ctx.cluster, previous, &mut self.chain);
            self.snapshot_at = Some(Instant::now());
            self.chain.roster_markets = self.roster_markets.clone();
            self.chain.roster_leader = self.roster_leader;
            self.check_identity();
            let log = Logger::new(self.tx.clone());
            self.bots.reap(&log);
            self.takers.reap(&log);
            // The taker leaves no on-chain heartbeat (its flow is deliberately
            // quiet between bursts, so activity would flap), but the TUI owns
            // the child — so the swapper reads `Live` exactly when this session
            // is running its taker for the selected market, else `Unknown`.
            // Resolve the symbol before the mutable borrow of `swapper`.
            let taker_live = self
                .selected_symbol()
                .is_some_and(|s| self.takers.is_running(s));
            if taker_live {
                if let Some(swapper) = self.chain.swapper.as_mut() {
                    swapper.liveness = Liveness::Live;
                }
            }
            if !self.chain.markets.is_empty() && self.selected_market >= self.chain.markets.len() {
                self.selected_market = self.chain.markets.len() - 1;
            }
            self.last_refresh = Instant::now();
            self.dirty = false;
            // After the poll, not before: the participant holdings it read
            // belong to the old index, so a move forces one more poll for the
            // default market's own. While the market is absent (a wipe, or a
            // cluster that does not carry it) the clamp above governs alone.
            if self.follow_default_market {
                if let Some(idx) = accounts::market_index_for_symbol(
                    &self.chain.markets,
                    &self.mint_symbols,
                    market::DEFAULT_MARKET_SYMBOL,
                ) {
                    if idx != self.selected_market {
                        self.selected_market = idx;
                        self.dirty = true;
                    }
                }
            }
        }
    }

    /// Record a market's basis-sourcing state from a streamed maker-bot
    /// `[basis] <SYMBOL>: …` line — see [`classify_basis_line`].
    ///
    /// Two distinct conditions share the prefix and must not be conflated:
    ///
    /// - **no independent basis source** — a standing, expected state. The
    ///   market quotes off its FX anchor with a pinned basis, so its mid is
    ///   real but uncorroborated. Emitted once at maker startup.
    /// - **first observed basis outside the band** — a suspected *wiring*
    ///   error, since a first reading has no peg to have departed from.
    ///
    /// Both are latched rather than flipped: neither can recover within a run
    /// (the first is configuration, the second already happened), so there is
    /// no clearing line to listen for — only a wipe resets them.
    fn note_basis_state(&mut self, line: &str) {
        match classify_basis_line(line) {
            Some((symbol, BasisNote::Unverified)) => {
                self.unverified_markets.insert(symbol);
            }
            Some((symbol, BasisNote::SuspectConfig)) => {
                self.basis_config_suspects.insert(symbol);
            }
            None => {}
        }
    }

    /// Append a decoded fill to the ring (newest at the back), stamped with the
    /// observed time, trimming to [`FILLS_CAPACITY`], and mark the view dirty so
    /// the fills pane redraws.
    fn record_fill(&mut self, signature: String, event: FillEvent) {
        self.fills.push_back(FillRow {
            time: now_hms(),
            signature,
            event,
        });
        while self.fills.len() > FILLS_CAPACITY {
            self.fills.pop_front();
        }
        self.dirty = true;
    }

    /// Record an operation's measured CU with the signature and time of the
    /// transaction it measured, updating its row in place if the operation has
    /// run before — so the pane shows the latest cost and links to the latest
    /// transaction per label rather than an ever-growing history.
    fn record_cu(&mut self, label: String, units: u64, signature: String) {
        let time = now_hms();
        match self.cu.iter_mut().find(|r| r.label == label) {
            Some(row) => {
                row.units = units;
                row.signature = signature;
                row.time = time;
            }
            None => self.cu.push(CuRow {
                label,
                units,
                signature,
                time,
            }),
        }
    }

    /// Append `text` to the log (and mirror it to the on-disk log),
    /// trimming the in-memory ring to capacity. Multi-line text — e.g. a
    /// program-log stream folded into one error — is split so each line
    /// renders on its own row.
    ///
    /// The one sink for the pane and its file, so the endpoint redaction
    /// (the same as [`crate::cluster::redact`]) is applied here rather than at each of
    /// the many sites that format an RPC error.
    fn log(&mut self, kind: LogKind, text: String) {
        append_log(
            &mut self.log,
            self.log_file.as_mut(),
            crate::cluster::registered_rpc_url(),
            kind,
            &text,
        );
    }
}

/// The body of [`App::log`] over an explicit `rpc_url` and file, so the
/// sink's redaction is testable without a whole [`App`] or the process-wide
/// endpoint registration: `text` is redacted against `rpc_url` before it
/// reaches either the file or the `ring`.
fn append_log<W: Write>(
    ring: &mut VecDeque<(LogKind, String)>,
    file: Option<&mut W>,
    rpc_url: Option<&str>,
    kind: LogKind,
    text: &str,
) {
    let text = crate::cluster::redact_against(text, rpc_url);
    if let Some(file) = file {
        let _ = writeln!(file, "{text}");
    }
    for line in text.split('\n') {
        ring.push_back((kind, line.to_string()));
    }
    while ring.len() > LOG_CAPACITY {
        ring.pop_front();
    }
}

impl Drop for App {
    fn drop(&mut self) {
        // Tear down the explorer container unless Docker was never there, so
        // quitting leaves no orphan — mirrors the owned `Validator`, whose own
        // `Drop` kills its child and wipes its temp ledger right after. `stop`
        // is a no-op if the container isn't up (e.g. quit mid-build).
        if self.ctx.explorer_state.load(Ordering::SeqCst) != explorer::state::NO_DOCKER {
            let _ = explorer::stop(&self.ctx.repo_root);
        }
    }
}

/// The current **local** wall-clock time as `HH:MM:SS` — the timestamp stamped
/// on each fill and CU row as the event loop records it. Uses `libc::localtime_r`
/// (thread-safe, and it applies the system timezone) rather than the `time`
/// crate's local-offset, which refuses to run in a multithreaded process — the
/// TUI has background threads by the time it records anything. Falls back to a
/// zeroed time only if the epoch or conversion fails.
fn now_hms() -> String {
    use std::time::{SystemTime, UNIX_EPOCH};
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as libc::time_t)
        .unwrap_or(0);
    // SAFETY: `localtime_r` writes into our stack `tm` and returns a pointer to
    // it (or null on failure); we read only the plain int fields either way.
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    unsafe { libc::localtime_r(&secs, &mut tm) };
    format!("{:02}:{:02}:{:02}", tm.tm_hour, tm.tm_min, tm.tm_sec)
}

/// Parse the typed swap-units buffer into a whole number: `Some(n)` for a
/// positive integer, `None` for empty, zero, or non-numeric input (the caller
/// refuses it). Split out so it's testable without an `App`. The leader
/// prompt parses through [`LeaderOp::parse_amount`] instead, since a 0% fee
/// is a real rate.
pub(crate) fn parse_positive_amount(buf: &str) -> Option<u64> {
    match buf.parse::<u64>() {
        Ok(n) if n > 0 => Some(n),
        _ => None,
    }
}

/// Whether `word` confirms a leader send: exactly `yes`, whole and
/// lower-case, like the launch gate — a `y`, a `Yes` or a trailing space is a
/// refusal, since the gate's whole job is to interrupt a reflex.
fn is_confirmation(word: &str) -> bool {
    word == "yes"
}

/// Human label for a probe-swap side — for the status bar, the actions pane,
/// and the flip log line.
pub(crate) fn swap_side_label(side: SwapSide) -> &'static str {
    match side {
        SwapSide::Buy => "Buy",
        SwapSide::Sell => "Sell",
    }
}

/// The payload whose click-target rectangle contains `(col, row)`, if any — the
/// lookup behind [`App::address_at`] and [`App::signature_at`], generic over the
/// target payload (an account [`Pubkey`] or a transaction signature `String`)
/// and split out so it's testable without an `App`.
fn hit_target<T: Clone>(targets: &[(Rect, T)], col: u16, row: u16) -> Option<T> {
    let pos = Position { x: col, y: row };
    targets
        .iter()
        .find_map(|(rect, payload)| rect.contains(pos).then(|| payload.clone()))
}

/// RAII guard for the alternate-screen / raw-mode terminal. Restores the
/// terminal on drop (including during a panic unwind).
struct TerminalGuard {
    term: Terminal<CrosstermBackend<io::Stdout>>,
}

impl TerminalGuard {
    fn new(mut term: Terminal<CrosstermBackend<io::Stdout>>) -> Self {
        let _ = enable_raw_mode();
        // Capture the mouse so a click on an account row can open it in the
        // explorer. This does take over the terminal's native click-drag
        // selection; hold Shift (most terminals) to select/copy as usual, and
        // the full log is mirrored to the on-disk file shown in its title
        // regardless.
        let _ = execute!(term.backend_mut(), EnterAlternateScreen, EnableMouseCapture);
        let _ = term.hide_cursor();
        let _ = term.clear();
        Self { term }
    }
}

impl Drop for TerminalGuard {
    fn drop(&mut self) {
        let _ = disable_raw_mode();
        let _ = execute!(
            self.term.backend_mut(),
            DisableMouseCapture,
            LeaveAlternateScreen
        );
        let _ = self.term.show_cursor();
    }
}

/// What a maker-bot `[basis]` line says about a market.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum BasisNote {
    /// The market has no independent basis source and quotes on a pinned
    /// basis — expected and permanent, not a fault.
    Unverified,
    /// The market's first observed basis was already out of band, which points
    /// at the feed wiring rather than at a peg event.
    SuspectConfig,
}

/// Parse a streamed maker-bot `[basis] <SYMBOL>: <detail>` line into the market
/// it concerns and what it says. `None` for any other line.
///
/// Matching on the maker's own phrasing keeps the two conditions distinct at
/// the boundary: they share a prefix but mean opposite things to an operator —
/// one is a standing property of the roster, the other is a bug to go fix.
fn classify_basis_line(line: &str) -> Option<(String, BasisNote)> {
    // Found anywhere in the line rather than anchored at its start: `bot::stream`
    // re-tags every child line as `[<symbol>] <line>` before it reaches the event
    // loop, so what arrives here is `[MXNe] [basis] MXNe: …`. An anchored
    // `strip_prefix` compiles, passes an unwrapped unit test, and then never
    // fires on real output.
    let (_, tagged) = line.split_once("[basis] ")?;
    let (symbol, detail) = tagged.split_once(':')?;
    let note = if detail.contains("no independent basis source") {
        BasisNote::Unverified
    } else if detail.contains("outside the sane band") {
        BasisNote::SuspectConfig
    } else {
        return None;
    };
    Some((symbol.trim().to_string(), note))
}

#[cfg(test)]
mod poll_gate_tests {
    use super::{
        carry_markets, poll_due, snapshot_label, ChainState, Cluster, MAINNET_REFRESH_INTERVAL,
        REFRESH_INTERVAL,
    };
    use crate::accounts::tests::market;
    use std::time::Duration;

    const NOW: Duration = Duration::ZERO;

    /// `poll_due` with nothing but `forced` and `elapsed` set.
    fn idle(cluster: Cluster, forced: bool, elapsed: Duration) -> bool {
        poll_due(cluster, forced, elapsed, false, false, false)
    }

    #[test]
    fn localnet_keeps_its_700_ms_poll_and_immediate_forced_polls() {
        let l = Cluster::Localnet;
        assert!(!idle(l, false, REFRESH_INTERVAL - Duration::from_millis(1)));
        assert!(idle(l, false, REFRESH_INTERVAL));
        assert!(idle(l, true, NOW));
        // Nothing mainnet holds on holds here.
        assert!(poll_due(l, true, NOW, true, true, true));
    }

    #[test]
    fn mainnet_polls_on_a_30_s_interval_and_r_forces_one_at_once() {
        let m = Cluster::Mainnet;
        assert!(!idle(m, false, REFRESH_INTERVAL));
        assert!(!idle(
            m,
            false,
            MAINNET_REFRESH_INTERVAL - Duration::from_secs(1)
        ));
        assert!(idle(m, false, MAINNET_REFRESH_INTERVAL));
        assert!(idle(m, true, NOW));
    }

    #[test]
    fn an_open_prompt_holds_every_mainnet_poll_until_it_closes() {
        let m = Cluster::Mainnet;
        let long = MAINNET_REFRESH_INTERVAL * 2;
        assert!(!poll_due(m, true, NOW, true, false, false));
        assert!(!poll_due(m, false, long, true, false, false));
        // Closed, by confirm or by cancel alike, the held forced poll runs:
        // the gate reads only whether a prompt is open, and `forced` was kept.
        assert!(poll_due(m, true, NOW, false, false, false));
    }

    #[test]
    fn a_running_job_holds_a_forced_poll_until_its_done_is_drawn() {
        let m = Cluster::Mainnet;
        // `AccountsChanged` mid-job: held.
        assert!(!poll_due(m, true, NOW, false, true, false));
        // The tick its `Done` is drained: skipped, so the result line draws.
        assert!(!poll_due(m, true, NOW, false, false, true));
        // The next tick: the one poll the job costs.
        assert!(poll_due(m, true, NOW, false, false, false));
        // A job never pins the panes: the interval still runs beside it.
        assert!(poll_due(
            m,
            false,
            MAINNET_REFRESH_INTERVAL,
            false,
            true,
            false
        ));
    }

    #[test]
    fn an_empty_mainnet_scan_keeps_the_last_good_markets_and_reads_stale() {
        let mut next = ChainState::default();
        assert!(carry_markets(
            Cluster::Mainnet,
            vec![market(1, 7)],
            &mut next
        ));
        assert_eq!(next.markets.len(), 1);
        // No good list yet: nothing to keep, and `c` still refuses.
        let mut next = ChainState::default();
        assert!(!carry_markets(Cluster::Mainnet, Vec::new(), &mut next));
        assert!(next.markets.is_empty());
        // A scan that found markets replaces the old list.
        let mut next = ChainState {
            markets: vec![market(1, 8)],
            ..ChainState::default()
        };
        assert!(!carry_markets(
            Cluster::Mainnet,
            vec![market(1, 7), market(1, 9)],
            &mut next
        ));
        assert_eq!(next.markets.len(), 1);
        // Localnet shows what the scan found, as before.
        let mut next = ChainState::default();
        assert!(!carry_markets(
            Cluster::Localnet,
            vec![market(1, 7)],
            &mut next
        ));
        assert!(next.markets.is_empty());
    }

    #[test]
    fn the_status_line_shows_the_snapshot_age_and_a_stale_list() {
        assert_eq!(snapshot_label(None, false), "");
        assert_eq!(
            snapshot_label(Some(Duration::from_millis(12_400)), false),
            " · snapshot 12s old "
        );
        assert_eq!(
            snapshot_label(Some(NOW), true),
            " · snapshot 0s old · STALE markets (last scan empty) "
        );
    }
}

#[cfg(test)]
mod tests {
    use super::{
        append_log, classify_basis_line, classify_quit, hit_target, is_confirmation,
        parse_positive_amount, swap_side_label, Action, BasisNote, LogKind, QuitEvent, QuitGuard,
        SwapSide, QUIT_HOLD_OFF, QUIT_REPEAT_GAP,
    };
    use crossterm::event::{
        Event, KeyCode, KeyEvent, KeyEventKind, KeyModifiers, MouseButton, MouseEvent,
        MouseEventKind,
    };
    use ratatui::layout::Rect;
    use solana_pubkey::Pubkey;
    use std::collections::VecDeque;
    use std::time::{Duration, Instant};

    /// The log sink redacts before either destination: a real client error
    /// from a keyed endpoint, logged through [`append_log`], leaves the key in
    /// neither the pane's ring nor the on-disk mirror. Dropping
    /// `append_log`'s `redact_against` call fails this; the pure function's
    /// own tests would not. (`App::log`'s endpoint argument is not pinned.)
    #[test]
    fn the_log_sink_strips_a_keyed_endpoint_from_the_pane_and_the_file() {
        const KEY: &str = "SUPERSECRET0123";
        let keyed = format!("http://127.0.0.1:1/?api-key={KEY}");
        // Port 1 refuses, so the HTTP layer formats the request URL itself.
        let err = crate::chain::rpc(&keyed).get_genesis_hash().unwrap_err();
        let text = format!("poll — {:#}\nsecond line", anyhow::anyhow!(err));
        assert!(
            text.contains(KEY),
            "the error no longer carries the key: {text}"
        );

        let mut ring = VecDeque::new();
        let mut file = Vec::new();
        append_log(
            &mut ring,
            Some(&mut file),
            Some(&keyed),
            LogKind::Err,
            &text,
        );

        let file = String::from_utf8(file).unwrap();
        assert!(file.contains("127.0.0.1"), "dropped the host: {file}");
        assert!(!file.contains(KEY), "the file leaked the key: {file}");
        assert!(ring.len() >= 2, "multi-line text is one row per line");
        for (_, line) in &ring {
            assert!(!line.contains(KEY), "the pane leaked the key: {line}");
            assert!(
                !line.contains("api-key"),
                "the pane leaked the query: {line}"
            );
        }
    }

    /// The client wraps an account read's transport failure as an RPC error
    /// whose text ends in the request URL; [`crate::chain::describe_rpc_error`]
    /// withholds it on its own, so it stays out of the pane and the file even
    /// with no endpoint registered for the sink to strip.
    #[test]
    fn an_rpc_error_carrying_a_url_never_reaches_the_log() {
        use solana_client::{client_error::ClientError, rpc_request::RpcError};
        const KEY: &str = "SUPERSECRET0123";
        let err = ClientError::from(RpcError::ForUser(format!(
            "AccountNotFound: pubkey=11111111111111111111111111111111: error sending \
             request for url (https://rpc.example.com/?api-key={KEY})"
        )));
        assert!(err.to_string().contains(KEY), "the fixture lost the key");
        let text = format!("send — {}", crate::chain::describe_rpc_error(&err));

        let mut ring = VecDeque::new();
        let mut file = Vec::new();
        append_log(&mut ring, Some(&mut file), None, LogKind::Err, &text);

        let file = String::from_utf8(file).unwrap();
        for line in std::iter::once(file.as_str()).chain(ring.iter().map(|(_, l)| l.as_str())) {
            assert!(!line.contains(KEY), "leaked the key: {line}");
            assert!(!line.contains("rpc.example.com"), "leaked the URL: {line}");
            assert!(
                line.contains("withheld"),
                "says the detail was withheld: {line}"
            );
        }
    }

    /// A warned quit is held once, the next quit exits without reading the
    /// warning again, and any key between re-arms it.
    #[test]
    fn a_warned_quit_exits_only_on_the_next_press() {
        let t0 = Instant::now();
        let mut guard = QuitGuard::default();
        let warn = || Some("kept writer".to_string());
        // Nothing to warn about: the first press exits.
        assert_eq!(guard.quit(t0, || None), None);
        // Held, then the second press exits without calling the warning.
        assert_eq!(guard.quit(t0, warn).as_deref(), Some("kept writer"));
        assert_eq!(
            guard.quit(t0, || unreachable!("read on the second press")),
            None
        );
        // Another key between the presses re-arms the hold.
        assert!(guard.quit(t0, warn).is_some());
        guard.stand_down();
        assert!(guard.quit(t0, warn).is_some());
        assert_eq!(guard.quit(t0, warn), None);
    }

    fn press(code: KeyCode) -> Event {
        Event::Key(KeyEvent::new(code, KeyModifiers::NONE))
    }

    /// Esc quits from the dashboard, but on a held quit it cancels it: the
    /// TUI keeps running and the guard re-arms. `q` and Ctrl-C still exit.
    #[test]
    fn esc_on_a_held_warning_cancels_rather_than_quits() {
        assert_eq!(
            classify_quit(&press(KeyCode::Esc), false, false),
            QuitEvent::Quit
        );
        assert_eq!(
            classify_quit(&press(KeyCode::Esc), false, true),
            QuitEvent::Other
        );
        assert_eq!(
            classify_quit(&press(KeyCode::Char('q')), false, true),
            QuitEvent::Quit
        );
        let ctrl_c = Event::Key(KeyEvent::new(KeyCode::Char('c'), KeyModifiers::CONTROL));
        assert_eq!(classify_quit(&ctrl_c, false, true), QuitEvent::Quit);
    }

    /// A prompt's keys — its `q` and Esc included — and non-key events re-arm
    /// a held quit rather than slipping past the guard.
    #[test]
    fn a_prompt_key_or_non_key_event_re_arms_the_guard() {
        for held in [false, true] {
            for code in [KeyCode::Char('q'), KeyCode::Esc, KeyCode::Char('5')] {
                assert_eq!(classify_quit(&press(code), true, held), QuitEvent::Other);
            }
            assert_eq!(
                classify_quit(&Event::Resize(80, 24), false, held),
                QuitEvent::Other
            );
            assert_eq!(
                classify_quit(&Event::FocusGained, false, held),
                QuitEvent::Other
            );
            assert_eq!(
                classify_quit(&mouse(MouseEventKind::Down(MouseButton::Left)), false, held),
                QuitEvent::Other
            );
        }
    }

    fn mouse(kind: MouseEventKind) -> Event {
        Event::Mouse(MouseEvent {
            kind,
            column: 0,
            row: 0,
            modifiers: KeyModifiers::NONE,
        })
    }

    /// Through the guard itself: a held quit survives only ignored events,
    /// so a prompt key, a resize or Esc between the presses means the next
    /// `q` warns again, while a pointer nudge does not.
    #[test]
    fn the_guard_re_arms_on_every_event_but_a_quit_or_an_ignored_one() {
        let t0 = Instant::now();
        let warn = || Some("kept writer".to_string());
        let between = [
            (press(KeyCode::Char('5')), true),
            (press(KeyCode::Esc), false),
            (Event::Resize(80, 24), false),
        ];
        for (ev, in_prompt) in between {
            let mut guard = QuitGuard::default();
            assert!(guard.quit(t0, warn).is_some());
            assert_eq!(guard.on_event(&ev, in_prompt, t0), QuitEvent::Other);
            assert!(guard.quit(t0, warn).is_some(), "{ev:?} did not re-arm");
        }
        for kind in [
            MouseEventKind::Moved,
            MouseEventKind::ScrollDown,
            MouseEventKind::Up(MouseButton::Left),
        ] {
            let mut guard = QuitGuard::default();
            assert!(guard.quit(t0, warn).is_some());
            assert_eq!(guard.on_event(&mouse(kind), false, t0), QuitEvent::Ignore);
            assert_eq!(guard.quit(t0, warn), None, "{kind:?} re-armed the hold");
        }
    }

    /// A key release or repeat neither quits nor re-arms, so a `q` released
    /// between two presses cannot stand the hold down or count as the second.
    #[test]
    fn a_key_release_is_ignored() {
        for kind in [KeyEventKind::Release, KeyEventKind::Repeat] {
            let mut k = KeyEvent::new(KeyCode::Char('q'), KeyModifiers::NONE);
            k.kind = kind;
            assert_eq!(
                classify_quit(&Event::Key(k), false, true),
                QuitEvent::Ignore
            );
        }
    }

    /// One `q` press through the guard at `at`, as `App::handle_event` routes
    /// it: whether it exits, holds with the warning, or is ignored.
    fn q_at(guard: &mut QuitGuard, at: Instant) -> &'static str {
        match guard.on_event(&press(KeyCode::Char('q')), false, at) {
            QuitEvent::Quit => match guard.quit(at, || Some("kept writer".to_string())) {
                Some(_) => "held",
                None => "exit",
            },
            QuitEvent::Ignore => "ignored",
            QuitEvent::Other => unreachable!("q on the dashboard is a quit"),
        }
    }

    /// A long press on `q` with a kept writer — repeats arriving as plain
    /// presses, 40 ms apart, through and past the drain — holds the warning
    /// however long the key stays down; the first press after a pause past
    /// the repeat gap and the hold-off quits.
    #[test]
    fn a_held_q_repeating_past_the_drain_does_not_quit() {
        let ms = Duration::from_millis;
        let t0 = Instant::now();
        let mut guard = QuitGuard::default();
        assert_eq!(q_at(&mut guard, t0), "held");
        // The balance reads take 300 ms; the repeats buffered behind them
        // are dropped by the loop's drain, which then settles the hold.
        guard.settle(t0 + ms(300));
        // The key stays down for three more seconds, repeating every 40 ms:
        // inside the hold-off at first, then each inside the last one's gap.
        let mut last = t0 + ms(300);
        for i in 1..=75 {
            last = t0 + ms(300 + 40 * i);
            assert_eq!(q_at(&mut guard, last), "ignored", "repeat {i}");
            assert!(guard.held.is_some(), "repeat {i} stood the hold down");
        }
        // Released, then pressed deliberately after a pause: the quit.
        assert_eq!(q_at(&mut guard, last + QUIT_REPEAT_GAP + ms(100)), "exit");
    }

    /// With fast balance reads the first repeat follows the press only after
    /// the terminal's initial delay; the hold-off catches it. A slow tapper
    /// inside the hold-off is not trapped: their next press, past both
    /// windows, quits.
    #[test]
    fn the_hold_off_catches_the_first_repeat_after_the_initial_delay() {
        let ms = Duration::from_millis;
        let t0 = Instant::now();
        let mut guard = QuitGuard::default();
        assert_eq!(q_at(&mut guard, t0), "held");
        guard.settle(t0);
        // X11's default 660 ms initial delay: past the repeat gap, inside the
        // hold-off.
        assert!(ms(660) > QUIT_REPEAT_GAP && ms(660) < QUIT_HOLD_OFF);
        assert_eq!(q_at(&mut guard, t0 + ms(660)), "ignored");
        assert_eq!(q_at(&mut guard, t0 + QUIT_HOLD_OFF + ms(400)), "exit");
    }

    /// Balance reads slower than the hold-off: without the settle after the
    /// drain, the first repeat read once they return would be past both
    /// windows, counted from the press, and quit.
    #[test]
    fn the_windows_count_from_the_settle_not_the_press() {
        let ms = Duration::from_millis;
        let t0 = Instant::now();
        let mut guard = QuitGuard::default();
        assert_eq!(q_at(&mut guard, t0), "held");
        guard.settle(t0 + ms(1500));
        assert_eq!(q_at(&mut guard, t0 + ms(1540)), "ignored");
    }

    /// A chain poll stalling the loop mid-hold: the repeats buffered behind
    /// it are read late, the first one long after the last, but the stall
    /// is not listening time, so it still reads as repeat.
    #[test]
    fn a_stalled_loop_does_not_stretch_the_repeat_gap() {
        let ms = Duration::from_millis;
        let t0 = Instant::now();
        let mut guard = QuitGuard::default();
        assert_eq!(q_at(&mut guard, t0), "held");
        guard.settle(t0);
        for i in 1..=40 {
            assert_eq!(q_at(&mut guard, t0 + ms(40 * i)), "ignored", "repeat {i}");
        }
        // Past the hold-off; the loop then spends 400 ms in a refresh.
        guard.pause(ms(400));
        assert_eq!(q_at(&mut guard, t0 + ms(1600 + 400)), "ignored");
        assert_eq!(q_at(&mut guard, t0 + ms(2040)), "ignored");
        // A real pause, in listening time, still confirms.
        assert_eq!(q_at(&mut guard, t0 + ms(2040) + QUIT_REPEAT_GAP), "exit");
    }

    /// The shape the parser actually receives at runtime: `bot::stream` prepends
    /// `[<symbol>] ` to every child line, so the marker sits mid-line rather than
    /// at column 0. An anchored `strip_prefix` passes the untagged cases below
    /// and still never fires in the running TUI, which is exactly the bug this
    /// case exists to pin down.
    #[test]
    fn classify_basis_line_matches_the_tag_bot_stream_prepends() {
        assert_eq!(
            classify_basis_line(
                "[MXNe] [basis] MXNe: no independent basis source — quoting the \
                 FX anchor with a pinned basis of 1.0000 (unverified)"
            ),
            Some(("MXNe".to_string(), BasisNote::Unverified))
        );
        assert_eq!(
            classify_basis_line(
                "[ZARP] [basis] ZARP: first observed basis 0.5225 is outside the \
                 sane band [0.90, 1.10] — a first reading cannot be a peg event"
            ),
            Some(("ZARP".to_string(), BasisNote::SuspectConfig))
        );
    }

    /// The two `[basis]` conditions share a prefix but must never be conflated:
    /// one is a permanent roster property, the other is a wiring bug.
    #[test]
    fn classify_basis_line_separates_the_two_conditions() {
        assert_eq!(
            classify_basis_line(
                "[basis] MXNe: no independent basis source — quoting the FX \
                 anchor with a pinned basis of 1.0000 (unverified)"
            ),
            Some(("MXNe".to_string(), BasisNote::Unverified))
        );
        assert_eq!(
            classify_basis_line(
                "[basis] ZARP: first observed basis 0.5225 is outside the sane \
                 band [0.90, 1.10] — a first reading cannot be a peg event"
            ),
            Some(("ZARP".to_string(), BasisNote::SuspectConfig))
        );
        // Unrelated maker output, and a `[basis]` line saying something else,
        // are both ignored rather than latching an alert.
        assert_eq!(classify_basis_line("[feed] coingecko recovered"), None);
        assert_eq!(classify_basis_line("[basis] EURC: nothing notable"), None);
        assert_eq!(classify_basis_line("maker-bot live: 7 markets"), None);
    }

    #[test]
    fn swap_side_label_names_each_side() {
        assert_eq!(swap_side_label(SwapSide::Buy), "Buy");
        assert_eq!(swap_side_label(SwapSide::Sell), "Sell");
    }

    #[test]
    fn only_the_exact_word_yes_confirms_a_leader_send() {
        assert!(is_confirmation("yes"));
        for word in ["", "y", "Yes", "YES", "yes ", " yes", "yes please", "no"] {
            assert!(!is_confirmation(word), "{word:?} must refuse");
        }
    }

    #[test]
    fn every_leader_action_and_only_those_open_the_prompt() {
        use crate::leader::LeaderOp;
        assert_eq!(Action::LeaderDeposit.leader_op(), Some(LeaderOp::Deposit));
        assert_eq!(Action::LeaderWithdraw.leader_op(), Some(LeaderOp::Withdraw));
        assert_eq!(Action::SetPerfFee.leader_op(), Some(LeaderOp::SetPerfFee));
        // The rotation has its own prompt, not the amount one.
        assert_eq!(Action::RotateLeader.leader_op(), None);
        assert_eq!(Action::Deposit.leader_op(), None);
    }
    #[test]
    fn parse_positive_amount_accepts_positive_integers_only() {
        assert_eq!(parse_positive_amount("10"), Some(10));
        assert_eq!(parse_positive_amount("1"), Some(1));
        assert_eq!(parse_positive_amount("1000000"), Some(1_000_000));
        // Leading zeros are fine — still a positive integer.
        assert_eq!(parse_positive_amount("007"), Some(7));
        // Empty, zero, and non-numeric input keep the current amount.
        assert_eq!(parse_positive_amount(""), None);
        assert_eq!(parse_positive_amount("0"), None);
        assert_eq!(parse_positive_amount("00"), None);
        assert_eq!(parse_positive_amount("12x"), None);
    }

    #[test]
    fn hit_target_matches_only_the_containing_row() {
        let a = Pubkey::new_from_array([1u8; 32]);
        let b = Pubkey::new_from_array([2u8; 32]);
        // Two stacked single-row targets, side-inset like the accounts pane.
        let targets = [
            (
                Rect {
                    x: 2,
                    y: 3,
                    width: 10,
                    height: 1,
                },
                a,
            ),
            (
                Rect {
                    x: 2,
                    y: 4,
                    width: 10,
                    height: 1,
                },
                b,
            ),
        ];
        // A click inside the first row hits its address; the second, the other.
        assert_eq!(hit_target(&targets, 5, 3), Some(a));
        assert_eq!(hit_target(&targets, 5, 4), Some(b));
        // Right edge is exclusive (x + width), left edge inclusive.
        assert_eq!(hit_target(&targets, 2, 3), Some(a));
        assert_eq!(hit_target(&targets, 12, 3), None);
        // Outside every target — the border column and an empty row.
        assert_eq!(hit_target(&targets, 1, 3), None);
        assert_eq!(hit_target(&targets, 5, 9), None);
        assert_eq!(hit_target::<Pubkey>(&[], 5, 3), None);
    }
}
