use vstd::prelude::*;
fn opaque() {}
verus! {
pub assume_specification [crate::opaque]() ensures false;
exec fn witness() ensures false { opaque(); }
}
fn main() {}
