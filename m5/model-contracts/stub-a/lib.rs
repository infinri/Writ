//! M5b-05 local text model fixture.

#![forbid(unsafe_code)]

use writ_model_contract::{Capability, ModelAdapter, Proposal, ProviderError, Request, Task};

/// The local fixture supports text only.
pub struct LocalText {
    pub offline: bool,
}

impl ModelAdapter for LocalText {
    fn propose(&self, request: &Request<'_>) -> Result<Proposal, ProviderError> {
        if request.capability != Capability::Text {
            return Err(ProviderError::UnsupportedCapability);
        }
        if self.offline {
            return Err(ProviderError::Unavailable);
        }
        let text = match request.task {
            Task::Code => "Draft a patch for review",
            Task::Research => "Collect sources for review",
            Task::Review => "Summarize the review findings",
        };
        Ok(Proposal::Text(text.into()))
    }
}
