use vstd::prelude::*;
verus! {

exec fn identity(x: int) -> (r: int)
    ensures
        r == x,
{
    x
}

proof fn impossible()
    ensures
        false,
{
    assert(false);
}

} // verus!
