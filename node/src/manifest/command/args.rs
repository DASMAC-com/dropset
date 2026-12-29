//! The `manifest` commands' command line, parsed by hand as `main.rs`
//! parses its own: a flag is `--name value`, two words, with no `=` form,
//! no short flags and no abbreviations; flags come in any order, each at
//! most once unless its command says it repeats. Anything else is a usage
//! error. The usage table is the one list of commands: `help` prints it,
//! and each command added later adds its line here.

use super::change;

/// One flag a command takes.
#[derive(Debug)]
pub struct Flag {
    /// Without the leading `--`.
    pub name: &'static str,
    /// Whether the next word is its value.
    pub value: bool,
    /// Whether it may come more than once.
    pub repeats: bool,
}

/// One command: its name after `manifest`, its usage line, its own flags
/// and the ones it shares with every command of its kind.
#[derive(Debug)]
pub struct Usage {
    pub name: &'static str,
    pub line: &'static str,
    pub flags: &'static [Flag],
    pub common: &'static [Flag],
}

pub const fn switch(name: &'static str) -> Flag {
    Flag {
        name,
        value: false,
        repeats: false,
    }
}

pub const fn valued(name: &'static str) -> Flag {
    Flag {
        name,
        value: true,
        repeats: false,
    }
}

/// A flag with a value that may come more than once.
pub const fn repeated(name: &'static str) -> Flag {
    Flag {
        name,
        value: true,
        repeats: true,
    }
}

pub const HELP: Usage = Usage {
    name: "help",
    line: "usage: dropset-node manifest help",
    flags: &[],
    common: &[],
};

pub const LIST: Usage = Usage {
    name: "list",
    line: "usage: dropset-node manifest list [--active] [--table <name>] [--json]",
    flags: &[switch("active"), valued("table"), switch("json")],
    common: &[],
};

pub const CHECK: Usage = Usage {
    name: "check",
    line: "usage: dropset-node manifest check [--json]",
    flags: &[switch("json")],
    common: &[],
};

pub const LOG: Usage = Usage {
    name: "log",
    line: "usage: dropset-node manifest log [--limit <n>] [--json]",
    flags: &[valued("limit"), switch("json")],
    common: &[],
};

pub const ADD_ASSET: Usage = Usage {
    name: "add-asset",
    line: "usage: dropset-node manifest add-asset --symbol <S> \
           [--dry-run] [--no-reload] [--note <text>] [--json]",
    flags: &[valued("symbol")],
    common: &change::FLAGS,
};

pub const ADD_CHAIN: Usage = Usage {
    name: "add-chain",
    line: "usage: dropset-node manifest add-chain --name <n> --kind <evm|solana> \
           --gas-asset <S> --undo-depth <n> [--chain-id <n>] [--confirmations <n>] \
           [--poll-secs <n>] [--data-fee <none|op_stack>] \
           [--dry-run] [--no-reload] [--note <text>] [--json]",
    flags: &[
        valued("name"),
        valued("kind"),
        valued("gas-asset"),
        valued("undo-depth"),
        valued("chain-id"),
        valued("confirmations"),
        valued("poll-secs"),
        valued("data-fee"),
    ],
    common: &change::FLAGS,
};

pub const ADD_TOKEN: Usage = Usage {
    name: "add-token",
    line: "usage: dropset-node manifest add-token --asset <S> --chain <n> --address <a> \
           --decimals <n> [--dry-run] [--no-reload] [--note <text>] [--json]",
    flags: &[
        valued("asset"),
        valued("chain"),
        valued("address"),
        valued("decimals"),
    ],
    common: &change::FLAGS,
};

pub const ADD_VENUE: Usage = Usage {
    name: "add-venue",
    line: "usage: dropset-node manifest add-venue --exchange <e> [--chain <n>] \
           [--contract <name>=<address>]... [--depth <n>] [--reconcile-secs <n>] [--inactive] \
           [--dry-run] [--no-reload] [--note <text>] [--json]",
    flags: &[
        valued("exchange"),
        valued("chain"),
        repeated("contract"),
        valued("depth"),
        valued("reconcile-secs"),
        switch("inactive"),
    ],
    common: &change::FLAGS,
};

pub const ADD_MARKET: Usage = Usage {
    name: "add-market",
    line: "usage: dropset-node manifest add-market --venue <name> --base <S> --quote <S> \
           [--address <a>] [--base-decimals <n> --quote-decimals <n>] \
           [--key-fee <n> --key-tick-spacing <n>] [--inactive] \
           [--dry-run] [--no-reload] [--note <text>] [--json]",
    flags: &[
        valued("venue"),
        valued("base"),
        valued("quote"),
        valued("address"),
        valued("base-decimals"),
        valued("quote-decimals"),
        valued("key-fee"),
        valued("key-tick-spacing"),
        switch("inactive"),
    ],
    common: &change::FLAGS,
};

/// Every command, in the order `help` prints them.
pub const COMMANDS: &[&Usage] = &[
    &HELP,
    &LIST,
    &CHECK,
    &LOG,
    &ADD_ASSET,
    &ADD_CHAIN,
    &ADD_TOKEN,
    &ADD_VENUE,
    &ADD_MARKET,
];

/// Every usage line, one per command.
pub fn usage_lines() -> Vec<&'static str> {
    COMMANDS.iter().map(|usage| usage.line).collect()
}

/// The command a first word names.
pub fn usage_of(name: &str) -> Option<&'static Usage> {
    COMMANDS.iter().copied().find(|usage| usage.name == name)
}

/// Why a command line was refused. Every one prints the same usage line;
/// the reason is for the tests.
#[derive(Debug, PartialEq, Eq)]
pub enum Refusal {
    /// A word that is not `--` followed by the name of a flag this command
    /// takes: a bare word, a short flag, an `=` form or an abbreviation.
    NotAFlag(String),
    /// A flag given twice that does not repeat.
    Repeated(&'static str),
    /// A flag that takes a value came last.
    NoValue(&'static str),
    /// A value the command does not take, such as text that is not a whole
    /// number, a number out of range or a word not on the command's list.
    BadValue(&'static str),
    /// A flag the command needs, or the other half of a pair, was not given.
    Missing(&'static str),
}

/// The flags given, in the order given.
#[derive(Debug, Default, PartialEq, Eq)]
pub struct Parsed {
    given: Vec<(&'static str, Option<String>)>,
}

impl Parsed {
    /// Whether the flag was given.
    pub fn has(&self, name: &str) -> bool {
        self.given.iter().any(|(given, _)| *given == name)
    }

    /// The flag's value, if it was given; the first, for one that repeats.
    pub fn value(&self, name: &str) -> Option<&str> {
        self.given
            .iter()
            .find(|(given, _)| *given == name)
            .and_then(|(_, value)| value.as_deref())
    }

    /// Every value of a flag that repeats, in the order given.
    pub fn values<'a>(&'a self, name: &'a str) -> impl Iterator<Item = &'a str> {
        self.given
            .iter()
            .filter(move |(given, _)| *given == name)
            .filter_map(|(_, value)| value.as_deref())
    }

    /// The flag's value as a whole number its column's type can hold.
    pub fn number<T: TryFrom<u64>>(&self, name: &'static str) -> Result<Option<T>, Refusal> {
        self.value(name)
            .map(|text| {
                whole(text)
                    .and_then(|n| T::try_from(n).ok())
                    .ok_or(Refusal::BadValue(name))
            })
            .transpose()
    }
}

/// The words after the command's name, against its flags.
pub fn parse(usage: &Usage, words: &[String]) -> Result<Parsed, Refusal> {
    let mut parsed = Parsed::default();
    let mut words = words.iter();
    while let Some(word) = words.next() {
        let flag = word
            .strip_prefix("--")
            .and_then(|name| {
                let mut flags = usage.flags.iter().chain(usage.common);
                flags.find(|flag| flag.name == name)
            })
            .ok_or_else(|| Refusal::NotAFlag(word.clone()))?;
        if !flag.repeats && parsed.has(flag.name) {
            return Err(Refusal::Repeated(flag.name));
        }
        let value = if flag.value {
            Some(words.next().ok_or(Refusal::NoValue(flag.name))?.clone())
        } else {
            None
        };
        parsed.given.push((flag.name, value));
    }
    Ok(parsed)
}

/// A whole number: ASCII digits only, no sign, no space, no separator.
pub fn whole(text: &str) -> Option<u64> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn words(line: &str) -> Vec<String> {
        line.split_whitespace().map(str::to_owned).collect()
    }

    #[test]
    fn flags_come_in_any_order() {
        for line in [
            "--active --table market --json",
            "--json --table market --active",
            "--table market --active --json",
        ] {
            let parsed = parse(&LIST, &words(line)).expect(line);
            assert!(parsed.has("active") && parsed.has("json"), "{line}");
            assert_eq!(parsed.value("table"), Some("market"), "{line}");
        }
        let none = parse(&LIST, &[]).expect("no flags");
        assert!(!none.has("active"));
        assert_eq!(none.value("table"), None);
    }

    #[test]
    fn each_refusal_is_named() {
        let cases = [
            ("market", Refusal::NotAFlag("market".to_owned())),
            ("-a", Refusal::NotAFlag("-a".to_owned())),
            (
                "--table=market",
                Refusal::NotAFlag("--table=market".to_owned()),
            ),
            ("--act", Refusal::NotAFlag("--act".to_owned())),
            ("--Active", Refusal::NotAFlag("--Active".to_owned())),
            ("--limit 5", Refusal::NotAFlag("--limit".to_owned())),
            ("--", Refusal::NotAFlag("--".to_owned())),
            ("--active --active", Refusal::Repeated("active")),
            ("--table a --table b", Refusal::Repeated("table")),
            ("--table", Refusal::NoValue("table")),
            ("--json --table", Refusal::NoValue("table")),
        ];
        for (line, refusal) in cases {
            assert_eq!(parse(&LIST, &words(line)), Err(refusal), "{line}");
        }
    }

    #[test]
    fn a_repeating_flag_keeps_every_value_in_order() {
        const TAGS: Usage = Usage {
            name: "tags",
            line: "usage: tags",
            flags: &[repeated("tag")],
            common: &[],
        };
        let parsed = parse(&TAGS, &words("--tag b --tag a")).expect("repeats");
        assert_eq!(
            parsed.given,
            [("tag", Some("b".to_owned())), ("tag", Some("a".to_owned()))]
        );
        assert_eq!(parsed.values("tag").collect::<Vec<_>>(), ["b", "a"]);
    }

    #[test]
    fn a_whole_number_is_ascii_digits_only() {
        assert_eq!(whole("0"), Some(0));
        assert_eq!(whole("1000"), Some(1000));
        assert_eq!(whole("007"), Some(7));
        for bad in [
            "",
            "-1",
            "+1",
            " 1",
            "1 ",
            "1_000",
            "1,000",
            "1e3",
            "٣",
            "99999999999999999999",
        ] {
            assert_eq!(whole(bad), None, "{bad:?}");
        }
    }

    #[test]
    fn the_usage_table_names_every_command_once() {
        assert_eq!(
            usage_lines(),
            [
                "usage: dropset-node manifest help",
                "usage: dropset-node manifest list [--active] [--table <name>] [--json]",
                "usage: dropset-node manifest check [--json]",
                "usage: dropset-node manifest log [--limit <n>] [--json]",
                "usage: dropset-node manifest add-asset --symbol <S> \
                 [--dry-run] [--no-reload] [--note <text>] [--json]",
                "usage: dropset-node manifest add-chain --name <n> --kind <evm|solana> \
                 --gas-asset <S> --undo-depth <n> [--chain-id <n>] [--confirmations <n>] \
                 [--poll-secs <n>] [--data-fee <none|op_stack>] \
                 [--dry-run] [--no-reload] [--note <text>] [--json]",
                "usage: dropset-node manifest add-token --asset <S> --chain <n> --address <a> \
                 --decimals <n> [--dry-run] [--no-reload] [--note <text>] [--json]",
                "usage: dropset-node manifest add-venue --exchange <e> [--chain <n>] \
                 [--contract <name>=<address>]... [--depth <n>] [--reconcile-secs <n>] \
                 [--inactive] [--dry-run] [--no-reload] [--note <text>] [--json]",
                "usage: dropset-node manifest add-market --venue <name> --base <S> --quote <S> \
                 [--address <a>] [--base-decimals <n> --quote-decimals <n>] \
                 [--key-fee <n> --key-tick-spacing <n>] [--inactive] \
                 [--dry-run] [--no-reload] [--note <text>] [--json]",
            ]
        );
        for usage in COMMANDS {
            assert!(
                usage
                    .line
                    .starts_with(&format!("usage: dropset-node manifest {}", usage.name)),
                "{}",
                usage.name
            );
            assert_eq!(usage_of(usage.name).map(|u| u.name), Some(usage.name));
            for flag in usage.flags.iter().chain(usage.common) {
                let shown = format!("--{}", flag.name);
                assert!(usage.line.contains(&shown), "{} {shown}", usage.name);
            }
        }
        assert!(usage_of("lis").is_none());
    }
}
