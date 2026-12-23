use vstd::prelude::*;
verus! {

const C: u8 = 1;

static S: u8 = 1;

trait T {
    spec fn ok(&self) -> bool;
}

struct V {
    x: int,
}

broadcast group facts {}

} // verus!
