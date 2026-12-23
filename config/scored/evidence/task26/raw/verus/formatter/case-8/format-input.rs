use vstd::prelude::*;
verus! {

pub open spec fn value() -> int {
    2
}

pub open spec fn valid(x: int) -> bool {
    x >= 0
}

} // verus!
