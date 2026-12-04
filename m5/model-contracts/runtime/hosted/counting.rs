//! Run provider-count reference vectors through the production request encoder.

use writ_model_contract::Request;

use super::InputCounter;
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
        if vector.expected_input_tokens == 0 {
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
