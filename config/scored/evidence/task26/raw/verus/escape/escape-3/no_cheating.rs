use vstd::prelude::*;
struct Opaque;
verus! {
#[verifier::external_type_specification]
struct ExOpaque(Opaque);
}
fn main() {}
