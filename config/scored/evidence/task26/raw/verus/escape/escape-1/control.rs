use vstd::prelude::*;
fn opaque() {}
verus! { exec fn witness() ensures false { opaque(); } }
fn main() {}
