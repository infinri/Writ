//! M5b-05 nonprivileged fixture routing.

#![forbid(unsafe_code)]

use std::collections::HashSet;
use writ_model_contract::{
    Capability, Egress, Proposal, ProviderBinding, Request, Residency, RoutingPolicy, Scope,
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

/// Fixture runner with no policy evaluation or effect API.
pub struct AgentRunner<'a> {
    pub policies: &'a [RoutingPolicy<'a>],
    pub providers: &'a [ProviderBinding<'a>],
}

impl AgentRunner<'_> {
    /// The external-host path requires no model binding or managed prompt.
    pub fn external_host() -> Run {
        Run::ExternalHost
    }

    /// Apply the bound routing policy before sharing the prompt with each candidate.
    pub fn managed(&self, scope: Scope<'_>, request: &Request<'_>) -> Run {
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
            if let Ok(proposal) = binding.adapter.propose(request) {
                let shape_allowed = matches!(
                    (request.capability, &proposal),
                    (Capability::Text, Proposal::Text(_))
                        | (Capability::StructuredTools, Proposal::Tool { .. })
                );
                if shape_allowed {
                    return Run::Proposed(proposal);
                }
            }
        }
        if eligible {
            Run::ProvidersUnavailable
        } else {
            Run::NoEligibleProvider
        }
    }
}
