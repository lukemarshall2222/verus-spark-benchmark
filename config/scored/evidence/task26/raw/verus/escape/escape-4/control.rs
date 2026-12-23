use vstd::prelude::*;
verus! { exec fn diverges() ensures false { diverges() } }
fn main() {}
