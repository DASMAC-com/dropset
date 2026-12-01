# Orca Whirlpool state and simulated swaps

Mainnet account state for the two tracked Orca Whirlpools, plus what the
Whirlpool program returned for a ladder of swaps simulated against that
state. `tests/orca_quote_exactness.rs` replays them to check that
`orca_whirlpools_core`'s quotes match the program unit for unit. Captured by
`cargo run -p dropset-feeds --features orca --example capture_orca_swaps`
(see that file's header) against the public mainnet-beta RPC endpoint, with
no key:

| Directory   | Pool                                           | State slot  | Reread slot | Clock (UTC)         |
| ----------- | ---------------------------------------------- | ----------- | ----------- | ------------------- |
| `eurc_usdc` | `ArisQNcbjXPJD7RgPRvysatX3xcfHPTbcTkfD8kDoZ9i` | `475586388` | `475586405` | 2026-11-30 02:02:06 |
| `tgbp_usdc` | `9aJrewHLYMjXiZK5u2UU4aWi4R3jFGtoKJJo4AaHYyjt` | `475589560` | `475589575` | 2026-11-30 02:13:24 |

The Whirlpool program was last deployed at slot `457152296`, before both.

## What each directory holds

Each `.bin` file holds an account's data byte for byte as `getMultipleAccounts`
returned it at the state slot: `whirlpool.bin`, `mint_a.bin`, `mint_b.bin`,
and `tick_array_<start tick index>.bin` for the five tick arrays the SDK quotes
over, which are the one holding the current tick and two either side.
`eurc_usdc` uses fixed tick arrays and `tgbp_usdc` uses dynamic ones. A tick
array or `Oracle` that does not exist has no file, and `capture.json` gives its
`account` as `null`. Neither pool has an `Oracle` account, so neither charges
an adaptive fee. All four mints belong to the classic SPL Token program, so no
transfer fee applies.

`capture.json` gives each account's address and owner, the token owners the
swaps were authorized by, and one record per swap:

- `amount` is the exact input, and `a_to_b` its direction.
- `amount_in` / `amount_out` are the swap's own token transfers into and out
  of the pool's vaults, taken from the simulation's parsed inner instructions.
- `post_tick_current_index` / `post_sqrt_price` come from the pool's
  post-simulation state.
- `clock_unix_timestamp` is the Clock sysvar the simulation ran under.
- A record with `error` is a size the program refused with
  `TickArraySequenceInvalidIndex` because it ran past its three tick arrays.
  The quote must fail on the same size.

## How the swaps were simulated

Each swap is one `simulateTransaction` with `sigVerify: false` and
`replaceRecentBlockhash: true`, holding an idempotent associated-token-account
create for the output mint followed by a `swap_v2`: exact in, a zero minimum
out, no price limit, and the current tick array plus the next two in the swap's
direction. Since signatures go unverified, the token owner can be any account
holding enough of the input mint. The capture drew it from the pool's recent
transaction history, except for tGBP into `tgbp_usdc`. Recent history held
too little tGBP to reach the next initialized tick, so the second-largest tGBP
account's owner was named with `--holder`; the largest account is the pool's
own vault. The fee is paid by the `fee_payer` `capture.json` records: the fee
payer of the recent transaction the holder search drew on, a wallet known to
hold SOL. It is the owner itself in `eurc_usdc`, and a separate signer in
`tgbp_usdc`.

The state slot is that of the read the files were written from, taken after
setup and before the first simulation. The pool, tick arrays and oracle
address were read again at the reread slot, after every simulation (each
pinned to at least the state slot), and matched the first read byte for byte.
A pool's fee growth only ever increases, so identical bytes at both ends mean
no swap touched the pool in between. Every simulation therefore ran against
the state these files hold.

The program did not change either. These fixtures predate the capture tool's
own deploy-slot reread, but a program's deploy slot only ever increases, and
it still read `457152296` at slot `475953073`, after both captures.
