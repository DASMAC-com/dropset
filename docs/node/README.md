# The node

`dropset-node` (the `node/` crate) is the Dropset node: an always-on
process. Today it does little on purpose. It exists so that the deploy
path, the logs and the stop signal can be proven on a program with few
reasons of its own to fail. It reads its settings and refuses a bad one,
migrates its database at start ("The database"), refusing to start if
it cannot, and stores the records its writer is sent ("The sinks").

Whether a deploy of it landed, and how to run a node command on the
deployed task, is in [`deploy.md`](deploy.md).

The document is one file per subject, in this order:

- [`settings.md`](settings.md): the settings it reads and refuses, the
  secrets, RPC and Geyser failover, signing, and the probe and capture
  examples.
- [`running.md`](running.md): the lines it prints, the pid file, the
  health check and the heartbeat.
- [`writer.md`](writer.md): the storage signal, the sinks, the writer,
  and the signals, the stop and the exit codes.
- [`model.md`](model.md): the model.
- [`manifest.md`](manifest.md): the manifest in memory and its rows,
  the manifest commands, the cost board and the load counters.
- [`supervisor.md`](supervisor.md): the state store, the EVM chain
  client, the supervisor, and the topics and commands.
- [`solana.md`](solana.md): the Solana RPC client, the history probe, the
  fixture capture, the Solana chain types and the task that holds the
  Geyser stream.
- [`records.md`](records.md): the records and the database.
- [`release.md`](release.md): the image, the version, staging and
  rolling back past a migration.
- [`deploy.md`](deploy.md): checking a deploy, following a release to
  the running task, running a node command on it, and the revert past a
  migration.
