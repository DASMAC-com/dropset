//! The two pure halves of the one shared Geyser subscription: every
//! subscriber's [`Interest`] merged into the one request, and each update
//! the provider sends routed back to the subscribers it names, as
//! [`ChainEvent`]s. Nothing here opens a stream or holds a queue.

use yellowstone_grpc_proto::geyser::subscribe_update::UpdateOneof;
use yellowstone_grpc_proto::geyser::{
    CommitmentLevel, SlotStatus, SubscribeRequest, SubscribeRequestFilterAccounts,
    SubscribeRequestFilterBlocksMeta, SubscribeRequestFilterSlots,
    SubscribeRequestFilterTransactions, SubscribeUpdate, SubscribeUpdateAccount,
    SubscribeUpdateBlockMeta, SubscribeUpdateSlot, SubscribeUpdateTransaction,
};
use yellowstone_grpc_proto::solana::storage::confirmed_block::{
    CompiledInstruction, InnerInstruction, TokenBalance as ProtoTokenBalance,
};

use super::events::{AccountWrite, ChainEvent, Interest, SlotEvent, SlotPhase};
use super::{Account, ChainTx, Inner, Instruction, Signature, TokenBalance, TxMessage, TxMeta};
use crate::evm::LostCause;
use crate::manifest::Address;
use crate::model::UnixMicros;

/// The name of the one slot-status filter, which every subscriber shares.
const SLOTS: &str = "slots";
/// The name of the one block-meta filter, which every subscriber shares.
const BLOCKS_META: &str = "blocks_meta";

type Converted<T> = Result<T, &'static str>;

/// The one subscribe request for every subscriber: an account filter and a
/// transaction filter named after each (votes never requested), plus slot
/// status unfiltered by commitment and block meta, all at processed.
///
/// A filter with no addresses is left out, so an empty one can never be
/// read as every account or every transaction. A subscriber's name must be
/// unique among them, since routing names subscribers by it; the merge does
/// not check it, and a duplicate's filters overwrite the first's kind by
/// kind.
pub fn request<'a>(
    subscribers: impl IntoIterator<Item = (&'a str, &'a Interest)>,
) -> SubscribeRequest {
    let mut request = SubscribeRequest {
        commitment: Some(CommitmentLevel::Processed.into()),
        ..SubscribeRequest::default()
    };
    request.slots.insert(
        SLOTS.to_owned(),
        SubscribeRequestFilterSlots {
            filter_by_commitment: Some(false),
            // On, as in the capture that measured the phases: the dead
            // status is surely sent, and the others cost little.
            interslot_updates: Some(true),
        },
    );
    request.blocks_meta.insert(
        BLOCKS_META.to_owned(),
        SubscribeRequestFilterBlocksMeta::default(),
    );
    for (name, interest) in subscribers {
        let accounts = keys(&interest.accounts);
        if !accounts.is_empty() {
            request.accounts.insert(
                name.to_owned(),
                SubscribeRequestFilterAccounts {
                    account: accounts,
                    ..SubscribeRequestFilterAccounts::default()
                },
            );
        }
        let mentions = keys(&interest.mentions);
        if !mentions.is_empty() {
            request.transactions.insert(
                name.to_owned(),
                SubscribeRequestFilterTransactions {
                    vote: Some(false),
                    account_include: mentions,
                    ..SubscribeRequestFilterTransactions::default()
                },
            );
        }
    }
    request
}

/// The base58 text of each Solana address; another chain's names nothing.
fn keys(addresses: &[Address]) -> Vec<String> {
    addresses
        .iter()
        .filter(|a| matches!(a, Address::Solana(_)))
        .map(Address::to_string)
        .collect()
}

/// Who an event goes to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum To {
    /// Every subscriber: a slot event.
    Every,
    /// The subscribers whose filters the update names.
    Named(Vec<String>),
}

/// One update's event and where it goes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Routed {
    pub to: To,
    pub event: ChainEvent,
    /// What could not be read, for the log line, when the event is
    /// `Lost(Invalid)`.
    pub invalid: Option<&'static str>,
}

/// The event one provider update yields and its recipients, or `None` for an
/// update no subscriber is told of: a ping or pong, a slot status other than
/// finalized or dead, one this build does not know, or a kind never
/// requested. An update that cannot be read ends the subscriptions it names
/// with `Lost(Invalid)`.
pub fn route(update: SubscribeUpdate, received: UnixMicros) -> Option<Routed> {
    let named = |event: Converted<ChainEvent>, filters: Vec<String>| {
        let (event, invalid) = match event {
            Ok(event) => (event, None),
            Err(why) => (ChainEvent::Lost(LostCause::Invalid), Some(why)),
        };
        Routed {
            to: To::Named(filters),
            event,
            invalid,
        }
    };
    let every = |slot: SlotEvent| Routed {
        to: To::Every,
        event: ChainEvent::Slot(slot),
        invalid: None,
    };
    match update.update_oneof? {
        UpdateOneof::Account(write) => Some(named(
            account_write(write, received).map(ChainEvent::Write),
            update.filters,
        )),
        UpdateOneof::Transaction(tx) => Some(named(
            chain_tx(tx, received).map(ChainEvent::Tx),
            update.filters,
        )),
        UpdateOneof::Slot(slot) => slot_event(&slot, received).map(every),
        UpdateOneof::BlockMeta(meta) => Some(every(complete(&meta, received))),
        _ => None,
    }
}

fn address(bytes: &[u8], what: &'static str) -> Converted<Address> {
    <[u8; 32]>::try_from(bytes)
        .map(Address::Solana)
        .map_err(|_| what)
}

fn signature(bytes: &[u8], what: &'static str) -> Converted<Signature> {
    <[u8; 64]>::try_from(bytes).map(Signature).map_err(|_| what)
}

fn place(index: u32, what: &'static str) -> Converted<u8> {
    u8::try_from(index).map_err(|_| what)
}

fn account_write(write: SubscribeUpdateAccount, received: UnixMicros) -> Converted<AccountWrite> {
    let info = write.account.ok_or("an account write carries no account")?;
    Ok(AccountWrite {
        address: address(&info.pubkey, "an account write's address is not 32 bytes")?,
        slot: write.slot,
        write_version: info.write_version,
        signature: info
            .txn_signature
            .as_deref()
            .map(|s| signature(s, "an account write's signature is not 64 bytes"))
            .transpose()?,
        account: Account {
            owner: address(&info.owner, "an account's owner is not 32 bytes")?,
            lamports: info.lamports,
            data: info.data,
        },
        received,
    })
}

fn chain_tx(update: SubscribeUpdateTransaction, received: UnixMicros) -> Converted<ChainTx> {
    let info = update
        .transaction
        .ok_or("a transaction update carries no transaction")?;
    let meta = info.meta.ok_or("a transaction carries no meta")?;
    let message = info
        .transaction
        .and_then(|tx| tx.message)
        .ok_or("a transaction carries no message")?;
    let accounts = message
        .account_keys
        .iter()
        .chain(&meta.loaded_writable_addresses)
        .chain(&meta.loaded_readonly_addresses)
        .map(|key| address(key, "a transaction's account is not 32 bytes"))
        .collect::<Converted<Vec<_>>>()?;
    let inner = meta
        .inner_instructions
        .into_iter()
        .map(|set| {
            Ok(Inner {
                index: place(set.index, "an inner set's index is past 255")?,
                instructions: set
                    .instructions
                    .into_iter()
                    .map(inner_instruction)
                    .collect::<Converted<_>>()?,
            })
        })
        .collect::<Converted<_>>()?;
    Ok(ChainTx {
        slot: update.slot,
        index: Some(u32::try_from(info.index).map_err(|_| "a transaction's index is past u32")?),
        signature: signature(&info.signature, "a transaction's signature is not 64 bytes")?,
        failed: meta.err.is_some(),
        message: TxMessage {
            accounts,
            instructions: message
                .instructions
                .into_iter()
                .map(instruction)
                .collect::<Converted<_>>()?,
        },
        meta: TxMeta {
            fee: meta.fee,
            logs: meta.log_messages,
            inner,
            pre_balances: meta.pre_balances,
            post_balances: meta.post_balances,
            pre_tokens: tokens(meta.pre_token_balances)?,
            post_tokens: tokens(meta.post_token_balances)?,
        },
        received: Some(received),
    })
}

fn instruction(ix: CompiledInstruction) -> Converted<Instruction> {
    Ok(Instruction {
        program: place(ix.program_id_index, "a program index is past 255")?,
        accounts: ix.accounts,
        data: ix.data,
    })
}

fn inner_instruction(ix: InnerInstruction) -> Converted<Instruction> {
    Ok(Instruction {
        program: place(ix.program_id_index, "a program index is past 255")?,
        accounts: ix.accounts,
        data: ix.data,
    })
}

fn tokens(balances: Vec<ProtoTokenBalance>) -> Converted<Vec<TokenBalance>> {
    balances
        .into_iter()
        .map(|balance| {
            let amount = balance
                .ui_token_amount
                .ok_or("a token balance carries no amount")?
                .amount;
            Ok(TokenBalance {
                account: place(balance.account_index, "a token account index is past 255")?,
                mint: Address::parse_solana(&balance.mint)
                    .ok_or("a token mint is not an address")?,
                // The proto's empty text is an owner the node did not know.
                owner: match balance.owner.as_str() {
                    "" => None,
                    owner => Some(
                        Address::parse_solana(owner).ok_or("a token owner is not an address")?,
                    ),
                },
                amount: amount
                    .parse()
                    .map_err(|_| "a token amount is not a raw amount")?,
            })
        })
        .collect()
}

/// A finalized or dead slot; nothing for any other status.
fn slot_event(slot: &SubscribeUpdateSlot, received: UnixMicros) -> Option<SlotEvent> {
    let phase = match SlotStatus::try_from(slot.status).ok()? {
        SlotStatus::SlotFinalized => SlotPhase::Finalized,
        SlotStatus::SlotDead => SlotPhase::Dead,
        _ => return None,
    };
    Some(SlotEvent {
        slot: slot.slot,
        parent: slot.parent,
        phase,
        chain_time: None,
        received,
    })
}

/// The block's meta, which follows every write and transaction of its slot.
fn complete(meta: &SubscribeUpdateBlockMeta, received: UnixMicros) -> SlotEvent {
    SlotEvent {
        slot: meta.slot,
        parent: Some(meta.parent_slot),
        phase: SlotPhase::Complete,
        // A time before 1970 or past the node's range is no real block's,
        // and reads as unknown, as `SlotEvent::chain_time` says.
        chain_time: meta
            .block_time
            .and_then(|t| u64::try_from(t.timestamp).ok())
            .and_then(UnixMicros::from_secs),
        received,
    }
}

#[cfg(test)]
mod tests {
    #![allow(
        clippy::indexing_slicing,
        clippy::panic,
        clippy::unwrap_used,
        reason = "a test builds its own fixtures, and panics to fail"
    )]

    use yellowstone_grpc_proto::geyser::{
        SubscribeUpdateAccountInfo, SubscribeUpdatePing, SubscribeUpdateTransactionInfo,
    };
    use yellowstone_grpc_proto::solana::storage::confirmed_block::{
        InnerInstructions, Message, Transaction, TransactionError, TransactionStatusMeta,
        UiTokenAmount, UnixTimestamp,
    };

    use super::*;

    const AT: UnixMicros = UnixMicros(1_700_000_000_000_000);

    fn sol(byte: u8) -> Address {
        Address::Solana([byte; 32])
    }

    fn update(filters: &[&str], kind: UpdateOneof) -> SubscribeUpdate {
        SubscribeUpdate {
            filters: filters.iter().map(|f| (*f).to_owned()).collect(),
            update_oneof: Some(kind),
            created_at: None,
        }
    }

    fn write_update(pubkey: Vec<u8>, txn_signature: Option<Vec<u8>>) -> UpdateOneof {
        UpdateOneof::Account(SubscribeUpdateAccount {
            account: Some(SubscribeUpdateAccountInfo {
                pubkey,
                lamports: 2_039_280,
                owner: vec![9; 32],
                data: vec![1, 2, 3],
                write_version: 44,
                txn_signature,
                ..SubscribeUpdateAccountInfo::default()
            }),
            slot: 300,
            is_startup: false,
            bank_id: Some(1),
        })
    }

    fn named(routed: &Routed) -> Vec<&str> {
        match &routed.to {
            To::Named(names) => names.iter().map(String::as_str).collect(),
            To::Every => panic!("sent to every subscriber"),
        }
    }

    // The request merge.

    #[test]
    fn no_subscriber_still_asks_for_slots_and_block_meta() {
        let request = request([]);
        assert_eq!(request.commitment, Some(CommitmentLevel::Processed.into()));
        let slots = &request.slots[SLOTS];
        assert_eq!(slots.filter_by_commitment, Some(false));
        assert!(request.blocks_meta.contains_key(BLOCKS_META));
        assert!(request.accounts.is_empty());
        assert!(request.transactions.is_empty());
    }

    #[test]
    fn one_subscriber_gets_one_account_and_one_transaction_filter() {
        let interest = Interest {
            accounts: vec![sol(1), sol(2)],
            mentions: vec![sol(3)],
        };
        let request = request([("venue:orca", &interest)]);
        let accounts = &request.accounts["venue:orca"];
        assert_eq!(
            accounts.account,
            vec![sol(1).to_string(), sol(2).to_string()]
        );
        assert!(accounts.owner.is_empty());
        let txs = &request.transactions["venue:orca"];
        assert_eq!(txs.account_include, vec![sol(3).to_string()]);
        assert_eq!(txs.vote, Some(false));
        assert_eq!(txs.failed, None);
    }

    #[test]
    fn three_subscribers_get_a_named_filter_each_and_empty_lists_none() {
        let a = Interest {
            accounts: vec![sol(1)],
            mentions: vec![sol(1)],
        };
        let b = Interest {
            accounts: vec![sol(2)],
            mentions: Vec::new(),
        };
        let c = Interest {
            accounts: Vec::new(),
            mentions: vec![sol(3)],
        };
        let request = request([("a", &a), ("b", &b), ("c", &c)]);
        let mut accounts: Vec<_> = request.accounts.keys().map(String::as_str).collect();
        accounts.sort_unstable();
        assert_eq!(accounts, ["a", "b"]);
        let mut txs: Vec<_> = request.transactions.keys().map(String::as_str).collect();
        txs.sort_unstable();
        assert_eq!(txs, ["a", "c"]);
        assert_eq!(request.accounts["b"].account, vec![sol(2).to_string()]);
        assert_eq!(
            request.transactions["c"].account_include,
            vec![sol(3).to_string()]
        );
        assert_eq!(request.slots.len(), 1);
        assert_eq!(request.blocks_meta.len(), 1);
    }

    #[test]
    fn another_chains_address_names_nothing() {
        let interest = Interest {
            accounts: vec![Address::Evm([7; 20])],
            mentions: Vec::new(),
        };
        assert!(request([("a", &interest)]).accounts.is_empty());
    }

    // The routing and the conversions.

    #[test]
    fn an_account_write_goes_to_the_one_subscriber_named() {
        let routed = route(
            update(&["a"], write_update(vec![5; 32], Some(vec![6; 64]))),
            AT,
        )
        .unwrap();
        assert_eq!(named(&routed), ["a"]);
        assert_eq!(routed.invalid, None);
        assert_eq!(
            routed.event,
            ChainEvent::Write(AccountWrite {
                address: sol(5),
                slot: 300,
                write_version: 44,
                signature: Some(Signature([6; 64])),
                account: Account {
                    owner: sol(9),
                    lamports: 2_039_280,
                    data: vec![1, 2, 3],
                },
                received: AT,
            })
        );
    }

    #[test]
    fn a_write_no_transaction_made_has_no_signature_and_reaches_several() {
        let routed = route(
            update(&["a", "b", "c"], write_update(vec![5; 32], None)),
            AT,
        )
        .unwrap();
        assert_eq!(named(&routed), ["a", "b", "c"]);
        let ChainEvent::Write(write) = routed.event else {
            panic!("not a write");
        };
        assert_eq!(write.signature, None);
    }

    fn tx_update(err: Option<TransactionError>) -> UpdateOneof {
        let token = |amount: &str, owner: &str| ProtoTokenBalance {
            account_index: 3,
            mint: sol(8).to_string(),
            ui_token_amount: Some(UiTokenAmount {
                amount: amount.to_owned(),
                ..UiTokenAmount::default()
            }),
            owner: owner.to_owned(),
            ..ProtoTokenBalance::default()
        };
        UpdateOneof::Transaction(SubscribeUpdateTransaction {
            transaction: Some(SubscribeUpdateTransactionInfo {
                signature: vec![4; 64],
                is_vote: false,
                transaction: Some(Transaction {
                    signatures: vec![vec![4; 64]],
                    message: Some(Message {
                        account_keys: vec![vec![1; 32], vec![2; 32]],
                        instructions: vec![CompiledInstruction {
                            program_id_index: 1,
                            accounts: vec![0, 2, 3],
                            data: vec![0xaa],
                        }],
                        ..Message::default()
                    }),
                }),
                meta: Some(TransactionStatusMeta {
                    err,
                    fee: 5_000,
                    pre_balances: vec![10, 20, 30, 40],
                    post_balances: vec![5, 20, 30, 40],
                    inner_instructions: vec![InnerInstructions {
                        index: 0,
                        instructions: vec![InnerInstruction {
                            program_id_index: 2,
                            accounts: vec![3],
                            data: vec![0xbb],
                            stack_height: Some(2),
                        }],
                    }],
                    log_messages: vec!["Program log: swap".to_owned()],
                    pre_token_balances: vec![token("100", "")],
                    post_token_balances: vec![token("90", &sol(7).to_string())],
                    loaded_writable_addresses: vec![vec![3; 32]],
                    loaded_readonly_addresses: vec![vec![4; 32]],
                    ..TransactionStatusMeta::default()
                }),
                index: 17,
            }),
            slot: 301,
            bank_id: 1,
        })
    }

    #[test]
    fn a_transaction_converts_whole() {
        let routed = route(update(&["a", "b"], tx_update(None)), AT).unwrap();
        assert_eq!(named(&routed), ["a", "b"]);
        let ChainEvent::Tx(tx) = routed.event else {
            panic!("not a transaction");
        };
        let balance = |amount, owner| TokenBalance {
            account: 3,
            mint: sol(8),
            owner,
            amount,
        };
        assert_eq!(
            tx,
            ChainTx {
                slot: 301,
                index: Some(17),
                signature: Signature([4; 64]),
                failed: false,
                message: TxMessage {
                    // The static keys, then the loaded writable, then the
                    // loaded read-only.
                    accounts: vec![sol(1), sol(2), sol(3), sol(4)],
                    instructions: vec![Instruction {
                        program: 1,
                        accounts: vec![0, 2, 3],
                        data: vec![0xaa],
                    }],
                },
                meta: TxMeta {
                    fee: 5_000,
                    logs: vec!["Program log: swap".to_owned()],
                    inner: vec![Inner {
                        index: 0,
                        instructions: vec![Instruction {
                            program: 2,
                            accounts: vec![3],
                            data: vec![0xbb],
                        }],
                    }],
                    pre_balances: vec![10, 20, 30, 40],
                    post_balances: vec![5, 20, 30, 40],
                    pre_tokens: vec![balance(100, None)],
                    post_tokens: vec![balance(90, Some(sol(7)))],
                },
                received: Some(AT),
            }
        );
    }

    #[test]
    fn a_transaction_with_an_error_failed() {
        let err = Some(TransactionError { err: vec![1] });
        let ChainEvent::Tx(tx) = route(update(&["a"], tx_update(err)), AT).unwrap().event else {
            panic!("not a transaction");
        };
        assert!(tx.failed);
    }

    fn slot_update(status: SlotStatus) -> UpdateOneof {
        UpdateOneof::Slot(SubscribeUpdateSlot {
            slot: 302,
            parent: Some(301),
            status: status.into(),
            dead_error: None,
            bank_id: None,
        })
    }

    #[test]
    fn a_finalized_or_dead_slot_reaches_every_subscriber() {
        for (status, phase) in [
            (SlotStatus::SlotFinalized, SlotPhase::Finalized),
            (SlotStatus::SlotDead, SlotPhase::Dead),
        ] {
            let routed = route(update(&[SLOTS], slot_update(status)), AT).unwrap();
            assert_eq!(routed.to, To::Every);
            assert_eq!(
                routed.event,
                ChainEvent::Slot(SlotEvent {
                    slot: 302,
                    parent: Some(301),
                    phase,
                    chain_time: None,
                    received: AT,
                })
            );
        }
    }

    #[test]
    fn the_other_slot_statuses_yield_nothing() {
        for status in [
            SlotStatus::SlotProcessed,
            SlotStatus::SlotConfirmed,
            SlotStatus::SlotFirstShredReceived,
            SlotStatus::SlotCompleted,
            SlotStatus::SlotCreatedBank,
        ] {
            assert_eq!(route(update(&[SLOTS], slot_update(status)), AT), None);
        }
        let mut unknown = slot_update(SlotStatus::SlotDead);
        if let UpdateOneof::Slot(slot) = &mut unknown {
            slot.status = 99;
        }
        assert_eq!(route(update(&[SLOTS], unknown), AT), None);
    }

    #[test]
    fn block_meta_completes_its_slot_for_every_subscriber() {
        let meta = UpdateOneof::BlockMeta(SubscribeUpdateBlockMeta {
            slot: 302,
            parent_slot: 301,
            block_time: Some(UnixTimestamp {
                timestamp: 1_700_000_000,
            }),
            ..SubscribeUpdateBlockMeta::default()
        });
        let routed = route(update(&[BLOCKS_META], meta), AT).unwrap();
        assert_eq!(routed.to, To::Every);
        assert_eq!(
            routed.event,
            ChainEvent::Slot(SlotEvent {
                slot: 302,
                parent: Some(301),
                phase: SlotPhase::Complete,
                chain_time: Some(UnixMicros(1_700_000_000_000_000)),
                received: AT,
            })
        );
    }

    #[test]
    fn an_unreadable_update_ends_the_subscriptions_it_names() {
        let short_key = route(update(&["a", "b"], write_update(vec![5; 31], None)), AT).unwrap();
        assert_eq!(named(&short_key), ["a", "b"]);
        assert_eq!(short_key.event, ChainEvent::Lost(LostCause::Invalid));
        assert_eq!(
            short_key.invalid,
            Some("an account write's address is not 32 bytes")
        );

        let mut no_meta = tx_update(None);
        if let UpdateOneof::Transaction(tx) = &mut no_meta {
            tx.transaction.as_mut().unwrap().meta = None;
        }
        let routed = route(update(&["c"], no_meta), AT).unwrap();
        assert_eq!(named(&routed), ["c"]);
        assert_eq!(routed.event, ChainEvent::Lost(LostCause::Invalid));

        // A place past 255 is refused, never cut to a byte.
        let mut wide = tx_update(None);
        if let UpdateOneof::Transaction(tx) = &mut wide {
            let message = tx
                .transaction
                .as_mut()
                .unwrap()
                .transaction
                .as_mut()
                .unwrap();
            message.message.as_mut().unwrap().instructions[0].program_id_index = 256;
        }
        let routed = route(update(&["d"], wide), AT).unwrap();
        assert_eq!(routed.event, ChainEvent::Lost(LostCause::Invalid));
        assert_eq!(routed.invalid, Some("a program index is past 255"));
    }

    #[test]
    fn a_ping_or_an_empty_update_yields_nothing() {
        let ping = update(&[], UpdateOneof::Ping(SubscribeUpdatePing {}));
        assert_eq!(route(ping, AT), None);
        let empty = SubscribeUpdate::default();
        assert_eq!(route(empty, AT), None);
    }
}
