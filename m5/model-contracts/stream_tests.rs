use super::*;

const LIMITS: Limits = Limits {
    bytes: 4096,
    events: 10,
    input_tokens: 40,
    output_tokens: 30,
};

fn frame(sequence: u32, id: &str, kind: &str, payload: &str) -> String {
    format!(
        r#"{{"contract_version":"2.0","request_id":"request","event_id":"{id}","sequence":{sequence},"kind":"{kind}"{payload}}}"#
    )
}

fn usage(sequence: u32, input: u32, output: u32) -> String {
    frame(
        sequence,
        "meter",
        "usage",
        &format!(r#","usage":{{"input_tokens":{input},"output_tokens":{output}}}"#),
    )
}

fn text(sequence: u32, id: &str, text: &str) -> String {
    frame(
        sequence,
        id,
        "message_delta",
        &format!(r#","text":"{text}""#),
    )
}

fn tool(sequence: u32, id: &str, call: &str) -> String {
    frame(
        sequence,
        id,
        "tool_call_proposal",
        &format!(
            r#","call":{{"call_id":"{call}","name":"inspect_diff","arguments_json":"{{\"selection\":\"pending\"}}"}}"#
        ),
    )
}

fn completed(sequence: u32) -> String {
    frame(sequence, "terminal", "completed", "")
}

fn collect(
    capability: Capability,
    frames: &[String],
    limits: Limits,
) -> Result<Completed, Failure> {
    let mut stream = Stream::new("request", capability, limits);
    for frame in frames {
        stream.push(frame.as_bytes())?;
    }
    stream.finish()
}

#[test]
fn accumulates_text_and_checks_final_usage() {
    let result = collect(
        Capability::Text,
        &[
            text(0, "first", "read "),
            text(1, "second", "result"),
            usage(2, 11, 12),
            completed(3),
        ],
        LIMITS,
    )
    .unwrap();
    assert_eq!(result.proposals, vec![Proposal::Text("read result".into())]);
    assert_eq!(
        result.usage,
        Usage {
            input_tokens: 11,
            output_tokens: 12
        }
    );
}

#[test]
fn accepts_multiple_independently_validated_tool_proposals() {
    let result = collect(
        Capability::StructuredTools,
        &[
            tool(0, "one", "one"),
            tool(1, "two", "two"),
            usage(2, 0, 0),
            completed(3),
        ],
        LIMITS,
    )
    .unwrap();
    assert_eq!(result.proposals.len(), 2);
    assert!(result.proposals[0].conforms_to(Capability::StructuredTools));
}

#[test]
fn rejects_duplicate_event_and_call_ids() {
    for frames in [
        [tool(0, "event", "first"), tool(1, "event", "second")],
        [tool(0, "first", "call"), tool(1, "second", "call")],
    ] {
        assert_eq!(
            collect(Capability::StructuredTools, &frames, LIMITS),
            Err(Failure::Duplicate)
        );
    }
}

#[test]
fn refuses_wrong_request_and_sequence() {
    for frame in [
        text(0, "one", "message").replace("request\"", "wrong\""),
        text(1, "one", "message"),
    ] {
        assert_eq!(
            collect(Capability::Text, &[frame], LIMITS),
            Err(Failure::Correlation)
        );
    }
}

#[test]
fn fails_closed_on_incomplete_trailing_and_cancelled_streams() {
    let frames = [text(0, "one", "message"), usage(1, 0, 1), completed(2)];
    for count in 0..frames.len() {
        assert_eq!(
            collect(Capability::Text, &frames[..count], LIMITS),
            Err(Failure::Incomplete)
        );
    }
    let mut stream = Stream::new("request", Capability::Text, LIMITS);
    for frame in &frames {
        stream.push(frame.as_bytes()).unwrap();
    }
    assert_eq!(
        stream.push(completed(3).as_bytes()),
        Err(Failure::AfterTerminal)
    );
    assert_eq!(stream.finish(), Err(Failure::AfterTerminal));

    let mut stream = Stream::new("request", Capability::Text, LIMITS);
    stream.push(frames[0].as_bytes()).unwrap();
    stream.cancel();
    assert_eq!(stream.push(frames[1].as_bytes()), Err(Failure::Cancelled));
    assert_eq!(stream.finish(), Err(Failure::Cancelled));
}

#[test]
fn cumulative_limits_refuse_before_more_output() {
    let frames = [text(0, "one", "message"), usage(1, 40, 30), completed(2)];
    let bytes = frames.iter().map(String::len).sum();
    let exact = Limits {
        events: 3,
        bytes,
        ..LIMITS
    };
    assert!(collect(Capability::Text, &frames, exact).is_ok());
    for limits in [
        Limits { events: 2, ..exact },
        Limits {
            bytes: bytes - 1,
            ..exact
        },
        Limits {
            input_tokens: 39,
            ..exact
        },
        Limits {
            output_tokens: 29,
            ..exact
        },
    ] {
        assert_eq!(
            collect(Capability::Text, &frames, limits),
            Err(Failure::Budget)
        );
    }
    assert_eq!(
        collect(
            Capability::Text,
            &[" ".repeat(MAX_EVENT_BYTES + 1)],
            Limits {
                bytes: MAX_EVENT_BYTES + 1,
                ..LIMITS
            }
        ),
        Err(Failure::Budget)
    );
}

#[test]
fn rejects_invalid_metadata_and_regressing_usage() {
    for frame in [
        text(0, "one", "message").replace(r#""text""#, r#""extra":24,"text""#),
        text(0, "one", "message").replace(r#""text""#, r#""text":null,"text""#),
        frame(0, "one", "completed", r#","finish_reason":false"#),
        frame(0, "one", "provider_error", r#","retryable":"true""#),
        frame(
            0,
            "one",
            "usage",
            r#","usage":{"input_tokens":1,"output_tokens":0,"estimated_cost_usd":1}"#,
        ),
    ] {
        assert_eq!(
            collect(Capability::Text, &[frame], LIMITS),
            Err(Failure::Malformed)
        );
    }
    let later_usage = usage(1, 1, 0).replace("meter", "second-meter");
    assert_eq!(
        collect(Capability::Text, &[usage(0, 2, 0), later_usage], LIMITS),
        Err(Failure::Malformed)
    );
    assert_eq!(
        collect(
            Capability::Text,
            &[usage(0, 2, 0), text(1, "one", "message"), completed(2)],
            LIMITS
        ),
        Err(Failure::Incomplete)
    );
}

#[test]
fn provider_error_discards_partial_proposals() {
    let mut stream = Stream::new("request", Capability::Text, LIMITS);
    stream.push(text(0, "one", "partial").as_bytes()).unwrap();
    let error = frame(
        1,
        "err",
        "provider_error",
        r#","error_code":"provider_unavailable","retryable":true"#,
    );
    assert_eq!(stream.push(error.as_bytes()), Err(Failure::ProviderError));
    assert_eq!(stream.finish(), Err(Failure::ProviderError));
}

#[test]
fn only_normalized_success_releases_proposals() {
    for (reason, expected) in [
        ("success", Ok(())),
        ("length", Err(Failure::ProviderError)),
        ("content_filter", Err(Failure::ProviderError)),
        ("unknown", Err(Failure::ProviderError)),
    ] {
        let terminal = frame(
            2,
            "terminal",
            "completed",
            &format!(r#","finish_reason":"{reason}""#),
        );
        let result = collect(
            Capability::StructuredTools,
            &[tool(0, "tool", "call"), usage(1, 1, 1), terminal],
            LIMITS,
        );
        assert_eq!(result.map(|_| ()), expected);
    }
}

#[test]
fn ndjson_checks_partial_reads_and_requires_clean_transport_eof() {
    use std::io::BufReader;

    let events = [text(0, "one", "message"), usage(1, 0, 1), completed(2)];
    let body = events.join("\n") + "\n";
    let collect = |bytes: &[u8]| {
        Stream::new("request", Capability::Text, LIMITS)
            .consume_ndjson(BufReader::with_capacity(1, bytes), || false)
    };
    assert_eq!(
        collect(body.as_bytes()).unwrap().proposals,
        vec![Proposal::Text("message".into())]
    );
    assert_eq!(
        collect(body.trim_end().as_bytes()),
        Err(Failure::Incomplete)
    );
    assert_eq!(
        collect((body + "\n").as_bytes()),
        Err(Failure::AfterTerminal)
    );
    assert_eq!(collect(&vec![b'x'; LIMITS.bytes + 1]), Err(Failure::Budget));
}

#[test]
fn ndjson_cancellation_and_transport_error_keep_completed_output_private() {
    use std::io::{self, Read};

    struct FailedTail<'a>(&'a [u8]);

    impl Read for FailedTail<'_> {
        fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
            if self.0.is_empty() {
                return Err(io::ErrorKind::BrokenPipe.into());
            }
            self.0.read(buf)
        }
    }
    let body = [text(0, "one", "message"), usage(1, 0, 1), completed(2)].join("\n") + "\n";
    assert_eq!(
        Stream::new("request", Capability::Text, LIMITS)
            .consume_ndjson(io::BufReader::new(FailedTail(body.as_bytes())), || false,),
        Err(Failure::Transport)
    );
    let mut polls = 0;
    assert_eq!(
        Stream::new("request", Capability::Text, LIMITS).consume_ndjson(body.as_bytes(), || {
            polls += 1;
            polls == 8
        }),
        Err(Failure::Cancelled)
    );
}

#[test]
fn cancelled_metered_attempt_stays_cancelled_when_measurement_is_unavailable() {
    let allowance = Usage {
        input_tokens: LIMITS.input_tokens + 1,
        output_tokens: LIMITS.output_tokens + 1,
    };
    let mut budget = TokenBudget::new("request", allowance);
    let mut polls = 0;
    let mut measurement_requested = false;
    assert_eq!(
        Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
            &mut budget,
            "primary",
            |_, _| Ok(&b""[..]),
            || {
                polls += 1;
                polls == 2
            },
            |_| {
                measurement_requested = true;
                None
            },
        ),
        Err(MeteredFailure::Stream(Failure::Cancelled))
    );
    assert!(measurement_requested);
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 1,
            output_tokens: 1,
        }
    );
}

#[test]
fn metered_completion_releases_only_agreed_usage() {
    let report = [text(0, "one", "result"), usage(1, 11, 12), completed(2)].join("\n") + "\n";
    let mut budget = TokenBudget::new(
        "request",
        Usage {
            input_tokens: 60,
            output_tokens: 60,
        },
    );
    let measured = Usage {
        input_tokens: 11,
        output_tokens: 12,
    };
    let opened = std::cell::Cell::new(None);
    let response = Stream::new("request", Capability::Text, LIMITS)
        .consume_metered_ndjson(
            &mut budget,
            "primary",
            |attempt, reserved| {
                opened.set(Some(attempt));
                assert_eq!(reserved.input_tokens, LIMITS.input_tokens);
                assert_eq!(reserved.output_tokens, LIMITS.output_tokens);
                Ok(report.as_bytes())
            },
            || false,
            |attempt| {
                assert_eq!(opened.get(), Some(attempt));
                assert_eq!(
                    attempt,
                    TransportAttempt {
                        request_id: "request",
                        provider_id: "primary",
                        sequence: 1
                    }
                );
                Some(MeterReading {
                    attempt,
                    usage: measured,
                })
            },
        )
        .unwrap();
    assert_eq!(response.usage, measured);
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 49,
            output_tokens: 48
        }
    );

    let mismatch = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "primary",
        |_, _| Ok(report.as_bytes()),
        || false,
        |attempt| {
            Some(MeterReading {
                attempt,
                usage: Usage {
                    input_tokens: 12,
                    output_tokens: 12,
                },
            })
        },
    );
    assert_eq!(mismatch, Err(MeteredFailure::ReportMismatch));
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 37,
            output_tokens: 36
        }
    );

    let refused = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "primary",
        |_, _| -> io::Result<&[u8]> { panic!("opened without allowance") },
        || false,
        |_| panic!("metered without an attempt"),
    );
    assert_eq!(refused, Err(MeteredFailure::InsufficientAllowance));
}

#[test]
fn failed_attempt_settles_or_consumes_reservation() {
    let mut budget = TokenBudget::new(
        "request",
        Usage {
            input_tokens: 100,
            output_tokens: 100,
        },
    );
    let broken = |_, _| -> io::Result<&'static [u8]> { Err(io::ErrorKind::ConnectionReset.into()) };
    let refused = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "primary",
        broken,
        || false,
        |_| None,
    );
    assert_eq!(refused, Err(MeteredFailure::MeasurementUnavailable));
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 60,
            output_tokens: 70
        }
    );

    let refused = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "fallback",
        broken,
        || false,
        |attempt| {
            assert_eq!(attempt.provider_id, "fallback");
            assert_eq!(attempt.sequence, 2);
            Some(MeterReading {
                attempt,
                usage: Usage {
                    input_tokens: 8,
                    output_tokens: 2,
                },
            })
        },
    );
    assert_eq!(refused, Err(MeteredFailure::Stream(Failure::Transport)));
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 52,
            output_tokens: 68
        }
    );

    let refused = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "primary",
        broken,
        || false,
        |attempt| {
            Some(MeterReading {
                attempt,
                usage: Usage {
                    input_tokens: 41,
                    output_tokens: 0,
                },
            })
        },
    );
    assert_eq!(refused, Err(MeteredFailure::MeasurementExceedsReservation));
    assert_eq!(budget.remaining(), Usage::default());
    let refused = Stream::new(
        "request",
        Capability::Text,
        Limits {
            input_tokens: 0,
            output_tokens: 0,
            ..LIMITS
        },
    )
    .consume_metered_ndjson(&mut budget, "fallback", broken, || false, |_| None);
    assert_eq!(refused, Err(MeteredFailure::InsufficientAllowance));
}

#[test]
fn metered_open_refuses_a_previously_failed_stream_without_reservation() {
    let allowance = Usage {
        input_tokens: 60,
        output_tokens: 60,
    };
    let mut budget = TokenBudget::new("request", allowance);
    let mut cancelled = Stream::new("request", Capability::Text, LIMITS);
    cancelled.cancel();
    let mut malformed = Stream::new("request", Capability::Text, LIMITS);
    assert_eq!(malformed.push(b"{"), Err(Failure::Malformed));
    for (stream, failure) in [
        (cancelled, Failure::Cancelled),
        (malformed, Failure::Malformed),
    ] {
        assert_eq!(
            stream.consume_metered_ndjson(
                &mut budget,
                "primary",
                |_, _| -> io::Result<&[u8]> { panic!("opened a failed stream") },
                || false,
                |_| panic!("metered without an attempt"),
            ),
            Err(MeteredFailure::Stream(failure))
        );
        assert_eq!(budget.remaining(), allowance);
    }
}

#[test]
fn metered_open_refuses_frames_from_outside_the_attempt() {
    let allowance = Usage {
        input_tokens: 60,
        output_tokens: 60,
    };
    let mut budget = TokenBudget::new("request", allowance);
    let mut stream = Stream::new("request", Capability::Text, LIMITS);
    stream
        .push(text(0, "prefill", "earlier frame").as_bytes())
        .unwrap();
    assert_eq!(
        stream.consume_metered_ndjson(
            &mut budget,
            "primary",
            |_, _| -> io::Result<&[u8]> { panic!("opened a started stream") },
            || false,
            |_| panic!("metered without an attempt"),
        ),
        Err(MeteredFailure::StreamAlreadyStarted)
    );
    assert_eq!(budget.remaining(), allowance);
}

#[test]
fn metered_fallback_refuses_a_replayed_reading_and_consumes_its_reservation() {
    let report = [text(0, "one", "result"), usage(1, 0, 0), completed(2)].join("\n") + "\n";
    let allowance = Usage {
        input_tokens: 60,
        output_tokens: 60,
    };
    let mut budget = TokenBudget::new("request", allowance);
    let primary = std::cell::Cell::new(None);
    Stream::new("request", Capability::Text, LIMITS)
        .consume_metered_ndjson(
            &mut budget,
            "primary",
            |_, _| Ok(report.as_bytes()),
            || false,
            |attempt| {
                primary.set(Some(attempt));
                Some(MeterReading {
                    attempt,
                    usage: Usage::default(),
                })
            },
        )
        .unwrap();
    assert_eq!(budget.remaining(), allowance);

    let reading = MeterReading {
        attempt: primary.get().unwrap(),
        usage: Usage::default(),
    };
    let result = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "fallback",
        |attempt, _| {
            assert_eq!(attempt.sequence, 2);
            Ok(report.as_bytes())
        },
        || false,
        |_| Some(reading),
    );
    assert_eq!(result, Err(MeteredFailure::MeasurementMismatch));
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 20,
            output_tokens: 30
        }
    );
}

#[test]
fn metered_open_refuses_a_budget_bound_to_another_request() {
    let allowance = Usage {
        input_tokens: 60,
        output_tokens: 60,
    };
    let mut budget = TokenBudget::new("different-request", allowance);
    let result = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "primary",
        |_, _| -> io::Result<&[u8]> { panic!("opened with another request's allowance") },
        || false,
        |_| panic!("metered without an attempt"),
    );
    assert_eq!(result, Err(MeteredFailure::InvalidAttempt));
    assert_eq!(budget.remaining(), allowance);
}

#[test]
fn managed_stream_routes_only_eligible_providers_and_shares_fallback_budget() {
    use writ_model_contract::{ProviderBinding, Residency, RoutingPolicy, Task};
    use writ_model_stub_b::HostedTools;

    const ENDPOINT: &str = "https://reviewed.example.invalid";
    let scope = Scope {
        tenant: "tenant",
        project: "project",
    };
    let policies = [RoutingPolicy {
        scope,
        allowed_providers: &["unapproved", "primary", "fallback"],
        allowed_residencies: &[Residency::HostedEu],
        approved_endpoints: &[ENDPOINT],
    }];
    let adapter = HostedTools { offline: true };
    let bindings = [
        ("unapproved", "https://unapproved.example.invalid"),
        ("primary", ENDPOINT),
        ("fallback", ENDPOINT),
    ]
    .map(|(id, endpoint)| ProviderBinding {
        id,
        residency: Residency::HostedEu,
        egress: Egress::Endpoint(endpoint),
        capabilities: &[Capability::Text],
        adapter: &adapter,
    });
    let runner = AgentRunner {
        policies: &policies,
        providers: &bindings,
    };
    let input = |scope| ManagedRequest {
        scope,
        request: Request {
            task: Task::Review,
            prompt: "review input",
            capability: Capability::Text,
        },
        limits: LIMITS,
    };
    let report = [text(0, "one", "result"), usage(1, 11, 12), completed(2)].join("\n") + "\n";
    let allowance = Usage {
        input_tokens: 45,
        output_tokens: 35,
    };
    let mut budget = TokenBudget::new("request", allowance);
    assert_eq!(
        consume_managed_ndjson(
            &runner,
            input(Scope {
                project: "other",
                ..scope
            }),
            &mut budget,
            |_, _, _, _| -> io::Result<&[u8]> { panic!("unbound scope opened a transport") },
            || false,
            |_| panic!("unbound scope reached the meter"),
        ),
        Err(ManagedFailure::Routing(RoutingFailure::PolicyUnavailable))
    );
    assert_eq!(budget.remaining(), allowance);

    let mut opened = Vec::new();
    let output = consume_managed_ndjson(
        &runner,
        input(scope),
        &mut budget,
        |attempt, endpoint, reserved, request| {
            opened.push((attempt.provider_id, attempt.sequence));
            assert_eq!(endpoint, Egress::Endpoint(ENDPOINT));
            assert_eq!(request.prompt, "review input");
            assert_eq!(reserved.input_tokens, LIMITS.input_tokens);
            match attempt.provider_id {
                "primary" => Err(io::ErrorKind::ConnectionReset.into()),
                "fallback" => Ok(report.as_bytes()),
                other => panic!("unexpected provider: {other}"),
            }
        },
        || false,
        |attempt| {
            let usage = match attempt.sequence {
                1 => Usage {
                    input_tokens: 5,
                    output_tokens: 3,
                },
                2 => Usage {
                    input_tokens: 11,
                    output_tokens: 12,
                },
                other => panic!("unexpected meter sequence: {other}"),
            };
            Some(MeterReading { attempt, usage })
        },
    )
    .unwrap();
    assert_eq!(opened, [("primary", 1), ("fallback", 2)]);
    assert_eq!(output.proposals, [Proposal::Text("result".into())]);
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 29,
            output_tokens: 20
        }
    );

    let opened = std::cell::Cell::new(0);
    let mut budget = TokenBudget::new("request", allowance);
    assert_eq!(
        consume_managed_ndjson(
            &runner,
            input(scope),
            &mut budget,
            |_, _, _, _| {
                opened.set(opened.get() + 1);
                Ok(report.as_bytes())
            },
            || false,
            |_| None,
        ),
        Err(ManagedFailure::Attempts(
            MeteredFailure::InsufficientAllowance
        ))
    );
    assert_eq!(opened.get(), 1);
    assert_eq!(
        budget.remaining(),
        Usage {
            input_tokens: 5,
            output_tokens: 5
        }
    );
}

#[test]
fn journal_refusal_precedes_transport_in_the_kernel_boundary() {
    struct RefusingJournal;

    impl ReservationJournal for RefusingJournal {
        fn reserve(&mut self, _: TransportAttempt<'_>, _: Usage) -> io::Result<()> {
            Err(io::ErrorKind::PermissionDenied.into())
        }

        fn record_final(&mut self, _: TransportAttempt<'_>, _: Usage) -> io::Result<()> {
            panic!("no reserved attempt to settle");
        }
    }

    let allowance = Usage {
        input_tokens: LIMITS.input_tokens,
        output_tokens: LIMITS.output_tokens,
    };
    assert!(!TokenBudget::new("request", allowance).has_reservation_journal());
    let mut budget = TokenBudget::with_journal("request", allowance, RefusingJournal);
    assert_eq!(budget.meter_namespace(), None);
    assert!(budget.has_reservation_journal());
    let result = Stream::new("request", Capability::Text, LIMITS).consume_metered_ndjson(
        &mut budget,
        "provider",
        |_, _| -> io::Result<io::Cursor<Vec<u8>>> { panic!("reservation was refused") },
        || false,
        |_| panic!("no attempt to measure"),
    );
    assert_eq!(result, Err(MeteredFailure::AccountingUnavailable));
}
