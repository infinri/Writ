//! Optional, in-process timings for the current synchronous broker invocation.
//! Export and all I/O belong to the embedding service, outside the policy hold.
use std::cell::RefCell;
use std::time::Instant;

thread_local! {
    static ACTIVE: RefCell<Option<Vec<Stage>>> = const { RefCell::new(None) };
}

/// A measured operation. A stage records an attempt, including refusal paths.
pub struct Stage {
    /// Fixed instrumentation name.
    pub name: &'static str,
    /// Monotonic start.
    pub start: Instant,
    /// Monotonic end.
    pub end: Instant,
    /// Decision metadata, when this stage ran the kernel.
    pub decision: Option<DecisionFields>,
}

/// Public correlation fields from the kernel result.
pub struct DecisionFields {
    /// Fingerprint of the verified, scoped request, for ledger correlation.
    pub request_fingerprint: String,
    /// Kernel disposition.
    pub status: &'static str,
    /// Resolved policy digest.
    pub policy_sha: String,
    /// Up to sixteen identifiers from the resolved policy.
    pub rule_ids: Vec<String>,
    /// Effective state revision.
    pub revision: i64,
}

/// Collect bounded measurements on this thread. Nested calls are isolated.
pub fn collect<T>(call: impl FnOnce() -> T) -> (T, Vec<Stage>) {
    struct Restore(Option<Vec<Stage>>);
    impl Drop for Restore {
        fn drop(&mut self) {
            ACTIVE.replace(self.0.take());
        }
    }
    let _restore = Restore(ACTIVE.replace(Some(Vec::new())));
    let result = call();
    (result, ACTIVE.take().unwrap_or_default())
}

pub(crate) fn start() -> Option<Instant> {
    ACTIVE.with_borrow(|active| active.as_ref().map(|_| Instant::now()))
}

pub(crate) fn finish(name: &'static str, start: Option<Instant>, decision: Option<DecisionFields>) {
    if let Some(start) = start {
        let end = Instant::now();
        ACTIVE.with_borrow_mut(|active| {
            if let Some(stages) = active {
                if stages.len() < 16 {
                    stages.push(Stage {
                        name,
                        start,
                        end,
                        decision,
                    });
                }
            }
        });
    }
}
