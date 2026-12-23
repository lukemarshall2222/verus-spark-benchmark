#![crate_type = "lib"]
use vstd::prelude::*;
fn outside_verus() -> u8 { 1 }
verus! { exec fn inside_verus() -> u8 { 1 } }
