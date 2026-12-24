# The node, the release jobs and action pins

## 10. The node version check

`node-version.yml` runs one job, `Dropset node version`, on every
`pull_request` and every `merge_group`, with no path filter, so it
always reports. It runs `.github/scripts/node_version_check.py`, which
the Lint workflow's `make tools-tests` tests, to hold the tag rule and
the bump rule `docs/node/release.md` states ("The version"), and the release
wall ("Staging").

The base the bump rule compares with is the merge base of the two commits the
workflow passes. On a pull request that is the merge base with main. In the
merge queue it is the group commit's first parent, the commit the PR was put on
top of, which already carries every PR ahead in the queue. That parent is taken
rather than the event's `base_sha` so the rule holds however many PRs share a
group. A change is a release when the version differs from the base's; in the
queue also when the PR's own head, read over the API, differs from its fork
point, so the second of two releases that picked one version fails there, not
on main. A base where the crate states no version of its own (it inherits the
workspace's, or has no manifest) has none to beat. The check prints one line:
the verdict, the versions compared and the rule that failed.

The wall runs on a release only. The PR number is the event's on a PR and the
queue branch's in a merge group. The check reads the PR's newest staging
record (a holder record, active or retired), fetches the staged commit when
the checkout lacks it, and compares the node's inputs between it and the
checked commit, naming the first path or lockfile package that differs, or
the root `Cargo.toml` outside its members list. An unreadable record exits 2.
A queue branch names only its own entry, so a release ahead in a group is
walled by its own entry's run: the ruleset's merge queue merges only
entries whose own runs passed, never a group on its head's run alone.

Two staging rules ride on it (`docs/node/release.md`, "Staging"). On a PR and in
the queue, `ImageTag` in `infra/aws/deploy/node-staging.yml` at the checked
commit must be empty. In the queue only, while staging is held, the check fails
if no active holder record exists, if the staging tip is in the group's history
(a holder anywhere in a group of several PRs), or if the record names the PR the
queue branch is for; the PR number is read from the queue branch's name, and a
name that yields none fails too. That rule and the wall read the API with the
job's token, so the job holds `deployments: read` and `pull-requests: read`
beside `contents: read`.

It is a required check (`docs/conventions/github-actions.md` → "Required
status checks"). Its local run is `make node-version-check`, the current
branch against main's tip with `--offline`, which skips the wall: CI holds it.
The workflow runs no `make` target, and carries the usual concurrency backstop
(section 8).

## 11. The node image

`node-image.yml` runs on a push to main that touches a node code path
(`docs/node/release.md`, "The version"), the service template
`infra/aws/node-service.yml`, a deployment file under `infra/aws/deploy/` or
either image workflow, and by hand (`workflow_dispatch`) for a rollback; on
nothing else: no pull request, no merge group. Its `target` job
(`.github/scripts/node_prod_target.py`) reads `ImageTag` from
`infra/aws/deploy/node-prod.yml` at the commit and asks Docker Hub whether that
tag has an image. On a merge, a present tag is nothing to release: the version
is unchanged, so the run ends green having built nothing and without entering
the `node-prod` environment, no approval asked, and its summary says so in one
line. Only an absent tag is a release: it calls the reusable
`node-image-build.yml` with the commit and tag, then the `tag` job
(`.github/scripts/release_tag.py`) writes the Git tag `dropset-node-v<version>`
at the commit, before the wait, so the tag marks what was released whether or
not it is approved. The tag is written once: one already at the commit (a re-run
of the failed jobs) is a no-op, and one at another commit fails the run. A
staging candidate gets no Git tag. `tag` runs only when this run's build pushed
the image: when a second merge at the same version built it first, the image is
that merge's commit, so this run tags and points nothing and the other run
releases. `point` waits only after a release's tag is written. Re-running every
job of a release run finds the image published and releases nothing; re-run the
failed jobs instead, and after a rejected or lapsed approval move `prod` by the
rollback dispatch. A build that fails after its push leaves the release untagged
and unpointed, since a re-run finds the image already pushed: the rollback
dispatch moves `prod`, and `release_tag.py` is run by hand for the tag.
`test_node_version_check.py` holds the trigger paths to the node code paths the
version check script lists.

The tag ruleset ("Node release tags", `dropset-node-v*`) restricts updating and
deleting such a tag, and is meant to restrict creating one, to its bypass list.
The workflow token cannot be on that list, so `tag` does not push with it. Its
job token holds only `contents: read`; its first step mints a token for the
release-tag GitHub App (`actions/create-github-app-token`), the actor meant for
the bypass list, requesting only `contents: write`, and the checkout persists
that token for the push. The App's client ID is the variable
`NODE_RELEASE_APP_CLIENT_ID`; its private key is the secret
`NODE_RELEASE_APP_KEY` of the `node-release-tag` environment, meant to deploy
from main only and to ask no approval, so that no other branch's workflow can
read it; in this workflow only the mint step does. That policy is the
operator's, like `node-prod`'s: GitHub creates a missing environment
unprotected when a job names it, so the branch policy goes on before the secret.
Creating and installing the App, the environment with its policy, the variable
and the secret, listing the App on the bypass list and then restricting creation
are all the operator's; until the App, the variable and the secret exist, a
release run fails at the mint step and `point` does not run (re-run the failed
jobs once they do). Once creation is restricted, a hand run of `release_tag.py`
needs a credential on the bypass list too. The App token holds no `workflows`
grant, so a push GitHub refuses for that reason is reported as refused.

Then the `point` job waits in the `node-prod` environment for the operator's
approval and moves the `prod` branch, the one the prod stack's Git sync watches,
to the commit, through `.github/scripts/move_branch.py` with `prod` its only
allowed branch. A merge's move is a fast-forward, creating `prod` when it is
absent; a commit `prod` is already at or past is refused and the run ends red.
Every move is leased on the `prod` tip `target` read before the wait. A merge's
move still goes ahead when `prod` has only moved forward since (another merge
approved first), and is refused when it moved any other way, so a merge approved
late cannot undo a rollback. The run summary states the commit, the tag and the
image digest. The `node-prod` environment's required reviewers and main-only
deployments, and a ruleset on `prod`, are what protect the branch, since the
dispatcher picks the ref a run executes; this workflow configures neither.
GitHub creates a missing environment unprotected when a job names it, so a run
before it is configured moves `prod` without an approval.

A rollback is the same workflow run by hand with a `commit` input.
Before the wait, `target` checks that main's tip reaches the commit and
that the tag the deployment file names there already has an image; it
rebuilds and tags nothing. After the same approval, `point` makes a forced move
under the same lease. Either way `prod` only names a commit main
reaches: the move checks it again, against the full
`refs/remotes/origin/main`. `point` holds `contents: write` and no
secret, and the ordinary workflow token pushes; only the build job holds
the Docker Hub token. Only the operator runs or approves it; a
session waits for the sync with `deploy_wait.py sync`
(`docs/conventions/aws-infra.md` → "Waiting on a Git sync deploy").

The build job runs on GitHub's ARM runner (`ubuntu-24.04-arm`), so the
`linux/arm64` compile is native. It checks the tag is a plain
`MAJOR.MINOR.PATCH`, or that plus `-rc.N` for a staging candidate
(section 12), resolves the commit, then asks Docker Hub's tag API
anonymously whether `dasmac/dropset-node:<tag>` exists. If it does, the
job pushes nothing and reports that image's digest: a tag is written
once, so a deployment-file change that keeps the version builds nothing.
Only a 404 counts as absent; any other reply fails the job rather than
risk overwriting a published tag. Otherwise it logs in to Docker Hub
(the username variable, the token secret), confirms through the
registry that the tag is absent (the anonymous API answers 404 for a
private repository's tags), builds `node/Dockerfile` from the repo root
with `BUILD_COMMIT` set to the full commit, and pushes the tag. Either way it
prints the image, the commit, the digest and whether it pushed, and
writes them to the run summary. The workflow's outputs carry the commit,
the digest and `pushed` for a caller; when nothing was pushed, the
commit is the one this run resolved, not the image's own. The layer
cache is a GitHub Actions cache in the image's own scope.

The build job's concurrency group is keyed on the tag, with cancellation
off, and the existence check runs inside it. Two quick merges with
different versions build side by side, since neither can touch the
other's tag; two with one version run one after the other, and the
second finds the first's image. A third arrival for that tag evicts the
pending second, which would have pushed nothing anyway. The group is the
second exception to section 8's run-id rule, beside `explorer-image.yml`.

The workflow holds no AWS secret, variable or identity; it deploys only by
moving `prod`. It has no concurrency group (section 8). It is not a
required check and is never added to the ruleset
(`docs/conventions/github-actions.md` → "Required status checks").
No bot opens a PR to move the node image's base pins; a pin is raised
by an ordinary task, whose PR changes the node's inputs but not its
version, so it passes the node version check and ships with the next
release (section 10).

## 12. Node staging

`node-staging.yml`, display name `Node staging`, keeps the staging lease
`docs/node/release.md` describes ("Staging"). It is **not a required check** and
is never added to the ruleset. It runs on `pull_request` (labeled, unlabeled,
synchronize, closed) and on a hand `workflow_dispatch` whose one boolean input,
`force_release`, must be true for it to run. A job-level condition starts a run
only for a PR from this repository carrying the `staging` label or for the event
that removed it, so every other PR, and every fork's, starts no runner. Its
concurrency group is one per PR number, cancellation off, so a newer waiting run
replaces an older one; there is no group across PRs, since GitHub keeps one
waiting run per group and would drop a release. This is the third exception to
section 8's run-id rule.

**Why not `pull_request_target`.** GitHub blocks that trigger on a public
repository by default, and the block shows as a run ending in
`startup_failure` with no job evaluated: its one annotation, on the run's page
and not in the API, names the Actions policy that would allow it. Every run
the file made on it failed so. On `pull_request` the workflow file, and the
reusable build it calls, run as the PR's merge commit has them, so a writer's
PR can edit what runs with the write token and the Docker Hub token. That adds
no reach: any branch pushed here can already add a `pull_request` workflow
holding both, so who can stage is bounded by who can push a branch. A fork's
run holds neither, which is why a fork's PR skips.

Two limits come with `pull_request`. **A head carrying `skip-checks: true`
starts no run** (section 8), so a candidate tag or its emptying pushed in a
session commit stages or releases nothing until a push without the trailer. **A
conflicted PR starts no run**, so removing its label or closing it releases
nothing; the next stage's dead-holder release, or a hand `force_release`, frees
it.

Three jobs, and no job holding a write token or a secret checks out the PR
(`decide` and `point` check out the base branch's tip by name, since
`pull_request`'s default ref is the merge commit and the payload's base commit
can lag main; a PR changing a script and the workflow together stages with
main's script):

- `decide` holds read-only tokens (contents, pull requests, deployments) and
  runs `.github/scripts/staging_decide.py`, which the Lint workflow's
  `make tools-tests` tests. It decides from state read through the API (the
  PR, the staging file and crate manifest at its head, the tips of `staging`,
  `prod` and main, the holder record), never from the event, so a lost or
  repeated event does no harm.
- `build`, on a stage only, calls `node-image-build.yml` with the PR's head
  and the candidate tag. It holds the Docker Hub token and a read-only
  token; the PR's code runs only inside the image build.
- `point` runs in the `staging` environment with `contents: write` and
  `deployments: write` and no secret. It moves `staging` with
  `.github/scripts/move_branch.py`, allow-list `staging`, forced and guarded
  by the tip `decide` read (`--lease`), creating the branch at main's tip
  first if it is absent and skipping a move already at its target, then
  writes or retires the holder record.

Every run's summary is one line from `decide`: who holds staging, at which
commit and tag, or why it was refused; `point` adds one more only when it fails.
A refusal ends the run red and builds nothing. A dead holder (closed or
unlabelled) is still released when this PR's own stage is then refused or its
build fails, and the run ends red after the release. GitHub is expected
(unproven) to reject a workflow-token push that adds commits changing
`.github/workflows/`, so a PR that edits a workflow may not be stageable;
`point` reports that as a refused push.

The holder record is written as a transient deployment, so the success status of
`point`'s own `staging` environment deployment never auto-inactivates it; a
release retires it explicitly. **The `staging` environment must not restrict
deployment branches to `main`**: a PR's run deploys from its merge ref
(`refs/pull/<n>/merge`), so a main-only rule would refuse every PR's run, a
release included. It would guard nothing either, since an edited `point` already
runs from a writer's PR. Creating the environment is the stack chore's.

## 13. The program release jobs

`program-image.yml`'s two jobs (not required) and the bump-time rebuild,
steps in `Tests (no teardown)`, serve the release file; no ordinary PR runs
one: `docs/program-build.md`, "The release jobs".

## 14. Action pins

Every `uses:` naming an action outside this repo is fixed to a full 40-character
commit, GitHub-owned actions included, with no exception. A tag can be moved,
and the next run then executes different code in jobs that hold the Docker Hub
token, a `contents: write` token, the release-tag App's key, the fee wallet
secret, or caches that main's runs restore. A local reference
(`./.github/actions/…`, `./.github/workflows/…`) is not pinned: it runs at the
workflow's own commit. The rule covers `.github/workflows/*.yml` and every
`action.yml` under `.github/actions/`.

A pin is a folded scalar, with the full release version (never a major
tag) in a comment on the `uses:` line and the reference on the next:

```yaml
- uses: >- # v6.1.0
    actions/checkout@<40-character commit>
```

The `action-pins` lint hook (`.claude/tools/action_pins.py`) holds it in
`make lint` and the Lint workflow. It reads lines, not YAML, and accepts the
value on the `uses:` line or folded onto the next, refusing any other shape; it
also refuses a tag, a branch, a short commit, a `docker://` reference and a
missing or major-only comment. A line in a `run:` script that starts with
`uses:` is read as a reference too, so the reader fails closed. It makes no
network call, so a pin to the wrong commit (a fork's, or another release's)
passes it: the PR that writes a pin lists each action's version and commit for
the reviewer to check against the action's repository. The daily dependency
audit (`.claude/tools/deps_audit.py`) checks each pin's commit afterwards,
resolving its comment's tag and reporting a pin whose commit differs.

**Raising a pin is by hand.** Resolve the release tag to its commit in the
action's own repository (`gh api repos/<owner>/<repo>/git/ref/tags/<tag>`; when
its `object.type` is `tag` the tag is annotated, so fetch
`git/tags/<object.sha>` and take that reply's `object.sha`), edit every
reference to that action in one change, and update each comment to the new
version. Prefer a release a few days old over one published that day. Nothing
raises a pin on a schedule and no bot opens a PR for one. GitHub raises no
Dependabot alert for an action pinned to a commit, so the daily dependency audit
asks GitHub's advisory database about every pin with a full version in its
comment (listing the rest as unchecked), and the auditor files a bump task for a
high or critical advisory with a fix, as for the Rust and JavaScript ones. The
repository setting "Require actions to be pinned to a full-length commit SHA",
once enabled, is the server-side backstop, refusing at run time any reference
not fixed to a full commit.

**The node's base images ride the same audit.** Each external `FROM` in
`node/Dockerfile` is pinned by tag and the digest of its multi-arch index. No
advisory names an image build, since a Debian image takes its security fixes as
a newer build, so the daily dependency audit asks Docker Hub anonymously whether
each pin is current: for a dated tag (the runtime's), whether its line has a
newer dated release; for every tag, the build stage's major-only one included,
whether the tag's digest is still the pinned one, since the build uses the
digest. It lists each stale pin (the image, the pinned build, the newest) and
counts an unreachable registry as a failed scanner. It only reports: a stale
pin is raised by an ordinary task with its own issue, whose PR leaves the
node's version unchanged and ships with the next node release.
