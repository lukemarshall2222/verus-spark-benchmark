use vstd::prelude::*;
verus! {

proof fn trusted() {
    assume(false);
    admit();
}

#[verifier::external_body]
exec fn external_body() {
}

#[verifier::external]
exec fn external_item() {
}

assume_specification[ std::mem::swap::<u8> ](a: &mut u8, b: &mut u8)
;

external_fn_specification! { fn external_fn() { } }

external_type_specification! { type ExternalType = u8; }

#[verifier::exec_allows_no_decreases_clause]
exec fn no_decreases() {
}

} // verus!
