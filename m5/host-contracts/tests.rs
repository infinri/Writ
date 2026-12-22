use super::*;
use writ_kernel::json::{obj, s};

const ROOT: &str = "/fixture/tree";
const SNAPSHOT: &str = "snap-cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc";
const MANIFEST: &str = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa";
const CONTENT: &str = "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";

fn encode(value: &Value) -> String {
    json::canonical(value).unwrap()
}

fn claude_request(path: &str) -> Value {
    obj([
        ("name", s("writ_fs_create")),
        (
            "arguments",
            obj([
                ("file_path", s(&format!("{ROOT}/{path}"))),
                ("source_path", s("source.txt")),
                ("snapshot_id", s(SNAPSHOT)),
                ("manifest_digest", s(MANIFEST)),
                ("content_digest", s(CONTENT)),
            ]),
        ),
    ])
}

fn cli_request(path: &str) -> Value {
    obj([
        ("command", s("create-file")),
        ("target", s(path)),
        ("source", s("source.txt")),
        ("snapshot", s(SNAPSHOT)),
        ("manifest", s(MANIFEST)),
        ("content", s(CONTENT)),
    ])
}

#[test]
fn both_advisory_paths_project_paired_fixture_inputs() {
    let file = json::parse(include_bytes!("portability.json")).unwrap();
    let Value::Arr(cases) = file else {
        panic!("fixture must be an array")
    };
    let mut count = 0;
    for case in cases.iter().map(|case| case.as_obj().unwrap()) {
        let Some(expected) = case.get("expected_observation").and_then(Value::as_obj) else {
            continue;
        };
        let hook = encode(&case["hook_input"]);
        let cli = encode(&case["cli_input"]);
        let phase = match text(expected, "event").unwrap() {
            "before_tool" => Phase::BeforeTool,
            "permission_prompt" => Phase::PermissionPrompt,
            event => panic!("unsupported fixture event {event}"),
        };
        let expected = WriteObservation {
            phase,
            relative_path: text(expected, "relative_path").unwrap().to_owned(),
        };
        assert_eq!(
            claude_observation(hook.as_bytes(), ROOT),
            Ok(expected.clone())
        );
        assert_eq!(cli_observation(cli.as_bytes()), Ok(expected));
        assert_eq!(
            claude_protected_write(hook.as_bytes(), ROOT),
            Err(InputError::Malformed)
        );
        assert_eq!(
            cli_protected_write(cli.as_bytes()),
            Err(InputError::Malformed)
        );
        count += 1;
    }
    assert_eq!(count, 4);
}

#[test]
fn create_proposals_are_equivalent_and_preserve_exact_path_bytes() {
    for path in [
        "docs/résumé.txt",
        "docs/re\u{301}sume\u{301}.txt",
        "link/result.txt",
    ] {
        let hook = encode(&claude_request(path));
        let cli = encode(&cli_request(path));
        let expected = CreateProposal {
            relative_path: path.to_string(),
            source_path: "source.txt".to_string(),
            snapshot_id: SNAPSHOT.to_string(),
            manifest_digest: MANIFEST.to_string(),
            content_digest: CONTENT.to_string(),
        };
        assert_eq!(
            claude_protected_write(hook.as_bytes(), ROOT),
            Ok(expected.clone())
        );
        assert_eq!(cli_protected_write(cli.as_bytes()), Ok(expected));
    }
}

#[test]
fn strict_parsing_refuses_ambiguous_json_on_both_modes() {
    for invalid in [
        br#"{"x": {"path": "one", "\u0070ath": "two"}}"#.as_slice(),
        br#"{"x": "\ud800"}"#.as_slice(),
        br#"{"x": 1e0}"#.as_slice(),
        br#"{}{}"#.as_slice(),
        b"{\"x\":\"\xff\"}".as_slice(),
    ] {
        assert_eq!(
            claude_observation(invalid, ROOT),
            Err(InputError::Malformed)
        );
        assert_eq!(cli_observation(invalid), Err(InputError::Malformed));
        assert_eq!(
            claude_protected_write(invalid, ROOT),
            Err(InputError::Malformed)
        );
        assert_eq!(cli_protected_write(invalid), Err(InputError::Malformed));
    }
}

#[test]
fn byte_limit_is_enforced_before_parsing() {
    let wire = "é".repeat(MAX_CONTROL_BYTES as usize / 2 + 1);
    assert_eq!(
        claude_observation(wire.as_bytes(), ROOT),
        Err(InputError::Oversized)
    );
    assert_eq!(cli_observation(wire.as_bytes()), Err(InputError::Oversized));
    for (request, action) in [
        (
            encode(&claude_request("report.txt")),
            (|bytes: &[u8]| claude_protected_write(bytes, ROOT))
                as fn(&[u8]) -> Result<CreateProposal, InputError>,
        ),
        (encode(&cli_request("report.txt")), cli_protected_write),
    ] {
        let mut boundary = request.into_bytes();
        boundary.resize(MAX_CONTROL_BYTES as usize, b' ');
        assert!(action(&boundary).is_ok());
        boundary.push(b' ');
        assert_eq!(action(&boundary), Err(InputError::Oversized));
    }
}

#[test]
fn protected_intake_refuses_paths_outside_the_lexical_contract() {
    for path in [
        "",
        "/absolute",
        "../escape",
        "nested/./file",
        "nested//file",
        "end/",
        "x\\y",
        "x\0y",
        "x\u{85}y",
    ] {
        let hook = encode(&claude_request(path));
        let cli = encode(&cli_request(path));
        assert_eq!(
            claude_protected_write(hook.as_bytes(), ROOT),
            Err(InputError::Malformed)
        );
        assert_eq!(
            cli_protected_write(cli.as_bytes()),
            Err(InputError::Malformed)
        );
    }
    let hook = encode(&claude_request("report.txt")).replace(ROOT, "/fixture/tree-other");
    assert_eq!(
        claude_protected_write(hook.as_bytes(), ROOT),
        Err(InputError::Malformed)
    );
}

#[test]
fn unknown_protected_operations_are_refused_and_cannot_become_promotions() {
    let hook =
        encode(&claude_request("report.txt")).replace("writ_fs_create", "workflow.transition");
    let cli = encode(&cli_request("report.txt")).replace("create-file", "workflow.transition");
    assert_eq!(
        claude_protected_write(hook.as_bytes(), ROOT),
        Err(InputError::UnknownOperation)
    );
    assert_eq!(
        cli_protected_write(cli.as_bytes()),
        Err(InputError::UnknownOperation)
    );
}

#[test]
fn protected_intake_rejects_choice_of_authority_or_untrusted_file_content() {
    let hook = encode(&claude_request("report.txt"));
    let cli = encode(&cli_request("report.txt"));
    for claims in [
        r#""grant": "grant-1""#,
        r#""session_id": "claimed-session""#,
        r#""approval": true"#,
        r#""tenant_id": "another-tenant""#,
        r#""content_bytes": "untrusted file body""#,
        r#""mode": "replace_if""#,
    ] {
        let hook = hook.replacen("\"arguments\":{", &format!("\"arguments\":{{{claims},"), 1);
        let cli = format!("{{{claims},{}", &cli[1..]);
        assert_eq!(
            claude_protected_write(hook.as_bytes(), ROOT),
            Err(InputError::Malformed)
        );
        assert_eq!(
            cli_protected_write(cli.as_bytes()),
            Err(InputError::Malformed)
        );
    }
    let invalid_digest = "sha256:1";
    let hook = hook.replace(CONTENT, invalid_digest);
    let cli = cli.replace(CONTENT, invalid_digest);
    assert_eq!(
        claude_protected_write(hook.as_bytes(), ROOT),
        Err(InputError::Malformed)
    );
    assert_eq!(
        cli_protected_write(cli.as_bytes()),
        Err(InputError::Malformed)
    );
}

#[test]
fn embedded_advisory_claims_do_not_change_projection() {
    let hook = br#"{
        "hook_event_name":"PermissionRequest", "tool_name":"Write",
        "tool_input":{"file_path":"/fixture/tree/report.txt", "content":"discarded",
                      "grant":"g1", "action":{"kind":"workflow.transition"}},
        "session_id":"agent-claims-id", "approval":true
    }"#;
    let cli = br#"{
        "phase":"prompt", "operation":"file-write", "target":"report.txt",
        "diagnostics":{"grant":"g1", "action":{"kind":"workflow.transition"}},
        "approval":true, "session":"agent-claims-id"
    }"#;
    let expected = WriteObservation {
        phase: Phase::PermissionPrompt,
        relative_path: "report.txt".to_string(),
    };
    assert_eq!(claude_observation(hook, ROOT), Ok(expected.clone()));
    assert_eq!(cli_observation(cli), Ok(expected));
}

#[test]
fn storage_id_and_source_syntax_are_distinct_from_target_syntax() {
    let hook = encode(&claude_request("résumé.txt"));
    let cli = encode(&cli_request("résumé.txt"));
    assert!(claude_protected_write(hook.as_bytes(), ROOT).is_ok());
    assert!(cli_protected_write(cli.as_bytes()).is_ok());
    for invalid_id in ["snap-1", "snap-cccc", CONTENT] {
        let hook = hook.replace(SNAPSHOT, invalid_id);
        let cli = cli.replace(SNAPSHOT, invalid_id);
        assert_eq!(
            claude_protected_write(hook.as_bytes(), ROOT),
            Err(InputError::Malformed)
        );
        assert_eq!(
            cli_protected_write(cli.as_bytes()),
            Err(InputError::Malformed)
        );
    }
    let deepest = ["a"; 64].join("/");
    let component = "a".repeat(255);
    let longest = format!(
        "{}/{}/a",
        &component[..254],
        [component.as_str(); 15].join("/")
    );
    assert_eq!(longest.len(), 4096);
    for (source, accepted) in [
        ("réport.txt".into(), false),
        ("source//doc".into(), false),
        ("../doc".into(), false),
        ("source\\doc".into(), false),
        (deepest.clone(), true),
        (format!("{deepest}/a"), false),
        (longest.clone(), true),
        (format!("{longest}a"), false),
    ] {
        let encoded_source = encode(&s(&source));
        let hook = hook.replace("\"source.txt\"", &encoded_source);
        let cli = cli.replace("\"source.txt\"", &encoded_source);
        let mut args = create_argv("résumé.txt");
        args[4] = std::ffi::OsStr::new(&source);
        let proposal = claude_protected_write(hook.as_bytes(), ROOT);
        assert_eq!(proposal, cli_protected_write(cli.as_bytes()));
        let command = cli_create_command(&args);
        assert_eq!(
            proposal.as_ref(),
            command.as_ref().map(CreateCommand::proposal)
        );
        if accepted {
            let proposal = proposal.unwrap();
            assert_eq!(proposal.source_path, source);
            assert!(proposal.request("idempotency-key").frame().is_some());
        } else {
            assert_eq!(proposal, Err(InputError::Malformed));
        }
    }
}

#[test]
fn target_depth_length_and_component_bounds_agree() {
    let multibyte_component = format!("{}a", "é".repeat(127));
    let deepest_target = ["a"; 64].join("/");
    let longest_target = format!(
        "{}/{}/a",
        [multibyte_component.as_str(); 15].join("/"),
        "é".repeat(127)
    );
    assert_eq!(multibyte_component.len(), 255);
    assert_eq!(deepest_target.split('/').count(), 64);
    assert_eq!(longest_target.len(), 4096);

    for (boundary, accepted) in [
        (multibyte_component.clone(), true),
        (format!("{multibyte_component}a"), false),
        (deepest_target.clone(), true),
        (format!("{deepest_target}/a"), false),
        (longest_target.clone(), true),
        (format!("{longest_target}a"), false),
    ] {
        let hook = encode(&claude_request(&boundary));
        let cli = encode(&cli_request(&boundary));
        let hook_result = claude_protected_write(hook.as_bytes(), ROOT);
        let cli_result = cli_protected_write(cli.as_bytes());
        assert_eq!(hook_result, cli_result);
        if accepted {
            assert_eq!(hook_result.unwrap().relative_path, boundary);
        } else {
            assert_eq!(hook_result, Err(InputError::Malformed));
        }
    }
    let hook = encode(&claude_request("report.txt"));
    for root in [
        "",
        "/",
        "fixture/tree",
        "/fixture/tree/",
        "/fixture/../tree",
    ] {
        assert_eq!(
            claude_protected_write(hook.as_bytes(), root),
            Err(InputError::Malformed)
        );
    }
}

#[path = "kernel_boundary.rs"]
mod kernel_boundary;

#[path = "kernel_cases.rs"]
mod kernel_cases;

fn create_argv(target: &str) -> [&std::ffi::OsStr; 13] {
    [
        "create-file",
        "--target",
        target,
        "--source",
        "source.txt",
        "--snapshot",
        SNAPSHOT,
        "--manifest",
        MANIFEST,
        "--content",
        CONTENT,
        "--idempotency-key",
        "local-request-1",
    ]
    .map(std::ffi::OsStr::new)
}

#[test]
fn command_line_has_the_same_proposal_as_both_structured_adapters() {
    for target in ["docs/re\u{301}sume\u{301}.txt", "docs/space in name.txt"] {
        let args = create_argv(target);
        let actual = cli_create_command(&args).unwrap();
        let generic = encode(&cli_request(target));
        let claude = encode(&claude_request(target));
        assert_eq!(
            &cli_protected_write(generic.as_bytes()).unwrap(),
            actual.proposal()
        );
        assert_eq!(
            &claude_protected_write(claude.as_bytes(), ROOT).unwrap(),
            actual.proposal()
        );

        let command = actual.request();
        let hook = claude_protected_write(claude.as_bytes(), ROOT).unwrap();
        assert_eq!(hook.request("local-request-1"), command);
        let wire = command.frame().unwrap();
        let writ_rpc::frame::Frame::Control(decoded) = writ_rpc::frame::read_frame(
            &mut wire.as_slice(),
            &writ_rpc::frame::FrameLimits::host(),
        )
        .unwrap() else {
            panic!("expected control frame");
        };
        assert_eq!(
            decoded,
            obj([
                ("op", s("effect.request")),
                ("action", s("fs.write")),
                ("mode", s("create_only")),
                ("relative_path", s(target)),
                ("source_path", s("source.txt")),
                ("snapshot_id", s(SNAPSHOT)),
                ("manifest_digest", s(MANIFEST)),
                ("content_digest", s(CONTENT)),
                ("idempotency_key", s("local-request-1")),
            ])
        );
        assert_eq!(
            writ_rpc::effect::CreateWrite::decode(&decoded),
            Some(command)
        );
        let fields = decoded.as_obj().unwrap();
        for (key, value) in [
            ("op", s("snapshot.ingest.begin")),
            ("action", s("runner.evaluate")),
            ("mode", s("replace")),
            ("source_path", s("../source.txt")),
            ("idempotency_key", s("key with spaces")),
            ("content_digest", writ_kernel::json::Value::Int(3)),
            ("principal_id", s("untrusted-principal")),
        ] {
            let mut malformed = fields.clone();
            malformed.insert(key.into(), value);
            assert_eq!(
                writ_rpc::effect::CreateWrite::decode(&writ_kernel::json::Value::Obj(malformed)),
                None,
                "{key}",
            );
        }
        let mut reordered = args;
        reordered[1..].rotate_left(2);
        assert_eq!(cli_create_command(&reordered).unwrap(), actual);
    }
}

#[test]
fn command_line_rejects_incomplete_unknown_and_duplicate_forms() {
    use std::ffi::OsStr;

    let args = create_argv("docs/output.txt");
    assert_eq!(cli_create_command(&[]), Err(InputError::Malformed));
    assert_eq!(cli_create_command(&args[..12]), Err(InputError::Malformed));
    let mut unknown = args;
    unknown[0] = OsStr::new("replace-file");
    assert_eq!(
        cli_create_command(&unknown),
        Err(InputError::UnknownOperation)
    );

    let mut duplicate = args;
    duplicate[3] = duplicate[1];
    assert_eq!(cli_create_command(&duplicate), Err(InputError::Malformed));
    let mut unknown_flag = args;
    unknown_flag[3] = OsStr::new("--other-flag");
    assert_eq!(
        cli_create_command(&unknown_flag),
        Err(InputError::Malformed)
    );

    let mut invalid_key = args;
    for key in ["", "contains space", "non-ascii-ü", &"x".repeat(201)] {
        invalid_key[12] = OsStr::new(key);
        assert_eq!(cli_create_command(&invalid_key), Err(InputError::Malformed));
    }

    let large = "x".repeat(MAX_CONTROL_BYTES as usize);
    assert_eq!(
        cli_create_command(&create_argv(&large)),
        Err(InputError::Oversized)
    );
}

#[cfg(unix)]
#[test]
fn command_line_rejects_non_utf8_without_path_substitution() {
    use std::ffi::OsStr;
    use std::os::unix::ffi::OsStrExt;

    let mut args = create_argv("docs/output.txt");
    args[2] = OsStr::from_bytes(b"docs/\xff");
    assert_eq!(cli_create_command(&args), Err(InputError::Malformed));
}

#[test]
fn hook_reader_caps_bytes_before_projecting_advisory_observations() {
    let mut wire = br#"{"hook_event_name":"PreToolUse","tool_name":"Write","tool_input":{"file_path":"/fixture/tree/report.txt","content":"discard"},"session_id":"host-asserted"}"#.to_vec();
    wire.resize(MAX_CONTROL_BYTES as usize, b' ');
    assert_eq!(
        read_claude_hook(wire.as_slice(), ROOT),
        Ok(WriteObservation {
            phase: Phase::BeforeTool,
            relative_path: "report.txt".into(),
        })
    );
    wire.extend_from_slice(b"  ");
    let mut input = wire.as_slice();
    assert_eq!(
        read_claude_hook(&mut input, ROOT),
        Err(HookReadError::Input(InputError::Oversized))
    );
    assert_eq!(input, b" ");
}
