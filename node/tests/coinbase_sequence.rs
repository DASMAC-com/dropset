//! Pins the Coinbase Advanced Trade `level2` stretch (`node/tests/fixtures/ws/`,
//! see the README there) as the gap test's input: the whole file, every frame
//! from connect, carries an unbroken `sequence_num` run, and its gap copy, one
//! frame removed after capture, breaks that run exactly once.

/// Every frame's `sequence_num`, in file order.
fn sequence(fixture: &str) -> Vec<u64> {
    fixture
        .lines()
        .enumerate()
        .map(|(n, line)| {
            let (_, text) = line.split_once('\t').expect("a `<micros>\\t<frame>` line");
            let frame: serde_json::Value = serde_json::from_str(text)
                .unwrap_or_else(|e| panic!("line {}: not JSON: {e}", n + 1));
            frame["sequence_num"]
                .as_u64()
                .unwrap_or_else(|| panic!("line {}: no `sequence_num`", n + 1))
        })
        .collect()
}

/// The places where a frame's number is not one past its predecessor's.
fn gaps(numbers: &[u64]) -> Vec<(u64, u64)> {
    numbers
        .windows(2)
        .filter(|pair| pair[1] != pair[0] + 1)
        .map(|pair| (pair[0], pair[1]))
        .collect()
}

#[test]
fn whole_level2_stretch_has_no_gap() {
    let numbers = sequence(include_str!("fixtures/ws/coinbase_level2.tsv"));
    assert!(numbers.len() > 50, "{} frames", numbers.len());
    assert_eq!(numbers[0], 0, "the stretch starts at connect");
    assert_eq!(gaps(&numbers), []);
}

#[test]
fn gap_copy_has_exactly_one_gap() {
    let numbers = sequence(include_str!("fixtures/ws/coinbase_level2_gap.tsv"));
    let found = gaps(&numbers);
    assert_eq!(found.len(), 1, "{found:?}");
    let (before, after) = found[0];
    assert_eq!(after, before + 2, "one frame removed");
}
