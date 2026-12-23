use vstd::prelude::*;
fn opaque() {}
verus! {
fn opaque_spec() ensures false { opaque() }
exec fn witness() ensures false { opaque(); }
}
fn main() {}
