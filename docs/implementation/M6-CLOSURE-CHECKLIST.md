# M6 closure checklist

M6 remains open. The [master plan](MASTER-IMPLEMENTATION-PLAN.md) requires fixtures, a registered implementation and an active enforcement point for 100% of enforced rules. [TASKS](TASKS.md), the [Control Center plan](../control-center/implementation-plan.md) and the [acceptance specification](../architecture/acceptance-gate-integrity.md) assign the related gates. This checklist tracks closure across those sources. Passing disposable tests establishes the behavior of the tested profile.

| Existing requirements | Implementation and evidence | Remaining work, owner decisions and blockers |
|---|---|---|
| M6-01, INV-12, INV-20, CC-SEC-18 | D-050 synthetic manifest compiler, conflict checks and executable kernel fixtures. E-097. | Inventory every enforced rule and verify its exact fixtures, implementation and active enforcement point on the governed host. Verify missing enforcement yields UNVERIFIED. M5 foundation and host evidence pending. |
| M6-02, AG-ADV-09, AG-ADV-10, CC-R03, CC-R05, CC-SEC-04, CC-SEC-12, INV-29 | D-051, D-055 and D-057 disposable signed pairs, selection, rollback, mandatory acceptance safeguards and inactive retirement. E-098, E-102 and E-104. D-060 adds the signed optional removal and direct mandatory-policy controls in the disposable profile (E-107). | Independent review findings are resolved. Verify the exact checkpoint CI under SESSION-HANDOFF. The authenticated browser exercises mandatory policy refusal through actual owner routes (E-110). Governed ingress remains open. Verify exact pair and current trust, fresh scoped publisher authorization, downgrade and stale-permit refusal through normal ingress. |
| AG-M6, CO-M6-01, AG-ADV-16, INV-37 | D-051 and D-052 signed acceptance and evaluator owner with pack rubric binding. E-098 and E-099. E-107 adds use-time pinning, publication and promotion trust outage controls and both key-revocation commit orders. | D-061 approves the [quorum recommendation](M6-QUORUM-DECISION.md). The [disposable quorum scenario](../../m6/evaluators/README.md#signed-high-stakes-quorum-under-d-061) covers signed policy, separately authenticated contributors, exact attempt membership, separate human signoff ceremony, transactional use and exact replay. Governed verification still needs reviewed independence assignments, deployed policy and source trust, verified M5 foundations and real host evidence. |
| CO-M6-02, M4-07, AG-POS-02 | D-053 exact scoped waiver and D-056 management, E-100 and E-103. Waived mandatory criteria remain incomplete. | Verify governed composition under the approved semantics. A different gate effect would require separate owner authorization. |
| CC-M2, CC-G02, CC-G11, CC-G13, CC-SEC-01, CC-SEC-02, CC-SEC-14 | D-054 and D-062 cover scoped fixture identities, typed bounded operations and common isolation across policy, evaluator, waiver, contract and pack resources (E-101, E-109). | E-110 repeats the matrix using scoped human and service principals, refused agent and adapter realms, credential expiry, rotation and revocation in a disposable owner catalog. Repeat against the designated deployment identity and trust systems on M5. |
| CC-M3, CC-A01–04, CC-G06 (service), CC-AD03 (metadata), CC-SEC-03/05/08/11, CC-UX-09 (service) | Scoped mutation audit and owner receipts in the fixture services. E-101 through E-106. | E-110 exercises the authenticated boundary, scoped audit search and timeline, recorded explanations, effect states and credential metadata. Verify the deployed management account source, effective clock, audit completeness and causally ordered multi-component replica on the governed host. |
| CC-M6, CC-R01–05, CC-R07–08, CC-G07–08, CC-SEC-04/12/18 | Drafts, validation, synthetic Decision comparisons, combined publish/select, rollback, retirement, plus D-062 read-only lifecycle inspection and evidence-derived CC-G07 labels in disposable profiles (E-109). | E-110 adds paired policy and acceptance drafts, recorded-transition and active-pair comparisons and the mutation UI. The disposable owner publishes and selects the signed pair together. Governed enforcement coverage, real evaluator assignments and independent review remain open. |
| CC-C01–06, CC-I03, CC-SEC-13/16 | D-058 and D-059 disposable custom contracts and declarative pack lifecycle, exact dependencies, no additional authority and 44-Decision parity. E-105, E-106 and required run 44626636604. | E-110 exposes the existing owner administration, dependency inspection and immutable version history through the authenticated management UI. Governed registration and integration remain open. Keep source-owned contracts and pack authority protections. |
| M6-RULES, R-G2, INV-20 | Human review worksheet and 288 rule rows prepared. Review remains 0 of 288. | Independent human review, re-binding, fixtures and missing-enforcer denial before each legacy import. Import needs separate authority. Preserve R-G2 for consuming milestones and release. |
| M5a-12, M5-SR06, CO-M5M9-01 | M5 user-space evidence and guarded guest inventory source, E-078, E-082, E-087 and E-094 through E-096. | Owner-designated rollback-capable Ubuntu guest, first inventory, full VM checklist and isolated containment CI, before M7. Governed M6 selection and enforcement depend on verified M5 and approved deployment identity and trust contracts. D-048 and D-049 retain their exact scopes and expiry. E-097's earlier CI stall remains unresolved. |

## Completed disposable batch and next gate

[E-110](TEST-EVIDENCE.md#e-110-authenticated-management-and-lifecycle-ui) carries D-062 forward. The finite implementation scope was CC-R01–05/07–08 for lifecycle and comparisons, inherited CC-M2/M3 for identity and recorded-data services, and CC-C01–06/I03 for contract and pack administration. The five-family matrix and browser checks remain required.

The E-110 implementation and test inventory covers the current discrete disposable scope. The open implementation in the table requires the governed identities, trust, ingress and enforcement it consumes. D-051 permits independent M7 engineering while those prerequisites remain open.

For governed integration, record owner designation of an Ubuntu 24.04 amd64 guest, the guest identity and rollback snapshot. Perform the [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory), preserve the exact build and redacted output, restore the snapshot, and complete every [VM verification row](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open). Use a separate disposable runner for [isolated containment CI](../../m5/containment-ci/README.md). Its owner must designate the private control repository, runner group, hypervisor, provisioner and status publisher.

## Conventional rule-review preparation

A read-only replay of the [M0 worksheet generator](../../m0/writ_m0/audit/rule_review.py) against pinned V1 commit `ebdafe5450b201339f81e717ed104e6bcfd3fe3e` verified the exact rule identities and proposed dispositions in all 15 CSV batches. It reproduced the per-batch source, code and fixture-reference worksheets byte for byte. All 288 IDs were unique and every review field was empty. The proposed counts were 251 advisory, 23 candidate-enforced, 11 obsolete and 3 unverified. No two source rules shared an identical statement after case, punctuation and whitespace normalization. Semantic duplicates, conflicts, actual enforcement adequacy and V2 disposition remain independent reviewer judgments.

## UI, transport and authentication gates

| Gate | Requirement and disposition |
|---|---|
| M6 rule registry and acceptance | Verified signed policy loading, trusted scoped human publishing and evaluator registration, and active enforcement all gate M6 under M6-01/02, AG-M6 and CO-M6-01. Test authorities demonstrate the disposable profile only. Governed service-owned identity and verification depend on M5 and an approved deployment trust contract. |
| CC-M6 and inherited CC-M2/M3 | CC-R01's policy lifecycle UI and CC-SEC-04's UI, API and direct registry controls are M6 requirements. CC-G07 requires evidence-backed labels. Scoped management-realm authentication and the authenticated API/service foundation remain M2/M3 prerequisites. D-054 through D-059 authorize bounded headless development and leave these open. E-110 exercises the UI and authenticated API with disposable backing services. The plan does not assign a separate early milestone to an installable local listener or a production identity integration. Any claim that the headless boundary satisfies the complete CC-M6 UI or inherited service gate requires an owner decision. |
| M9 local beta | CC-M9 and P-20 require the unified local UI, local administration and managed accounts (CC-AD02), CLI/API parity (CC-G14, CC-UX-08), usability and the local browser transport security controls (CC-SEC-06). These are already assigned to M9. CC-G06 and CC-UX-09 place the explanation UI there and its service foundation in M3. |
| M10 enterprise | TLS and restricted enterprise transport, OIDC/SAML and automation service accounts, enterprise identity administration (CC-AD11), and CC-R06 staged rollout and enterprise separation are assigned to M10. Production key management remains explicitly carried in M5/M9 under CO-M5M9-01. |

At this checkpoint ADR-0008 was approved in principle. The owner subsequently accepted the design at demonstrated scope under D-066 on December 12. Release and production require separate evidence. [ADR-0008](../decisions/ADR-0008-acceptance-gate-integrity.md) · [Profile qualification](../security/qualification.md)

## December dependency-checkpoint sprint

The current independent engineering and review-preparation scope is exhausted.
The pinned registry suite passed all 18 cases in a fresh build at 7a249310.
The 288 unique rules and 30 generated worksheets retain the previously
reproduced identities. Independent reviewers own semantic duplication,
conflicts, intended disposition and enforcement adequacy. The next
integration requires governed publisher trust, authenticated ingress, live
enforcement evidence, causal audit ordering, approved quorum assignments and
waiver authority. Legacy import requires separate authorization. M6 remains
open at those gates.

### CC-SEC-01 conventional acceptance

The required M2 kernel job runs the shipping gateway code on private loopback
with a disposable TLS identity. It compares complete outputs from the frozen
kernel parity sets and M3 closure cases, including receipts and companion
cases, while the gateway is idle, stopped normally, terminated abruptly or
serving three concurrent readers on its single request handler. The separate
kernel example measures the pure production decision call against preloaded
inputs for the 26 golden decisions. Each process warms up on 20 passes and
reports nearest-rank p95 from the next 100. Five processes run per condition.
The comparison checks each condition's median p95 against the largest
observed idle p95. The artifact retains all samples and executable digests.
[M9 acceptance driver](../../m9/check_control_independence.py)

The local development run used freshly built optimized kernel executables
and the retained December 8 debug broker adapter. All decision and broker
outputs matched. The idle p95 ceiling was 2,945 ns. The stopped and crashed
medians were 3,146 and 3,556 ns respectively, and the loaded median was
2,936 ns. CC-SEC-01 latency remains open on this evidence. Exact-source CI
builds all three examples and publishes the measured disposition in the
`cc-sec-01-management-independence` artifact. A timing miss fails strict qualification, with its distinct latency verdict retained.
For experimental main development only, CI reports a completed latency-only miss under the
[public development policy](V2-PUBLIC-DEVELOPMENT.md#experimental-main-and-cc-sec-01). No absolute
kernel timing budget substitutes for the baseline comparison.

A subsequent integrated run produced two different raw broker digests. The
entire difference was SC-64, which races artifact invalidation against
publication. Replacing only that case with the other frozen `one_of` result
reproduced the opposite raw digest exactly. Invalidation first refused
publication with `PROMOTION_STALE`; publication first completed effect
`k1`. The frozen expectation for each order retains its own refusal count
and effect state.

The driver preserves the free-running race, every closure output, the kernel
parity responses and both separately driven SC-64 serial orders in each
gateway condition. It checks the complete result of each fixed order against
the original oracle, then compares the fixed-order observations, all other
broker outputs and every adaptation record across gateway conditions.
The first matched-order local run observed both valid race outcomes and passed
the functional comparison. The idle p95 ceiling was 2,935 ns. Median p95
was 2,866 ns after orderly stop, 2,815 ns after abrupt termination and
2,916 ns under gateway load. The per-process samples remain in the evidence.

The integrated source with the scoped transition audit producer passed the
same complete output comparisons. Its idle ceiling was 3,046 ns. Median p95
was 2,905 ns stopped, 3,096 ns crashed and 2,905 ns loaded. The crash-phase
measurement exceeded the idle ceiling by 50 ns. The driver returned 3 and
the hosted policy in force at that time required this failure to propagate. Keep both measurements.
