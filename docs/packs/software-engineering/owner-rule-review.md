# Software Engineer Package rule decisions for owner review

The unsigned engineering pack has 288 rule proposals. The package owner can accept or revise the proposed scope. The named independent reviewer records each rule decision, surviving intent, conflicts, evidence and rationale in its M0 worksheet. All decisions below are pending. [Complete planning queue](v1-planning.csv) · [Decision worksheets](../../audit/m0/rule-review/README.md)

## 213 proposed advisory rules

These rules fall within the ten engineering domains and have an M0 advisory disposition. Selection would make their text eligible for scoped guidance after review. The [queue](v1-planning.csv) identifies each one as `advisory_text`.

## 20 held for evaluator review

Each rule below points to a mechanical check that resolved in the pinned V1 source. The binding identifies the old implementation. Its existence alone does not establish that a V2 evaluator checks this rule, at the right enforcement point, with the required scope. For each rule, decide whether its enforcement intent survives. If so, name the V2 evaluator and verify a passing fixture, a failing fixture and an absent-enforcer result of UNVERIFIED. The source links include the statement, trigger and V1 enforcement claim.

| Rule | V1 binding to review |
|---|---|
| [ENF-SEC-001](../../audit/m0/rule-review/batch-12.md#enf-sec-001) | `bin/run-analysis.sh:78 (PHPStan ownership check)` |
| [PERF-QUERY-001](../../audit/m0/rule-review/batch-09.md#perf-query-001) | `bin/run-analysis.sh::analyze_performance_n_plus_one` |
| [SCALE-STATELESS-001](../../audit/m0/rule-review/batch-11.md#scale-stateless-001) | `bin/run-analysis.sh::analyze_scaling_stateless` |
| [SEC-AUTH-HASH-001](../../audit/m0/rule-review/batch-12.md#sec-auth-hash-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-AUTH-TOKEN-001](../../audit/m0/rule-review/batch-12.md#sec-auth-token-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-AUTHZ-DEFAULT-001](../../audit/m0/rule-review/batch-12.md#sec-authz-default-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-AUTHZ-ENFORCE-001](../../audit/m0/rule-review/batch-12.md#sec-authz-enforce-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-AUTHZ-IDOR-001](../../audit/m0/rule-review/batch-12.md#sec-authz-idor-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-AUTHZ-MASS-001](../../audit/m0/rule-review/batch-12.md#sec-authz-mass-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-CRYPTO-KEY-001](../../audit/m0/rule-review/batch-12.md#sec-crypto-key-001) | `bin/run-analysis.sh::analyze_security_crypto_headers` |
| [SEC-CRYPTO-RAND-001](../../audit/m0/rule-review/batch-13.md#sec-crypto-rand-001) | `bin/run-analysis.sh::analyze_security_crypto_headers` |
| [SEC-DATA-PII-001](../../audit/m0/rule-review/batch-13.md#sec-data-pii-001) | `bin/run-analysis.sh::analyze_security_data_protection` |
| [SEC-INJ-CMD-001](../../audit/m0/rule-review/batch-13.md#sec-inj-cmd-001) | `bin/run-analysis.sh::analyze_security_injection` |
| [SEC-INJ-CSRF-001](../../audit/m0/rule-review/batch-13.md#sec-inj-csrf-001) | `bin/run-analysis.sh::analyze_security_injection` |
| [SEC-INJ-DESER-001](../../audit/m0/rule-review/batch-13.md#sec-inj-deser-001) | `bin/run-analysis.sh::analyze_security_injection` |
| [SEC-INJ-SQL-001](../../audit/m0/rule-review/batch-14.md#sec-inj-sql-001) | `bin/run-analysis.sh::analyze_security_injection` |
| [SEC-INJ-SSRF-001](../../audit/m0/rule-review/batch-14.md#sec-inj-ssrf-001) | `bin/run-analysis.sh::analyze_security_injection` |
| [SEC-INJ-XSS-001](../../audit/m0/rule-review/batch-14.md#sec-inj-xss-001) | `bin/run-analysis.sh::analyze_security_injection` |
| [SEC-VAL-FILE-001](../../audit/m0/rule-review/batch-14.md#sec-val-file-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |
| [SEC-VAL-SERVER-001](../../audit/m0/rule-review/batch-14.md#sec-val-server-001) | `bin/run-analysis.sh::analyze_security_auth_authz` |

## 55 proposed exclusions

Exclusion concerns membership in this pack. The first-pass M0 disposition travels with the rule to its proposed owner. The source links identify the individual statements and worksheets.

### Workflow core

These 41 rules concern shared process, orchestration or host workflow. The workflow owner decides how their intent maps to V2 workflow steps and gates across packs.

| Rule | M0 proposal | Reason retained for the receiving owner |
|---|---|---|
| [ENF-CTX-003](../../audit/m0/rule-review/batch-07.md#enf-ctx-003) | `obsolete` | names retired V1 mechanism 'the Bible'. Review the surviving intent. |
| [ENF-GATE-006](../../audit/m0/rule-review/batch-07.md#enf-gate-006) | `obsolete` | names retired V1 mechanism 'handoff'. Review the surviving intent. |
| [ENF-GATE-007](../../audit/m0/rule-review/batch-07.md#enf-gate-007) | `obsolete` | names retired V1 mechanism 'Test skeletons'. Review the surviving intent. |
| [ENF-META-CONCISE-001](../../audit/m0/rule-review/batch-08.md#enf-meta-concise-001) | `candidate_enforced` | The V1 check resolved. Enforcement needs a reviewed V2 binding. `tests/test_inc3_authoring_uplift.py::TestConcise (per-node-type word-budget check on authored nodes)` |
| [ENF-OPS-001](../../audit/m0/rule-review/batch-07.md#enf-ops-001) | `advisory` | Guidance with no enforcement claim. |
| [ENF-OPS-002](../../audit/m0/rule-review/batch-07.md#enf-ops-002) | `advisory` | Guidance with no enforcement claim. |
| [ENF-POST-003](../../audit/m0/rule-review/batch-07.md#enf-post-003) | `candidate_enforced` | The V1 check resolved. Enforcement needs a reviewed V2 binding. `bin/run-analysis.sh (PHPStan level 8)` |
| [ENF-POST-004](../../audit/m0/rule-review/batch-07.md#enf-post-004) | `advisory` | Guidance with no enforcement claim. |
| [ENF-POST-005](../../audit/m0/rule-review/batch-07.md#enf-post-005) | `advisory` | Guidance with no enforcement claim. |
| [ENF-POST-006](../../audit/m0/rule-review/batch-07.md#enf-post-006) | `obsolete` | names retired V1 mechanism 'handoff'. Review the surviving intent. |
| [ENF-POST-007](../../audit/m0/rule-review/batch-07.md#enf-post-007) | `candidate_enforced` | The V1 check resolved. Enforcement needs a reviewed V2 binding. `bin/run-analysis.sh (PHPStan level 8)` |
| [ENF-PRE-001](../../audit/m0/rule-review/batch-07.md#enf-pre-001) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PRE-002](../../audit/m0/rule-review/batch-07.md#enf-pre-002) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PRE-003](../../audit/m0/rule-review/batch-07.md#enf-pre-003) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PRE-004](../../audit/m0/rule-review/batch-07.md#enf-pre-004) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PROC-BRAIN-001](../../audit/m0/rule-review/batch-10.md#enf-proc-brain-001) | `obsolete` | names retired V1 mechanism 'Work mode'. Review the surviving intent. |
| [ENF-PROC-DEBUG-001](../../audit/m0/rule-review/batch-10.md#enf-proc-debug-001) | `obsolete` | names retired V1 mechanism 'work mode'. Review the surviving intent. |
| [ENF-PROC-FIXLOOP-001](../../audit/m0/rule-review/batch-10.md#enf-proc-fixloop-001) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PROC-PLAN-001](../../audit/m0/rule-review/batch-10.md#enf-proc-plan-001) | `obsolete` | names retired V1 mechanism 'plan.md'. Review the surviving intent. |
| [ENF-PROC-PRIORITY-001](../../audit/m0/rule-review/batch-10.md#enf-proc-priority-001) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PROC-SDD-001](../../audit/m0/rule-review/batch-10.md#enf-proc-sdd-001) | `advisory` | Guidance with no enforcement claim. |
| [ENF-PROC-TDD-001](../../audit/m0/rule-review/batch-10.md#enf-proc-tdd-001) | `unverified` | The claimed file was absent at the pinned baseline. `.claude/hooks/validate-test-file.sh` |
| [ENF-PROC-VERIFY-001](../../audit/m0/rule-review/batch-10.md#enf-proc-verify-001) | `obsolete` | names retired V1 mechanism 'TodoWrite'. Review the surviving intent. |
| [ENF-PROC-WORKTREE-001](../../audit/m0/rule-review/batch-10.md#enf-proc-worktree-001) | `unverified` | The claimed file was absent at the pinned baseline. `.claude/hooks/writ-worktree-safety.sh` |
| [ENF-SYS-002](../../audit/m0/rule-review/batch-07.md#enf-sys-002) | `advisory` | Guidance with no enforcement claim. |
| [ENF-SYS-003](../../audit/m0/rule-review/batch-07.md#enf-sys-003) | `advisory` | Guidance with no enforcement claim. |
| [ENF-SYS-005](../../audit/m0/rule-review/batch-07.md#enf-sys-005) | `advisory` | Guidance with no enforcement claim. |
| [ENF-SYS-006](../../audit/m0/rule-review/batch-07.md#enf-sys-006) | `advisory` | Guidance with no enforcement claim. |
| [ENF-TEST-001](../../audit/m0/rule-review/batch-07.md#enf-test-001) | `unverified` | The claimed file was absent at the pinned baseline. `.claude/hooks/writ-run-pending-tests.sh` |
| [META-AUTH-001](../../audit/m0/rule-review/batch-08.md#meta-auth-001) | `advisory` | Guidance with no enforcement claim. |
| [META-AUTH-002](../../audit/m0/rule-review/batch-08.md#meta-auth-002) | `advisory` | Guidance with no enforcement claim. |
| [PROC-BRANCH-001](../../audit/m0/rule-review/batch-10.md#proc-branch-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-CHANGELOG-001](../../audit/m0/rule-review/batch-10.md#proc-changelog-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-COMMIT-001](../../audit/m0/rule-review/batch-10.md#proc-commit-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-DEPLOY-001](../../audit/m0/rule-review/batch-10.md#proc-deploy-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-ENV-001](../../audit/m0/rule-review/batch-10.md#proc-env-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-INCIDENT-001](../../audit/m0/rule-review/batch-10.md#proc-incident-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-PLAN-001](../../audit/m0/rule-review/batch-10.md#proc-plan-001) | `obsolete` | names retired V1 mechanism 'Work mode'. Review the surviving intent. |
| [PROC-REVIEW-001](../../audit/m0/rule-review/batch-10.md#proc-review-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-ROLLBACK-001](../../audit/m0/rule-review/batch-10.md#proc-rollback-001) | `advisory` | Guidance with no enforcement claim. |
| [PROC-TEST-001](../../audit/m0/rule-review/batch-10.md#proc-test-001) | `obsolete` | names retired V1 mechanism 'Test skeletons'. Review the surviving intent. |

### General

These ten rules cover cross-domain guidance. The general guidance owner decides applicability across packs.

| Rule | M0 proposal | Reason retained for the receiving owner |
|---|---|---|
| [DOC-API-001](../../audit/m0/rule-review/batch-06.md#doc-api-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-ARCH-001](../../audit/m0/rule-review/batch-06.md#doc-arch-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-CONFIG-001](../../audit/m0/rule-review/batch-06.md#doc-config-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-INLINE-001](../../audit/m0/rule-review/batch-06.md#doc-inline-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-ONBOARD-001](../../audit/m0/rule-review/batch-06.md#doc-onboard-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-README-001](../../audit/m0/rule-review/batch-06.md#doc-readme-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-TYPE-001](../../audit/m0/rule-review/batch-06.md#doc-type-001) | `advisory` | Guidance with no enforcement claim. |
| [DOC-TYPE-002](../../audit/m0/rule-review/batch-06.md#doc-type-002) | `advisory` | Guidance with no enforcement claim. |
| [ENF-COMMS-001](../../audit/m0/rule-review/batch-05.md#enf-comms-001) | `advisory` | Guidance with no enforcement claim. |
| [ENF-COMMS-OUTPUT-001](../../audit/m0/rule-review/batch-05.md#enf-comms-output-001) | `advisory` | Guidance with no enforcement claim. |

### Research and investigation

These four rules concern investigative method. The research owner reviews them in that context.

| Rule | M0 proposal | Reason retained for the receiving owner |
|---|---|---|
| [RESEARCH-CITE-001](../../audit/m0/rule-review/batch-10.md#research-cite-001) | `obsolete` | names retired V1 mechanism 'INV-2'. Review the surviving intent. |
| [RESEARCH-CORROBORATE-001](../../audit/m0/rule-review/batch-10.md#research-corroborate-001) | `advisory` | Guidance with no enforcement claim. |
| [RESEARCH-SOURCE-001](../../audit/m0/rule-review/batch-10.md#research-source-001) | `advisory` | Guidance with no enforcement claim. |
| [RESEARCH-STALENESS-001](../../audit/m0/rule-review/batch-10.md#research-staleness-001) | `advisory` | Guidance with no enforcement claim. |
