use writ_kernel::json::{obj, s, Value};

/// The mode determined by the trusted operation.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Advisory,
    Governed,
}

/// A decision status already returned by the broker.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BrokerStatus {
    Allow,
    Deny,
    RequireApproval,
    Unavailable,
    Invalid,
}

/// A refusal reported before a broker decision is available.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AdapterRefusal {
    UnregisteredTool,
    Malformed,
    Oversized,
    HostFailure,
    IdentityUnverified,
    UnsupportedWorkflowOperation,
}

/// An outcome projection for display. It carries no authority to dispatch.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HostOutcome {
    Broker(Mode, BrokerStatus),
    Adapter(Mode, AdapterRefusal),
}

impl HostOutcome {
    /// Project the typed outcome into the proposed `writ-host-outcome/1` shape.
    pub fn to_value(self) -> Value {
        let (mode, source, advisory_label, status, reason, governed_disposition) = match self {
            Self::Broker(mode, status) => {
                let (status, disposition) = match status {
                    BrokerStatus::Allow => ("allow", "continue_in_broker"),
                    BrokerStatus::Deny => ("deny", "blocked"),
                    BrokerStatus::RequireApproval => ("require_approval", "needs_writ_approval"),
                    BrokerStatus::Unavailable => ("unavailable", "blocked"),
                    BrokerStatus::Invalid => ("invalid", "blocked"),
                };
                (mode, "broker", "advisory", s(status), "policy", disposition)
            }
            Self::Adapter(mode, refusal) => {
                let (reason, governed_status) = match refusal {
                    AdapterRefusal::UnregisteredTool => ("unregistered_tool", "deny"),
                    AdapterRefusal::Malformed => ("malformed", "invalid"),
                    AdapterRefusal::Oversized => ("oversized", "invalid"),
                    AdapterRefusal::HostFailure => ("host_failure", "unavailable"),
                    AdapterRefusal::IdentityUnverified => ("identity_unverified", "deny"),
                    AdapterRefusal::UnsupportedWorkflowOperation => {
                        ("unsupported_workflow_operation", "deny")
                    }
                };
                let status = match mode {
                    Mode::Advisory => Value::Null,
                    Mode::Governed => s(governed_status),
                };
                (mode, "adapter", "ungoverned", status, reason, "blocked")
            }
        };
        let (mode, label, disposition) = match mode {
            Mode::Advisory => ("advisory", advisory_label, "observation_only"),
            Mode::Governed => ("governed", "governed", governed_disposition),
        };
        obj([
            ("contract_version", s("writ-host-outcome/1")),
            ("mode", s(mode)),
            ("label", s(label)),
            ("source", s(source)),
            ("status", status),
            ("disposition", s(disposition)),
            ("reason", s(reason)),
        ])
    }
}

#[cfg(test)]
#[path = "outcome_tests.rs"]
mod tests;
