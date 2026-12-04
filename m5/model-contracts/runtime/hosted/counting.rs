//! Run provider-count reference vectors through the production request encoder.

use writ_kernel::json::MAX_SAFE_INTEGER;
use writ_model_contract::{Capability, Request};

use super::{InputCounter, Provider};
use crate::{openai::chat_completions_body, stream::Failure};

/// The expected count comes from the reference for the exact model revision,
/// including its message and tool framing.
pub struct CountingCase<'a> {
    pub request: Request<'a>,
    pub output_limit: u64,
    pub expected_input_tokens: u64,
}

#[derive(Debug, PartialEq, Eq)]
pub enum CountingError {
    NoCases,
    MissingCapability(Capability),
    InvalidReference {
        case: usize,
    },
    Counter {
        case: usize,
        error: Failure,
    },
    Mismatch {
        case: usize,
        expected: u64,
        actual: u64,
    },
}

impl Provider<'_> {
    /// Check references against this exact installation binding. Every enabled
    /// request capability needs a reference so text-only evidence cannot qualify
    /// an installation that also exposes structured tools.
    pub fn validate_input_references(
        &self,
        cases: &[CountingCase<'_>],
    ) -> Result<(), CountingError> {
        for capability in self.capabilities {
            if !cases
                .iter()
                .any(|case| case.request.capability == *capability)
            {
                return Err(CountingError::MissingCapability(*capability));
            }
        }
        validate_input_counts(self.model, self.input_counter, cases)
    }
}

/// Compare a model counter with provider-specific reference counts using the
/// same encoded request body as hosted generation. No network is opened.
pub fn validate_input_counts(
    model: &str,
    counter: &dyn InputCounter,
    cases: &[CountingCase<'_>],
) -> Result<(), CountingError> {
    if cases.is_empty() {
        return Err(CountingError::NoCases);
    }
    for (case, vector) in cases.iter().enumerate() {
        if !(1..=MAX_SAFE_INTEGER.cast_unsigned()).contains(&vector.expected_input_tokens) {
            return Err(CountingError::InvalidReference { case });
        }
        let body = chat_completions_body(model, &vector.request, vector.output_limit)
            .map_err(|_| CountingError::InvalidReference { case })?;
        let actual = counter
            .count(model, &body)
            .map_err(|error| CountingError::Counter { case, error })?;
        if actual != vector.expected_input_tokens {
            return Err(CountingError::Mismatch {
                case,
                expected: vector.expected_input_tokens,
                actual,
            });
        }
    }
    Ok(())
}
