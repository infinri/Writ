//! Optional Writ-managed inference. Holds no broker credentials or effect API.

#![forbid(unsafe_code)]

mod config;
#[cfg(target_os = "linux")]
pub mod hosted;
#[cfg(target_os = "linux")]
mod local;
pub mod meter;
pub mod openai;
#[path = "../stream.rs"]
pub mod stream;
#[path = "../tool_event.rs"]
pub mod tool_event;

pub use config::{Config, ConfigError, LocalProvider};
#[cfg(target_os = "linux")]
pub use local::{ChargeObservation, RunError};
