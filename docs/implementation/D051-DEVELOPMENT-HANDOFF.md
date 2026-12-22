# D-051 development handoff

This review branch advances the isolated fixtures from
`d59948c1504cac015c798bf1c38c6f5b193970cb`. The preserved M5 source
checkpoint is `c5f7f7dcf35d4c7e287b0c39631d446f370cbb23` and the verified
owner base is `f3e17050858ceab69ac50559e536abec00b3c5d1`.
The M5 checkpoint inherits all 173 source and review path changes relative
to the owner base. Use the actual review commit to identify this development
slice and a separate admitted source archive to identify any live attempt.

## Conventional verification

Run the following from a clean checkout with Rust and Cargo 1.99.1 on PATH,
Python 3.11 or newer, and the reviewed offline Cargo vendor configuration
prepared. Supply a sandbox-local output directory on a filesystem with
adequate space.

```sh
m5/containment-ci/development/verify-d051-fixtures.sh /path/to/d051-output
```

The driver covers the independent model, host, rule registry, evidence
catalog, Recall, operations, enterprise storage and release fixtures.
The [pinned Rust validation procedure](../../m5/containment-ci/development/RUST-VALIDATION.md)
covers verified source input, native SQLite, the production workspace,
isolated filesystem requirements and targeted crash suites.
The matching host adapter JSON Schema check additionally needs
`jsonschema==4.23.0` from `requirements-v2-docs.txt`.

Fresh sandbox workspace checks on the unchanged production Rust source
passed formatting, locked offline debug build, launcher-profile build and
all-target Clippy with warnings denied. The no-fail-fast workspace suite
reported 926 passes, 31 failures and 12 ignored tests. The 30 filesystem-effect
failures required `/dev/disk/by-uuid`. The remaining rename probe correctly
reported that the sandbox overlay was outside the supported filesystem
allow-list and the test required a supported filesystem. Rerun those
suites and the guest-only crash and property checks on the supported disposable
filesystem. The targeted SQLite crash suite passed 5 cases using the pinned
SQLite archive. The separate host adapter JSON Schema check could not
import its pinned client dependency because the sandbox denied PyPI access.
Historical owner evidence retains its original source and environment bindings.

The integrated fixture driver passed 50 Rust tests and 64 Python tests.
The M7 lexical [golden run](../../m7/retrieval-harness/README.md) processed
265 cases across 864 scoped records and measured 34.9 ms p95 and 10.6 MiB
peak RSS in one sandbox run. It missed all 20 negative abstentions and
refused 9 overlength queries. A same-workload V1 reference run is still
required. The [enterprise quota workload](../../m10/storage-fixtures/README.md)
processed 448 in-memory transitions across 64 tenants in 7.032 ms and
14.909 ms in two sandbox runs.

## Remaining work by prerequisite

| Area | Work still required |
| --- | --- |
| Product implementation | M5b governed host adapter, production CLI, and trusted session/delegation integration. M6 signed bundle lifecycle wiring and registered enforcement coverage. M7 durable retention and a retrieval ranker that meets quality, abstention and budget requirements. M8 durable Recall workflow and approved graph adapter. M9 accessible Control Center and operational service integration. M10 reviewed PostgreSQL adapter and migration path. M12 receipt-backed migration, release SBOM, CO-M4X-04 legacy approval-label recovery without rewriting history, and durable rollback. |
| Conventional testing | Review the fixture interfaces against their consumers. Measure retrieval on equal corpora using captured V1 outputs and independently reviewed expected results. Run supported filesystem regressions and test update and restore failures against the actual offline deployment. Compare Control Center prototypes using the proposed accessibility and redaction checks. |
| Protected integration | M5a qualifies the governed M5b path and protected service foundations. M6 consumes actual M3 evaluator and M4 human authorization, signed publication and M5 scope. M7 catalog evidence must bind into M3 acceptance at use time. M8 consumes verified M7 evidence and caller scope. M9 consumes the applicable M5–M8 services. M10 requires the verified M3 effect/reconciliation model and M9 operations. M12 consumes the applicable release profile gates. |
| Missing qualification tooling | Exact-instance descriptor and status-pipe comparison, complete paired job-denial producer, kernel-overflow peer and complete no-job evidence, and full desktop positive predicate remain open. Review the row-by-row inventory before assembling a new package. |
| Specialist measurements | Independently observe containment on the pinned ordinary and fault guest, the broker interruption and non-redispatch outcome, the exact ordinary keyring refusals and residue control, independent destruction, and publication attribution and merge blocking. Desktop coverage requires the reviewed offline guest console, credential provider and dedicated physical authenticator. |
| Production release | Require exact attempt and artifact binding, protected admission, all 44 readiness cases before governed cutover, and all 48 publication rows. The existing protected integrations, AG-M12 disposable adversarial/integration/failure campaign, full release evidence, disposition of independent findings and all P0 defects, authorized migration rehearsal, and signed owner sign-off remain mandatory. Apply ENT-04, ENT-05 and ENT-07 where required by the release profile. |

CO-DEP-01 and D-048 still require release dependency disposition and a
passing `kernel/tools/check_deps.py --release`. The lockfile retains the
development-only `rsa` advisory exception, the `crypto-glue` maintainer
concentration item, and the locked/unbuilt `chrono` advisory exception.
Return to V1 only under an explicitly accepted security posture. Otherwise,
pause privileged execution and use the approved receipt-backed recovery path.

M11 remains deferred. The retrieval comparison does not select a technology.
The Control Center ADR remains proposed. Synthetic storage timings describe
the Python model. PostgreSQL effect safety requires independent observations
under actual process, storage and network failures.

- [Sequencing and dependency graph](Writ-V2-sequencing-amendment.md)
- [Task ledger](TASKS.md)
- [Independent M5a qualification package](M5A-SME-QUALIFICATION.md)
- [Pinned qualification matrix and gaps](../../m5/containment-ci/guest/MATRIX-INVENTORY.md)

For subsequent implementation, verification scope and remaining dependencies,
see the [M5 continuation review](M5-CONTINUATION-REVIEW.md).
