# M6 rule registry and acceptance policy fixtures

`writ-rule-registry-fixture/1` compiles the PolicyManifest 2.0 enforcement subset
against explicit local evaluator registrations. Every declared action must have
a registered enforcement point and every cited test vector must appear in that
registration. Missing coverage, unreviewed imports, advisory rules in an
enforcement registry, and equal-priority overlaps on tenant, class and action
reject the entire batch. Compiler bindings and diagnostics have deterministic
order. The offline JSON parser checks duplicate members, document shape and
optional expiry. Import review comes from the caller.

`writ-rule-coverage-fixture/1` emits a canonical, hashed report of the compiled
rule bindings and identifies added, removed, or changed bindings across
revisions. The report lists declared actions and exercised vectors separately.

The draft registry validates the actual M3 `evaluator-registry-entry/1`
document through `writ_broker::contracts::RegistryEntry`. It models exact
tenant, project, evaluator and version lookup, append-only history, revision
compare-and-set, and terminal revocation of an exact version. A revoked version
remains in history and disappears from active lookup. Revision-specific lookup
reconstructs the historical view for audit and comparison. Replay uses the same
revision and event validation as incremental updates. Proposed pack rubrics use
the broker's existing validator against the exact current evaluator version.
A replayed revocation prevents the old rubric from remaining eligible, even
after a successor version is registered. Audit and output comparison can
evaluate the same rubric through a pinned historical revision. That view
includes revocations through the chosen revision and excludes later events.
The scoped history reader indexes
events by tenant and project and returns at most 64 exact records per page.
Use the same scope and upper registry revision throughout a readback.
A continuation has to identify an event in that scope and revision prefix.
Publications appended during readback stay outside the pinned prefix.
After a lost acknowledgement, exact event confirmation can identify the
stored document at the proposed revision using the expected prior revision.
It checks the whole validated document, including scope, and remains valid
for historical events after revocation. It does not advance the registry.

A reviewer can record a canonical digest of the complete ordered global prefix.
`replay_verified` validates every event, then checks that independently supplied
digest before returning a reconstructed registry. A valid substituted event
in another scope, a truncated prefix or an added event fails verification.

`writ-waiver-approval-fixture/1` consumes the existing
`AcceptanceRequirements`, `CurrentState` and `CriterionStatus` types.
It models a separate authenticated, active scoped approver, an exact request
and acceptance transition binding, expiry and terminal decisions. Omitted,
prohibited and invariant-derived criteria stay ineligible. A successful
synthetic approval yields a `Waived` receipt. The kernel acceptance check
continues to return `ACCEPTANCE_INCOMPLETE` for a waived required criterion.

Evaluator registrations, review IDs, waiver policy classifications and approval
decisions are fixture inputs. Signed publication, operator authorization, live
enforcer attachment, authenticated M4 waiver ingress, durable audit and
differential testing of actual evaluator results require protected integration.
See the [M6 policy lifecycle](../../docs/implementation/MASTER-IMPLEMENTATION-PLAN.md),
[sequencing](../../docs/implementation/Writ-V2-sequencing-amendment.md) and
[PolicyManifest schema](../../docs/contracts/policy-manifest.schema.json).

Use Rust 1.99.1 and build the actual workspace dependencies from the lockfile
before running the fixtures. Set `WRIT_TARGET` to that build's target directory
and `WRIT_TEST_DIR` to an existing output directory.

```sh
cargo build --locked -p writ-kernel -p writ-broker
rustc --edition=2021 -D warnings --test m6/rule-registry/lib.rs \
  -L "dependency=$WRIT_TARGET/debug/deps" \
  --extern "writ_kernel=$WRIT_TARGET/debug/libwrit_kernel.rlib" \
  --extern "writ_broker=$WRIT_TARGET/debug/libwrit_broker.rlib" \
  -o "$WRIT_TEST_DIR/rule-registry-tests"
"$WRIT_TEST_DIR/rule-registry-tests"
```
