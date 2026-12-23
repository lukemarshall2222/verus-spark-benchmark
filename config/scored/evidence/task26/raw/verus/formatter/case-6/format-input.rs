use std::sync::atomic::{AtomicUsize, Ordering};
fn main() { let value = AtomicUsize::new(0); value.fetch_add(1, Ordering::SeqCst); assert_eq!(value.load(Ordering::SeqCst), 1); }
