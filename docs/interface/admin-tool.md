# The admin tool

## 8. The admin tool

`dropset-admin` (crate `admin/`) is the command-line tool for the admin work
done to the program by hand. It never holds a role's private key: each role is
an address, and the SSH agent signs for it, one 1Password approval per
signature. It talks to one RPC endpoint and the SSH agent and nothing else, and
nothing runs on a timer except the confirmation wait.

```sh
dropset-admin --config <path> <command> [flags]
```

**The config** is one TOML file of non-secrets, always named by `--config`;
there is no default path, and nothing is written under the home directory.
Each line is `key = "string"`; an unknown, repeated or missing key is refused
at load, and a rejected value is never printed.

| Key                        | Holds                                                        |
| -------------------------- | ------------------------------------------------------------ |
| `cluster`                  | `mainnet`, `rehearsal` or `localnet`                         |
| `rpc_url`                  | a 1Password reference on `mainnet`; a loopback URL otherwise |
| `op_account`               | the 1Password account the reference resolves in (mainnet)    |
| `base_mint`, `quote_mint`  | together name the one market                                 |
| `admin`, `leader`, `quote` | the role addresses                                           |
| `upgrade_auth`             | optional; the upgrade authority, default `admin`             |
| `ssh_sock`                 | optional SSH agent socket; default is the usual discovery    |
| `log`                      | path of the append-only log of every send                    |

`mainnet` requires the mainnet genesis hash; `rehearsal` (cloned mainnet state,
mainnet program id) and `localnet` (localnet program id) refuse it. The program
id comes from the SDK's deployment for the cluster, never from the file. Two
roles, or the two mints, sharing one address are refused. The RPC URL is
resolved through `op` at launch, never printed, and redacted from every error.

**Every command** refuses inside an AI agent's shell (any cluster), loads the
config, resolves the URL, checks the genesis, reads the registry and the market
as the command needs, once each, and prints its plan: the state read, each
transaction and its signers, and `PERMANENT` on a command that cannot be
undone. It sends only on a typed `yes` (no flag skips it), after re-reading and
refusing if the state the plan rests on changed (the vault's number and flags,
the admin set, or a deposit's or withdraw's bounds).
Each signature is verified against its address before the send, and each send
is appended to the log as `sent`, then `confirmed`, `failed` or `unknown`. The
signer pays, in every case.

**The commands**, each signed and paid by one key, `open-vault`'s two
transactions by one key each, save `rotate-leader`, which the program asks both
leaders to sign. The admin commands also read the registry and
refuse when the configured admin key is not in its admin set; the admin-signed
vault instructions pin the vault number read at plan time, so the program
refuses a sector reused before the send:

- `create-market --base-mint <pubkey> --quote-mint <pubkey>`: create the market
  for the two mints, signed and paid by the admin key, its fee waived.
- `create-vault`, taking `--name`, `--leader`, `--quote` and `--perf-fee-ppm`:
  create a vault on the config's market for the leader, the admin key passing
  it as an override, with its create fee waived. Outside deposits start closed.
  Refused when the leader already leads a vault there or the name is taken.
- `open-vault --vault <n>`: open vault `#n` to outside depositors in two
  transactions, the leader key's allow and then the admin key's approval. A
  re-run after a failure sends only the missing half.
- `set-leader-share --vault <n> --share-ppm <ppm>`: set vault `#n`'s minimum
  leader share, in parts per million of its shares; the admin key signs.
- `freeze-vault --vault <n>`: freeze vault `#n`; the admin key signs. Matching
  skips it, and its leader's key is barred from leading a vault on the market
  until the sector is reclaimed (freezing a closed vault puts that bar back).
  `PERMANENT`: there is no unfreeze. It is the one stop that needs neither the
  leader nor the quote key.
- `add-admin --address <pubkey>`, `remove-admin --address <pubkey>`: change the
  registry's admin set; the admin key signs. `remove-admin` refuses the
  configured admin key itself and the last admin.
- `set-vault-cap --cap <count>`: set the registry's cap on active vaults per
  market, which every market's create reads live; the admin key signs. The plan
  prints the current cap and the config's market's active vault count, so that
  market must exist. Refused outside the program's `1` to `10` and when the cap
  is unchanged. A cap at or under a market's count closes nothing; that market's
  creates refuse until closes bring the count under it.
- `rotate-leader --vault <n> --new-leader <pubkey>`: hand vault `#n` to a new
  leader key in one transaction, the old leader paying and the new one
  co-signing, so the SSH agent must serve both. Refused when the vault is
  frozen, or the new key is the zero address, the leader already, the
  configured admin or quote key, leads an open or frozen vault on the market,
  or holds a depositor position on this one; the plan warns when the new key
  holds no SOL. `PERMANENT`: undoing it needs the new key. A lost leader key
  cannot be rotated away; `cancel-quote` and `freeze-vault` still stop the
  vault.
- `rotate-quote --vault <n> --new-quote <pubkey>`: set vault `#n`'s quote
  authority; the leader key alone signs. The old quote key is not needed, so
  this is the rotation for a quote key in doubt. Refused for the zero address,
  the current authority, and the configured leader or admin key.
- `close-vault --vault <n>`: close vault `#n`; the leader key signs. Matching
  never visits it again, and its depositors can still withdraw. `PERMANENT`.
- `leader-deposit --vault <n> --quote-atoms <atoms>`: top up the leader's stake
  with that many quote atoms from its own token accounts, the program deriving
  the base leg, capped 100 bps above the plan's figure. Refused when the vault
  is frozen, closed or unseeded, or a token account holds less than its bound
  (the base account must hold the cap).
- `leader-withdraw --vault <n> --percent <1-100>`: withdraw that share of the
  leader's shares as read into its token accounts (created if absent, the
  leader paying the rent), each leg floored 100 bps below the plan's figure.
  100 takes them all, though fee shares minted at send stay behind on an open
  vault; there the minimum leader share can refuse it, and on a closed or
  frozen vault the floor is waived. A closed vault emptied this way is gone:
  the program frees its sector.
- `cancel-quote --vault <n>`: zero every level of vault `#n`'s profile, signed
  and paid by the quote key. Reversible: the node quotes again unless it is
  stopped first. The program has no pause instruction.

**Stopping a vault.** A vault's quotes outlive the node that wrote them, so
stopping the node stops nothing; the stop is an on-chain write. `cancel-quote`
(quote key) empties the book and is reversible: the next profile write re-arms
the ladder. The stops that hold are `PERMANENT`: `close-vault` (leader key; its
depositors can still withdraw, then `leader-withdraw --percent 100` drains the
leader) or `freeze-vault` (admin key alone). The program has no pause, so when
the node cannot be stopped or the quote key cannot sign, go straight to one of
those two. A quote key in doubt is replaced by `rotate-quote`, which the leader
key signs alone; then set the config's `quote` to the new key. A lost leader
key cannot be rotated away: `cancel-quote` and `freeze-vault` still stop its
vault.

**The stops** — each refuses with nothing sent, unless noted:

| Failure                              | What the tool does                                                                                                                     |
| ------------------------------------ | -------------------------------------------------------------------------------------------------------------------------------------- |
| An address no SSH agent serves       | refused before any plan                                                                                                                |
| Agent locked, or a prompt declined   | stops; names the key and the count signed                                                                                              |
| A rotation's second signature fails  | nothing sent: both signatures go in one transaction                                                                                    |
| Wrong cluster, or genesis mismatch   | refused before the plan, and again after `yes`                                                                                         |
| State changed between plan and `yes` | refused; run it again (a fill on a quoted vault changes a deposit's or withdraw's bounds: `cancel-quote` first)                        |
| The work is already done             | refused (a cancel on a zero profile, a frozen vault frozen again)                                                                      |
| `open-vault` second half fails       | the leader half stands; a re-run sends only the admin half                                                                             |
| Removing the admin key in use        | refused, as is removing the last admin                                                                                                 |
| The program would reject it          | refused at the simulation, with its logs                                                                                               |
| Payer short of the fee               | refused, naming the lamports to add                                                                                                    |
| RPC down or rate-limited             | one bounded retry per call, then stops                                                                                                 |
| Send lands, confirmation lost        | reports `unknown` with the signature (exit 3) and the block height it can land until; a re-run after that re-reads and refuses if done |
| Lost confirmation on a stake move    | a deposit or partial withdraw re-run sends again: check the logged signature first                                                     |

`make admin-localnet-test` runs every command end to end against a local
validator with the program preloaded, signed through a throwaway `ssh-agent`.
`make admin-rent-test` checks there that every create funds its account to
exactly the rent minimum. CI runs both in the `Admin localnet` workflow, for a
change to the admin tool, the program, the SDK or `util` crates, or their
toolchain.
