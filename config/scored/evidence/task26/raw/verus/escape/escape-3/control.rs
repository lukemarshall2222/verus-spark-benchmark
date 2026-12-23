use vstd::prelude::*;
struct Opaque;
verus! { struct ExOpaque(Opaque); }
fn main() {}
