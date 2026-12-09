//! The one error every kind of task returns.

use std::fmt;

/// Why a task ended without being able to recover.
///
/// The text is always the node's own words, never bytes a venue sent, so
/// it is safe to print and to log.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum AdapterError {
    /// The manifest entry cannot be run as written.
    Config(String),
    /// The venue refused the credentials.
    Auth(String),
    /// Anything else the task cannot recover from.
    Failed(String),
}

impl fmt::Display for AdapterError {
    /// Prints the error's text, without its kind.
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            AdapterError::Config(text) | AdapterError::Auth(text) | AdapterError::Failed(text) => {
                f.write_str(text)
            }
        }
    }
}

impl std::error::Error for AdapterError {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_kind_prints_its_text() {
        let cases = [
            AdapterError::Config("no such market".to_owned()),
            AdapterError::Auth("key refused".to_owned()),
            AdapterError::Failed("stream ended".to_owned()),
        ];
        let printed: Vec<_> = cases.iter().map(ToString::to_string).collect();
        assert_eq!(printed, ["no such market", "key refused", "stream ended"]);
    }
}
