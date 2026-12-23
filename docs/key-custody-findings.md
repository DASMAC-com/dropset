# Key Custody: Settled Findings

Two closed findings of the maker bot's key-custody audit, moved out of
`docs/key-custody.md` → "1. Current state: the signing key today" with
their § numbers kept, so every § citation there still names them. They
are the record the recurring pass (§6) re-checks against; every other §
number below names a section of `docs/key-custody.md`.

## 1.4 Resolved: the key was cloned per market

**Status: fixed.** Recorded rather than deleted because §3.1 is written
against it, and because §6's signing-seam re-check is what would catch
it coming back.

The defect, as found: the startup loop built one `Context` per market
and gave each its own `leader.insecure_clone()`, so the 32-byte secret
existed in memory once *per market*, in long-lived structs, for the
life of the process. The method that put it there is named
`insecure_clone` by upstream precisely because it defeats the
single-owner discipline the type is designed around. The context doc
comment already said the markets "share a leader", which was true of
the *identity* and false of the *storage*.

The key is now read once (`main.rs:180`) into an `Arc<Keypair>` that
every context shares (`context.rs:95`), and the `insecure_clone` call
is gone. One long-lived copy of the secret exists for any roster size.

Be precise about what the type does and does not hold, because a
security spec that overstates its own guarantee is worse than one that
records a gap. `Keypair` is deliberately not `Clone` upstream, so
cloning the handle to build the next context cannot duplicate key
material: the *accidental* return of the N-copies shape is closed. The
deliberate one is not — `insecure_clone` stays reachable through the
same `Deref` that lets `&ctx.leader` reach the signing helpers.
Foreclosing it is §3.1's signer interface; until that exists, §6's
re-derivation of the §1.3 producer set is what would catch a
reintroduction.

This is the storage half of §3.1 and not the whole of it — contexts
still receive something that *is* a `Keypair` rather than something
that merely signs. Narrowing that to a signer interface is the part
still outstanding, and it belongs with the deployment work, where a
non-file key first exists.

## 1.5 CI leak surface: measured clean

The concern is that a key-shaped file reaches a build log, an action
artifact, a cached layer, or a published image.

The workflows do materialize a keypair — `make program-keypair` copies
`keys/AAAA.json` into `target/deploy/` so `declare_id!` and anchor's
build-time check agree. That is the *program* keypair, already public
in the repository, so it discloses nothing new.

What matters is that no CI path sweeps up the directory it lands in.
Every artifact and cache path is file-scoped to a compiled binary:

```text
target/deploy/dropset.so
target/deploy/dropset_ref.so
```

No path covers `target/deploy/` wholesale, so the keypair beside them
is never cached and never uploaded. The repository secrets in use
(container registry credentials, the GitHub token) are referenced
through `${{ secrets.* }}` in `env:` and `with:` blocks and are never
echoed into a `run:` step.

**This is a negative result about today's workflows only.** It is not a
guarantee about a future deploy workflow, which does not exist yet —
see §3.6.
