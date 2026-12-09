//! Which way an order trades against a book.

/// The direction of a trade, named by what happens to the base asset.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Side {
    /// Base in, quote out, against the bids.
    SellBase,
    /// Quote in, base out, against the asks.
    BuyBase,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_two_sides_differ() {
        assert_ne!(Side::SellBase, Side::BuyBase);
    }
}
