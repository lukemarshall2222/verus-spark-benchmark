use vstd::prelude::*;
verus! {

exec fn obligations(x: u8, values: Vec<u8>, value: Option<u8>) -> u8 {
    x + 1 + values[2] + value.unwrap()
}

} // verus!
