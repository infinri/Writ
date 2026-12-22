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

impl Proposal {
    /// Check the local capability and closed fixture argument schemas before
    /// accepting an output from any provider.
    pub fn conforms_to(&self, capability: Capability) -> bool {
        const PAYLOAD_LIMIT: usize = 64 * 1024;
        let bounded_text = |value: &str| {
            value.len() <= PAYLOAD_LIMIT
                && !value.trim().is_empty()
                && value
                    .chars()
                    .all(|ch| !ch.is_control() || matches!(ch, '\n' | '\t'))
        };
        match (capability, self) {
            (Capability::Text, Self::Text(text)) => bounded_text(text),
            (Capability::StructuredTools, Self::Tool { name, arguments }) => {
                valid_tool_arguments(name, arguments)
            }
            _ => false,
        }
    }
}

/// Closed fixture proposal registry. Each tool accepts one named string.
#[derive(Clone, Copy)]
pub enum ProposalTool {
    InspectSource,
    SuggestSearch,
    InspectDiff,
}

impl ProposalTool {
    pub const ALL: [Self; 3] = [Self::InspectSource, Self::SuggestSearch, Self::InspectDiff];

    pub const fn fields(self) -> (&'static str, &'static str) {
        match self {
            Self::InspectSource => ("inspect_source", "path"),
            Self::SuggestSearch => ("suggest_search", "query"),
            Self::InspectDiff => ("inspect_diff", "selection"),
        }
    }

    fn accepts(self, value: &str) -> bool {
        match self {
            Self::InspectSource => {
                value.len() <= 4096
                    && !value.contains('\\')
                    && value.split('/').count() <= 64
                    && value
                        .split('/')
                        .all(|segment| !matches!(segment, "" | "." | "..") && segment.len() <= 255)
            }
            Self::SuggestSearch => value.len() <= 4096,
            Self::InspectDiff => value.len() <= 256,
        }
    }
}

fn valid_tool_arguments(tool: &str, arguments: &[ToolArgument]) -> bool {
    let [argument] = arguments else {
        return false;
    };
    let value = &argument.value;
    if value.trim().is_empty() || value.chars().any(char::is_control) {
        return false;
    }
    ProposalTool::ALL.into_iter().any(|proposal| {
        proposal.fields() == (tool, argument.name.as_ref()) && proposal.accepts(value)
    })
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
    /// The adapter received an event that failed local wire or proposal validation.
    InvalidResponse,
}

/// A fixture adapter. The adapter receives only the request it was selected for.
pub trait ModelAdapter {
    fn propose(&self, request: &Request<'_>) -> Result<Proposal, ProviderError>;
}
