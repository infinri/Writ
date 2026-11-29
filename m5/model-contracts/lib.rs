//! M5b-05 dependency-free model proposal and routing interfaces.

#![forbid(unsafe_code)]

use std::borrow::Cow;

/// The kind of work requested of a model.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Task {
    Code,
    Research,
    Review,
}

/// Capability required by the agent-side task.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Capability {
    Text,
    StructuredTools,
}

/// Data residency of a configured provider binding.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Residency {
    Local,
    HostedEu,
}

/// Where an approved adapter would send a request.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Egress<'a> {
    None,
    Endpoint(&'a str),
}

/// Agent-side model input without credentials, policy or approval material.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Request<'a> {
    pub task: Task,
    pub prompt: &'a str,
    pub capability: Capability,
}

/// Service-owned tenant and project binding supplied by the local test interface.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Scope<'a> {
    pub tenant: &'a str,
    pub project: &'a str,
}

/// Locally configured provider eligibility for a tenant and project.
pub struct RoutingPolicy<'a> {
    pub scope: Scope<'a>,
    pub allowed_providers: &'a [&'a str],
    pub allowed_residencies: &'a [Residency],
    pub approved_endpoints: &'a [&'a str],
}

/// Locally configured adapter binding. Routing facts come from this binding.
pub struct ProviderBinding<'a> {
    pub id: &'a str,
    pub residency: Residency,
    pub egress: Egress<'a>,
    pub capabilities: &'a [Capability],
    pub adapter: &'a dyn ModelAdapter,
}

/// Agent-side model output. An effect requires separate broker authorization.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Proposal {
    Text(Cow<'static, str>),
    Tool {
        name: Cow<'static, str>,
        arguments: Cow<'static, [ToolArgument]>,
    },
}

/// One decoded string argument. Preserve repeated names until schema validation.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ToolArgument {
    pub name: Cow<'static, str>,
    pub value: Cow<'static, str>,
}

/// The fixture provider failed to produce a result.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ProviderError {
    Unavailable,
    UnsupportedCapability,
}

/// A fixture adapter. The adapter receives only the request it was selected for.
pub trait ModelAdapter {
    fn propose(&self, request: &Request<'_>) -> Result<Proposal, ProviderError>;
}
