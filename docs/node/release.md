# Releasing the node

## The image

`node/Dockerfile` builds the image from the repo root as its context. It lives
with the crate, so it is one of the node's inputs ("The version"). It follows
the localnet images' pattern: the pinned toolchain in its own early layer,
cargo-chef so dependencies build once and cache apart from the source, and a
slim Debian runtime with certificates only.

- Both base images come from Docker Hub, pinned by the digest of their
  multi-arch index, and the image is built for ARM (`linux/arm64`). The
  runtime base also names its exact dated release; the Rust base keeps
  its major-only tag, since `rust-toolchain.toml` is the one compiler
  pin. No bot moves either pin; an ordinary task raises one. cargo-chef
  is pinned to an exact version.
- The `BUILD_COMMIT` build argument, the full commit SHA, becomes the
  start line's `<build>`.
- The node runs as the non-root `dropset` user (uid 10001), as the
  container's first process, so the host's stop signal reaches it
  directly.
- Its build caches are its own (`node-reg`, `node-git`).

Only two kinds of image exist: a staging candidate (`<version>-rc.N`,
"Staging") and a release (`<version>`). A release is a merge to main
whose prod deployment file names, as `ImageTag`, a version with no image
on Docker Hub yet. That merge builds the image from its own commit and
pushes it as `dasmac/dropset-node:<version>`, then writes the Git tag
`dropset-node-v<version>` at the commit, once, whether or not prod is
ever moved to it; a tag already at another commit fails the run. The same
run then waits for the operator's approval in the `node-prod` environment
and moves the `prod` branch to the release commit, stating the commit,
the tag and the image's digest; a commit `prod` is already at or past is
refused. A node merge that leaves the version unchanged is not a release:
its tag already has an image, so it builds nothing, asks for no approval
and leaves `prod` where it is, and main's tip gets no image between
releases. A rollback is that workflow run by hand with an earlier commit
on main, whose image must already exist: the same approval, then a forced
move (`docs/ci/node-and-releases.md`, "11. The node image"). The image is
public, so it holds no secret or setting. It runs on AWS and is not part of the
localnet compose project; no make target builds or runs it.

## The version

The node's image is named by the node's version, so the crate states its
own `version` in `node/Cargo.toml` rather than the workspace's. The prod
stack reads the image to run from `infra/aws/deploy/node-prod.yml`, the
Git sync deployment file for the prod service stack: once the prod sync
switch on the node foundation stack is on, a push to the `prod` branch
updates the stack from that file (`infra/aws/README.md`, "The node's
service stacks"). The tag rule: its `ImageTag` parameter equals that
version, always.

A change to the node needs no version bump. A **release** is a PR that
changes the version. The bump rule: a release's new version is a plain
`MAJOR.MINOR.PATCH`, with no pre-release or build suffix, and greater than
the version at the base. A release merges only the code that was staged (the
wall, "Staging").

The **node's inputs** are `node/**`, `rust-toolchain.toml`,
`infra/aws/node-service.yml`, `infra/aws/deploy/node-prod.yml`, the root
`Cargo.toml` apart from its `members` list, and the node's own dependency
set in `Cargo.lock`: every package reachable from the node crate, by name,
version, source and checksum. A workspace crate in that set counts its
directory too. The staging deployment file is not an input. The **node code
paths**, which the image workflow builds on (`docs/ci/node-and-releases.md`,
"11. The node image"), are `node/**`, `Cargo.lock`, the root `Cargo.toml` and
`rust-toolchain.toml`.

The `Dropset node version` check holds the tag rule, the bump rule and the
wall on every pull request and in the merge queue
(`docs/ci/node-and-releases.md`, "The node version check"). Its
`--inputs-changed` mode says whether a change touches the node's inputs.

## Staging

The staging service stack deploys from `infra/aws/deploy/node-staging.yml`
on the `staging` branch, a pointer branch: nothing is committed to it, it is
only moved, and Git sync applies the staging file at its tip. Staging is
**held** when that tip is not a commit on main and **free** when it is. On
main the file's `ImageTag` is empty, so the service runs no task. The
session rules for taking a turn are `docs/conventions/node-staging.md`'s.

**The lease.** A PR takes staging by committing a **candidate tag** to the
staging file, the crate's version at its head plus `-rc.N` (`0.2.0-rc.1`),
and carrying the `staging` label. The `Node staging` workflow
(`node-staging.yml`, `docs/ci/node-and-releases.md`, "12. Node staging") then
builds `dasmac/dropset-node:<candidate tag>`, points `staging` at the PR's head
and writes the **holder record**: a deployment in the `staging` environment with
the commit, the PR number, the candidate tag and the time. Before it stages it
checks that the tag is `<version>-rc.N` with N a positive integer, that Docker
Hub has no image at that tag, and that the head contains the commit `prod`
points at. A tag is written once, so each new candidate raises N. Another PR
asking while staging is held is refused, naming the holder and since when; a
holder whose PR is closed or unlabelled is released first.

**The release.** Staging goes back to main's tip, and the record is marked
inactive, when the holder empties the tag, removes the label or closes the
PR. A force-release, a hand dispatch of the workflow, does the same
whoever holds staging; it is also the remedy when the branch and the
record disagree, which the workflow refuses to act on. The order before a
staged PR merges:

1. empty the candidate tag and push;
1. wait for the release run to end green;
1. enqueue.

The `Dropset node version` check holds the tag empty on every PR and in the
merge queue. In the queue, while staging is held, it also fails a group that
holds the staged commit or the PR the holder record names, and any group when
no active record exists, so a PR cannot merge holding staging.

**The wall.** A release must have been staged, at its own inputs. The check
reads the PR's newest staging record, active or retired, and fails a release
when there is none, when its candidate tag is not the head's version plus
`-rc.N`, or when any of the node's inputs ("The version") differs between the
staged commit and the checked one. It compares content, not commits, so a
squash or a rebase that changes no input passes. In the queue the checked
commit is the group's head, so a node change queued ahead of the release fails
it. A record that cannot be read fails the check as an error, never a pass. The
wall holds no PR that leaves the version alone; one adding a migration is still
staged, for its rehearsal (below).

## After the merge

The session that carries the release runs
`python3 .claude/tools/node_deploy.py watch prod` once it merges: the attended
release chore where one exists, else the session whose release PR merged. It
shows the operator the approval line when it appears, and its last word on the
release is the watch's `LIVE` line or its stop ([`deploy.md`](deploy.md),
"`watch`"). For a rollback run by hand, whoever starts the run starts the
watch, with `--expect <version>`. No chore is filed only to watch.

## Rolling back past a migration

The procedure for a node version that carried a migration, the schema
taken back first on the newer image and then the ordinary rollback run,
is in [`deploy.md`](deploy.md), "Rolling back past a migration", with
what a revert deletes and the rule for a PR that changes the revert path.

**A new migration is rehearsed.** A candidate that adds a file under
`node/migrations/` runs `node_deploy.py rehearse-revert staging` during
its staging turn, before it merges: it reverts the staging clone to
prod's version on the candidate's image, checks that prod's image
accepts the result, and lets the candidate migrate again. Its
`REHEARSE-REVERT PASS` line goes in the PR description, where
`review-pr` looks for it ([`deploy.md`](deploy.md),
"`rehearse-revert`"). The rule holds for a release PR or not; until the
node's first deploy the check skips it, visibly
([`node-staging.md`](../conventions/node-staging.md), "Which PRs take a
turn").
