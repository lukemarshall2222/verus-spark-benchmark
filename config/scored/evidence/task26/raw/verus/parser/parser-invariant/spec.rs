// comment
use vstd::prelude::*;
verus! {
mod alpha { pub open spec fn value<T>(x: T) -> int requires true ensures true decreases 0 {
  1
} }
mod beta { pub open spec fn value<T>(x: T) -> int requires true ensures true decreases 0 {
  1
} }
trait Rule { spec fn valid(&self) -> bool { true } }
struct S { n: int }
impl S { pub open spec fn value(&self) -> int { self.n } }
#[verifier::type_invariant]
pub open spec fn s_valid(s: S) -> bool { s.n >= 0 }
}
