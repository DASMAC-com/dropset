//! The state table: one event and what the supervisor knows of the task
//! go in, the new state and the actions to carry out, in order, come out.
//!
//! | From      | To       | When                                                   |
//! | --------- | --------- | ------------------------------------------------------ |
//! | (new)     | `Running` | node start; a plan starts it; no stop asked            |
//! | `Running` | `Backoff` | it failed, not parking, no stop asked                  |
//! | `Running` | `Parked`  | it failed with `Config` or `Auth`, no stop asked       |
//! | `Running` | `Stopped` | it ended, or was aborted, after a stop was asked       |
//! | `Running` | `Stopped` | it ended after a plan removed it; markets excluded     |
//! | `Running` | `Stopped` | a run-once task returned `Ok`                          |
//! | `Backoff` | `Running` | the wait ran out; it is started again                  |
//! | `Backoff` | `Stopped` | a stop was asked, or a plan removed it; wait dropped   |
//! | `Parked`  | `Running` | a reload tries it again, its failures in a row at zero |
//! | `Parked`  | `Stopped` | a stop was asked, or a plan removed it                 |
//!
//! Three readings the rows leave open. A stop asked of a running task,
//! or its removal by a plan, is not a transition: it stays `Running`
//! until it ends, and sends no record. An aborted future arrives as an
//! ending (`Failed`, `Panicked` or `ReturnedOk`), and only after a stop
//! was asked. And a wait that runs out, or a reload, once a stop was
//! asked goes to `Stopped`, not `Running`.
//!
//! Any other pair cannot happen, and comes back as an `Unreachable`
//! value, never a panic.

use super::{ErrorKind, Runs, TaskKind, TaskState};
use crate::model::AdapterError;

/// What happened to a task.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Event {
    /// The task was started for the first time. The loop adds no task
    /// once a stop was asked.
    Started,
    /// Its future returned an error.
    Failed(AdapterError),
    /// It panicked, in its future or in the `run` that builds it.
    Panicked,
    /// Its future returned `Ok`.
    ReturnedOk,
    /// The wait before its restart ran out.
    WaitRanOut,
    /// The node was asked to stop. Sent to every task not yet `Stopped`:
    /// a stopped task, a finished run-once one included, is skipped. For
    /// a task in `Backoff` the loop drops its pending restart.
    StopAsked,
    /// A plan stops the task for good, and the loop then forgets it. The
    /// loop sets `stop_asked` and `removed` first, and sends it only to a
    /// task `Running`, in `Backoff` or `Parked`.
    Removed,
    /// A plan tried a parked task again, from zero failures in a row.
    Reload,
}

impl Event {
    fn name(&self) -> &'static str {
        match self {
            Self::Started => "started",
            Self::Failed(_) => "failed",
            Self::Panicked => "panicked",
            Self::ReturnedOk => "returned ok",
            Self::WaitRanOut => "wait ran out",
            Self::StopAsked => "stop asked",
            Self::Removed => "removed",
            Self::Reload => "reload",
        }
    }
}

/// What the supervisor knows of a task when an event arrives.
#[derive(Clone, Copy, Debug)]
pub struct Task {
    /// `None` for a task not yet started.
    pub state: Option<TaskState>,
    pub kind: TaskKind,
    pub runs: Runs,
    /// Its failures in a row, after `failures_after_run` has been applied
    /// to the run that just ended.
    pub failures: u32,
    /// Whether a stop has been asked. Every ending after it is `Stopped`.
    pub stop_asked: bool,
    /// Whether a plan removed it: its ending, once it ends, excludes its
    /// markets as a failure's does, with no line.
    pub removed: bool,
}

/// A log line the supervisor writes, each named `task <variant>` in the
/// log. `failures` is the task's failures in a row, the same number on the
/// failure line and the restart line after.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum LogLine {
    /// `task failed`: an error returned, or a quiet return.
    Failed {
        error_kind: ErrorKind,
        failures: u32,
    },
    /// `task panicked`.
    Panicked { failures: u32 },
    /// `task parked`, at `error`.
    Parked {
        error_kind: ErrorKind,
        failures: u32,
    },
    /// `task restarted`, once the wait ends or a reload retries it.
    Restarted { failures: u32 },
    /// `task finished`, at `info`: a run-once task returned `Ok`.
    Finished,
}

/// One thing the loop carries out. A failure's actions come in the order
/// markets, then the line, then the timer: a reader acting on a dead book
/// is the only harm that grows with each microsecond.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Action {
    /// The ending of a failure or of a plan's removal. The state store
    /// has already excluded the task's markets, as it does on every
    /// ending; on a failure the loop marks a failed writer's storage down
    /// and runs the spec's failure call.
    ExcludeMarkets,
    /// Write the line, with the task's id and the error's scrubbed text.
    Log(LogLine),
    /// Restart the task after `wait(failures, <a random draw>)`.
    ScheduleRestart { failures: u32 },
    /// Send one task-state record of the transition.
    SendTaskState {
        from: Option<TaskState>,
        to: TaskState,
        error_kind: Option<ErrorKind>,
        failures: u32,
    },
    /// Call the task's `run` and spawn the future it returns.
    Start,
}

/// The result of one event.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Outcome {
    pub state: TaskState,
    pub failures: u32,
    pub actions: Vec<Action>,
}

/// An event that cannot arrive in the task's state.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Unreachable {
    pub from: Option<TaskState>,
    pub event: &'static str,
}

/// Applies one event to a task.
///
/// A stop asked of a running task changes nothing here: it counts as
/// `Running` until it ends, and its ending then goes to `Stopped`.
pub fn transition(task: &Task, event: &Event) -> Result<Outcome, Unreachable> {
    use TaskState::*;
    let Some(from) = task.state else {
        return match event {
            Event::Started if !task.stop_asked => Ok(started(task, None)),
            _ => Err(Unreachable {
                from: None,
                event: event.name(),
            }),
        };
    };
    match (from, event) {
        (Running, Event::StopAsked | Event::Removed) => Ok(Outcome {
            state: Running,
            failures: task.failures,
            actions: vec![],
        }),
        (Running, Event::Failed(_) | Event::Panicked | Event::ReturnedOk) => Ok(ended(task, event)),
        (Backoff, Event::WaitRanOut) if !task.stop_asked => Ok(restarted(task, from)),
        // A retry starts the count again: a parked task waits on a change
        // of config, not on time, so its count says nothing of the next run.
        (Parked, Event::Reload) if !task.stop_asked => Ok(restarted(
            &Task {
                failures: 0,
                ..*task
            },
            from,
        )),
        (Backoff, Event::WaitRanOut | Event::StopAsked | Event::Removed)
        | (Parked, Event::Reload | Event::StopAsked | Event::Removed) => {
            Ok(stopped(task, from, vec![]))
        }
        _ => Err(Unreachable {
            from: Some(from),
            event: event.name(),
        }),
    }
}

fn record(
    from: Option<TaskState>,
    to: TaskState,
    error_kind: Option<ErrorKind>,
    failures: u32,
) -> Action {
    Action::SendTaskState {
        from,
        to,
        error_kind,
        failures,
    }
}

fn started(task: &Task, from: Option<TaskState>) -> Outcome {
    let actions = vec![
        Action::Start,
        record(from, TaskState::Running, None, task.failures),
    ];
    Outcome {
        state: TaskState::Running,
        failures: task.failures,
        actions,
    }
}

fn restarted(task: &Task, from: TaskState) -> Outcome {
    let mut outcome = started(task, Some(from));
    let line = LogLine::Restarted {
        failures: task.failures,
    };
    outcome.actions.insert(0, Action::Log(line));
    outcome
}

fn stopped(task: &Task, from: TaskState, mut actions: Vec<Action>) -> Outcome {
    actions.push(record(Some(from), TaskState::Stopped, None, task.failures));
    Outcome {
        state: TaskState::Stopped,
        failures: task.failures,
        actions,
    }
}

/// A running task's future ended: by an error, a panic or a return.
fn ended(task: &Task, event: &Event) -> Outcome {
    // After a stop, however it ends means nothing: no failure line, no
    // failure call, no restart. A panic's note goes unread. The store has
    // excluded its markets either way; only a task a plan removed takes
    // `ExcludeMarkets`, which runs no failure call for it.
    if task.stop_asked || task.removed {
        let actions = if task.removed {
            vec![Action::ExcludeMarkets]
        } else {
            vec![]
        };
        return stopped(task, TaskState::Running, actions);
    }
    let error_kind = match (event, task.runs) {
        (Event::ReturnedOk, Runs::Once) => {
            return stopped(
                task,
                TaskState::Running,
                vec![Action::Log(LogLine::Finished)],
            );
        }
        (Event::ReturnedOk, Runs::Forever) => Some(ErrorKind::Returned),
        (Event::Failed(error), _) => Some(ErrorKind::of(error)),
        _ => None,
    };
    let failures = task.failures.saturating_add(1);
    let parks =
        task.kind.can_park() && matches!(error_kind, Some(ErrorKind::Config | ErrorKind::Auth));
    let (state, line) = match error_kind {
        None => (TaskState::Backoff, LogLine::Panicked { failures }),
        Some(error_kind) if parks => (
            TaskState::Parked,
            LogLine::Parked {
                error_kind,
                failures,
            },
        ),
        Some(error_kind) => (
            TaskState::Backoff,
            LogLine::Failed {
                error_kind,
                failures,
            },
        ),
    };
    let mut actions = vec![Action::ExcludeMarkets, Action::Log(line)];
    if !parks {
        actions.push(Action::ScheduleRestart { failures });
    }
    actions.push(record(
        Some(TaskState::Running),
        state,
        error_kind,
        failures,
    ));
    Outcome {
        state,
        failures,
        actions,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Action::*;
    use TaskState::*;

    const N: u32 = 2;

    fn task(state: Option<TaskState>) -> Task {
        Task {
            state,
            kind: TaskKind::Ingest,
            runs: Runs::Forever,
            failures: N,
            stop_asked: false,
            removed: false,
        }
    }

    /// A task a plan removed: the loop sets both flags.
    fn removed(state: TaskState) -> Task {
        Task {
            stop_asked: true,
            removed: true,
            ..task(Some(state))
        }
    }

    fn config() -> Event {
        Event::Failed(AdapterError::Config("bad address".into()))
    }

    fn failed() -> Event {
        Event::Failed(AdapterError::Failed("socket closed".into()))
    }

    fn rec(
        from: Option<TaskState>,
        to: TaskState,
        error_kind: Option<ErrorKind>,
        failures: u32,
    ) -> Action {
        record(from, to, error_kind, failures)
    }

    fn all_events() -> Vec<Event> {
        vec![
            Event::Started,
            config(),
            Event::Failed(AdapterError::Auth("refused".into())),
            failed(),
            Event::Panicked,
            Event::ReturnedOk,
            Event::WaitRanOut,
            Event::StopAsked,
            Event::Removed,
            Event::Reload,
        ]
    }

    #[test]
    fn one_case_per_row_of_the_table() {
        let stopping = Task {
            stop_asked: true,
            ..task(Some(Running))
        };
        let once = Task {
            runs: Runs::Once,
            ..task(Some(Running))
        };
        let failed_kind = Some(ErrorKind::Failed);
        let cases: Vec<(&str, Task, Event, TaskState, Vec<Action>)> = vec![
            (
                "new to running",
                task(None),
                Event::Started,
                Running,
                vec![Start, rec(None, Running, None, N)],
            ),
            (
                "running to backoff",
                task(Some(Running)),
                failed(),
                Backoff,
                vec![
                    ExcludeMarkets,
                    Log(LogLine::Failed {
                        error_kind: ErrorKind::Failed,
                        failures: N + 1,
                    }),
                    ScheduleRestart { failures: N + 1 },
                    rec(Some(Running), Backoff, failed_kind, N + 1),
                ],
            ),
            (
                "running to parked",
                task(Some(Running)),
                config(),
                Parked,
                vec![
                    ExcludeMarkets,
                    Log(LogLine::Parked {
                        error_kind: ErrorKind::Config,
                        failures: N + 1,
                    }),
                    rec(Some(Running), Parked, Some(ErrorKind::Config), N + 1),
                ],
            ),
            (
                "running to stopped after a stop",
                stopping,
                failed(),
                Stopped,
                vec![rec(Some(Running), Stopped, None, N)],
            ),
            (
                "running to stopped after a removal",
                removed(Running),
                failed(),
                Stopped,
                vec![ExcludeMarkets, rec(Some(Running), Stopped, None, N)],
            ),
            (
                "running to stopped, run once",
                once,
                Event::ReturnedOk,
                Stopped,
                vec![Log(LogLine::Finished), rec(Some(Running), Stopped, None, N)],
            ),
            (
                "backoff to running",
                task(Some(Backoff)),
                Event::WaitRanOut,
                Running,
                vec![
                    Log(LogLine::Restarted { failures: N }),
                    Start,
                    rec(Some(Backoff), Running, None, N),
                ],
            ),
            (
                "backoff to stopped",
                task(Some(Backoff)),
                Event::StopAsked,
                Stopped,
                vec![rec(Some(Backoff), Stopped, None, N)],
            ),
            (
                "backoff to stopped, removed",
                removed(Backoff),
                Event::Removed,
                Stopped,
                vec![rec(Some(Backoff), Stopped, None, N)],
            ),
            (
                "parked to running",
                task(Some(Parked)),
                Event::Reload,
                Running,
                vec![
                    Log(LogLine::Restarted { failures: 0 }),
                    Start,
                    rec(Some(Parked), Running, None, 0),
                ],
            ),
            (
                "parked to stopped",
                task(Some(Parked)),
                Event::StopAsked,
                Stopped,
                vec![rec(Some(Parked), Stopped, None, N)],
            ),
            (
                "parked to stopped, removed",
                removed(Parked),
                Event::Removed,
                Stopped,
                vec![rec(Some(Parked), Stopped, None, N)],
            ),
        ];
        for (row, task, event, state, actions) in cases {
            let outcome = transition(&task, &event).unwrap_or_else(|e| panic!("{row}: {e:?}"));
            assert_eq!(outcome.state, state, "{row}");
            assert_eq!(outcome.actions, actions, "{row}");
        }
    }

    #[test]
    fn a_removal_of_a_running_task_waits_for_its_ending_and_then_excludes() {
        let outcome = transition(&removed(Running), &Event::Removed).unwrap();
        assert_eq!(
            outcome,
            Outcome {
                state: Running,
                failures: N,
                actions: vec![]
            }
        );
        for runs in [Runs::Forever, Runs::Once] {
            for event in [failed(), config(), Event::Panicked, Event::ReturnedOk] {
                let task = Task {
                    runs,
                    ..removed(Running)
                };
                let outcome = transition(&task, &event).unwrap();
                assert_eq!(outcome.state, Stopped, "{event:?}");
                let actions = [ExcludeMarkets, rec(Some(Running), Stopped, None, N)];
                assert_eq!(outcome.actions, actions, "{event:?}");
            }
        }
    }

    #[test]
    fn a_retry_sets_the_failures_in_a_row_to_zero() {
        let outcome = transition(&task(Some(Parked)), &Event::Reload).unwrap();
        assert_eq!(outcome.failures, 0);
        let waited = transition(&task(Some(Backoff)), &Event::WaitRanOut).unwrap();
        assert_eq!(waited.failures, N, "a wait running out keeps the count");
    }

    #[test]
    fn every_pair_the_table_does_not_list_is_an_error_value() {
        let listed = |from: Option<TaskState>, stop_asked: bool, event: &Event| match from {
            None => *event == Event::Started && !stop_asked,
            Some(Running) => matches!(
                event,
                Event::Failed(_)
                    | Event::Panicked
                    | Event::ReturnedOk
                    | Event::StopAsked
                    | Event::Removed
            ),
            Some(Backoff) => matches!(event, Event::WaitRanOut | Event::StopAsked | Event::Removed),
            Some(Parked) => matches!(event, Event::Reload | Event::StopAsked | Event::Removed),
            Some(Stopped) => false,
        };
        let mut unlisted = 0;
        for from in [
            None,
            Some(Running),
            Some(Backoff),
            Some(Parked),
            Some(Stopped),
        ] {
            for (stop_asked, removed) in [(false, false), (true, false), (true, true)] {
                for event in all_events() {
                    let result = transition(
                        &Task {
                            stop_asked,
                            removed,
                            ..task(from)
                        },
                        &event,
                    );
                    if listed(from, stop_asked, &event) {
                        assert!(result.is_ok(), "{from:?} {event:?}");
                    } else {
                        assert_eq!(
                            result,
                            Err(Unreachable {
                                from,
                                event: event.name()
                            })
                        );
                        unlisted += 1;
                    }
                }
            }
        }
        // 36 per pair of flags, plus a first start once a stop was asked.
        assert_eq!(unlisted, 3 * 36 + 2);
    }

    #[test]
    fn a_stop_asked_of_a_running_task_waits_for_its_ending() {
        let outcome = transition(&task(Some(Running)), &Event::StopAsked).unwrap();
        assert_eq!(
            outcome,
            Outcome {
                state: Running,
                failures: N,
                actions: vec![]
            }
        );
    }

    #[test]
    fn after_a_stop_every_ending_is_stopped_with_nothing_else_done() {
        for runs in [Runs::Forever, Runs::Once] {
            for event in all_events() {
                if !matches!(
                    event,
                    Event::Failed(_) | Event::Panicked | Event::ReturnedOk
                ) {
                    continue;
                }
                let stopping = Task {
                    runs,
                    stop_asked: true,
                    ..task(Some(Running))
                };
                let outcome = transition(&stopping, &event).unwrap();
                assert_eq!(outcome.state, Stopped, "{event:?}");
                assert_eq!(
                    outcome.actions,
                    [rec(Some(Running), Stopped, None, N)],
                    "{event:?}"
                );
            }
        }
        for (state, event) in [(Backoff, Event::WaitRanOut), (Parked, Event::Reload)] {
            let stopping = Task {
                stop_asked: true,
                ..task(Some(state))
            };
            assert_eq!(transition(&stopping, &event).unwrap().state, Stopped);
        }
    }

    #[test]
    fn only_config_and_auth_park() {
        for event in all_events() {
            let Ok(outcome) = transition(&task(Some(Running)), &event) else {
                continue;
            };
            let parks = matches!(
                event,
                Event::Failed(AdapterError::Config(_) | AdapterError::Auth(_))
            );
            if event != Event::StopAsked {
                assert_eq!(outcome.state == Parked, parks, "{event:?}");
            }
        }
        let returned = transition(&task(Some(Running)), &Event::ReturnedOk).unwrap();
        assert_eq!(returned.state, Backoff);
        let line = Log(LogLine::Failed {
            error_kind: ErrorKind::Returned,
            failures: N + 1,
        });
        assert_eq!(returned.actions[1], line);
        let panicked = transition(&task(Some(Running)), &Event::Panicked).unwrap();
        assert_eq!(
            panicked.actions[1],
            Log(LogLine::Panicked { failures: N + 1 })
        );
    }

    #[test]
    fn only_ingest_tasks_and_refreshers_park() {
        let auth = Event::Failed(AdapterError::Auth("refused".into()));
        for kind in [
            TaskKind::Writer,
            TaskKind::Sampler,
            TaskKind::Refresher,
            TaskKind::Ingest,
        ] {
            for event in [config(), auth.clone()] {
                let outcome = transition(
                    &Task {
                        kind,
                        ..task(Some(Running))
                    },
                    &event,
                )
                .unwrap();
                let parks = matches!(kind, TaskKind::Refresher | TaskKind::Ingest);
                assert_eq!(
                    outcome.state,
                    if parks { Parked } else { Backoff },
                    "{kind:?}"
                );
            }
        }
    }

    #[test]
    fn a_run_once_task_finishes_on_ok_and_is_retried_on_failure() {
        let once = Task {
            runs: Runs::Once,
            ..task(Some(Running))
        };
        assert_eq!(
            transition(&once, &Event::ReturnedOk).unwrap().actions[0],
            Log(LogLine::Finished)
        );
        for event in [failed(), Event::Panicked] {
            let outcome = transition(&once, &event).unwrap();
            assert_eq!(outcome.state, Backoff, "{event:?}");
            let retry = ScheduleRestart { failures: N + 1 };
            assert!(outcome.actions.contains(&retry), "{event:?}");
        }
        assert_eq!(transition(&once, &config()).unwrap().state, Parked);
    }

    #[test]
    fn a_failure_counts_one_more_in_a_row() {
        let outcome = transition(
            &Task {
                failures: u32::MAX,
                ..task(Some(Running))
            },
            &failed(),
        )
        .unwrap();
        assert_eq!(outcome.failures, u32::MAX);
        assert_eq!(
            transition(&task(Some(Running)), &failed())
                .unwrap()
                .failures,
            N + 1
        );
    }
}
