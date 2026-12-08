//! Local operator lookup on a stopped, private collision-review candidate.

use std::path::Path;
use std::process::ExitCode;
use writ_ledger_sqlite::SqliteLedger;

fn main() -> ExitCode {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [path, tenant, project, original, fingerprint] = args.as_slice() else {
        eprintln!("usage: writ-legacy-approval-lookup CANDIDATE TENANT PROJECT ORIGINAL_REQUEST FRESH_FINGERPRINT");
        return ExitCode::FAILURE;
    };
    let (Some(tenant), Some(project), Some(original), Some(fingerprint)) = (
        tenant.to_str(),
        project.to_str(),
        original.to_str(),
        fingerprint.to_str(),
    ) else {
        return ExitCode::FAILURE;
    };
    let result = SqliteLedger::open_collision_review(Path::new(path)).and_then(|ledger| {
        ledger.collision_review_request_id(tenant, project, original, fingerprint)
    });
    if let Ok(Some(id)) = result {
        println!("{id}");
        ExitCode::SUCCESS
    } else {
        eprintln!("review successor unavailable");
        ExitCode::FAILURE
    }
}
