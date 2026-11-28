//! Non-shipping guest qualification example. Build only from reviewed qualification source.

use std::fs;
use std::io::{self, BufRead, Read, Write};
use std::os::unix::fs::MetadataExt;
use std::path::Path;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use writ_approval::verifier::PasskeyVerifier;
use writ_broker::approval_store::{
    BootstrapEnrollment, RegistrationBegin, RegistrationFinish, RegistrationLedger,
};
use writ_broker::clock::{FixedClock, ObservedTime, timestamp_from_parts};
use writ_broker::human::{ApprovalChannel, SubjectId};
use writ_broker::writ_kernel::json;
use writ_ledger_sqlite::BootstrapSession;

const MARKER: &str = "/etc/writ-disposable-vm";
const DESIGNATION: &[u8] = b"writ-disposable-vm/1\nname=writ-m5a12-qualification\n";
const LEDGER: &str = "/var/lib/writ/ledger/ledger.db";
const ORIGIN: &str = "http://localhost:38173";
const ISSUER: &str = "writ-local";
const SUBJECT: &str = "writ-desktop-qualification-canary";
const MAX_REPLY: u64 = 32_768;

fn observe(session: &BootstrapSession) -> Result<ObservedTime, &'static str> {
    let wall = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| "invalid wall time")?;
    let secs = i64::try_from(wall.as_secs()).map_err(|_| "wall time out of range")?;
    let now = timestamp_from_parts(secs, wall.subsec_nanos()).ok_or("invalid wall time")?;
    session
        .observe(&FixedClock::new(now))
        .map_err(|_| "bootstrap clock refused")
}

fn enroll() -> Result<(), &'static str> {
    if std::env::args_os().len() != 1 {
        return Err("the qualification example accepts no arguments");
    }
    let marker = fs::symlink_metadata(MARKER).map_err(|_| "qualification marker unavailable")?;
    if !marker.is_file()
        || marker.uid() != 0
        || marker.mode() & 0o7777 != 0o644
        || fs::read(MARKER).map_err(|_| "qualification marker unreadable")? != DESIGNATION
    {
        return Err("qualification marker refused");
    }
    let ledger = Path::new(LEDGER);
    if fs::canonicalize(ledger).map_err(|_| "ledger missing")? != ledger {
        return Err("unexpected ledger identity");
    }
    let verifier = Arc::new(
        PasskeyVerifier::new("localhost", ORIGIN)
            .map_err(|_| "approval verifier initialization")?,
    );
    let channel = ApprovalChannel::new(verifier.clone(), verifier, "approval-listener")
        .ok_or("approval channel initialization")?;
    let session = BootstrapSession::open(ledger)
        .map_err(|_| "ledger ownership unavailable")?
        .map_err(|_| "ledger is ineligible for bootstrap")?
        .with_approval_channel(channel)
        .map_err(|_| "bootstrap channel refused")?;
    let subject = SubjectId::new(ISSUER, SUBJECT);
    let issued = session
        .begin_registration(&RegistrationBegin {
            subject: &subject,
            operator: None,
            now: observe(&session)?,
        })
        .map_err(|_| "bootstrap registration unavailable")?
        .map_err(|_| "bootstrap registration refused")?;
    if issued.client_options.contains(&b'\n') {
        return Err("unexpected registration options framing");
    }
    {
        let mut out = io::stdout().lock();
        out.write_all(&issued.client_options)
            .and_then(|()| out.write_all(b"\n"))
            .and_then(|()| out.flush())
            .map_err(|_| "registration options pipe closed")?;
    }
    let mut reply = Vec::new();
    io::stdin()
        .lock()
        .take(MAX_REPLY + 1)
        .read_until(b'\n', &mut reply)
        .map_err(|_| "registration reply pipe closed")?;
    if reply.len() as u64 > MAX_REPLY || reply.pop() != Some(b'\n') {
        return Err("unexpected registration reply framing");
    }
    let submitted = json::parse(&reply).map_err(|_| "registration reply invalid")?;
    let credential = submitted
        .get("credential")
        .and_then(|value| value.as_str())
        .ok_or("registration credential missing")?;
    let credential = session
        .finish_registration(&RegistrationFinish {
            registration_id: &issued.registration_id,
            response: credential.as_bytes(),
            operator: None,
            now: observe(&session)?,
        })
        .map_err(|_| "bootstrap registration finish unavailable")?
        .map_err(|_| "bootstrap registration finish refused")?;
    let now = observe(&session)?;
    session
        .bootstrap(
            &BootstrapEnrollment {
                subject,
                credential,
                linked_identities: vec![],
            },
            now,
        )
        .map_err(|_| "bootstrap commit unavailable")?
        .map_err(|_| "bootstrap enrollment refused")?;
    println!("enrolled");
    Ok(())
}

fn main() {
    if let Err(error) = enroll() {
        eprintln!("desktop qualification bootstrap refused: {error}");
        std::process::exit(1);
    }
}
