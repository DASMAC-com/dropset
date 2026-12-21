//! The manifest reload SIGHUP starts: load, compare with the running
//! manifest, hand the new one on and apply the plan, so only the ingest
//! tasks whose input changed move (`docs/node/manifest.md`, "The reload").
//! The start builds its ingest tasks through the same `build_tasks`.

use std::collections::BTreeMap;
use std::future::Future;
use std::pin::Pin;
use std::sync::Arc;

use tokio::sync::mpsc::UnboundedReceiver;

use super::manifest::{print_loaded, refusal_parts, Handoff};
use super::{Cause, Signal};
use crate::logger::{Line, Logger};
use crate::manifest::{diff, ingest_inputs, IngestInput, LoadError, Manifest};
use crate::settings::{Module, Modules, Settings};
use crate::supervisor::heartbeat::ManifestMarks;
use crate::supervisor::run_loop::{Handle, Plan};
use crate::supervisor::task::TaskSpec;
use crate::supervisor::TaskId;

/// One load of the manifest: the database's, or a test's script.
pub type LoadFn =
    Box<dyn Fn() -> Pin<Box<dyn Future<Output = Result<Arc<Manifest>, LoadError>> + Send>>>;

/// From an ingest task's input to the task: `ingest::ingest_spec`, or a
/// test's stand-in tasks.
pub type BuildFn = Box<dyn Fn(&TaskId, &IngestInput) -> Option<TaskSpec>>;

/// What the running node reloads with.
pub struct Reloader {
    pub load: LoadFn,
    pub build: BuildFn,
    pub handoff: Handoff,
}

/// The ingest tasks `manifest` leads to that `build` gives, by id, and
/// those it gives none for. Two tasks with one id are the `Err`, with
/// the ingest module on or off. Off, there are neither: nothing is
/// built, so the start registers no ingest task and a reload starts none.
pub fn build_tasks(
    build: &BuildFn,
    manifest: &Manifest,
    modules: &Modules,
) -> Result<(BTreeMap<TaskId, TaskSpec>, Vec<TaskId>), TaskId> {
    let inputs = ingest_inputs(manifest)?;
    let mut built = BTreeMap::new();
    let mut not_built = Vec::new();
    if !modules.has(Module::Ingest) {
        return Ok((built, not_built));
    }
    for (id, input) in inputs {
        match build(&id, &input) {
            Some(spec) => {
                built.insert(id, spec);
            }
            None => not_built.push(id),
        }
    }
    Ok((built, not_built))
}

/// The `ingest task not built` line of each id in `ids`.
pub fn not_built_lines(log: &Logger, ids: &[TaskId]) {
    for id in ids {
        log.log(&Line::IngestTaskNotBuilt {
            task: id.to_string(),
        });
    }
}

/// The `errors` of a refusal for a clash of two tasks on `id`.
pub fn clash(id: &TaskId) -> String {
    format!("two tasks would be named {id}")
}

/// What the reloads read and write.
pub(super) struct Reloading<'a> {
    pub log: &'a Logger,
    pub settings: &'a Settings,
    pub handle: &'a Handle,
    pub reloader: &'a Reloader,
    pub marks: &'a ManifestMarks,
}

impl Reloading<'_> {
    /// The running node's reloads, until a stop signal or the stream's
    /// end or panic, which it returns. `pending` is a SIGHUP already
    /// received. One SIGHUP or many during a reload are one more reload
    /// after it; a stop signal during the load drops the reload with no
    /// line.
    pub(super) async fn serve(
        &self,
        mut running: Arc<Manifest>,
        signals: &mut UnboundedReceiver<Signal>,
        mut pending: bool,
    ) -> Cause {
        loop {
            if !pending {
                if let Some(cause) = Cause::of(signals.recv().await) {
                    return cause;
                }
            }
            pending = false;
            let load = (self.reloader.load)();
            tokio::pin!(load);
            let loaded = loop {
                // The signals first, so a stop ready with the load wins.
                tokio::select! {
                    biased;
                    received = signals.recv() => match Cause::of(received) {
                        Some(cause) => return cause,
                        None => pending = true,
                    },
                    loaded = &mut load => break loaded,
                }
            };
            if let Some(next) = self.apply(&running, loaded).await {
                running = next;
            }
        }
    }

    /// Acts on one load: the new running manifest, or `None` for a
    /// refusal, which changes nothing.
    async fn apply(
        &self,
        running: &Arc<Manifest>,
        loaded: Result<Arc<Manifest>, LoadError>,
    ) -> Option<Arc<Manifest>> {
        let new = match loaded {
            Ok(new) => new,
            Err(error) => {
                let (rev, errors) = refusal_parts(error);
                return self.refuse(running, rev, errors);
            }
        };
        let modules = self.settings.modules();
        let checked = diff(running, &new)
            .and_then(|d| build_tasks(&self.reloader.build, &new, modules).map(|built| (d, built)));
        let (changes, (mut built, not_built)) = match checked {
            Ok(checked) => checked,
            Err(id) => return self.refuse(running, Some(new.revision), vec![clash(&id)]),
        };
        // From here the new manifest is the running one.
        self.reloader.handoff.hand_on(&new);
        self.marks.loaded(new.revision);
        let mut plan = Plan {
            stop: changes.stop,
            ..Plan::default()
        };
        plan.start = changes
            .start
            .iter()
            .filter_map(|id| built.remove(id))
            .collect();
        for id in changes.restart {
            match built.remove(&id) {
                Some(spec) => plan.replace.push(spec),
                // No task to put in its place: the old one stops.
                None => plan.stop.push(id),
            }
        }
        // `None`: the loop has returned, which the run ends as fatal; the
        // node's stop begins only once this returns.
        let applied = self.handle.apply(plan).await?;
        print_loaded(self.log, self.settings, &new);
        not_built_lines(self.log, &not_built);
        let names = |ids: Vec<TaskId>| ids.iter().map(ToString::to_string).collect();
        self.log.log(&Line::ManifestReloaded {
            rev: new.revision,
            from_rev: running.revision,
            started: names(applied.started),
            stopped: names(applied.stopped),
            restarted: names(applied.replaced),
            retried: names(applied.retried),
            fees: changes.fees,
            retention: changes.retention,
        });
        Some(new)
    }

    /// The refusal's line and mark; nothing else changes.
    fn refuse(
        &self,
        running: &Manifest,
        rev: Option<u64>,
        errors: Vec<String>,
    ) -> Option<Arc<Manifest>> {
        self.log.log(&Line::ManifestReloadRefused {
            running_rev: running.revision,
            rev,
            errors,
        });
        self.marks.refused();
        None
    }
}
