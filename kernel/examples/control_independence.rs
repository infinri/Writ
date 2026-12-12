//! CC-SEC-01 measurement of the production decision function over the frozen golden corpus.
use std::hint::black_box;
use std::time::Instant;
use writ_kernel::{
    contracts::StateRevision,
    decision::{decide, Policy},
    json::{self, Value},
    policy::load_bundle,
    time::Timestamp,
};

fn main() -> Result<(), &'static str> {
    let mut cases = Vec::new();
    for line in include_str!("../../m1/fixtures/sets/golden-decisions.jsonl").lines() {
        let case = json::parse(line.as_bytes()).map_err(|_| "invalid fixture")?;
        let input = case.get("input").ok_or("missing input")?;
        let request = input.get("request").ok_or("missing request")?.clone();
        let policy = match input.get("bundle") {
            None | Some(Value::Null) => None,
            Some(bundle) => Some(load_bundle(bundle)),
        };
        let revision = input
            .get("state_revision")
            .and_then(Value::as_int)
            .and_then(StateRevision::new)
            .ok_or("missing revision")?;
        let now = input
            .get("now")
            .and_then(Value::as_str)
            .and_then(Timestamp::parse_strict)
            .ok_or("missing time")?;
        cases.push((request, policy, revision, now));
    }

    let mut samples = Vec::new();
    for round in 0..120 {
        for (request, bundle, revision, now) in &cases {
            let policy = match bundle {
                None => Policy::Absent,
                Some(Ok(bundle)) => Policy::Loaded(bundle),
                Some(Err(_)) => Policy::Rejected,
            };
            let start = Instant::now();
            let decision = black_box(decide(black_box(request), policy, *revision, *now));
            let elapsed = start.elapsed().as_nanos();
            if round == 0 {
                println!("{}", decision.to_value().to_json_text());
            }
            if round >= 20 {
                samples.push(elapsed);
            }
        }
    }
    samples.sort_unstable();
    println!("{}", samples[(samples.len() * 95).div_ceil(100) - 1]);
    Ok(())
}
