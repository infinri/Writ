//! Isolated compile and test entry point for the SQLite final-charge store.

#![forbid(unsafe_code)]

pub mod meter_store;
pub mod reservation_store;

#[cfg(test)]
#[path = "meter_store_boundary/tests.rs"]
mod tests;
