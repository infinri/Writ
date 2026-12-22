//! Advisory Claude Code hook and registration generator.

#![forbid(unsafe_code)]

use std::ffi::{OsStr, OsString};
use std::io::{self, Write};

use writ_host_adapter::{read_claude_hook, valid_claude_root, Phase};
use writ_kernel::json;

fn main() {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    let result = match args.as_slice() {
        [mode, root] if mode == "--observe" => {
            observe(root);
            return;
        }
        [mode, executable, root] if mode == "--registration" => {
            match (executable.to_str(), root.to_str()) {
                (Some(executable), Some(root))
                    if [executable, root]
                        .into_iter()
                        .all(|path| valid_claude_root(path) && !path.contains('$')) =>
                {
                    registration(executable, root)
                        .and_then(|line| writeln!(io::stdout().lock(), "{line}").ok())
                }
                _ => None,
            }
        }
        _ => None,
    };
    if result.is_none() {
        eprintln!(
            "usage: writ-claude-hook --registration ABSOLUTE_EXECUTABLE ABSOLUTE_PROJECT_ROOT"
        );
        std::process::exit(1);
    }
}

fn observe(root: &OsStr) {
    let Some(root) = root.to_str().filter(|root| valid_claude_root(root)) else {
        return;
    };
    let Ok(observation) = read_claude_hook(io::stdin().lock(), root) else {
        return;
    };
    let phase = match observation.phase {
        Phase::BeforeTool => "before_tool",
        Phase::PermissionPrompt => "permission_prompt",
    };
    let diagnostic = json::obj([
        ("contract", json::s("writ-native-write-observation/1")),
        ("phase", json::s(phase)),
        ("relative_path", json::s(&observation.relative_path)),
    ]);
    if let Ok(line) = json::canonical(&diagnostic) {
        let _ = writeln!(io::stderr().lock(), "{line}");
    }
}

fn registration(executable: &str, root: &str) -> Option<String> {
    let command = format!(
        "{} --observe {}",
        shell_quote(executable),
        shell_quote(root)
    );
    let event = || {
        json::Value::Arr(vec![json::obj([
            ("matcher", json::s("Write")),
            (
                "hooks",
                json::Value::Arr(vec![json::obj([
                    ("type", json::s("command")),
                    ("command", json::s(&command)),
                    ("timeout", json::Value::Int(2)),
                ])]),
            ),
        ])])
    };
    json::canonical(&json::obj([(
        "hooks",
        json::obj([("PreToolUse", event()), ("PermissionRequest", event())]),
    )]))
    .ok()
}

fn shell_quote(value: &str) -> String {
    format!("'{}'", value.replace('\'', "'\"'\"'"))
}
