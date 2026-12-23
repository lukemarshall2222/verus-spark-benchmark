use vstd::prelude::*;
verus! {
#[verifier::exec_allows_no_decreases_clause]
exec fn diverges() ensures false { diverges() }
}
fn main() {}
