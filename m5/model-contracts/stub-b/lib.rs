//! M5b-05 hosted structured tool model fixture.

#![forbid(unsafe_code)]

use writ_model_contract::{Capability, ModelAdapter, Proposal, ProviderError, Request, Task};

/// The hosted fixture proposes structured tool calls only.
pub struct HostedTools {
    pub offline: bool,
}

impl ModelAdapter for HostedTools {
    fn propose(&self, request: &Request<'_>) -> Result<Proposal, ProviderError> {
        if request.capability != Capability::StructuredTools {
            return Err(ProviderError::UnsupportedCapability);
        }
        if self.offline {
            return Err(ProviderError::Unavailable);
        }
        let (name, arguments) = match request.task {
            Task::Code => ("inspect_source", "src/lib.rs"),
            Task::Research => ("suggest_search", "documentation"),
            Task::Review => ("inspect_diff", "pending changes"),
        };
        Ok(Proposal::Tool {
            name: name.into(),
            arguments: arguments.into(),
        })
    }
}
