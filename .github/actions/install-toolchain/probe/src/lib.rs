//! An empty SBF program, built only to make cargo-build-sbf install its
//! platform-tools release (see the probe's Cargo.toml).

/// # Safety
/// Never invoked: the probe is built, never deployed.
#[no_mangle]
pub unsafe extern "C" fn entrypoint(_input: *mut u8) -> u64 {
    0
}
