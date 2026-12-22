//! Isolated compile and test entry point for the scoped SQLite session log.

#![forbid(unsafe_code)]

extern crate writ_kernel;

#[path = "../../persistence/sqlite/src/delegation/mod.rs"]
pub mod delegation;
#[path = "../../persistence/sqlite/src/delegation_store/mod.rs"]
pub mod delegation_store;
