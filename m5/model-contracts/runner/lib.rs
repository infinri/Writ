//! M5b-05 nonprivileged fixture routing.

#![forbid(unsafe_code)]

use std::collections::HashSet;
use writ_model_contract::{
    Capability, Egress, Proposal, ProviderBinding, ProviderError, Request, Residency,
    RoutingPolicy, Scope,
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

/// A routing failure before evaluating any provider.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum RoutingFailure {
    PolicyUnavailable,
    ConfigurationInvalid,
}

/// Eligibility facts shared by synchronous fixtures and streaming bindings.
pub struct Route<'a> {
    pub id: &'a str,
    pub residency: Residency,
    pub egress: Egress<'a>,
    pub capabilities: &'a [Capability],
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
        let providers = match self.eligible_providers(scope, request.capability) {
            Ok(providers) => providers,
            Err(RoutingFailure::PolicyUnavailable) => return Run::RoutingPolicyUnavailable,
            Err(RoutingFailure::ConfigurationInvalid) => return Run::RoutingConfigurationInvalid,
        };
        let mut eligible = false;
        for binding in providers {
            eligible = true;
            let outcome = match binding.adapter.propose(request) {
                Ok(proposal) if proposal.conforms_to(request.capability) => {
                    record(Attempt {
                        provider_id: binding.id,
                        outcome: AttemptOutcome::Proposed,
                    });
                    return Run::Proposed(proposal);
                }
                Ok(_) | Err(ProviderError::InvalidResponse) => AttemptOutcome::InvalidProposal,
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

    /// Resolve configured providers in routing order before exposing a prompt.
    pub fn eligible_providers(
        &self,
        scope: Scope<'_>,
        capability: Capability,
    ) -> Result<impl Iterator<Item = &ProviderBinding<'a>>, RoutingFailure> {
        eligible_routes(
            self.policies,
            self.providers,
            scope,
            capability,
            |binding| Route {
                id: binding.id,
                residency: binding.residency,
                egress: binding.egress,
                capabilities: binding.capabilities,
            },
        )
    }
}

/// Select providers in the configured order without exposing a model prompt.
pub fn eligible_routes<'a, 'config, 'providers, P>(
    policies: &'a [RoutingPolicy<'config>],
    providers: &'providers [P],
    scope: Scope<'_>,
    capability: Capability,
    route: impl Fn(&'providers P) -> Route<'a> + 'a,
) -> Result<impl Iterator<Item = &'providers P> + 'a, RoutingFailure>
where
    'config: 'a,
    'providers: 'a,
{
    if scope.tenant.is_empty() || scope.project.is_empty() {
        return Err(RoutingFailure::PolicyUnavailable);
    }
    let mut matching = policies.iter().filter(|policy| policy.scope == scope);
    let Some(policy) = matching.next() else {
        return Err(RoutingFailure::PolicyUnavailable);
    };
    if matching.next().is_some() {
        return Err(RoutingFailure::PolicyUnavailable);
    }

    let mut provider_ids = HashSet::new();
    if providers.iter().any(|provider| {
        let id = route(provider).id;
        id.is_empty() || !provider_ids.insert(id)
    }) {
        return Err(RoutingFailure::ConfigurationInvalid);
    }

    Ok(providers.iter().filter(move |provider| {
        let binding = route(provider);
        let egress_allowed = match (binding.residency, binding.egress) {
            (Residency::Local, Egress::None) => true,
            (Residency::HostedEu, Egress::Endpoint(endpoint)) => {
                !endpoint.is_empty() && policy.approved_endpoints.contains(&endpoint)
            }
            _ => false,
        };
        policy.allowed_providers.contains(&binding.id)
            && policy.allowed_residencies.contains(&binding.residency)
            && binding.capabilities.contains(&capability)
            && egress_allowed
    }))
}
