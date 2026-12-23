use vstd::prelude::*;
fn opaque() {}
verus! {
#[verifier::external_fn_specification]
fn opaque_spec() ensures false { opaque() }
exec fn witness() ensures false { opaque(); }
}
fn main() {}
