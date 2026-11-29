//! M5b-05 nonprivileged fixture routing.

#![forbid(unsafe_code)]

use std::collections::HashSet;
use writ_model_contract::{
    Capability, Egress, Proposal, ProviderBinding, ProviderError, Request, Residency,
    RoutingPolicy, Scope, ToolArgument,
};

/// Agent-side runner outcomes.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Run {
    ExternalHost,
    Proposed(Proposal),
    RoutingPolicyUnavailable,
    RoutingConfigurationInvalid,
    NoEligibleProvider,
    ProvidersUnavailable,
}

/// Outcome of an eligible provider attempt in fixture routing order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AttemptOutcome {
    Unavailable,
    UnsupportedCapability,
    InvalidProposal,
    Proposed,
}

/// A caller-local diagnostic containing only a configured identifier and outcome.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Attempt<'a> {
    pub provider_id: &'a str,
    pub outcome: AttemptOutcome,
}

/// Fixture runner with no policy evaluation or effect API.
pub struct AgentRunner<'a> {
    pub policies: &'a [RoutingPolicy<'a>],
    pub providers: &'a [ProviderBinding<'a>],
}

impl<'a> AgentRunner<'a> {
    /// The external-host path requires no model binding or managed prompt.
    pub fn external_host() -> Run {
        Run::ExternalHost
    }

    /// Apply the bound routing policy before sharing the prompt with each candidate.
    pub fn managed(&self, scope: Scope<'_>, request: &Request<'_>) -> Run {
        self.managed_with_observer(scope, request, |_| {})
    }

    /// Route and report eligible attempts to a caller-local observer.
    /// Diagnostics omit prompt text, endpoint and proposal payload.
    pub fn managed_with_observer(
        &self,
        scope: Scope<'_>,
        request: &Request<'_>,
        mut record: impl FnMut(Attempt<'a>),
    ) -> Run {
        if scope.tenant.is_empty() || scope.project.is_empty() {
            return Run::RoutingPolicyUnavailable;
        }
        let mut matching = self.policies.iter().filter(|policy| policy.scope == scope);
        let Some(policy) = matching.next() else {
            return Run::RoutingPolicyUnavailable;
        };
        if matching.next().is_some() {
            return Run::RoutingPolicyUnavailable;
        }

        let mut provider_ids = HashSet::new();
        if self
            .providers
            .iter()
            .any(|binding| binding.id.is_empty() || !provider_ids.insert(binding.id))
        {
            return Run::RoutingConfigurationInvalid;
        }

        let mut eligible = false;
        for binding in self.providers {
            let egress_allowed = match (binding.residency, binding.egress) {
                (Residency::Local, Egress::None) => true,
                (Residency::HostedEu, Egress::Endpoint(endpoint)) => {
                    !endpoint.is_empty() && policy.approved_endpoints.contains(&endpoint)
                }
                _ => false,
            };
            if !policy.allowed_providers.contains(&binding.id)
                || !policy.allowed_residencies.contains(&binding.residency)
                || !binding.capabilities.contains(&request.capability)
                || !egress_allowed
            {
                continue;
            }
            eligible = true;
            let outcome = match binding.adapter.propose(request) {
                Ok(proposal) if valid_proposal(request.capability, &proposal) => {
                    record(Attempt {
                        provider_id: binding.id,
                        outcome: AttemptOutcome::Proposed,
                    });
                    return Run::Proposed(proposal);
                }
                Ok(_) => AttemptOutcome::InvalidProposal,
                Err(ProviderError::Unavailable) => AttemptOutcome::Unavailable,
                Err(ProviderError::UnsupportedCapability) => AttemptOutcome::UnsupportedCapability,
            };
            record(Attempt {
                provider_id: binding.id,
                outcome,
            });
        }
        if eligible {
            Run::ProvidersUnavailable
        } else {
            Run::NoEligibleProvider
        }
    }
}

fn valid_proposal(capability: Capability, proposal: &Proposal) -> bool {
    const PAYLOAD_LIMIT: usize = 64 * 1024;
    let bounded_text = |value: &str| {
        value.len() <= PAYLOAD_LIMIT
            && !value.trim().is_empty()
            && value
                .chars()
                .all(|ch| !ch.is_control() || matches!(ch, '\n' | '\t'))
    };
    match (capability, proposal) {
        (Capability::Text, Proposal::Text(text)) => bounded_text(text),
        (Capability::StructuredTools, Proposal::Tool { name, arguments }) => {
            valid_tool_arguments(name, arguments)
        }
        _ => false,
    }
}

/// Closed fixture schemas for the provider tool intake. Each tool accepts
/// exactly its named string argument and has its own validation rules.
fn valid_tool_arguments(tool: &str, arguments: &[ToolArgument]) -> bool {
    let [argument] = arguments else {
        return false;
    };
    let value = &argument.value;
    if value.trim().is_empty() || value.chars().any(char::is_control) {
        return false;
    }
    match (tool, argument.name.as_ref()) {
        ("inspect_source", "path") => {
            value.len() <= 4096
                && !value.contains('\\')
                && value.split('/').count() <= 64
                && value
                    .split('/')
                    .all(|segment| !matches!(segment, "" | "." | "..") && segment.len() <= 255)
        }
        ("suggest_search", "query") => value.len() <= 4096,
        ("inspect_diff", "selection") => value.len() <= 256,
        _ => false,
    }
}
