use vstd::prelude::*;

verus! {

pub fn entry_increment(value: u64) -> (result: u64)
    requires
        value < u64::MAX,
    ensures
        result == value + 1,
{
    value + 1
}

fn helper_identity(value: u64) -> (result: u64)
    ensures
        result == value,
{
    value
}

pub fn entry_uses_helper(value: u64) -> (result: u64)
    ensures
        result == value,
{
    helper_identity(value)
}

pub fn overflow_probe(value: u8) -> u8 {
    value + 1
}

pub fn bounds_probe(values: &Vec<u8>, index: usize) -> u8 {
    values[index]
}

pub fn unwrap_probe(value: Option<u8>) -> u8 {
    value.unwrap()
}

pub const MODULE_CONSTANT: u8 = 7;

}

fn main() {}
