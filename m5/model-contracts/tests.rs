use writ_agent_runner_stub::{AgentRunner, Run};
use writ_model_contract::{
    Capability, Egress, ModelAdapter, Proposal, ProviderBinding, ProviderError, Request, Residency,
    RoutingPolicy, Scope, Task, ToolArgument,
};
use writ_model_stub_a::LocalText;
use writ_model_stub_b::HostedTools;

const SCOPE: Scope<'static> = Scope {
    tenant: "fixture-tenant",
    project: "fixture-project",
};
const ENDPOINT: &str = "https://provider.example.invalid";
const REQUEST: Request<'_> = Request {
    task: Task::Review,
    prompt: "synthetic fixture",
    capability: Capability::Text,
};

fn policy<'a>(allowed_providers: &'a [&'static str]) -> RoutingPolicy<'a> {
    RoutingPolicy {
        scope: SCOPE,
        allowed_providers,
        allowed_residencies: &[Residency::Local, Residency::HostedEu],
        approved_endpoints: &[ENDPOINT],
    }
}

fn local<'a>(id: &'a str, adapter: &'a dyn ModelAdapter) -> ProviderBinding<'a> {
    ProviderBinding {
        id,
        residency: Residency::Local,
        egress: Egress::None,
        capabilities: &[Capability::Text],
        adapter,
    }
}

fn args(name: &'static str, value: impl Into<std::borrow::Cow<'static, str>>) -> Vec<ToolArgument> {
    vec![ToolArgument {
        name: name.into(),
        value: value.into(),
    }]
}

#[test]
fn coding_research_and_review_produce_inert_proposals() {
    let providers = [
        local("local", &LocalText { offline: false }),
        ProviderBinding {
            id: "hosted",
            residency: Residency::HostedEu,
            egress: Egress::Endpoint(ENDPOINT),
            capabilities: &[Capability::StructuredTools],
            adapter: &HostedTools { offline: false },
        },
    ];
    let runner = AgentRunner {
        policies: &[policy(&["local", "hosted"])],
        providers: &providers,
    };
    for (task, text, tool, field, value) in [
        (
            Task::Code,
            "Draft a patch for review",
            "inspect_source",
            "path",
            "src/lib.rs",
        ),
        (
            Task::Research,
            "Collect sources for review",
            "suggest_search",
            "query",
            "documentation",
        ),
        (
            Task::Review,
            "Summarize the review findings",
            "inspect_diff",
            "selection",
            "pending changes",
        ),
    ] {
        let request = Request { task, ..REQUEST };
        assert_eq!(
            runner.managed(SCOPE, &request),
            Run::Proposed(Proposal::Text(text.into()))
        );
        let tools_request = Request {
            capability: Capability::StructuredTools,
            ..request
        };
        assert_eq!(
            runner.managed(SCOPE, &tools_request),
            Run::Proposed(Proposal::Tool {
                name: tool.into(),
                arguments: args(field, value).into(),
            })
        );
    }
}

#[test]
fn generated_proposals_outlive_the_request() {
    struct GeneratedOutput;

    impl ModelAdapter for GeneratedOutput {
        fn propose(&self, request: &Request<'_>) -> Result<Proposal, ProviderError> {
            let text = format!("Draft for {}", request.prompt);
            Ok(match request.capability {
                Capability::Text => Proposal::Text(text.into()),
                Capability::StructuredTools => Proposal::Tool {
                    name: "inspect_diff".into(),
                    arguments: args("selection", text).into(),
                },
            })
        }
    }

    let providers = [ProviderBinding {
        capabilities: &[Capability::Text, Capability::StructuredTools],
        ..local("generated", &GeneratedOutput)
    }];
    let runner = AgentRunner {
        policies: &[policy(&["generated"])],
        providers: &providers,
    };
    let (text, tool) = {
        let prompt = String::from("synthetic");
        let request = Request {
            prompt: &prompt,
            ..REQUEST
        };
        (
            runner.managed(SCOPE, &request),
            runner.managed(
                SCOPE,
                &Request {
                    capability: Capability::StructuredTools,
                    ..request
                },
            ),
        )
    };
    assert_eq!(
        text,
        Run::Proposed(Proposal::Text("Draft for synthetic".into()))
    );
    assert_eq!(
        tool,
        Run::Proposed(Proposal::Tool {
            name: "inspect_diff".into(),
            arguments: args("selection", "Draft for synthetic").into(),
        })
    );
}

struct MustNotReceivePrompt;

impl ModelAdapter for MustNotReceivePrompt {
    fn propose(&self, _request: &Request<'_>) -> Result<Proposal, ProviderError> {
        panic!("an ineligible provider must not receive the prompt")
    }
}

#[test]
fn each_ineligible_binding_is_excluded_before_provider_call() {
    let offline = LocalText { offline: true };
    let online = LocalText { offline: false };
    let providers = [
        local("offline", &offline),
        local("unlisted", &MustNotReceivePrompt),
        ProviderBinding {
            residency: Residency::HostedEu,
            ..local("wrong-region", &MustNotReceivePrompt)
        },
        ProviderBinding {
            egress: Egress::Endpoint("https://unapproved.example.invalid"),
            ..local("wrong-endpoint", &MustNotReceivePrompt)
        },
        ProviderBinding {
            capabilities: &[Capability::StructuredTools],
            ..local("wrong-capability", &MustNotReceivePrompt)
        },
        local("backup", &online),
    ];
    let rules = [RoutingPolicy {
        allowed_residencies: &[Residency::Local],
        ..policy(&[
            "offline",
            "wrong-region",
            "wrong-endpoint",
            "wrong-capability",
            "backup",
        ])
    }];
    let runner = AgentRunner {
        policies: &rules,
        providers: &providers[..providers.len() - 1],
    };
    assert_eq!(runner.managed(SCOPE, &REQUEST), Run::ProvidersUnavailable);
    assert_eq!(
        (AgentRunner {
            providers: &providers,
            ..runner
        })
        .managed(SCOPE, &REQUEST),
        Run::Proposed(Proposal::Text("Summarize the review findings".into()))
    );
    assert_eq!(
        (AgentRunner {
            policies: &rules,
            providers: &providers[1..5]
        })
        .managed(SCOPE, &REQUEST),
        Run::NoEligibleProvider
    );
}

#[test]
fn absent_or_ambiguous_scope_cannot_send_a_prompt() {
    let providers = [local("provider", &MustNotReceivePrompt)];
    let runner = AgentRunner {
        policies: &[policy(&["provider"])],
        providers: &providers,
    };
    assert_eq!(
        runner.managed(
            Scope {
                tenant: "other",
                ..SCOPE
            },
            &REQUEST
        ),
        Run::RoutingPolicyUnavailable
    );
    assert_eq!(
        runner.managed(
            Scope {
                project: "other",
                ..SCOPE
            },
            &REQUEST
        ),
        Run::RoutingPolicyUnavailable
    );
    let runner = AgentRunner {
        policies: &[policy(&["provider"]), policy(&["provider"])],
        providers: &providers,
    };
    assert_eq!(
        runner.managed(SCOPE, &REQUEST),
        Run::RoutingPolicyUnavailable
    );
}

#[test]
fn mismatched_proposal_is_ignored_and_fallback_stays_eligible() {
    struct WrongShape;

    impl ModelAdapter for WrongShape {
        fn propose(&self, _request: &Request<'_>) -> Result<Proposal, ProviderError> {
            Ok(Proposal::Tool {
                name: "fixture".into(),
                arguments: Vec::new().into(),
            })
        }
    }

    let online = LocalText { offline: false };
    let providers = [local("wrong-shape", &WrongShape), local("backup", &online)];
    let rules = [policy(&["wrong-shape", "backup"])];
    let runner = AgentRunner {
        policies: &rules,
        providers: &providers[..1],
    };
    assert_eq!(runner.managed(SCOPE, &REQUEST), Run::ProvidersUnavailable);
    assert_eq!(
        (AgentRunner {
            providers: &providers,
            ..runner
        })
        .managed(SCOPE, &REQUEST),
        Run::Proposed(Proposal::Text("Summarize the review findings".into()))
    );
}

#[test]
fn external_host_needs_no_model() {
    assert_eq!(AgentRunner::external_host(), Run::ExternalHost);
}

#[test]
fn hosted_provider_requires_the_configured_endpoint_to_be_approved() {
    let rules = [policy(&["hosted"])];
    for egress in [
        Egress::None,
        Egress::Endpoint("https://unapproved.example.invalid"),
    ] {
        let providers = [ProviderBinding {
            residency: Residency::HostedEu,
            egress,
            ..local("hosted", &MustNotReceivePrompt)
        }];
        let runner = AgentRunner {
            policies: &rules,
            providers: &providers,
        };
        assert_eq!(runner.managed(SCOPE, &REQUEST), Run::NoEligibleProvider);
    }
}

#[test]
fn duplicate_provider_id_is_rejected_before_any_adapter_call() {
    let providers = [
        local("provider", &MustNotReceivePrompt),
        ProviderBinding {
            residency: Residency::HostedEu,
            egress: Egress::Endpoint(ENDPOINT),
            ..local("provider", &MustNotReceivePrompt)
        },
    ];
    let runner = AgentRunner {
        policies: &[policy(&["provider"])],
        providers: &providers,
    };
    assert_eq!(
        runner.managed(SCOPE, &REQUEST),
        Run::RoutingConfigurationInvalid
    );
}

#[test]
fn incomplete_scope_cannot_send_a_prompt_even_with_a_matching_policy() {
    let providers = [local("provider", &MustNotReceivePrompt)];
    for scope in [
        Scope {
            tenant: "",
            ..SCOPE
        },
        Scope {
            project: "",
            ..SCOPE
        },
    ] {
        let rules = [RoutingPolicy {
            scope,
            ..policy(&["provider"])
        }];
        let runner = AgentRunner {
            policies: &rules,
            providers: &providers,
        };
        assert_eq!(
            runner.managed(scope, &REQUEST),
            Run::RoutingPolicyUnavailable
        );
    }
}

#[test]
fn hosted_fallback_requires_exact_endpoint_and_matching_residency() {
    let approved = policy(&["offline", "near-match", "wrong-residency", "backup"]);
    let online = HostedTools { offline: false };
    let offline = HostedTools { offline: true };
    let hosted = ProviderBinding {
        id: "backup",
        residency: Residency::HostedEu,
        egress: Egress::Endpoint(ENDPOINT),
        capabilities: &[Capability::StructuredTools],
        adapter: &online,
    };
    let providers = [
        ProviderBinding {
            id: "offline",
            adapter: &offline,
            ..hosted
        },
        ProviderBinding {
            id: "near-match",
            egress: Egress::Endpoint("https://provider.example.invalid/"),
            adapter: &MustNotReceivePrompt,
            ..hosted
        },
        ProviderBinding {
            id: "wrong-residency",
            residency: Residency::Local,
            adapter: &MustNotReceivePrompt,
            ..hosted
        },
        hosted,
    ];
    let rules = [approved];
    let runner = AgentRunner {
        policies: &rules,
        providers: &providers,
    };
    let request = Request {
        capability: Capability::StructuredTools,
        ..REQUEST
    };
    assert_eq!(
        runner.managed(SCOPE, &request),
        Run::Proposed(Proposal::Tool {
            name: "inspect_diff".into(),
            arguments: args("selection", "pending changes").into(),
        }),
    );
}

#[test]
fn fixture_diagnostics_report_eligible_fallback_attempts_in_order() {
    use writ_agent_runner_stub::{Attempt, AttemptOutcome};

    struct WrongShape;
    impl ModelAdapter for WrongShape {
        fn propose(&self, _: &Request<'_>) -> Result<Proposal, ProviderError> {
            Ok(Proposal::Tool {
                name: "proposal".into(),
                arguments: args("selection", "fixture").into(),
            })
        }
    }

    let providers = [
        local("excluded", &LocalText { offline: false }),
        local("offline", &LocalText { offline: true }),
        local("malformed", &WrongShape),
        local("ready", &LocalText { offline: false }),
        local("unneeded", &LocalText { offline: false }),
    ];
    let runner = AgentRunner {
        policies: &[policy(&["offline", "malformed", "ready", "unneeded"])],
        providers: &providers,
    };
    let mut attempts = Vec::new();
    let run = runner.managed_with_observer(SCOPE, &REQUEST, |attempt| attempts.push(attempt));
    assert!(matches!(run, Run::Proposed(Proposal::Text(_))));
    assert_eq!(
        attempts,
        [
            Attempt {
                provider_id: "offline",
                outcome: AttemptOutcome::Unavailable
            },
            Attempt {
                provider_id: "malformed",
                outcome: AttemptOutcome::InvalidProposal
            },
            Attempt {
                provider_id: "ready",
                outcome: AttemptOutcome::Proposed
            },
        ]
    );
    attempts.clear();
    let wrong_scope = Scope {
        project: "other-project",
        ..SCOPE
    };
    assert_eq!(
        runner.managed_with_observer(wrong_scope, &REQUEST, |attempt| attempts.push(attempt)),
        Run::RoutingPolicyUnavailable
    );
    assert!(attempts.is_empty());
}

#[test]
fn rejects_malformed_structured_payloads_before_fallback() {
    use writ_agent_runner_stub::AttemptOutcome;

    struct Provider(Proposal);
    impl ModelAdapter for Provider {
        fn propose(&self, _: &Request<'_>) -> Result<Proposal, ProviderError> {
            Ok(self.0.clone())
        }
    }

    let mut duplicates = args("selection", "first");
    duplicates.extend(args("selection", "second"));
    let mut extra = args("selection", "pending");
    extra.extend(args("query", "unexpected"));
    for (name, arguments) in [
        ("", args("selection", "fixture")),
        ("unregistered", args("selection", "fixture")),
        ("inspect_diff", Vec::new()),
        ("inspect_diff", args("path", "fixture")),
        ("inspect_diff", duplicates),
        ("inspect_diff", extra),
        ("inspect_diff", args("selection", "   ")),
        ("inspect_diff", args("selection", "\x1b[31m")),
        ("inspect_diff", args("selection", "x".repeat(257))),
        ("inspect_source", args("path", "/absolute.rs")),
        ("inspect_source", args("path", "src/../other.rs")),
        ("suggest_search", args("query", "x".repeat(4097))),
    ] {
        let provider = Provider(Proposal::Tool {
            name: name.into(),
            arguments: arguments.into(),
        });
        let safe = HostedTools { offline: false };
        let binding = |id, adapter| ProviderBinding {
            id,
            residency: Residency::HostedEu,
            egress: Egress::Endpoint(ENDPOINT),
            capabilities: &[Capability::StructuredTools],
            adapter,
        };
        let providers = [binding("bad", &provider), binding("safe", &safe)];
        let runner = AgentRunner {
            policies: &[policy(&["bad", "safe"])],
            providers: &providers,
        };
        let mut outcomes = Vec::new();
        let request = Request {
            capability: Capability::StructuredTools,
            ..REQUEST
        };
        assert!(matches!(
            runner.managed_with_observer(SCOPE, &request, |attempt| outcomes.push(attempt.outcome)),
            Run::Proposed(Proposal::Tool { name, .. }) if name == "inspect_diff"
        ));
        assert_eq!(
            outcomes,
            [AttemptOutcome::InvalidProposal, AttemptOutcome::Proposed]
        );
    }
}
