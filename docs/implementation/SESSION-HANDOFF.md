# Session handoff

Read this first after compaction or in a new session, then [WORK-STATE](WORK-STATE.md). This file is the authoritative recovery entry point. Only the section "Current recovery state" gives current instructions; everything under "Prior checkpoints" and "Historical record" is preserved evidence and superseded instructions, never a current next step.

## Current recovery state

The experimental Core topic adds an independent source install and a scoped declarative retrieval workflow. Use the [package quickstart](../../m11/README.md) and [promotion plan](V2-PUBLIC-DEVELOPMENT.md) for its scope, publication blockers and separate stable gates.

### M10 implementation after the December 16 continuation

The fenced PostgreSQL coordinator supports human criterion signoff, ordinary
and protected delegated transitions, M4 grant spending and high-stakes quorum.
The loopback M4 listener serves scoped passkey reads, decisions, signoff and
revocation. Governed reviews require the deployment's independently authenticated
session source and current issuer head. The operator guide gives the incremental
schema order, role assignments and source-provider interfaces.
[PostgreSQL operator guide](../../m10/postgres/README.md)

Historical migration can install evidence from 2–64 pinned SQLite ledgers.
The separate accounting reconciliation compares issued permit ranges, quota,
existing spends and controlled-effect observations against a pinned coordinator
and quiesced destination sink. The report grants no authority to admit a
writer, issue permits or cut over. D-066 retains custodian admission, deployment
credentials, operational failover and independent multi-worker qualification.
[Migration procedures](../../m10/postgres/README.md)

The Software Engineer Package owner packet lists 213 advisory proposals, 20
held evaluator bindings and 55 proposed exclusions with their receiving owners.
The individual worksheets retain their pending review status.
[Owner packet](../packs/software-engineering/owner-rule-review.md)

### ENT-02 and CC-M2 after the December 15 component review

The 174-row inventory has 115 sufficient and 59 outstanding. Its two ordinary
open rows are ENT-02 and CC-M2. CO-DEP-01 is closed.

**ENT-02.** The headless OIDC review assembly now carries the license for the
cffi wheel recipe's libffi 3.4.6. Challenge issuance and creation of bound
browser state share a transaction. Both manifests reproduced on the review
source and the installed x86-64 adapter passed its three tests. Complete
target clearance requires the native Noble x86-64 and ARM64 image identities,
signed package/index chains, loader, libc, libgcc, DB client, resolver and
trust-store receipts, vendor applicability dispositions and the wheel's
static input provenance. The retained Noble libc6 2.39-0ubuntu8.13 still
has an open glibc advisory. Use the existing private target receipt collector
on each actual target. The isolated installed service and admitted issuer,
assurance and session authorities follow clearance.
[Component evidence](TEST-EVIDENCE.md#ent-02-headless-review-assembly-on-december-15)
· [Review profile](../../m10/oidc-review/README.md#isolated-headless-install)

**CC-M2.** At `6acb95f` the hosted driver exited 3. Functional comparisons
passed, a phase median exceeded the largest idle p95 and M2 gate evidence
was skipped. The sandbox could verify the artifact identity but the Actions
API returned a local-rule 403. Use the existing Actions-readable host to
acquire the original ZIP in a new private directory. Run the following in Bash.

```bash
set -euo pipefail
umask 077
cd "$(mktemp -d)"
gh api repos/infinri/Writ/actions/artifacts/16940016707/zip > cc-sec-01-6acb95f.zip
echo '32f8b7ee5f7ac67cca738a31ec11d51a13435f76c701f6db7446932069205db1  cc-sec-01-6acb95f.zip' | sha256sum --strict -c -
```

Return the ZIP through the private handoff. The workspace kit
`owner-handoff/reference-6acb95f/OWNER.md` includes the verifier, job-log
fallback and the frozen two-trial procedure on a reserved KVM host with
scheduler and physical-frequency telemetry. Source attribution and the original
hosted acceptance criterion remain open.
[Run 49666691673](https://github.com/infinri/Writ/actions/runs/49666691673)

### CO-DEP-01 closed

On December 15 the owner approved the exact WebAuthn serializer, distributable
and Cargo.lock at `38c2411102337a6a15fe5e870e6ce320e897befa`. The integration
branch fast-forwarded to that commit. The release dependency gate passed on
the integrated source with 261 external packages and zero problems. The four
D-065 shim graph fingerprints reproduced. [Dependency review and package hashes](M5-DEPENDENCY-REVIEW.md#co-dep-01-replacement-at-375ef4a) · [Hosted checks](https://github.com/infinri/Writ/commit/38c2411102337a6a15fe5e870e6ce320e897befa/checks)

### D-066 owner dispositions

[Decision D-066](DECISION-LOG.md#d-066--deployment-responsibility-acceptance-design-published-contracts-and-postgresql-m4-grants)
approves all three provider-neutral responsibility profiles, accepts ADR-0008 at
design scope, publishes the four reviewed M3/M4 schemas, and extends D-042's M4
grant authority to fenced PostgreSQL for conventional implementation. Actual
deployment people, operational evidence, protected credential admission and
independent qualification remain open. M5a and M5b stay held. M11 remains deferred.

The authoritative 174-row register is the sandbox workspace file
`Writ-V2-completion-inventory.md`. At decision review, 115 rows were
sufficient, two ordinary/open, 25 protected integration, 16 qualification,
ten independent, two decisions, zero contract review and four conditional.
This included CC-M2 on the accepted 73c2842 checkpoint evidence. On each
integrated candidate its original exact-source independence test still applies.
AG-00 and AG-M2 are sufficient. ENT-01 now awaits deployment integration,
in addition to the original 24-row preparation packet. ENT-06 remains a
protected integration. At the D-066 checkpoint, CO-DEP-01 and
ENT-02 retained their authenticated-input blockers. D-065 cleared the earlier
p521 finding. D-048 still refuses locked Chrono. D-049 expires at
2026-12-18 00:00 UTC. The exact job outcomes at 73c2842 belong to that checkpoint.

**D-066 conventional verification.** At `5724dee1ccf5eb4d18765ed026648fe0bf52c2d5`
the exact-commit coordinator package was assembled, verified against its test
provenance statement, scanned and installed in disposable PostgreSQL 17.12.
All 22 live Rust cases in the non-benchmark profile passed, alongside the SQL
and Python transaction checks. A sealed ordinary request crossed M4 challenge,
approval, single-use reserve/resume, permit dispatch, independent effect and
reconciliation. Role withdrawal between reserve and dispatch refused further
use; global subject withdrawal removed authority from a second enrolled scope.
The suite exercised grant, credential, subject and role withdrawal, scope and
privilege refusals, rollback, exact retry, restart and promotion of a physical
standby with the original primary offline. The verified backup retained both
M4 use links and two committed external effects; a damaged copy refused.
The joined storage fixture used a disposable verifier. The production WebAuthn
verifier separately passed five signed-assertion cases including counter
persistence, exact response recovery, stale counter, RP/origin and UV refusal.
Production channel wiring, actual isolated credentials, scope and human
admission, cutover, and independent multi-worker and hardware qualification
remain outstanding. Delegated, recovery and workflow-dependent authority
retain their existing prerequisites.

The four production schema files matched the reviewed bytes; D-066 records
their SHA-256 values. The docs check covered 119 Markdown files, 15 HTML files
and 21 schemas. The M6 mediation source binding was regenerated with its
prescribed disposable enforcement and lifecycle replay. Local PostgreSQL
log SHA-256: `c71140af151a661c9df46e80c57bd0ccc8d1acabad4959089abc7fc6f4709b55`.
The workspace evidence directory is `owner-handoff/d066-owner-engineering/`.

**Subsequent exact-source verification.** At `9740e9b` the native
dependency source rule refused the SQLite test's cross-crate path import.
`0969f207673022a5a8ada25264aab8a7db103de3` restores that fixture and keeps
the disposable verifier inside the PostgreSQL tests. The unchanged source
gate and both native Linux jobs passed. The packaged PostgreSQL suite passed
again, including the two durable M4 use links after physical promotion.

The production job at `0969f20` failed its original CC-SEC-01 step. The
local exact-source run retained identical decision, parity and fixed-order
broker outputs in all four phases. Its idle ceiling was 2,846 ns. The stopped,
crashed and loaded median p95s were 2,876, 2,885 and 2,996 ns. It exited 3.
The hosted run lists timing artifact 16639003266, SHA-256
`4bb65e542841c412d11d1b8e85d57a028586bd9daf0fcb0be5bad47ffcf67c24`;
its raw hosted samples were unavailable here. The kernel tree and original
driver match 73c2842. At the failed revision CC-M2 returns to Open; CC-M3
and CC-M9 retain their inherited timing condition under their existing
primary dispositions. This gives 114 sufficient and three ordinary/open at
that revision. Earlier passing results remain historical. Use the final
candidate's check results and named register for its disposition. The
existing reference-host procedure governs causal attribution; the available
measurements identify no specific production hot-path change.
[Exact source checks](https://github.com/infinri/Writ/commit/0969f207673022a5a8ada25264aab8a7db103de3/checks)
· [CC-SEC-01 procedure](M6-CLOSURE-CHECKLIST.md#cc-sec-01-conventional-acceptance)

### Earlier December 12 pre-SME engineering review

The exact final job states and named 174-row dispositions are tracked in the sandbox workspace inventory `Writ-V2-completion-inventory.md` and in the architecture branch commit checks. Neither a previous CI success nor a hosted job skipped after an earlier failure establishes the missing criterion.

The recovered architecture branch and remote matched at `946dc90d1a4c878584a11299bb5a3afb94c1bff2`. All six required and three native jobs on that revision passed. The sandbox-local evidence directory is `owner-handoff/pre-sme-946dc90/` beside the checkout. It contains the exact-commit job states, dependency gate output, authenticated input findings, joined browser evidence and raw CC-SEC-01 comparisons. Keep the saved qualification evidence and installation inputs.

**Control Center.** The installed hybrid gateway supplies six navigation areas, ten guided workflows, contextual help, scope breadcrumbs, current component health, typed destructive confirmation, refusal recovery and scoped receipt links. The paired interfaces cover cancellation of source imports and refresh, knowledge conflicts, filtered audit export and verification, scoped history, administrative receipts and security posture. The first-admin CLI preview and confirmation lead into issuer-bound Overview and Administration. The nine-member encrypted restore drill and scheduled stopped-owner backup cover retry, overlap, missed periods, tampering, source locks and receipt readback. Actual custodian scheduling and restore activation require a deployment. [Management operations](../../m9/management/README.md)

The integrated TLS browser exercise covered 139 rendered states with a positive response for each of 92 registered tasks. Keyboard navigation reached all 94 forms including uploads. Chromium with pinned axe found zero serious or critical violations in light and dark themes and zero overflow at 360, 768 and 1280 pixels. Incomplete axe findings remain available for human judgment. A separate exact-binary exercise covers the added 93rd task (scoped transition attempts), the current Overview and populated transition evidence. Results are retained in `cc-a08-attempts-axe.json`. The original 26 golden explanations and installed scoped seven-class search retain their prior evidence. Actual publisher-backed state changes, production human browser issuance, the ten-workflow manual keyboard and screen-reader walkthrough, the moderated eight-task study (at least five non-core participants, ≥80% success and SUS ≥70) and the zero-edit reference-hardware installation under five minutes remain open.

The final seven-page accessibility check reached all 95 keyboard forms including both uploads. No violations or overflow were found. Overview color contrast remained incomplete in both themes. The six other screens had no incomplete rules.

At integrated checkpoint `830dc99`, the hosted Rust workspace built, linted and tested. Its later M6 publication step refused a stale mediation fixture binding. The prescribed exact-source replay succeeded. The refreshed mediation seal binds `sha256:9ad3af69d452c709274446633825ac4a692b232e289a2b2469378ea651d41741` with the same required tests. All four named tests passed native replay. The host-coverage seal retained its original bytes. Both Linux native jobs reported RUSTSEC-2026-0662. The staged management files and current local binary passed browser, CLI, first-admin, installation and operational collection checks. Full delivery verification on both Linux architectures still requires a cleared dependency gate.

**Transition evidence.** The broker now records authenticated, scoped transition refusals with the underlying decision when observed. Ambiguous transaction outcomes retain their uncertainty. Successful promotions atomically record the authorization policy, digest of the consumed grant when required, evaluator and criterion bindings, resolved evidence digests and consumed attestation/signoff references in the receipt transaction. The CLI, API and HTML read separately pinned stopped-owner archives. The management owner matches optional captured AcceptanceRecord claims by scope and original request fingerprint. A model-assisted result is labelled as advice. The original AG presentation fixtures exercised 30 committed/replayed steps and 31 refusals across 50 applicable cases. A scoped refusal from the running broker was archived and read through all three interfaces. The affirmative broker and SQLite test bound actual evaluator evidence, recorded the active policy and preserved the receipt on replay. No authority can recover missing causal bindings from older code-only denials or attribute another project's evidence.

**Management independence.** The original protected CC-M2 and CC-M3 rows each included a conventional CC-SEC-01 obligation. The real kernel parity and broker closure cases ran during gateway stop, abrupt termination and concurrent load. The free-running SC-64 case produced both outcomes allowed by its frozen oracle. Complete decisions and receipts matched for both fixed orders under every gateway condition. The intermediate two-CPU run had a 2,935 ns idle p95 ceiling and median p95 of 2,866 ns stopped, 2,815 ns crashed and 2,916 ns loaded. On the integrated broker source the four functional comparisons passed again. Median p95 was 2,885 ns idle, 2,905 ns stopped, 3,096 ns crashed and 2,905 ns loaded against the measured ceiling of 3,046 ns. The crashed condition failed. Keep each verdict and its raw samples. CC-M2 and the inherited CC-M3/CC-M9 latency condition require a passing exact-source measurement. [Acceptance method](M6-CLOSURE-CHECKLIST.md)

**Externally blocked engineering.** ENT-02 still requires an advisory-cleared provider-neutral OIDC runtime, its package integration and regressions. Admitting a real issuer, privileged assurance policy and isolated service identity is separate. CO-DEP-01 release still refuses Chrono 0.4.45 (RUSTSEC-2026-0543) through the locked WebAuthn/serde_with graph. Ten previously authenticated compatible serde_with resolutions retained it. The current built p521 0.14.0 introduces RUSTSEC-2026-0662. Both development and release refuse it. The 0.14.1 patch is in range but lacks the authenticated index/archive and trial graph needed for D-064 review. Both RSA fixes stand. Resume on the consolidated authenticated acquisition or changed advisory data. D-049 expires at 2026-12-18 00:00 UTC. [Acquisition and mandatory reviews](REGISTRY-ACQUISITION.md) · [OIDC review](../../m10/oidc-review/README.md)

**Decisions and qualification.** D-063 covered the compatible management, archive projection, scheduling and conventional test choices. The five owner decisions remain ENT-01 (service boundary and accountable humans), AG-00 (ADR-0008 disposition), AG-M2 (production contract promotion), M5a-GATE and M5b-GATE. ENT-06 positive PostgreSQL grant construction requires a D-042 trust-boundary decision. Its grantless ALLOW path has conventional evidence. No protected authority was designated. The original M5a matrix retains 42 implementation-complete and six partial rows with authenticated evidence intake and verdict processing. All 48 require live qualification. Preserve 44 readiness cases, all 48 publication obligations, J-2/J-8, SR-06, independent observations and destruction verification. M5b retains installed issuer/ingress and current-head admission, the designated host, hardware authenticator, independent adapter review and evidence package. M11 stays deferred.

| Remaining integration IDs | Deployment or protected evidence required |
| --- | --- |
| ENT-03, ENT-04, ENT-05, ENT-06 | Deployed audit sources, signing and retention owners, protected release builder and signer, licence and provider selection, operational recovery objectives and cutover. Positive enterprise grant use also requires the D-042 authority disposition. |
| M6-RULES | Independent semantic dispositions before authorized legacy imports, an identified production enforcer and fixtures for each enforced rule. |
| CC-M3, CC-M4, CC-M5 | Designated management identity and clock, causally joined deployment audit, actual approval channel and step-up, observed adapter coverage, mediation labels and installed ingress. |
| CC-M6, CC-M7, CC-M8 | Signed policy, contract and pack publishers, registered evaluators and active enforcement. Authoritative holds, references, consent and session issuers, complete copy inventory, verified erasure and a surviving referring decision. |
| AG-M4, AG-M6, M4-07, CO-M6-01, CO-M6-02 | Real separated approvers and signers, policy/registry publication and revocation, governed quorum and scoped waiver authority. |
| M5b-03, M5b-04, M5b-06, M5b-07, CO-M5M9-01 | Verified M5a service and keys, installed adapter endpoints and ingress, independent lifecycle/current-head owners, paired adapter observations, designated pinned VM, protected credentials and custody. |
| CO-M4X-03, CO-M4X-04, CO-M4X-05 | Authorized retention, enforced capacity and tombstone signer, withdrawal of old ledger/effect owners and verified recovery cutover, J-2/J-8 service drain and ownership transfer. |

The 15 qualification rows remain ENT-07, AG-M12, M5a-04/05/06/07a/07/09/11/12/14, M5b-09/12 and CO-M5-01/02. They retain the hardened deployment and evidence package, AG campaign, VM isolation, key, snapshot, runner, file effect, shutdown and publication qualifications. The ten independent rows remain M0-01d (288 rule dispositions), M0-01e (isolated hook outcomes), M0-05a and REL-01 (attributable golden/scenario review), SR-06, M5-SR06 and M5b-08 (designated live host), M5b-10 and CO-M4X-02 (real hardware/browser boundary) and M5b-11 (independent security review). Retain ENT-08, RM-01, CC-E and CO-HR-01 under their original conditional triggers.

## Prior checkpoints from December 9 and earlier

### Final ten ordinary requirements after 7b4e811

The original named register contains 174 requirements. At 7b4e811 all six required hosted and three native jobs passed. The starting register assigned 111 rows to sufficient, ten to ordinary engineering, 19 to protected integration, 15 to qualification, ten to independent observation, five to decisions and four to conditional obligations. The current register has **112 sufficient, three open, 25 protected integration, 15 qualification, ten independent observation, five decisions, zero contract review and four conditional**. The three open rows are ENT-02, CC-M9 and CO-DEP-01. External dependency failures still count as open. Each transferred row retains its original full acceptance criteria.

| Row | Implementation and conventional stopping evidence | Outstanding original dependency |
| --- | --- | --- |
| ENT-02 | Scoped registrar and verifier, OIDC code exchange with PKCE, MFA assurance checks, linked enrollment, revocation, nonce and session binding passed against disposable TLS and PostgreSQL authorities. | The evaluated OIDC distributions carry unresolved advisories. A shippable reviewed runtime and a deployment-admitted issuer, assurance policy and service isolation are required. [Runtime review](../../m10/oidc-review/README.md) |
| ENT-06 | Sealed grantless ALLOW crossed an authenticated broker, fenced PostgreSQL work and an independent transactional effect target. Contention, failed effects, reconciliation, interrupted authenticated work and physical replica promotion were exercised. | Positive enterprise grants need the D-042 trusted grant constructor extended to PostgreSQL or an independently approved equivalent. Production cutover and human approval custody require owner admission. [PostgreSQL transaction boundaries](../../m10/postgres/README.md) |
| CO-PROP-01 | Sufficient at property-test scope. Generated same- and distinct-key operations, concurrency, transaction faults, uncertain outcomes, recovery and distinguishing mutants exercised independent coordinator and sink databases. | Deployments must admit the effect owner and its separate authority to fence a prior epoch, drain effects and acknowledge the exact successor durably after connection loss. No production sink has been selected. |
| ENT-03 | Scoped holds serialize with expiry. Signed range commitments and encrypted exports survived restore. Eight enterprise identity/key lifecycle facts are traced to their source. Wrong recipients, altered sources and mismatched pins refused. | Retention policy ownership, deployed export sources, independent signing and actual key custody. [Audit and retention](../control-center/audit-and-observability.md) |
| CO-M4X-03 | SQLite independently authorized range compaction preserves refusal counts and permanent history. Both anonymous persistence paths serialize space admission with their final write. At one byte of headroom only one concurrent request added a refusal. Subsequent refusals left the store sizes stable. | Production signing, installation capacity and retention policy, and the ingress boundary for distinguishing clients. Historical undated denials stay ineligible for expiry. |
| ENT-04 | Both Linux architectures assemble source-bound local and enterprise images, file and component SBOMs, notices, corresponding Cargo sources and platform attribution. A disposable signed recipient exercised installation, patch and rollback of the compiler and a complete PostgreSQL schema package. | Protected builder, signer, release approval, final distribution/licence disposition, selected deployment providers and live cutover. [Packaging and recipient verification](../../m12/migration-fixtures/README.md) |
| ENT-05 | A local common cut covers broker, effects, snapshots, Recall, management and publication state. Four independently encrypted catalog captures held their writers across the primary capture. Deleting all seven source databases yielded 544.77 ms from capture start to loss and 885.64 ms from loss to verified staging, with zero intervening commits. The PostgreSQL ledger, independent effect store and Neo4j restored from a common cut after source loss. The measured follow-up recovered zero intervening commits, 12.886 seconds from capture start to simulated loss and 19.798 seconds from loss to verified stores. | The deployment owns RPO, RTO, SLO, custody, accountable access/change/incident exercises and reactivation. [Recovery operators](../../m9/README.md) |
| CC-M7 | The source owner checks holds and open references, schedules deletion, permits seven-day undo, resumes erasure and reconciles Recall and graph state. The source-referring decision record and audit chain survived readback. | Deployed authoritative holds/references, complete custody and coverage, media erasure, independent publication and erasure qualification. |
| CC-M9 | Scoped management operates through the TLS gateway and CLI. Search met the original reference workload at 0.954052 s nearest-rank p95. Installed workflows exercise administration, scoped contracts and pack inspection, alerts, audit exports, key custody, first administrator commissioning, source import/refresh, signed migration previews and recovery staging. All 26 original M0 golden outcomes were checked in the authenticated browser. The executable ten-group CLI/API report distinguishes matched operations from protected positive paths. | Signed production mutations, issuer-bound human sessions, supported restore and human acceptance retain their assigned authorities. Consult the current parity evidence before closing the original beta workflow criteria. [Management operations](../../m9/management/README.md) |
| CO-DEP-01 | The release graph and authenticated advisory disposition were compared with the prior review. | RUSTSEC-2026-0543 lists no fixed Chrono version. The locked WebAuthn → serde_with → Chrono 0.4.45 edge has no reviewed compatible advisory-clearing selection. Resume on changed advisory, lock or authenticated dependency evidence. |

M5a remains at 42 implementation-complete, six partial with authenticated intake and verdict processing, and 48 awaiting live qualification. The 44-case readiness gate, 48 publication obligations, J-2/J-8 and SR-06 remain in force. M11 is deferred. No SME involvement or release action was initiated.

### Prior ordinary engineering after 82b7f18 · December 8

The starting source was `82b7f189342a6578fefaba666b085f38b988bb0c`.
Its six required jobs and three native jobs passed. The named task register
contains **174** unique IDs. **111 sufficient, 10 ordinary, 19 protected
integration, 15 qualification, 10 independent, five decisions, zero contract
review and four conditional**. The original 174 register IDs are retained.
TASKS.md also contains M5a-03 in the M5a milestone. Its probe and VM obligations
remain under their existing gate outside this register.

**CO-M4X-01** is sufficient for requests with an authenticated chain, its
assigned scope under M5-START-PLAN §6.2. At `31132e7` the host sealed the full
ordered ancestry and the lifecycle issuer separately attested its fingerprint.
The owner checked each ancestor and leaf principal and agent at the human
approval and signoff boundaries. It refused changed or incomplete source
sets, signer conflicts, inherited grants and stale ancestry. A separately
admitted presenter could consume an exactly signed contribution once.
After restart, replay returned the original result. The service composes
these transactions behind its existing deployment and reconciliation checks.
The exact-source fixture replay is retained at `e60af7a`.
[M5b engineering inventory](M5B-COMPLETION-INVENTORY.md)

**M5b-06** moves to integration. The installed positive case needs the admitted
lifecycle issuer, an independently held current head, verified M5a-05 keys,
M5b-03 ingress and the J-2/J-8 listener disposition. The real socket refused
an unverified deployment. Independent proof and boundary review remains M5b-11.

**CO-M4X-04.** The stopped-writer operator can stage, verify, retry and
prepare a successor for an authentic historical refusal from either SQLite
v6 or v7. The review candidate retains the original request, refusal, grant,
uses and receipt bindings. The positive path uses fresh broker evaluation,
the authenticated approval page and a new ceremony. It checks exact retry,
concurrent finishes after an uncertain commit, grant revocation between
reservation and dispatch, and refusal of the historical grant. The installed
lookup now preserves the writer epoch, original database bytes, and committed
WAL contents. It refuses a held owner or wrong scope. This repaired a real
defect that had made a repeated preparation differ after a read. Sources
`c9c22cd`, `c5b3be9`, `043fa26` and `9b81520` carry that evidence.
The normal installed service rejects the review schema. The production
successor changes the approval identity binding, and a separate candidate
with the same ledger identity has an independent owner lock. D-063 requires
owner disposition and coordinated withdrawal of the old authority with its
effect, receipt and snapshot stores before installed migration. [Operator recovery](../../m12/migration-fixtures/LEGACY-APPROVAL-RECOVERY.md)

**CC-M8** moves to integration, with CC-M01 through CC-M04 implemented at
their ordinary service scope. The selected hybrid reads the real SQLite
authority and authenticated Neo4j graph. Its depth-two default and 200-node
limit were exercised. Source, confidence (including absent and zero),
consent and retention survive the scoped read. Corrections create an
explicit successor under separately admitted consent. Archive, restore,
seven-day removal, undo and expiry have durable outcomes. A fresh process
returned the original steward’s receipt, without running the mutation.
Foreign scopes, another steward, revoked grants and withdrawn M7
admission refused access. A committed source-purge input marked citing
revisions, removed 203 graph relationships and fenced stale reinsertion.
These are conventional results on `a0169f9`, `08debe5` and `d51a88d`.
The deployed human session and consent issuers, and a real referring
security decision whose chain survives actual source and memory deletion
(CC-SEC-09), remain prerequisites. The signed promotion currently binds
evidence digests, without choosing a specific source observation or Recall
store, memory and revision. [Recall owner and integration](../../m8/README.md)

| Ordinary row | Engineering demonstrated | Remaining stopping condition |
| --- | --- | --- |
| ENT-02 | The local authenticated management entry point checks the opened credential descriptor. Installation logging pins a current human grant to its exact installation, tenant and project. Wrong scope, revoked grants and caller-selected installations refused. | ENT-01 must identify the supported enterprise issuer, privileged MFA, enrollment, current scoped roles and offboarding authority. D-040 O-1 assigns WebAuthn to the local profile. The enterprise service and cross-worker isolation still require implementation and verification against the admitted authority. |
| ENT-03 | Scoped PostgreSQL broker ranges and stopped SQLite approval, workflow and administration ranges have re-verifiable digests. Readback on a broker-created v7 ledger corroborated protected promotion, consumption and admin provenance; absent historical timestamps and ordering IDs remain unknown (`afd1293`). An auditor can export scoped grant changes to a pinned head. The owner catalog now prevents replacement and backfill behind that head, including on existing catalogs upgraded without rewriting history (`62684ed`). | Additional security-event owners, independent integrity anchors, hold-aware authorized retention, encryption and protected key rotation/restore. |
| ENT-04 | The native Linux delivery recipe includes the service, compiler, stopped lookup, management CLI, Python operators and owner schemas. The compiler installs from the archive. The recipient stages and rechecks a signed, source-bound native delivery before activation. The release assembler distinguishes observed Python startup modules from supplied standard-library sources and their native library and package-licence inputs (`5bf9b5c`). The installed Recall read helper and the management binary were exercised together on a real scoped SQLite store (`6435d95`, `b39073e`). At `911994a` the Linux archive includes the ten committed third-party licence texts referenced by its notice document, including the MPL terms for the corresponding-source offer. Both native Linux jobs generate the CycloneDX file inventory from the verified staged archive. | Complete the supported profile inventory and licence dispositions, protected signing, release dependency check and installed patch/rollback drill. The enterprise release also needs its admitted service and providers. |
| ENT-05 | The installed auditor exports grant history to a fixed head and verifies it offline. The roster preserves installation identity. After two grants to the same subject for the same role, revoking one installation left exactly the other, including after export and independent readback (`717c78b`). The installed operator compares the recovered grant history with an independently pinned export under the current scoped auditor authority. An earlier or divergent recovery, extra events and current credential or role revocation refused. Historical installation identity is reported only where recorded (`71fe2b0`). | Accountable access/change/vendor reviews, incident/restore/upgrade exercises, and recorded RPO, RTO, SLO and retention. Current backup staging handles a fixture ledger, snapshot and audit set. A recoverable encrypted capture of the supported stores needs the independent effect and graph stores, separate key custody and a common continuity check. |
| ENT-06 | Real PostgreSQL 17.12 refused a stale multi-worker reconciliation set atomically under the writer fence (`e94c4f2`). Staging preserves all 42 SQLite v6 or 45 v7 tables. A v7 SQLite ledger from the broker and its separate durable effect store produced an identical archive on replay. PostgreSQL preserved the observed outcome, request fingerprint and original-to-target permit mapping (`6256526`). Ordinary PostgreSQL pending approval now checks the scope, policy, timestamps and digest of the displayed request and refuses delegated or recovery contexts. PostgreSQL 17.12 verified replay across restart (`50d76be`). The admitted writer now expires ordinary requests at the persisted trusted time floor. Two competing maintenance sessions, the exact nanosecond deadline, atomic rollback on missing audit and restart readback passed on PostgreSQL 17.12 (`ae9b48e`). | Enterprise human challenge, grant and revocation transactions, protected promotion, and cross-worker dispatch fenced at the independent effect owner through connection loss. The local WebAuthn verifier and PostgreSQL infrastructure login do not supply an admitted enterprise enrollment or revocation authority. The migration observations grant no execution authority. |
| CC-M7 | Scoped document/repository import records the chunk version, origin, producing principal and digest. Curator metadata and classifications are versioned and audited. Health reports failures, conflicts, duplicates and policy staleness. The inspector shows eligible candidates, filters, ranking and abstention. Archive/restore, staged refresh and reindex exercise the real publication and scope fences (`ff3a36f`, `6f6f9a3`, `beb15ed`). The authenticated curator can now preview deletion impact across the selected and registered catalogs, the scoped Recall store and authenticated Neo4j. The preview counted shared chunks, retained copies, dependent memory revisions and graph edges. A missing registered slot or an excessive request refused the whole preview (`efd54e9`). | CC-K05 still needs the destructive owner, fresh human step-up, hold and required-evidence checks, the seven-day grace period and undo, fenced erasure across retained content and indexes, and a complete reconciliation against the graph, Recall and surviving decision audit. The independently judged V1 retrieval gate remains separate. |
| CC-M9 | The scoped API/CLI and shared hybrid render knowledge, Recall and steward previews. Installation admins preview and apply versioned logging settings. The same installed CLI consumes them for its knowledge, Recall, access and settings operations with two fixed sinks. A mandatory audit failure prevented the mutation, and retry recovered the original receipt (`57f60d3`). The installed audit command also searches, explains and renders actual committed draft receipts and scoped replica events. An interrupted dispatch displayed UNKNOWN_RECONCILE, with foreign-project rows and unapproved payload fields excluded (`f6e85fc`). CC-G11 and CC-UX-05 now cover all 15 admitted management API error codes. JSON and the selected hybrid supply cause, recovery and offline help. A denied installed read and an unavailable policy service rendered their topics in Chromium 156 (`05518cc`). | Complete the remaining tier-B service workflows, browser transport bound to admitted human sessions, supported restore and release integration, and the applicable security and independent human UX gates. |
| CO-M4X-03 | The SQLite owner closes bounded, scoped approval, workflow and administration ranges on stopped v6/v7 stores, including committed WAL. Exact retry and predecessor readback bind the original approval commitments and the recorded workflow/administration references. Separate chains preserve historical approval bytes (`718a3ae`, `afd1293`). Expiry processes outstanding requests and challenges in pages of 64, preserving the single fenced transaction and its recorded order across the page boundary (`a3a737a`). | Additional eligible history, authorized hold placement/release serialized with expiry, independent tombstone signing, safe challenge/registration compaction, and bounded growth under sustained local load. [Audit retention boundary](../control-center/audit-and-observability.md#retention-implementation-boundary-for-co-m4x-03-and-ent-03) |
| CO-PROP-01 | The single-worker M5a-10 result stands. A real independent SQLite effect-store regression returned false success for an observation of the wrong permit before `14a9aa2`. The fix retained uncertainty and recovered exactly once on the matching observation. Source-bound mediation replay is retained at `b39de40`. | The PostgreSQL takeover transaction can complete between a prior worker’s permit verification and its independent SQLite effect commit. Permit v2 carries no authenticated owner epoch. Establish sink-side scope/epoch admission, drain and durable takeover acknowledgement, including connection loss, before exercising real multi-worker fault groups, serialization and distinguishing mutants. |
| CO-DEP-01 | Fresh OSV gates checked all 274 locked packages. Development reported zero problems. Release refused only Chrono 0.4.45 (RUSTSEC-2026-0543). The locked edge is WebAuthn 0.6.2 → serde_with 3.24.0 → Chrono. The lock is unchanged from 82b7f18. | The December 8 live advisory still lists an introduced range with no fixed version. No authenticated compatible advisory-clearing upstream selection is present. A compatible selection or a separately reviewed authentication change, mandatory security review and a passing release gate remain required under D-049/D-064. |

The D-063 review of ENT-06 and CO-PROP-01 identified the decision needed
for safe takeover. J-3 permit/2 authenticates the request and its scope.
The effect adapter can apply an individual permit and report its outcome.
The PostgreSQL takeover owner commits the predecessor, successor and
accounting state. No admitted production sink currently authenticates the
epoch transition, fences the previous worker, drains its in-flight effects
and durably acknowledges that drain for the successor to read after
connection loss. The owner must assign the sink identity and authority
before that path can be implemented and exercised. The two rows remain open.
[Permit](../../broker/src/permit.rs) · [Effect adapter](../../broker/src/effects.rs) · [Takeover](../../m10/postgres/enterprise_accounting.sql)

M5a-12 remains at **42 implementation-complete, six partial and zero
live-qualified**. All six have authenticated evidence intake and verdict
processing. The 44-case readiness and 48-row publication criteria stand.
The specialist-dependent producers, independent observers and protected live
measurements are recorded in the [M5a qualification handoff](M5A-SME-QUALIFICATION.md).
No SME engagement or governed cutover took place. M6 and M11 retain their
previous stopping conditions.

### Prior requirement closure from 31473ea (December 8)

The starting branch and remote matched `31473ea717b513efc6afb19f4c2518849d304a9a`.
Its six required hosted jobs and three native jobs passed. The protected Pages deployment failed separately.
[Required run](https://github.com/infinri/Writ/actions/runs/48084775122) · [Native run](https://github.com/infinri/Writ/actions/runs/48084775159)

| Named requirement | Stopping evidence and scope |
| --- | --- |
| CO-M7-01 | The broker resolves authenticated evaluation and runner contribution digests in the sealed scope and holds both admission and catalog fences through the SQLite promotion commit. A cross-crate rehearsal used the concrete M7 resolver and SQLite broker. Missing membership, a foreign scoped catalog containing both digests, and restoration of an older authentic checkpoint all refused with workflow revision 1 preserved. Admitting the exact complete generation allowed revision 2 and durable replay. The production root lock and D-051 labs retain their approved graphs. [Catalog](../../m7/evidence-catalog/README.md#evidence-at-protected-promotion-co-m7-01) |
| V2-TEL | The built local lexical reader's process workload passed with zero proxy requests and zero transmitted packets in the isolated network namespace. Controls exercised the denied proxy and direct IPv4 and IPv6. The named V2-TEL step passed on published source `06c11f0`. Verify the step again on the final branch tip. [Egress gate](../../m7/evidence-catalog/check-egress.py) |
| M5b-01 | Lead review accepted the proposed HostAdapter development contract on the pinned schemas and normalizer/kernel fixtures. Unknown tools, labels and attempted promotion meet §6.2. The live observed coverage matrix belongs to M5b-03/08. [M5b inventory](M5B-COMPLETION-INVENTORY.md) |
| M5b-03 | The trusted create-only handler uses the registered root, admitted connection, verified snapshot and reconciled broker. Real SQLite exercises scoped receipts and replay. Running rejects missing, ambiguous and unverified routes. Completion requires integrating the verified M5a-04/05/09 service, keys and approved filesystem root, J-2/J-8 listener disposition and observed coverage on the pinned host. |
| M5b-07 | Reviewed the staging preflight and evidence template. The dry-run tests hash the checkout and four staged inputs and refuse substitutions. Its next step is to rehearse the installed M5b-03 adapter with the admitted M5a-03 guest and actual pinned host artifacts. The row remains open for integration. |

**M5a-12.** The inventory now has 42 implementation-complete and six partial rows.
Zero are diagnostic-only or missing. All 48 await independent live qualification.
The consumer checks signed observations against the independently admitted plan,
parent and child attempt, and individual case. Publication requires the full
48-row report and separate destruction, attribution and merge-blocking evidence.
Governed cutover still requires the 44 readiness cases. The [row criteria](../../m5/containment-ci/guest/ROW-QUALIFICATION.md)
and [specialist handoff](M5A-SME-QUALIFICATION.md) name the six outstanding producers.

The 174-row inventory started at 107 sufficient and 18 ordinary. Its current
counts are **110 sufficient, 14 ordinary, 16 integration,
15 qualification, 10 independent, five decision, zero contract review and four
conditional**. M5b-03 and M5b-07 move to integration. M5b-01 closes the previous
contract review. The remaining ordinary rows appear below.

| Rows from the original ordinary inventory | Stopping condition still open |
| --- | --- |
| ENT-02 | Integrate supported-profile SSO, privileged MFA, role revocation and tenant isolation. ENT-01 supplies deployment scope and accountable identities. |
| ENT-03 | Integrate authorized audit export and key lifecycle with protected retention, holds and deletion. Exercise corruption, redaction and rotation with the designated authorities. |
| ENT-04 | Assemble the entire selected distribution, cover shipped dependencies and licences, verify signed provenance and exercise patch and rollback under the protected release identity. |
| ENT-05 | Complete operational controls and verify access/change reviews and recovery with accountable operators, recorded RPO, RTO, SLO and retention. |
| ENT-06 | PostgreSQL needs the current approval decision, challenge, grant, revocation, ingress-key and promotion facts inside the broker's reserve and dispatch transactions. Staged historical streams cannot authorize use. Then qualify real multi-worker effects, fencing and recovery. |
| CC-M7 | Complete authenticated knowledge administration and the CC-K01–K07 workflows, including current source, policy and generation controls. The independent original V1 retrieval inputs and judgments remain separate quality obligations. |
| CC-M8 | The management service needs scoped memory-steward authorization held through commit, bounded graph/list views, sourced confidence with legacy handling, correction and archive lineage, and consent/retention-aware deletion that preserves referring audit history. Verify CC-M01–M04 and the designated security tests. |
| CC-M9 | Deliver all applicable tier-B management workflows and local service integration. Authenticated operations, restore, all beta security tests and human usability observations remain. |
| M5b-06, CO-M4X-01 | Bind a versioned request and proof to an admitted lifecycle issuer, realm and generation. Order grant, approval and signoff separation with every authenticated member at use time. Missing authority must continue to refuse. |
| CO-M4X-03 | Enforce hold-aware retention of eligible data under the authorized audit expiry policy, with durable replay, denial, grant and ordering evidence. Verify bounded growth during sustained local load. |
| CO-M4X-04 | Implement and review the versioned successor request/storage identity and all broker, ceremony, revocation and replay consumers. Rehearse the stopped-writer migration, independently authorized fresh ceremony, refusal replay and interruption without rewriting prior grants. |
| CO-PROP-01 | The single-worker filesystem model is covered by M5a-10. Exercise per-operation effect-store failures, serialized recovery and distinguishing mutants against the M10 multi-worker broker/effect path once its transactions exist. |
| CO-DEP-01 | Obtain a compatible reviewed upstream resolution for the remaining locked Chrono finding, or the separately reviewed authentication change, and pass the release dependency checker. |

Owner operations include admitting the exact guest, source, observer and signer
identities, assigning the console and exclusive physical authenticator, and
providing the protected publisher, merge-block observation and rollback.
The designated specialist owns the measurement methods and independent
observations. Separate reviewers own the 26 oracle verdicts and 288 rule
dispositions. Enterprise scope, real operator rehearsals and final release
sign-off retain their assigned authorities.

The first integrated CI run on `06c11f0` passed V2-TEL and failed the M6
publication check because the mediation fixture named the prior implementation.
The official disposable replay exercised its four named tests, the lifecycle
and enforcement suites and both host contract suites under the pinned Rust
and schema tools. The reviewed replacement mediation digest is
`sha256:f486acb26ddfb818d24457b37e1868a2aea8ca9f79a266f6854adbb4c2857ed2`.
The source manifests, expected test identities, host-coverage record and D-051
dependency graphs retain their approved values. The correction requires its
own exact-source verification. [First integrated CI](https://github.com/infinri/Writ/actions/runs/48104991594)

The integrated development dependency check passed with zero problems across
the 274-package lock. Release mode found one problem, RUSTSEC-2026-0543 on
locked Chrono 0.4.45. The local network rule denies index.crates.io. No registry
exception, D-049 renewal or production admission was made. D-047, D-049,
D-050, D-051, D-063, D-064 and the M11 deferral remain in force.

### Prior checkpoint at 31473ea · requirements-driven implementation after D-064

Starting point `00ba379baa0281a2df528eca70ce34ae170a9f9c`. The closure inventory contains 174 named rows. At this checkpoint the dispositions remain 107 sufficient, 18 ordinary engineering or conventional testing, 14 protected integration, 15 qualification or evidence packages, 10 independent review or observation, five decisions, one contract review and four conditional. The changes below close specific parts of those rows. No whole ledger row changes disposition.

**M5a-12.** The 48-row implementation inventory is now **42 complete, five partial and one diagnostic-only**. No row has live qualification. The 44 readiness and 48 publication requirements stay in force. Previously, treating the remaining six rows as solely a specialist handoff deferred ordinary validation that could be done safely. Commit `2d2697f` supplies the following passive processing and retains the outstanding measurement boundaries.

| J-9 row and previous state | Ordinary implementation verified | Updated state, outstanding producer and implementation stopping condition |
|---|---|---|
| P-FD-POSITIVE · diagnostic only | The ordinary collector retains the job and attempt identity. At seed/matrix and stopped-report boundaries the paired validator binds release pins, invocation, exact real exit, finished fields and teardown to the post-start comparison. The regression rejects a substituted invocation, missing comparison and differing paired inputs. | **Partial.** The authorized specialist must supply the actual post-start comparison collector for the approved instance, including the independent status and cleanup observations. A passing record parser alone cannot provide those values. |
| P-FD-CONTROL · partial | Fault report validation checks both distinct trial identities, inherited descriptor origin, fault-build identity and the changed finished result. Signed reports with missing observations fail before publication. | **Partial.** The separate fault-service producer must integrate both reviewed comparisons. The existing local inherited-descriptor test covers only its stated process boundary. The restricted fault operation and independent measurements stay with the SME. |
| P-JOB-DENY-POSITIVE · partial | The ordinary capture retains parent binding and host namespaces. Passive checks recompute scoped release, endpoint, process, cgroup, syscall and residue facts against a separately observed comparison. The test suite distinguishes evidence shape from trusted observation. | **Partial.** Close implementation when the authorized comparison producer supplies exact subject, target and execution context through reviewed provenance and the ordinary path consumes those inputs. The current signed report and independent destruction receipt cannot establish them. |
| P-JOB-DENY-CONTROL · partial | The case-specific verifier checks the loose canary, changed label and all seven locations, including per-trial identity and restoration. The real publication path refuses an uncorroborated signed child report. | **Partial.** The SME must integrate the approved differential producer and independently observed target/restoration readbacks. The standalone one-location diagnostic cannot represent these controls. |
| P-LAUNCHER-ADMIT-POSITIVE · partial | Storage observation spans both inventory samples around the root and request refusals. Configured-peer checks establish the same actual socket identity. Existing 13 request checks remain. | **Partial.** A reviewed producer must provide the genuine ordinary-endpoint overflow refusal and continuous process/cgroup observations sufficient to exclude a transient job. Then the complete predicate can credit the row. Passive validation is permissible; engineering must not manufacture the overflow at the protected endpoint in the development sandbox. |
| P-AGENT-DESKTOP-POSITIVE · diagnostic only | Positive component checks bind the enrollment receipt to this boot, attempt, browser, service, ledger and device. File and memory-backed write snapshots validate their actual backing objects. | **Diagnostic only.** The owner supplies the designated console, physical authenticator and offline platform provider. The SME needs complete session-lifetime write coverage and actual human-access/agent-denial evidence at the credential store. No general restriction on desktop evidence processing prevents this work; only snapshots and virtual enrollment are available here. |

The first four rows require a reviewed independent comparison producer. The validators can be conventionally tested before live data exists. Publication needs genuine bound observations, destruction, attribution and merge-blocking evidence. Run the actual approved guest and fault procedures only at their existing gates. [Manifest inventory](../../m5/containment-ci/guest/MATRIX-INVENTORY.md) · [Formal row criteria](../../m5/containment-ci/guest/ROW-QUALIFICATION.md) · [Specialist handoff](M5A-SME-QUALIFICATION.md)

| Closure row | Implementation and conventional verification | Stopping condition and remaining gap |
|---|---|---|
| M5b-03 | `fe271ca` prepares and seals an existing create-only control against admitted peer scope, root policy, verified immutable snapshot membership and exact source bytes. Pinned Rust 1.99.1 service library and socket suites and strict Clippy passed. A real socket test still refuses general write dispatch with no receipt. | Trusted preparation met. Production root/endpoint selection and broker dispatch require verified M5a-04/05/09 and J-2/J-8 disposition. M5b-06/CO-M4X-01 also need an approved lifecycle issuer, persisted realm/generation bindings and transactional relying parties. The live integration is open. |
| CC-M7 / CC-K02, K07 | `3d1deb7` exposes scores, eligible count, applied scope/budget and abstention through the installed pinned reader. Conventional Cargo, Clippy and real reader checks passed on a 500-record checkpoint. | Installed bounded inspection met. Authenticated knowledge administration, remaining knowledge workflows, original V1 runtime inputs, independent judgments and quality parity remain open. CO-M7-01 requires a current catalog/restore fence through the M3 promotion transaction. |
| CC-M8 / CC-M02 | `ae86826` reads one visible record with provenance, consent and retention from an actual scoped SQLite transaction. The local port and CLI apply generation, lifetime and byte limits. Python regressions passed; four live Neo4j cases were skipped in this environment. | Scoped local read met. Confidence is unknown in the v1 store. Deployed identity, authoritative time, graph/management integration, recovery and independent erasure qualification remain open. |
| CC-M9 / CC-AD10, CC-SEC-05, CC-UX-08 | `00e7c4d` exports the same allowlisted redacted diagnostics through the installed CLI, HTTP API and downloadable UI. Installed process regression checks include a canary, exact output parity and both staged databases. | The offline diagnostics operation met its criterion. Full tier B workflows, actual authenticated administration, protected restore, parity and human acceptance remain open. CO-M4X-03 must retain replay/ordering evidence and respect retention and legal holds. |
| ENT-06 / M10 target migration | `2a25287` converts historical approval requests and their creation events in the same fully verified PostgreSQL stage. Real PostgreSQL 17.12 exercised exact replay, full source readback, rejection and both new streams. | Historical approval-request projection met. Actual issuance, decisions/challenges, grant and revocation lineage, admitted target baseline/fencing, reservation and effect safety still require implementation and qualified integration. |
| ENT-04 / M12 release assembly | `15b7b19` assembles reviewed delivery files with pinned digests, paths and modes and emits their CycloneDX inventory against a reproduced archive hash. Two retained native builds produced the same two-executable payload. Migration/release tests passed. | Production assembly for a reviewed regular-file list met. The complete release profile, all shipped runtime inputs, complete SBOM and license closure, signed provenance, protected migration/revert and owner sign-off are outstanding. |
| CO-DEP-01 | D-064 retains its 274-package lock. The reviewed candidates leave Chrono unbuilt via serde_with; the authenticated upstream inputs cover no compatible advisory-clearing selection. | Release dependency gate remains blocked on RUSTSEC-2026-0543. Reopen on a compatible reviewed upstream resolution or the separately reviewed authentication change. No exception renewal or enforcement change. |

M6 compiler and worksheets, historical startup investigation, retrieval parameter tuning and curl-loader diagnostics received no additional implementation. M11 stays deferred. Independent review of the 26 oracle cases and the 288 rule dispositions retains its assigned authority. Exact-source hosted and native CI attach to the branch tip.

### D-064 dependency integration

The owner approved the exact combined development candidate after the closure
sprint below. The permanent branch now uses the reviewed 274-package lock
`3acfcb83a49132b4a7bf4ef90e04e543abf6cfd7b6cb2cbb739d0d89591cddd7`.
Both RSA findings cleared. Release remains blocked on locked Chrono 0.4.45.
D-049 remains confined to its original built-shim profile and expires at
2026-12-18 00:00 UTC. Use the actual branch tip and its own CI for recovery.
[Owner decision](DECISION-LOG.md#d-064--owner-approval-for-the-exact-combined-rsa-and-mcp-development-lock)
· [Dependency evidence](M5-DEPENDENCY-REVIEW.md)

### Closure sprint from 7a249310

The initial clean checkout and the live permanent branch matched
`7a2493102cbdcd6a89a7b0525d9f658fc9931e2c`. Its [required CI](https://github.com/infinri/Writ/actions/runs/47943710376)
passed. Use the current remote SHA and its own workflow results on recovery.
D-047, D-049, D-050, D-051, D-063 and the M11 deferral remain in force.

Three simultaneous agents covered M5, M8/M10 and M7/M9/M12. Later cycles
included independent dependency and writer review. The lead ran candidate
compatibility and security review, M6 registry tests, artifact integration,
PostgreSQL conversion, scoped Evidence 2.0 serialization and hosted CI.

| Milestone | Independent engineering and conventional tests | Environmental, protected, independent and owner gates |
| --- | --- | --- |
| Dependencies | All four shim graphs and the lock reproduced for each profile. Each trial passed the four-package compatibility suite, documentation retry and strict Clippy. Both directions of WebAuthn credential and in-flight ceremony exchange passed. | Owner is reviewing the eight exact licence dispositions and authentication dependency changes. The combined trial remains release-blocked on locked Chrono. The branch retains its original approvals and D-049 expiry at 2026-12-18 00:00 UTC. See the [security review](M5-DEPENDENCY-REVIEW.md). |
| M5a | First failure reason survives watchdog retries. The inventory is 48 total, 42 implementation-complete, four partial, two diagnostic-only, zero missing. All 48 await live qualification. | Six unfinished rows require authorized specialist implementation or measurement. Keep the 44-case readiness and 48-row publication gates, designated guest, separately observed destruction and protected publisher. The [SME handoff](M5A-SME-QUALIFICATION.md) owns the methods. |
| M5b | Restart discovers pending requests by namespace. A checked lifecycle mutation and workflow fact can commit or roll back together. The installed Linux curl launcher verified the pinned interpreter and libraries; two trust-bundle generations exercised rotation and rollback. | The actual tokenizer, authoritative framing and vectors, authenticated per-attempt final usage and lost-response reconciliation require a supported provider contract. The reviewed writer and delegation proof still need authenticated service binding. J-2/J-8, SR-06, the M5a foundation, physical authenticator and independent data-egress review remain open. See the [completion inventory](M5B-COMPLETION-INVENTORY.md). |
| M6 | Current independent engineering and preparation exhausted. 18 fresh registry tests passed. The existing 288 rule identities and 30 worksheets retain their historical reproduction record. | Independent semantic and enforcement adequacy, governed publisher trust and ingress, live enforcement, causally ordered audit, quorum and waiver verification, and authorized legacy import remain open. [Checklist](M6-CLOSURE-CHECKLIST.md) |
| M7 | Streaming index construction enforces the posting cap; 288 frozen-case comparisons retained the prior result identities. Scoped export verifies original evidence bytes and recorded observation before emitting an unverified Evidence 2.0 context record. | Ambiguous, symptom, document and negative-query quality and independently judged representative cases remain open. Exact V1 replay needs the original model/tokenizer and runtime, or an authenticated byte-identical source. A baseline substitution requires formal owner disposition. [Recovery evidence](../../m7/retrieval-harness/README.md) |
| M8 | The Rust writer handles import/reconciliation, revocation, retention/deletion, durable receipts and fenced projection delivery. Fresh tests compared state and ordered receipt digests with the Python writer and exercised the real Neo4j service. | The v1 store still hashes the complete image. Enterprise scaling and representative multi-worker recovery remain engineering work. Authenticated time, session, delivery and restore bindings are protected. Restored-state and physical erasure are independent qualifications. [Storage contract](../../m8/STORAGE-CONTRACT.md) |
| M9 | Installed operations overview, backup and staging checks share CLI/API projections. Automated tests found and corrected dark-theme contrast. The installed Chromium/axe report covers 28 light/dark scans on seven screens, zero violations and zero incomplete rules. | Authenticated management, coordinated operational recovery and restore activation need the respective authorities. Supported screen-reader and human workflow qualification remain open. [Installed report](../../m9/INSTALLED-AXE-4.11.0.json) |
| M10 | Verified all 42 table streams in real PostgreSQL 17.12. Frozen SQLite snapshots produce recoverable, private COPY archives. Staging converts execution receipts and grant-use history against exact project and permit assignments; incorrect assignments roll back. | Authoritative grant issuance requires the consumed ceremony, active credential/role and revocation checks. Reservation and dispatch require the fenced workflow, seal key and promotion facts. Full target mapping, protected cutover and multi-worker qualification remain open. [Adapter](../../m10/postgres/README.md) |
| M12 | A real native x86-64 release-profile service produced a schema-validated 220-component build/link inventory plus installed ELF readback. Its statically linked SQLite object matches the pinned archive. Native Intel advisory compiler install/upgrade/rollback and ARM64 service jobs [passed at 7700e2a](https://github.com/infinri/Writ/actions/runs/47959997998). | D-045 limits governed execution to the approved Linux profile. Remaining work includes complete shipped runtime inputs, release-wide reproduction, signed provenance, protected migration/rollback, independent qualification and final owner approval. [Packaging](../../m12/migration-fixtures/README.md) |

The later integration cycle installed a pinned local M7 reader. Its locked
Cargo tests passed 21 catalog cases and the process-level reader case. The
hosted gate also checks its ten registry identities against the reviewed
root lock. The M10 loader locks and verifies all 42 PostgreSQL tables,
retains their source-stage commitment, and recovers a concurrent or uncertain
commit by full readback. Mapped reconciliation history retains both source
sequence numbers and independent permit assignments. M8 warm UTF-8 reads
now rehash the committed bytes in 64 KiB chunks within one transaction.
Under four-worker load the two candidate runs peaked at 49,268 and 49,140 KiB,
compared with 54,880 and 54,864 KiB on the baseline. The [M8 measurements](../../m8/README.md)
record workload, timings and remaining linear verification cost.

The policy compiler distribution recipe built identical executable bytes in two
separate directories. Its normalized workspace is verified against the original
normal/build feature tree. Native CI exercises that release recipe. For the
Linux x86-64 service, the two independent installed runtime inventories and 220
component records matched. Raw linker maps and Cargo message streams include
build paths. The x86-64 distribution SBOM combines the exact binary's build
and installed ELF records (223 components and four dependency rows). Official
CycloneDX 1.6 validation passed. Two distinct builds produced the same
compiler digest, `292307b1451847a97a5324bb88ede73ffdae77349c78acea807936472be0d5a0`.
The raw inputs, binaries, inventories and comparison are retained in the
sandbox owner handoff at `sprint-7700e2a-native-repro.C2NgWC`. Complete
shipped-product reproduction and signed provenance are open.

At the next integration boundary, M7 serves multiple LF-delimited local queries
from one verified snapshot with a byte cap per query. Its Evidence 2.0
timestamp conversion uses the existing sealed kernel API. The M6 compiler
again produced the exact approved offline bundle digest on the deny fixture;
all 19 compiler tests passed. The M9 installed stage verifier checks both
SQLite images against their physical integrity and foreign-key constraints
after byte and destination verification. The latest installed package
(`d1e84d9d1c0c363b875045c38e8a811b52660435f9a436a1deaa01e8b42ea877`)
passed 28 axe scans and 69 conventional tests.

The PostgreSQL receipt converter emits the complete source journal, receipts,
grant uses and reconciliation records. The optional accounting export checks
all source allocations (including numbers without surviving receipts) and
per-tenant charges against a pinned target baseline. PostgreSQL 17.12 tests
read back the seven typed streams, refused 14 invalid accounting inputs,
and passed all 21 Rust TLS migration/takeover tests in the disposable suite.
The live target baseline, effect bindings, cross-ledger coordination,
protection and target installation remain open. See the [conversion commands](../../m10/postgres/README.md).

Integrated Linux curl verification compares loader rows with the *same
child's* kernel mappings, device/inode identities and vDSO address. The
hosted model adapter step passed at `d2a5808`. All three native jobs passed
at [ff509cb](https://github.com/infinri/Writ/actions/runs/47964765029),
covering both Linux service distribution inventories and Intel macOS advisory
compiler installation, upgrade and rollback. Verify the live tip's own CI
before using any later changes. Pages deployment remains subject to branch
environment protection.

The sandbox's overlay filesystem lacks the qualified local disk topology.
The full workspace invocation encountered 30 filesystem-effect test failures
on missing disk UUIDs; the separately run remainder passed 1,018 and failed
one host rename probe on overlay. Preserve the checks. The root lock passed
the development gate with zero problems and failed release with three,
including the existing development-only exceptions. Protected production,
milestone acceptance and release remain open.

### Historical continuation from the verified `36eaca1` checkpoint

The exact source `36eaca1bfa843eff3dee5b27f00fc19405b091ca` passed
[all six required jobs](https://github.com/infinri/Writ/actions/runs/47930899876)
and [both native jobs](https://github.com/infinri/Writ/actions/runs/47930899900).
Use the current permanent branch tip for subsequent work. The release gate
remains closed. Preserve D-047, D-049, D-050, D-051 and D-063 and the
existing M11 deferral.

- The reviewed Rust manifest and its 351 archives were reverified. At the
  recovered source the development gate had zero problems and the release
  gate had three problems over the 270-package root lock. Offline Cargo
  first lacks the `phc` and `unicode-general-category` sparse records on
  the separate trials. The authorized acquisition runner procedure resolves
  both complete locks, verifies the delta and the axe-core tarball, and
  reproduces all four shim feature graphs. The current exception expires
  at the start of December 18 UTC. [Acquisition](REGISTRY-ACQUISITION.md)
- M5a reproduced 48 inventory rows, with 42 implementation-complete,
  four partial and two diagnostic-only, zero missing, 48 awaiting live
  qualification. The 44-case readiness and 48-row publication requirements
  remain. M5b binds recovered delegation history to its expected scope
  revision and verifies exact retained rows before commit. The installed
  transport rejects malformed status prefixes. Tokenizer, framing, provider
  correlation and settlement still require the immutable model and authenticated
  provider evidence. [Delegation](../../m5/host-contracts/DURABLE-DELEGATION.md)
- M10 binds pending approvals and refusal audits, observations and
  reconciliation to fenced transactions. All 42 supported SQLite tables can
  be converted to PostgreSQL binary COPY within one source snapshot. A
  populated prior stage requires the ordered schema upgrades and a new
  staged inventory before protected writer admission. Live grant issuance,
  reservation, dispatch and authoritative conversion remain open.
  [PostgreSQL](../../m10/postgres/README.md) ·
  [Source conversion](../../m10/storage-fixtures/README.md)
- The optional Rust M8 authority reader verifies the existing SQLite scope
  image, state and mutation journal for coordinated restore. It reuses a
  bounded index after verifying the current digest and reevaluates time and
  consent for each read. Its isolated lock contains 77 registry packages
  with zero findings on the December 7 OSV check. M8 compares the persisted
  relationship endpoints and exact retained topology to the scoped authority
  export. The 512 MiB optimized runs used
  disposable Neo4j and different warmup histories. See the conditions
  and results before comparing runs. Restore activation, erasure qualification
  and authenticated service integration remain open. [Graph](../../m8/README.md)
- M6 regenerated all 30 worksheets byte-for-byte, covering 288 identities.
  Independent semantic and enforcement judgments remain 0/288. M7
  reproduced both active and comparison ranker results across 288 cases.
  BM25 improved some golden cohorts and regressed on expansion symptoms.
  It remains opt-in. The new local reader binds scope, checkpoint, generation
  and result budgets before a query. Original V1 model/runtime export and independently
  judged queries are outstanding. [M7](../../m7/retrieval-harness/README.md)
- M9 verifies the archive name after directory sync and ships an offline,
  destination-bound restore staging command. The axe runner requires
  authenticated axe-core 4.11.0. Supported screen-reader validation and
  governed management remain open. [Control Center](../../m9/README.md)
- M12's installed native Intel macOS policy compiler and Linux ARM64
  service passed [on source 8a11737](https://github.com/infinri/Writ/actions/runs/47938852855).
  Linux service installation now inventories resolved ELF files. The native
  build also binds Cargo units and static linker contributions to the executable.
  [Native run at f223723](https://github.com/infinri/Writ/actions/runs/47941365355)
  passed after the [ARM64 readback refusal at 1fdbec3](https://github.com/infinri/Writ/actions/runs/47941060643).
  The earlier rejected loader record was unavailable in the public logs. Native
  macOS service contracts, full shipped dependency accounting, signed
  provenance and owner release approval remain open.
  [M12](../../m12/migration-fixtures/README.md)

### Historical engineering checkpoint from `77c2e9b`

Recover on `v2/architecture-rebuild` and verify the exact local and remote
tips. All six jobs on `77c2e9b47425a3e7982ef224812e40eb13cceaa8` were
independently rechecked in [hosted run 47922185275](https://github.com/infinri/Writ/actions/runs/47922185275).
The subsequent implementation preserves D-047, D-049, D-050, D-051,
D-063 and the approved M11 deferral. Verify the exact current tip's
required jobs before relying on it.

- M10 passed live PostgreSQL 17.12 checks for tenant quotas, canonical
  broker fingerprints, receipt lifecycle, the global permit high-water
  check, protected takeover roles, and durable restart and exact discovery.
  The SQLite source census verified real retained ledgers. Grant,
  reserve/dispatch/observe transactions, governed effect reconciliation and
  authority-bound end-to-end conversion remain open.
  [Adapter and measurements](../../m10/postgres/README.md) ·
  [SQLite source census](../../m10/storage-fixtures/README.md)
- M8's isolated Rust GraphPort passed live Neo4j 5.26.32 correctness and
  recovery checks with compact topology and scoped endpoint construction.
  A 512 MiB heap completed the 10,000-node rebuild in 2.553 seconds.
  The 256 MiB heap still refused that rebuild. Durable Rust authority
  binding, authenticated service wiring and independent restore and erasure
  qualification are open. [Graph evidence](../../m8/README.md)
- M5b now validates reviewed count and request-byte references before
  installing version 3 hosted routes. Production tokenizers and framing,
  verified upstream usage and attempt correlation, authoritative writers
  and delegation, installed provider peers and protected contracts remain
  open. M5a cleanup can recover from an interrupted write of a signed
  absence record. Its inventory remains 42 complete, four partial,
  two diagnostic-only and zero missing, with 48 awaiting live qualification.
  Retain the 44-case readiness gate, all 48 publication rows and the SME
  handoff. [M5b runtime](../../m5/model-contracts/README.md) ·
  [M5a inventory](../../m5/containment-ci/guest/MATRIX-INVENTORY.md)
- M6 reproduced the 288-rule worksheet inventory. Independent judgments
  remain 0/288. M7 reproduced 288 ordered results while improving dense
  query performance and accepting independently pinned new cohorts.
  Independent relevance labels, full production V1 comparison, quality
  parity and production serving remain open.
  [M6 gate](M6-CLOSURE-CHECKLIST.md) · [M7 evidence](../../m7/retrieval-harness/README.md)
- M9 streams archive verification for its redacted CLI and API and preserves
  keyboard focus through hybrid updates. Conventional Chromium checks passed.
  Governed management and restore activation, axe and supported screen-reader
  validation remain open. M12 verifies staged archive inventory and prepares
  unsigned provenance. Native Linux ARM64 build, install and stopped bootstrap
  verification passed on `3cf66cd`, with the independent Intel macOS Python
  staging lane. Native macOS Rust support, full shipped dependency coverage,
  signed provenance, protected migration and release approval remain open.
  [M9](../../m9/README.md) · [M12](../../m12/migration-fixtures/README.md) ·
  [Native hosted run](https://github.com/infinri/Writ/actions/runs/47929383154)
- Live OSV passed development and refused release on Chrono and RSA. The
  two isolated adapter locks returned zero findings. The D-049 expiry
  remains the start of December 18 UTC. The local full workspace run
  encountered filesystem exhaustion while compiling dependencies. Preserve
  that environmental result and obtain the workspace result from exact-source
  hosted CI. [Consolidated acquisition](REGISTRY-ACQUISITION.md)

### Earlier recovery snapshots

The following records preserve the evidence and status as reported at
their checkpoints.

Recover on `v2/architecture-rebuild`. Verify the local and remote tips
and their exact-source hosted CI, then read the
[consolidated technology review](V2-TECHNOLOGY-REVIEW.md). The recovered
source `1e0501a6e092070d8a5a7400e7ae712da064b4a2` passed all six hosted jobs,
with the reviewed dependency checkpoint `bac12a55` in its ancestry.
[Recovered exact-source run](https://github.com/infinri/Writ/actions/runs/47248314473)

The implementation batch through `42e6b91da964ff9e90e2721c3ce44d74b1daed5e`
adds defensive M5a evidence binding, M5b trust staging and usage batch
ingestion, M7 atomic catalog activation and a measured ranking experiment,
M8 verified standalone backup, M9 coordinated capture, M10 quota uncertainty
fixtures and M12 exact release staging. Ordinary engineering can continue
independently under the approved boundaries while deployment and specialist
evidence is pending. Preserve the 44-case readiness and 48-row publication
gates, J-2/J-8, the recorded startup attribution, all governed integration
prerequisites, and the M11 deferral. All 48 M5a rows await live qualification.
M6 has exhausted the discrete disposable items in the current assessment.
No technology decision or milestone acceptance was granted by this batch.

### Live dependency remediation and registry inputs

The live OSV scan reproduced both serde_json advisories against the
current lock. Preserve the exact D-049 input review and use the
consolidated root, GraphPort and PostgreSQL acquisition inventory.
The Rust driver trials and root security update need canonical registry
inputs. [Registry acquisition](REGISTRY-ACQUISITION.md)

### 2026-12-07 Neo4j and recovery checkpoint

Verified the retained Neo4j Community 5.26.32 archive and extracted the
hash-verified Debian OpenJDK 21 headless runtime inside the sandbox.
The authenticated, loopback-only instance exercised the Python Query
API adapter against actual Neo4j. It survived restart and exact publication
replay. The 1,024-node, 100-query workload reproduced the ordered results
of both references. The Rust production adapter, bounded in-database
traversal strategy and authenticated integration remain open.
[Runtime provenance and measurements](M8-NEO4J-CONVENTIONAL.md)

The M5b meter accepts exact-attempt final usage from a separately
authenticated local producer socket and acknowledges durable storage.
Provider-source authentication, production identity provisioning and
reviewed attempt correlation remain open.
[M5b implementation](../../m5/model-contracts/README.md)

M10 added exact UUID-bound fence receipts, verified against PostgreSQL
through concurrent writes, rollback and restart. The receipt and fence
are retained together. Enterprise Rust and protected adapter qualification
remain open. M12 can materialize a reviewed archive using its independent
digest and retains no-clobber publication and exact readback.
[PostgreSQL admission](../../m10/postgres/README.md) ·
[Release staging](../../m12/migration-fixtures/README.md)

### D-063 engineering checkpoint

Hosted run [47257486518](https://github.com/infinri/Writ/actions/runs/47257486518)
passed all six jobs for `4459a7ba3211ad8093adffd0f4250f37c85e68e6`.
The previous [green run](https://github.com/infinri/Writ/actions/runs/47254418424)
passed all six on `f05d7e9aac794b221f047df5e42805184e52b94b`. Verify the
hosted result again for the exact current tip. Both checkpoints retain
`bac12a55` in their history. [D-063](DECISION-LOG.md#d-063-autonomous-ordinary-engineering-for-the-full-writ-v2-architecture-owner-2026-12-03)
delegates ordinary selections within the approved boundaries.

- M5a gained offline recovery verification for interrupted already-evidenced
  attempts. The exact [48-row inventory](../../m5/containment-ci/guest/MATRIX-INVENTORY.md)
  retains 42 implementation-complete rows, four partial and two diagnostic-only.
  All rows await live qualification. The 44-case readiness gate and the
  48-row publication requirement remain open.
- M5b deployed-trust engineering gained version 2 bundle-only curl settings.
  Staging verifies a pinned profile under controlled glibc resolution. The
  target package, native launcher resolution and late-loaded runtime inputs,
  exact model-specific accounting,
  authenticated usage production, authoritative lifecycle and proof bindings,
  installed rehearsal, and governed J-2/J-8 dependencies remain open. Preserve
  the in-unit startup attribution evidence for specialist review.
  [M5b inventory](M5B-COMPLETION-INVENTORY.md)
- M6 verified the existing disposable inventory and its 288 rule IDs across
  15 batches. Independent judgments remain 0/288. Governed publisher trust,
  ingress, audit ordering, composition, enforcement and authorized import
  remain open. [M6 checklist](M6-CLOSURE-CHECKLIST.md)
- M7 reuses a budgeted lexical index for a verified active catalog generation
  and reproduced ordered baseline results across 288 cases. Ranking quality,
  representative production-scale evidence and full V1 pipeline comparison
  remain outstanding. [M7 evidence](../../m7/retrieval-harness/README.md)
- M8 added a verified scope and revision-bound projection export. The actual
  Neo4j adapter, dependency/runtime measurement and protected Recall lifecycle
  verification remain outstanding. [M8 contract](../../m8/STORAGE-CONTRACT.md)
- M9 selected hybrid rendering and implemented an opt-in configuration check
  with exact CLI/API parity and a fixed loopback authority. Production
  management workflows, authenticated integration, axe,
  supported screen readers and package qualification remain open.
  [M9 ADR](../../m9/UI-TECHNOLOGY-ADR.md)
- M10 exercised actual PostgreSQL migration admission, fencing and fresh
  readback on a disposable PostgreSQL 17.12 cluster, including shared
  replay locks that block fence advancement. The Rust adapter and
  the enterprise transaction, recovery and tenant-authorization integration
  remain open. [M10 database evidence](../../m10/postgres/README.md)
- M12 added read-only verification of staged release files against the
  pinned canonical archive digest. A native macOS hosted staging job is
  configured. The shipped runtime inventory, signed provenance, hosted
  macOS result, governed migration and rollback rehearsal,
  and final release sign-off remain open.
  [M12 evidence](../../m12/migration-fixtures/README.md)

Fresh Rust 1.99.1 formatting, locked workspace build and strict Clippy
passed. The workspace run passed 1,025 tests, with 12 ignored and 31 failures
bound to the existing filesystem limitations. Thirty require
`/dev/disk/by-uuid` and the rename probe requires a supported filesystem in
place of overlay. The focused SQLite crash suite passed all five tests. The
local dependency check found zero problems across 270 locked packages and
emitted an input SBOM. The hosted advisory check and the shipped SBOM remain
separate release evidence.

### Follow-up implementation and verification

Hosted run [47254418424](https://github.com/infinri/Writ/actions/runs/47254418424)
completed successfully on `f05d7e9aac794b221f047df5e42805184e52b94b` with
all six jobs passing. The benchmark and engineering follow-up starts at
`9a07427`. Retrieve the hosted status for the current exact tip before use.
Keep the frozen retrieval evidence and both title experiments. Post-admission
title scoring preserves the ordered-pair result membership and avoids the
earlier held-out document regression. Full V1 pipeline and independent
judgments remain required. The M6 review inventory still has zero completed
reviews across 288 rules. See the [review inventory](../audit/m0/rule-review/README.md).

The fresh sandbox workspace passed pinned formatting, strict Clippy and the
locked build. The non-fail-fast workspace test run passed 1,025 tests and had
31 environment-bound failures. Thirty require `/dev/disk/by-uuid` and one
requires the approved test filesystem in place of overlay. The M3 seeded
property fixture passed 19,796 checks with zero failures. The local dependency
gate reported zero problems across 270 locked packages and emitted the locked
input SBOM. Shipped dependency inventory still requires the selected release
profile. The workspace dependency locks and governed prerequisites remain in
force.

### Earlier recovery record

The post-D-062 development batch extends verified checkpoint `aea6d53d4682215d5e355f75578867dad7453ab2`. Both that checkpoint and its correction `9b4bac4` passed all six required jobs. The [finite checklist](M6-CLOSURE-CHECKLIST.md) and [E-110](TEST-EVIDENCE.md#e-110-authenticated-management-and-lifecycle-ui) record the authenticated lifecycle UI, active and recorded comparisons, audit and explanation service, and contract and pack administration. Carry forward the D-062 browser, enforcement-label, full-Decision and isolation regressions.

Verify the six jobs for the exact published SHA in the v2-docs workflow. Keep the original divergent checkout at `a1eee0d`, main, private audit material and unrelated work intact. Use a separate checkout for the next batch.

**Next gate is exact-SHA CI and replacement inventory build.** The [attribution review](M5A-GATE-REVIEW.md#shared-socket-attribution-review) records the correction. Require all six ordinary jobs on the published revision and a checksummed Ubuntu 24.04 amd64 build before requesting fresh owner designation for one inventory attempt. The [full VM verification checklist](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open) remains open. Separately verify the [isolated containment CI](../../m5/containment-ci/README.md) with its designated private runner and host-side status publisher. Resume governed M6 integration after M5 evidence is available.

M6 remains open for governed integration and independent human review. Deployment identity, trust sources and reviewed evaluator independence assignments require their owners. Legacy import requires separate authorization and review of the 288 rows. D-048, D-049 and its 2026-12-18 UTC expiry, and the unresolved earlier E-097 CI stall retain their recorded status. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.

## M5 verification in progress

The original build used `71593d9f9247ca7b52881b177e97b76a5f1a3f4c`. The [verification record](M5A-GATE-REVIEW.md#2026-11-20-inventory-preparation) includes the six job IDs, Canonical signature and image digest, Ubuntu build and inventory digest. The owner verified the signed image, console SSH fingerprint, power-off witness rollback and guest designation, and ran the inventory. Broader trials have not run. Preparation scripts and the independent comparator were published at `6d9c0d7d0da0f5669f816c74fc39ddf3165fe167`. Its [required run](https://github.com/infinri/Writ/actions/runs/44793848787) failed the workspace job, ID 136488156175, with exit 101 in two publication enforcement tests. A wording change in `hostsys/src/deny.rs` changed the measured mediation source digest. The correction restores that sealed input byte for byte and documents the legacy wording in the reference README. The group correction in `trial.sh` remains. Select a verified six-job correction SHA for all broader trial builds and scripts. Keep the earlier E-097 stall separate. The isolated containment control path remains inactive. M5b integration, delegation, SR-06 and real-device acceptance retain their prerequisites.

The terminal result for run 44793848787, attempt 1, is **5/6**. M0, Rust parity, Go parity, docs and seeded properties passed. The workspace job failed. Local correction `3e8e9e7398c8bfd6ecf98aab85e313553d02698a` restored the registered source digest `sha256:a39b941523911eb7a9a41c5a6684827f8477b93713b0034abe2d2e9affda61dd`. Both failing enforcement tests and all eight offline containment tests passed against its exact tree on Ubuntu 24.04 amd64. The attribution batch includes this correction. Verify the final revision against ordinary CI. No broader trial SHA is admitted. The first-inventory binary remains the build from `71593d9f9247ca7b52881b177e97b76a5f1a3f4c`; its fingerprint and binary digest are recorded in the M5a verification record. The first inventory exited 3 with `collection Ambiguous` and empty stdout. A subsequent read-only observation found mixed-UID holders for the D-Bus and rsyslog sockets, each shared between PID 1 and its service. Both meet the refusal condition; the collector did not identify the first failing inode. Positive comparison remains open. The owner verified the private refusal archive and all six recovered files, then confirmed restoration of the unmarked `fresh` snapshot over pinned SSH at 2026-11-20T20:04:19Z. Inventory files, temporary accounts and group, and the rollback witness were absent.

## Prior checkpoints

### D-062 verified recovery

D-062 is the disposable enforcement-label and policy lifecycle checkpoint. Read [WORK-STATE](WORK-STATE.md), [D-062](DECISION-LOG.md#d-062-evidence-derived-enforcement-labels-and-disposable-lifecycle-view-owner-2026-11-19), [E-109](TEST-EVIDENCE.md#e-109-disposable-enforcement-labels-and-policy-inspection) and the [finite M6 checklist](M6-CLOSURE-CHECKLIST.md). The [fixture commands](../../m6/management/README.md) reproduce the scoped read-only export. The publication owner checks current evidence again inside the final change transaction. A fixture label conveys no deployed host guarantee.

Recover in an isolated checkout of `infinri/Writ` on `v2/architecture-rebuild`. Preserve the divergent original at `a1eee0d40e2e331046640d98497c2fbc1b3e0d0f`, unrelated local work and private audit material.

The D-062 test correction was reconstructed from published baseline `20710ea4f8f8308ce8ec96f0ebbe27082fd4f477`. The baseline passed five of six required jobs and failed the management isolation regression. New correction `9b4bac4c73f607ef9b9840322458b60217d3799d` passed all six required jobs on its exact SHA. The regression now distinguishes malformed stdin from an authorized read with unavailable storage, verifies the full Decision and durable state, and proves that the grant permits one effect. [Baseline CI](https://github.com/infinri/Writ/actions/runs/44654094968) · [Correction CI](https://github.com/infinri/Writ/actions/runs/44664550566) · [Correction evidence](TEST-EVIDENCE.md#reconstructed-d-062-isolation-regression-correction)


### D-061 recovery checkpoint

Read [WORK-STATE](WORK-STATE.md), [D-061](DECISION-LOG.md#d-061-high-stakes-evaluator-quorum-owner-2026-11-19), [E-108](TEST-EVIDENCE.md#e-108-d-061-disposable-evaluator-quorum) and the [M6 closure checklist](M6-CLOSURE-CHECKLIST.md). The [scenario commands](../../m6/evaluators/README.md#signed-high-stakes-quorum-under-d-061) exercise the signed acceptance selection, human signoff, evaluator publication, complete evidence, protected promotion and restart recovery.

The D-061 implementation through the reviewed legacy-projection fix is `862c40dce812bd6716d8161026e2f301117cf614` on [required run 44648932564](https://github.com/infinri/Writ/actions/runs/44648932564). The initial quorum implementation was `69fcb1a5ca445729b568a6767b3fdc9becf9e24e` on [run 44648274938](https://github.com/infinri/Writ/actions/runs/44648274938). The signed scenario asserts the ordinary requirements accessor and waiver view both refuse a lossy quorum projection. The independent reviewer confirmed the fix. This documentation checkpoint follows the implementation commit. Use its own SHA for the final six-job CI lookup.

Verify the current remote branch and its exact required CI run in an isolated checkout. Use `gh run list --repo infinri/Writ --workflow v2-docs.yml --branch v2/architecture-rebuild --commit <sha>` followed by `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs`. The previous checkpoint `7f3f2c00a7e6ca15fa9378038f01fe74e2eab8b9` passed all six required jobs in [run 44643223150](https://github.com/infinri/Writ/actions/runs/44643223150). Preserve the original divergent checkout at `a1eee0d40e2e331046640d98497c2fbc1b3e0d0f`, unrelated work and private material.

Fresh-chat batch: implement the CC-G07 enforcement-label path and its policy lifecycle view with common isolation tests from the [existing checklist](M6-CLOSURE-CHECKLIST.md#next-unblocked-development-batch). M6, CC-M2, CC-M3 and CC-M6 remain open. The inherited authenticated management service, lifecycle UI and governed enforcement still gate their assigned milestones. Real independence review, deployed trust and M5 foundations remain outstanding.

After unblocked M6 work, execute the [first guest inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory) on the owner-designated rollback-capable Ubuntu 24.04 VM, [full VM verification](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open) and [isolated containment CI](../../m5/containment-ci/README.md) before M7. D-048 and D-049 retain their exact scopes. D-049 expires at the start of 2026-12-18 UTC. E-097's earlier stall and the independent human reviews remain open. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.

### D-060 recovery checkpoint

Read [WORK-STATE](WORK-STATE.md), [E-107](TEST-EVIDENCE.md#e-107-d-060-optional-policy-removal-and-ag-adv-16-2026-11-20), the [M6 closure checklist](M6-CLOSURE-CHECKLIST.md), and [D-060](DECISION-LOG.md#d-060-supported-synthetic-optional-policy-removal-owner-2026-11-19).

- D-060 implementation `39fbd3fdc33d0b99c49802f016dd6295b937300d` is published on `v2/architecture-rebuild` with [required run 44642143521](https://github.com/infinri/Writ/actions/runs/44642143521). Fetch the branch in an isolated checkout. Verify the fetched checkpoint SHA with `gh run list --repo infinri/Writ --branch v2/architecture-rebuild --workflow v2-docs.yml --commit <sha> --limit 5`, then `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs`. Require the exact SHA and all six successful jobs.
- Run the [optional-removal scenario](../../m6/management/README.md#run-signed-optional-policy-removal) and the evaluator command in E-107 to reproduce the new disposable evidence. The independently reviewed fixes cover final source expiry, displayed Decision binding, historical removal rollback and exact receipt recovery after an intervening authorized rollback.
- The original checkout is intentionally divergent at `a1eee0d40e2e331046640d98497c2fbc1b3e0d0f`. Keep it, unrelated work and private hook-audit material separate. The common ancestor with the starting remote branch is `631985902c1cde5b31e87ec48300fbc09727ca90`.
- M6 and CC-M2, CC-M3 and CC-M6 remain in progress. The owner must decide [high-stakes quorum](M6-QUORUM-DECISION.md). Check the closure checklist for M6 UI and service requirements and the already scheduled M9 and M10 gates. Governed activation, live deployment and legacy imports require separate authority.
- Fresh-chat action after the exact-SHA check: record the quorum decision if available, then prioritize the rollback-capable owner-designated Ubuntu 24.04 guest [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory), [full VM verification](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open), and [isolated containment CI](../../m5/containment-ci/README.md) before M7. M6 governed integration depends on M5.
- Preserve the unresolved E-097 CI stall and all M5 obligations. D-048 and D-049 keep their exact scopes. D-049 expires at the start of 2026-12-18 UTC. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.


### 2026-11-19 (M6 slice 5F checkpoint)

[D-059](DECISION-LOG.md#d-059-m6-slice-5f-headless-capability-pack-administration-owner-2026-11-19) approves the disposable pack registry and test authorities. Read [WORK-STATE](WORK-STATE.md) and [E-106](TEST-EVIDENCE.md#e-106-d-059-disposable-capability-pack-administration-2026-11-19) in a fresh chat.

- Run the [headless pack scenario](../../m6/management/README.md#run-capability-pack-administration). It installs and verifies two signed immutable versions, enables version 1, upgrades to version 2, disables, and recovers the exact receipts after reopening. A selected pack blocks retirement of its referenced custom contract through the D-058 owner. All 44 complete Decisions agree across absent, enabled, upgraded and disabled states.
- The baseline `ebbf8f04f1ef4afe9c5f31f16e01bdd841f7ccd2` passed all six required jobs in [run 44619390302](https://github.com/infinri/Writ/actions/runs/44619390302). Verify the current remote SHA by fetching `origin v2/architecture-rebuild` in an isolated checkout, then use `gh run list --repo infinri/Writ --branch v2/architecture-rebuild --workflow v2-docs.yml --commit <remote-sha> --limit 5` and `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs`. Match the exact SHA and all six jobs. Preserve E-097's unresolved earlier CI stall.
- Preserve the original checkout at divergent `a1eee0d` and keep unrelated work and private hook-audit material separate.
- M6 and CC-M2, CC-M3 and CC-M6 remain in progress. Optional policy removal, evaluator quorum, remaining AG-ADV-16 obligations, UI, transport, production authentication and M5-dependent integration remain open. Governed activation, live deployment and legacy imports require separate authority.
- Prioritize the owner-designated rollback-capable Ubuntu 24.04 guest [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory), [full VM checklist](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open) and separate [isolated containment CI](../../m5/containment-ci/README.md) before M7. D-048 and D-049 remain in force. D-049 expires at the start of 2026-12-18 UTC. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.

### 2026-11-19 (M6 slice 5E checkpoint)

[D-058](DECISION-LOG.md#d-058-m6-slice-5e-headless-custom-contract-administration-owner-2026-11-19) approves the disposable custom-contract registry and test authorities. Read [WORK-STATE](WORK-STATE.md) and [E-105](TEST-EVIDENCE.md#e-105-d-058-disposable-custom-contract-administration-2026-11-19) in a fresh chat.

- Run the [custom-contract lab](../../m6/management/README.md#run-custom-contract-administration). The shared API and fixture CLI browse immutable source contracts, create and validate scoped custom versions, publish with compatibility, deprecate with a replacement and end date, refuse an active dependency, retire an eligible version and recover the registry's receipt after reopening. D-058 introduces no runtime authority.
- The verified baseline was `43eb8bf0993fc359e937f1290bb3f6a2dd353b14` on [run 44612305086](https://github.com/infinri/Writ/actions/runs/44612305086), 6/6. Verify the current published checkpoint by fetching `origin v2/architecture-rebuild` in an isolated checkout, then run `gh run list --repo infinri/Writ --branch v2/architecture-rebuild --workflow v2-docs.yml --commit <remote-sha> --limit 5` and `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs`. Match the exact SHA and verify all six jobs. E-097 preserves the unresolved earlier CI stall.
- Preserve the original checkout at its divergent `a1eee0d` and preserve unrelated work. Keep private hook-audit material separate.
- CC-M2, CC-M3, CC-M6 and M6 remain in progress. Optional policy removal, pack administration, evaluator quorum, remaining AG-ADV-16 obligations, UI, transport, production authentication and M5-dependent integration remain open. Governed activation, live deployment and legacy imports require separate authority.
- Prioritize M5 VM testing and isolated containment CI before M7. Await the owner-designated rollback-capable Ubuntu 24.04 guest, then run its [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory) and the [full VM checklist](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open). [Isolated containment CI](../../m5/containment-ci/README.md) is a separate gate. D-048 and D-049 remain in force; D-049 expires at the start of 2026-12-18 UTC. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.


### 2026-11-19 (M6 slice 5D checkpoint)

[D-057](DECISION-LOG.md#d-057-m6-slice-5d-disposable-signed-policy-deactivation-and-retirement-owner-2026-11-19) approves M6 slice 5D for disposable stores and test authorities. Read [WORK-STATE](WORK-STATE.md) and [E-104](TEST-EVIDENCE.md#e-104-d-057-disposable-signed-policy-retirement-2026-11-19) first in a fresh chat.

- Run the [signed retirement lab](../../m6/management/README.md#run-signed-policy-retirement). The shared API and fixture CLI preview and retire an exact inactive publication with typed confirmation and fresh scoped publisher authorization. The registry owns dependency eligibility, immutable history and the transaction with audit. Exact management recovery correlates the existing authoritative receipt. The compiler profile keeps optional removal unsupported. Direct registry calls preserve mandatory acceptance requirements.
- The verified baseline was `99861181cab9d5dbff5364e8a0ad420a7063968f` on [run 44606340000](https://github.com/infinri/Writ/actions/runs/44606340000), 6/6. To verify the published checkpoint, fetch `origin v2/architecture-rebuild` in an isolated checkout, find its exact SHA with `git rev-parse FETCH_HEAD`, then use `gh run list --repo infinri/Writ --branch v2/architecture-rebuild --workflow v2-docs.yml --commit <remote-sha> --limit 5` and `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs`. Match the SHA and check all six jobs. E-097 preserves the unresolved earlier CI stall.
- Preserve the original checkout with its divergent `a1eee0d` and unrelated work. Keep private hook-audit material separate.
- CC-M2, CC-M3, CC-M6 and M6 remain in progress. Optional policy removal needs an explicitly supported signed compiler path. Contract and pack administration, evaluator quorum, remaining AG-ADV-16 obligations, UI, transport and production authentication remain open. Governed activation, live deployment and legacy imports require separate authority.
- Finish unblocked M6 development with the next bounded owner decision, then prioritize M5 VM testing and isolated containment CI before M7. M6 host integration depends on M5. D-048 and D-049 remain in force. D-049 expires at the start of 2026-12-18 UTC. M5 requires the owner-designated rollback-capable Ubuntu 24.04 guest, its [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory), the [full VM checklist](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open) and separate [isolated containment CI](../../m5/containment-ci/README.md). ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.

### 2026-11-19 (M6 slice 5C checkpoint)

[D-056](DECISION-LOG.md#d-056-m6-slice-5c-headless-evaluator-and-waiver-management-owner-2026-11-19) approves M6 slice 5C for disposable stores and test authorities. Read [WORK-STATE](WORK-STATE.md) and [E-103](TEST-EVIDENCE.md#e-103-d-056-headless-evaluator-and-waiver-management-2026-11-19) in a fresh chat.

- Run the [headless evaluator and waiver lab](../../m6/management/README.md#run-evaluator-and-waiver-management). The shared service uses the D-052 broker and registry for evaluator inspection, preview, publication and revocation. It uses the D-053 owning approval lifecycle and trusted ingress for waiver request, approval, recording and current validation. Inspect and recover return historical evidence. The separate management dispatch and owner transactions are correlated by exact receipt identity.
- The verified starting point was `003e0921934babc67ff2c43357031a2c93588d57` on [run 44596064005](https://github.com/infinri/Writ/actions/runs/44596064005), 6/6. For the published checkpoint, fetch `origin v2/architecture-rebuild` in an isolated checkout, then use `gh run list --repo infinri/Writ --branch v2/architecture-rebuild --workflow v2-docs.yml --commit <remote-sha> --limit 5` and `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs`. Verify the exact remote SHA and all six jobs before continuing. E-097 preserves the unresolved earlier CI stall.
- The original checkout retains its divergent `a1eee0d` commit and unrelated work. Start from the verified remote SHA and keep the original checkout and private hook-audit material separate.
- Next bounded development batch, subject to separate owner approval, is disposable signed policy deactivation and retirement. Define current-selection and active-dependent refusal cases first, then extend the D-051 registry and D-055 management boundary with preview, fresh publisher intent, expected revision, audit and recovery. Preserve the refusal of weakening or omitting mandatory policies.
- CC-M2, CC-M3 and CC-M6 remain partial. Remaining policy lifecycle operations, contract and pack administration, evaluator quorum, remaining AG-ADV-16 obligations, UI, transport and production authentication remain open. Governed activation, live deployment and legacy imports require separate authority.
- Finish unblocked M6 development, then prioritize M5 VM testing and isolated containment CI before M7. M6 host integration depends on M5. D-048 and D-049 remain in force. D-049 expires at the start of 2026-12-18 UTC. M5 requires the owner-designated rollback-capable Ubuntu 24.04 guest, its [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory), the [full VM checklist](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open) and separate [isolated containment CI](../../m5/containment-ci/README.md). M5 and M6 remain in progress. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.

### 2026-11-19 (M6 slice 5B checkpoint)

[D-055](DECISION-LOG.md#d-055-m6-slice-5b-headless-signed-policy-lifecycle-owner-2026-11-19) implements M6 slice 5B for disposable stores and test authorities. Read [WORK-STATE](WORK-STATE.md) and [E-102](TEST-EVIDENCE.md#e-102-d-055-headless-signed-policy-lifecycle-2026-11-19) in a fresh chat. A later M6 slice needs a separate owner decision.

- Run the [headless publication lab](../../m6/management/README.md#run-signed-publication-and-rollback). The shared API and CLI create and validate drafts, preview signed pairs, obtain fresh human authorization, publish and select, inspect the audit, roll back and reopen. The registry owns the atomic selection and audit. Separate management intent records support exact recovery. Managed rollback requires attributable draft context. Prior D-051 publications retain the standalone rollback path.
- Implementation SHA `8852e3c66e0fbf19b9149ba5be5009d3eeeefcbd` passed all six required jobs on [run 44592961803](https://github.com/infinri/Writ/actions/runs/44592961803). This documentation checkpoint has its own exact-SHA run. Fetch `origin v2/architecture-rebuild`, then use `gh run list --repo infinri/Writ --branch v2/architecture-rebuild --workflow v2-docs.yml --commit <remote-sha> --limit 5` and `gh run view <run-id> --repo infinri/Writ --json headSha,conclusion,jobs` to verify the exact remote SHA and all six jobs. The E-097 CI stall remains unresolved.
- Slice 5B source edits are in `/home/agent/workspace/Writ-m6-slice-5a` on local branch `work/m6-slice-5b`. The full workspace filesystem could not stage the edits, so publication used an isolated checkout on a separate volume. Start from the verified remote SHA. The original checkout retains the divergent `a1eee0d` commit and unrelated work. Keep private hook-audit material outside this work.
- CC-M2, CC-M3 and CC-M6 remain partial. Deactivation, retirement, contract and pack administration, evaluator and waiver endpoints, UI, transport and production authentication remain open. High-stakes evaluator quorum and remaining AG-ADV-16 obligations stay open. Governed activation, live deployment and legacy import require separate authority.
- D-048 and D-049 remain in force. D-049 expires at the start of 2026-12-18 UTC. M5 requires the owner-designated rollback-capable Ubuntu 24.04 guest, its [first inventory](../../m5/reference-vm/PROVISIONING.md#first-guest-inventory), the [full VM checklist](M5A-GATE-REVIEW.md#4-verify-in-vm-checklist-all-open) and separate [isolated containment CI](../../m5/containment-ci/README.md). M5 remains open. M6 remains in progress. ADR-0008 remains APPROVED IN PRINCIPLE. Release and production remain NO-GO.

### 2026-11-15 through 2026-11-16 (M3 and M4 accepted for scoped development, M5a gate package prepared)

### 1. Repository and CI (verify on recovery with the commands in section 7)

| Item | State |
|---|---|
| Branch | `v2/architecture-rebuild` only; never `main`; fast-forward pushes only, never force |
| D-037 commits | `644b4aa` (D-037 recorded) .. this checkpoint: `67fe4d9`, `7532b5c`, `d882c86`, `43d18be`, `baf8d86`, `6620a52`, `4f8d109`, `01c40a4`, `0a7c0fe`, then the docs checkpoint (E-072). **Verified code baseline `dd11ed179e8596a3e6be9bf577c873c53b40edb8`: run https://github.com/infinri/Writ/actions/runs/43484993389, 6/6.** The documentation commit recording this has its own CI run |
| **Accepted M3 code (D-039)** | `b60bf33983b96ccfbc5c1464dcf32687c789703e`: run https://github.com/infinri/Writ/actions/runs/43518287362, 6/6, closure gate GATE PASS and `report current and passing`. Commits `68c72b4` (D-039), `3fc0616`, `d3fad61`, `7a1463e`, `522bf5c`, `b60bf33`; the documentation commit recording acceptance has its own CI run |
| D-037 checkpoint | docs `a30f0898d88e1b82e03417bbafc7b436ece1982b`: run https://github.com/infinri/Writ/actions/runs/43485655070, 6/6 |
| D-038 commits | `80fe5a9`, `4e32902`, `80b9eaf`, `325b125`, `321ed39`, `912794a`, `210a03d`, `95a68a2`, `8d17c09`, `d056d69`, `34cdc12`, `6c79819`, docs `5ac6675`. **Verified baseline `5ac66755fed000f7d6c6cdd98c88fa878ab24959`: run https://github.com/infinri/Writ/actions/runs/43498619705, 6/6, closure gate step GATE PASS.** The documentation commit recording this has its own CI run |
| Previous verified code baseline | `146260e` run 43475168083 (6/6); checkpoint `9dda1d0` run https://github.com/infinri/Writ/actions/runs/43475928301 (6/6); `6be251c` run 43465393620 (6/6) |
| Earlier verified commits | D-035 `5fdcd30` run 43346923290 (6/6 success); docs `154be77` run 43347554447 (6/6 success); M3-04 code `8ead392` run 43340059204 (6/6 success) |
| M3-07 commits | `e52e6ca`..`7eb995f` (runner, process lifecycle, review fixes and tests, M3-08 gate preparation). CI on `7eb995f` (run 43474169870) **failed** in the production workspace job: the CI host leaks a descriptor without close-on-exec, so the sandbox refused every job (E-071). Fixed in `146260e` (tests and kill tests run through `m3/tools/run-with-clean-fds.sh`; the CI host leaked pipe descriptors 142 and 145): run https://github.com/infinri/Writ/actions/runs/43475168083 **success, 6/6**. **Verified code baseline: `146260e485795865e4b5cc72a1b0da0cb8e48778`.** The documentation commit recording this has its own CI run |
| Previous checkpoint | `82971fd` (docs) passed run https://github.com/infinri/Writ/actions/runs/43466394626, 6/6 |
| Required CI | workflow `.github/workflows/v2-docs.yml` ("V2 documentation integrity"), 6 jobs: docs and schemas; production Rust workspace (fmt, clippy, build, tests, isolated process-kill step, kernel parity, M2 evidence, dependency gate); M0 harness; M1 Rust parity; M1 Go parity; M1 properties and differential |
| Not required CI | "Publish Writ V2 architecture website": the site assembly job succeeds; the Pages deploy job fails on every push with `Branch "v2/architecture-rebuild" is not allowed to deploy to github-pages due to environment protection rules`. Not a code failure; deployment protections are not to be changed |
| Working tree | clean except untracked `docs/audit/m0/hook-audit/` (private owner material: never stage, publish, summarize or modify); no unpublished commits at checkpoint time |

### 2. Status by task (details: [TASKS](TASKS.md), evidence [TEST-EVIDENCE](TEST-EVIDENCE.md))

- **Done:** M3-PLAN, M3-00 (workspace, per-crate dependency gate), M3-01 (single-owner SQLite ledger: canonical identity, owner lock, fencing epoch, create versus open), M3-02 (sealed ingress, use-time re-decision, policy gate, permits, `PERMIT_STALE`, contract semantic validation, trusted time), M3-03 (authenticated approvals, atomic single-use grants; E-064), M3-04 (execute lifecycle, separate effect store, stage evidence, kills; E-065, E-066), D-035 (E-067).
- **M3-05 implemented under D-036 (E-068):** verified locally (310 tests passed 3 times, kill tests 3/3, parity 320/320, gate 0 problems); exact-SHA CI on `6be251c` green (run 43465393620, 6/6). The 66 transition-scenarios and 6 protocol-transition cases are not yet run against production code (M3-08).
- **M3-06:** contracts approved in D-034 with semantic validation in `broker::contracts`; authenticated AcceptanceRecord `authenticated-acceptance-record/1` (D-036). (a) runner attestations end to end: done with the test-only uncontained profile (M3-07); (b) EvaluationRecord scope: **superseded for the authorization path by D-038 item 1** (authenticated embedded evaluations authoritative, never ingested; enforcement map and gaps in M3-ACCEPTANCE-CONTRACTS); (c) registry publication by authorized humans (M6); (d) evidence-digest resolution (M7); (e) human criteria refused until authenticated signoff (M4); (f) JSON Schema in `docs/contracts/proposed/` (E-072); promotion out of `proposed/` is an owner action.
- **M3-07 implemented (E-069):** runner as a broker effect (`runner.evaluate`) producing `runner-attestation/1` under the registry-named runner key from trusted state; process-wide lifecycle gate plus unlock-before-close ownership locks (E-066 resolved in production code); `LocalProcessSandbox` (bounded, descriptors checked) is uncontained, so `RunnerRequirements::production()` refuses every job until a contained sandbox exists (M5); the uncontained profile is compiled only for tests. Reviewed by an independent subagent; findings fixed or documented (M3-ACCEPTANCE-CONTRACTS "Mechanical runner").
- **M3-08 DONE (E-072..E-074):** scoped closure gate (exact 17, adapted 64, approved differences 21, deferred to M4 25 as carried obligations, unexplained 0, unclassified 0; companions 33/33), required CI with corrected report verification; property gates and production tests as in [M3-08-CLOSURE-MAP](M3-08-CLOSURE-MAP.md).
- **M3 ACCEPTED (D-039) for its documented development scope**: not 127/127 exact parity, not production enforcement. Carried obligations CO-M4-01..CO-HR-01 in [TASKS](TASKS.md) section "M3 carried obligations".

### 3. Decisions in force (do not request again)

D-030 Rust selected, **ADR-0002 ACCEPTED** (scoped to the trusted kernel and broker); D-031 kernel readings; D-032..D-034 M3 decisions; **D-035** (reservation retention, effect-store ownership, permit presentation, failure precedence, approver provenance) and **D-036** (authenticated records, no promotion permits, no client-asserted reconciliation, b-36 exception, trusted workflow inputs) approved and implemented; **D-037** (M3-08 closure: test seeding, harness bundles, test evidence, M4 human-signoff carry-over, production differences, harness compositions, ledger differences) approved and implemented (E-072); **D-038** (OQ-13 option A, one promotion `REVISION_CONFLICT`, `WORKFLOW_UNKNOWN` for sc-27, integrity precedence for sc-26, stage-aware C4 precedence, 25-case M4 carry-over confirmed, remaining closure work) approved and implemented (E-073); **D-039** (M3 gate review: scoped acceptance, report-verification correction, carried obligations, effect-guarantee wording) approved, conditions met (E-074); **D-041** (dependency adoption conditions, Hyper/Tokio listener) and **D-040** (M4 authorization: WebAuthn local profile, approval channel, challenges, signoff object, revocation, roles, services, single approver, waivers deferred, local approval page, loopback deployment, no break-glass, legacy grants non-executable) approved. ADR-0008 **APPROVED IN PRINCIPLE**. Release and production **NO-GO**. Stop for any new semantic or trust-boundary decision.

### 4. Schemas, migrations and source map

| Store | Version | Entry points | Files |
|---|---|---|---|
| Ledger | `writ-ledger-6` (M4; unreleased, amended in place during M4) | `SqliteLedger::create` (new), `SqliteLedger::open` (current version only, never initializes or upgrades), `SqliteLedger::upgrade` (explicit operator upgrade of exact `writ-ledger-3`, `-4` or `-5`, keeps every row; pre-M4 grants non-executable, O-14), `with_approval_channel` (configured approval channel, once per open), `BootstrapSession` (one-shot bootstrap through the ownership lock) | `persistence/sqlite/src/schema.sql` (frozen `writ-ledger-3` base), `schema_v4.sql`, `schema_v5.sql`, `schema_v6.sql`, `lib.rs`, `approval_store.rs` |
| Effect store (controlled test adapter) | `writ-effects-2` | `SqliteEffectStore::create`/`open` bound to a `LedgerId`; `writ-effects-1` refused | `persistence/sqlite/src/effects.sql`, `effects.rs` |
| Approver provenance | `writ-provenance-2` (M4 ceremony; executable only with an `approval_grants` link, X1); `writ-provenance-1` legacy, non-executable on `-6` | `broker/src/grants.rs`, `persistence/sqlite/src/approval_store.rs` |
| Authenticated record | `authenticated-acceptance-record/2` (signoff reference for trust H; M4) and `/1` (mechanical only), purpose `writ.acceptance-record.v1` | `acceptance::verify_record`, `check_signoff` | `broker/src/acceptance.rs` |
| Runner store | `writ-runner-1` | `SqliteRunnerStore::create`/`open` bound to a `LedgerId` | `persistence/sqlite/src/runner.sql`, `runner_store.rs` |

Broker modules (`broker/src/`): `ingress`, `authorize`, `policy` (gate), `clock` (trusted time), `permit`, `keys` (ingress, permit, acceptance-record and runner keys), `grants` (approvals, T-reserve, effect prerequisites), `execute` (lifecycle, reconcile, present_permit), `effects` (adapter interface), `acceptance` (records, attestations, use-time checks), `workflow` (promotion, administration, sources, snapshot store), `runner` (interfaces, `adapter`), `process` (lifecycle gate, `OwnerLock`, `LocalProcessSandbox`), `contracts` (semantic validation), `store` (ledger traits), `refusal`, M4: `human` (subjects, roles, verifier traits, `ApprovalChannel`), `approval` (requests, decisions, challenges, signoffs, revocations), `approval_store` (ceremony traits). Approval channel crate `approval/` (`writ-approval`): `verifier.rs` (webauthn-rs `PasskeyVerifier`), `listener.rs` and `page.rs` (Hyper loopback page), `backend.rs`. SQLite crate (`persistence/sqlite/src/`): `lib.rs` (ledger, grants, execute transactions), `workflow.rs` (workflow transactions, prerequisite check), `effects.rs`, `runner_store.rs`; tests `grant_tests`, `execute_tests`, `d035_tests`, `transition_tests`, `runner_tests`, `kill_tests` (ignored in the parallel run), `tests/initialization.rs`, `tests/ownership.rs`, `tests/process_lifecycle.rs`. M3-08 gate: `persistence/sqlite/examples/m3_line_adapter/`, `m3/closure/`, `m3/props/`; tests `d037_tests`, `d038_tests`, `transition_props`.

### 5. Production obligations not met (never claim otherwise)

A contained runner sandbox (filesystem, network, process-tree and resource containment; production configuration refuses every job until then; M5); process-group kill of job descendants (needs a dependency decision); sweeping leftover runner work directories and an operator path for `started` runs; acceptance service and its key provisioning (M4/M6); production key management for ingress, permit, acceptance-record and runner keys (M5, M9); a service-controlled immutable snapshot store (INV-40; interface only); authenticated operators and approvers (M4; interfaces with test authorities only); evidence catalog (M7); signed acceptance policies and registry publication (M6); real external effect adapters, each with its own concurrency, replay, authorization and recovery contract; power-loss durability (M9); multi-owner coordination (PostgreSQL profile, M10); real-host verification (M5, SR-06); independent human review of golden cases and fixtures (REL-01) and of the 288 V1 rules (M6-RULES).

### 6. Authorized next action and continuation checklist

**M4 authorized by D-040; dependencies D-041/D-042; remediation D-042; completion D-043 (read all fully).** Shared interfaces: [M4-INTERFACES](M4-INTERFACES.md) (lead-owned; sections up to 'Security review of the approval ledger' and 'Open integration items after W2' are **superseded history**: G1..G5 and S1..S8 are resolved per X1..X8 and E-075; current binding design is X1..X8, the configured-channel subsection and Y1..Y3). Dependency review: [M4-DEPENDENCY-REVIEW](M4-DEPENDENCY-REVIEW.md) (adopted).

State at checkpoint (2026-11-14, D-042): dependencies adopted (`69dc720`, `0417b5d`, CI run 43623217447 6/6). **S1..S8 remediation, verifier, enrollment, approval page, M4-06, M4-11, M4-12 integrated at `edc4116` plus this documentation commit (E-075)**; independent review and re-review: no CRITICAL/HIGH/MEDIUM open. **Exact-SHA CI: `faa7f595cca84a2d9e792854e04d805a8fb7f1fb` run https://github.com/infinri/Writ/actions/runs/43634523474, 6/6** (this recording commit has its own CI run). Worker worktrees under `.claude/worktrees/` (agent-a1dbb..., agent-a7073..., agent-aecb3..., agent-a66cc..., and the old candidate agent-a11e9...) are fully merged; removal needs the owner's confirmation. **Owner questions pending:** (1) `sc-12` classification (deferred with its M4 observation; options: approved difference, or keep 'matches exactly' and present the case differently); (2) maximum signoff lifetime (L3). **Remaining M4 work:** M4-13 pages for signoff, revoke, enroll, role change and a real browser run; production wiring of the approval channel; M4-14 gate-review package (exact-SHA CI, limitations, carried obligations).

**Current state (2026-11-16, end of M5a user-space work):** M5a implemented and verified in user space; M5a-13 independent security review done and remediated (E-087); required CI `4f4f92f` run 43948789763 6/6. **M5a gate package [M5A-GATE-REVIEW](M5A-GATE-REVIEW.md) PREPARED, NOT READY**: blocked on the owner providing the designated disposable reference VM (Ubuntu 24.04) and the isolated containment CI runner (M5a-12). When they exist: run `m5/reference-vm/setup.sh`, `service-install.sh`, `trial.sh` and the verify-in-VM checklist (M5A-GATE-REVIEW section 4), record evidence, wire the required containment job, re-present the package. Meanwhile M5b contract work may proceed under D-045 (integration waits for verified foundations); open owner item when M5b MCP work starts: `rmcp` Apache-2.0 licence. Lead decisions for every deviation are recorded at the end of M5-INTERFACES. Merged worker worktrees under `.claude/worktrees/` may be removed with owner approval; retained `worktree-agent-a11e9f080900be29e`. Worker wait loops using `pgrep -f` hang (self-match): check for and stop them after each worker reports.

### 7. Commands

```bash
# state
git branch --show-current && git fetch -q origin && git status --short
git log --oneline -8 && git rev-parse HEAD origin/v2/architecture-rebuild
gh run list --branch v2/architecture-rebuild --workflow v2-docs.yml --limit 5
# production workspace (pinned toolchain and SQLite from m1/tools/env.sh)
source m1/tools/env.sh
cargo fmt --all --check && cargo clippy --workspace --all-targets --locked -- -D warnings
m3/tools/run-with-clean-fds.sh cargo test --workspace --locked   # sandbox needs no inherited fd above 2 (E-071)
m3/tools/run-with-clean-fds.sh cargo test -p writ-ledger-sqlite --locked --lib kill_tests -- --ignored --test-threads=1   # alone, single-threaded (E-066)
python3 -m unittest discover -s m3/closure && python3 -m unittest discover -s m3/props   # gate and property self-tests (self-tests passing is not the gate passing)
cargo build --release --locked -p writ-ledger-sqlite --example m3_line_adapter
python3 m3/closure/check.py --proto target/release/examples/m3_line_adapter --repeat 2 --report /tmp/m3-08.json && python3 m3/closure/check.py --proto target/release/examples/m3_line_adapter --verify-report /tmp/m3-08.json   # PASS, scoped M3, not 127/127 (E-073, E-074)
m3/tools/run-with-clean-fds.sh python3 m3/props/run.py --profile ci --proto "$PWD/target/release/examples/m3_line_adapter" --out /tmp/m3-props.json
python3 kernel/tools/check_deps.py --osv --sbom /tmp/sbom.json
cargo build --release --locked --example m1_line_adapter && python3 m1/driver/parity.py --proto "$PWD/target/release/examples/m1_line_adapter" --manifest m1/fixtures/manifest.json --repeat 2 --sets canonical-vector,strict-json,golden-decisions,transition-decisions,acceptance-binding,external-refusal,protocol-decide,protocol-acceptance
python3 -m unittest discover -s kernel/tools && python3 scripts/check-v2-docs.py
```

### 8. Requires owner approval

Any new semantic or trust-boundary decision; any change to D-017..D-036 or frozen fixture expectations; changing deployment or branch protections; anything touching `main`, V1 trees, the M0 harness or `hook-audit/`; marking ADR-0008 ACCEPTED; any release or production action; benchmarks or CPU and system settings; stopping the owner's processes. Reviewed fast-forward pushes within M3 are authorized.

## Historical record (superseded; not current instructions)

The sections below are preserved as written at earlier checkpoints (mostly 2026-11-10 and 2026-11-12). Statements such as "ADR-0002 OPEN", "Next task: M2 completion", the M1-08 directive, `a91af1d` as published baseline and "choosing Rust or Go" requiring approval are superseded by section 1 to 8 above.

### Historical A. Repository state (verify with the commands in section H)

| Item | State |
|---|---|
| Branch | `v2/architecture-rebuild` (never `main`) |
| Verified published baseline | `aff6ce3` docs checkpoint, CI run 43343727179 **success, all 6 jobs**; code `8ead392`, CI run 43340059204 **success, all 6 jobs** (incl. isolated process-kill step); D-035 `5fdcd30`, CI run 43346923290 **success, all 6 jobs** |
| Last code commit | `8ead392` (test isolation fix); M3-04 `3c92d42`, M3-03 `844407e`, trusted time `1e193cc` |
| This update | M3 authorized (bounded); [M3-START-PLAN](M3-START-PLAN.md); use git and CI to verify publication |
| Working tree | untracked `docs/audit/m0/hook-audit/` (private owner material: never stage, publish or summarize); backup branch `backup/m1-08-pre-rebase-567e088` is local only |
| Milestone | **M3 in progress, not complete** (M3-00..M3-05 and D-035 implemented; M3-07 next, then M3-08). Release and production **NO-GO** |

Commit chain since M1-05 (all published): `9e6f9f1` M1-06a harness; `a44c9cc` D-022; `935e4e3` D-023 SQLite ledger; `e1dc2e1` M1-07 report (CI failed: system SQLite linked); `3012940` D-024 plus CI fix; `6b7eab1` M1-06d broker timing; `68f4593` D-025; `8d1915c` docs; `d9815f8` guard refuses discharging battery (CI failed: busy timeouts, E-034); `1994b67` docs; `7a5a366` D-026; `988a840` docs; `d9054c9` docs checkpoint; `52b31fe` D-027; `41529d1` docs (CI red, E-039); `a0769b6` docs (CI red, same cause); `c5effec` D-028, D-029; `d99faa2` docs (CI green, E-044); `612e1f4` docs; `138163d` readiness docs; `a91af1d` official results and scorecard.

### Historical B. Architecture in one page

- **Kernel:** pure, deterministic, key-free authorization (no I/O, injected time); strict JSON (D-017), D-006 canonical form; decides allow, deny, require_approval, invalid or unavailable with matched rule ids ([V2-ARCHITECTURE](../../V2-ARCHITECTURE.md)).
- **Broker:** the only path to governed effects. Adapter-sealed ingress (D-010), use-time re-decision, approval grants from authenticated humans on a separate channel (single use, bound to the full request, D-009), permits bound to the full request fingerprint and bundle (D-012), idempotency receipts and reconciliation; effect adapter simulated in M1.
- **SQLite ledger (D-023..D-027):** one pinned SQLite 3.54.1 static library linked by both prototypes; WAL, `synchronous=FULL`, `busy_timeout=5000`, `BEGIN IMMEDIATE` logical transactions (reserve, dispatch, adapter, observe, approve, reconcile, audit), per-key locks, durable receipts, grant uses, refusal audit, simulated adapter tables; fail closed on storage failures with one sanitized response ([LEDGER-SQLITE](../../m1/fixtures/broker/LEDGER-SQLITE.md), [BROKER](../../m1/fixtures/broker/BROKER.md)).
- **Acceptance Gate Integrity:** protected workflow transitions need a trusted, version-bound acceptance record bound to tenant, project, task, workflow, transition, artifact snapshot id and digest, policy version and state revision, checked by the broker plus kernel structure checks; promotion separate from publish or deploy; model-assisted findings advisory only ([spec](../architecture/acceptance-gate-integrity.md), ADR-0008 **APPROVED IN PRINCIPLE**).
- **Model independence:** model output is untrusted; kernel and broker import no model SDK; packs never grant permissions.
- **Bake-off:** equivalent Rust and Go prototypes from shared language-neutral specifications, implemented by separate agents that never read each other's code; ADR-0002 **OPEN** until final owner decision after targeted M1-08 confirmation; Rust is the provisional leader and preferred direction.
- **Writ Control Center:** roadmap (D-015, ADR-0007, `docs/control-center/`); not started.

### Historical C. Completed work (do not repeat)

M1-00 toolchains; M1-01 parity driver; M1-02 fixtures (amendments 1..7, 12 sets, **447 cases**, all PENDING INDEPENDENT REVIEW); M1-03 Rust and M1-04 Go prototypes; M1-05 property, metamorphic, concurrency and differential harness; M1-06a guarded benchmark harness; M1-06b D-022; M1-06c D-023 SQLite ledger; M1-06e D-024 storage failures; M1-06d broker timing (`bench-broker-scenario`); M1-06f D-025 corrections; M1-06g D-026 concurrency oracle; D-027..D-029 implemented and CI green (E-044); official M1-06 and M1-07 measurements recorded (E-046/E-047). M1-07 facts collected ([report](M1-07-BUILD-ASSESSMENT.md)); newline-only incremental timings are invalid for comparison and require replacement.

### Historical D. Decisions in force ([DECISION-LOG](DECISION-LOG.md))

| Decision | Status |
|---|---|
| D-001..D-013 | accepted (M0) |
| D-014 | M0 development GO (16 risks open) |
| D-015 Control Center, D-016 Acceptance Gate Integrity | accepted; ADR-0008 APPROVED IN PRINCIPLE (not ACCEPTED) |
| D-017 strict JSON, identifiers, exact transitions, permits, completeness | implemented, tested |
| D-018 final semantics A1..A8; D-019 protection in bundle, effect prerequisites; D-020 refusal mapping, transition support | implemented, tested |
| D-021 strict protocol responses | implemented, tested |
| D-022 decide input validation | implemented, tested, approved (D-024) |
| D-023 SQLite ledger required for workload B | implemented, tested |
| D-024 trimpath, Linux x86_64 only, storage failures fail closed, `ReadID` removed | implemented, tested |
| D-025 DEP-1, C-1..C-6, C-4 grant integrity, adapter precedence, S-1, S-2, sanitized stderr | implemented, tested |
| D-026 verified lock-contention aborts, availability separate from correctness | implemented, tested, CI green at `7a5a366` |
| D-027 standardized concurrent-worker start | implemented (`52b31fe`), refined by D-028 |
| D-028 equivalent release protocol | implemented (`c5effec`), CI green E-044 |
| D-029 process-local coordination gate, `STATE_CONFLICT`, verified contention acceptance | implemented (`c5effec`), CI green E-044; process-local only |

### Historical E. Historical and current evidence ([TEST-EVIDENCE](TEST-EVIDENCE.md))

Current runtime/measurement records: E-042..E-047; published baseline CI `a91af1d`, run 42943984397 green. ENT-E01 records only readiness documentation checks. The next paragraph is historical evidence at `7a5a366`, not a current benchmark status.

At `7a5a366` (CI run 42898828550, success, all 5 jobs; and locally, E-035): Rust 58 unit + 3 integration tests; Go vet clean, race tests ok in 6 packages; both link SQLite 3.54.1 (source id `2026-10-16 14:45:20 555e07ef...`), identical settings; fixtures **447/447** in memory and on SQLite for each prototype; regressions 11/11; `m1/ledger_tests` **30** OK (13 storage failures, 3 timing integrity, 14 D-025); D-026 oracle negative tests **14** OK; memory property CI profile seeds 20261107 and 1; Rust-SQLite versus Go-SQLite broker campaigns with 64-way groups PASS (CI 348 cases, 6,780 checks; local 2,584 cases, 52,920 checks; 0 mismatches); mutation smoke 9 of 9 mutants caught for each (including `masked-effect`); harness self-tests 18 OK; benchmark dry run 0 correctness failures; M0 281 passed; drift, driver and docs checks OK. Availability (preliminary, not comparable before D-027): E-034 Rust 89 / Go 6 timeouts of 12,800; E-036 CI Rust 2 of 1,408 at 64-way. Guarantee level: **Tested (unit or reference) only**; no test result is a real-host security certification. **At that historical checkpoint no official measurement existed; E-046/E-047 now record the official measurements.**

### Historical F. Next task: M2 completion (see the top of this checkpoint and TASKS rows M2-00..M2-06)

Plan: [M2-START-PLAN](M2-START-PLAN.md). The completed M1-08 confirmation record follows for reference.

**Status (2026-11-12): ALL ITEMS DONE** (2: E-052; 4: E-053; 7: scorecard final draft with recommendation). Earlier status (2026-11-11): item 1 evidence bundle DONE (`m1/bench/evidence/2026-11-11-seed-20261111/`); item 3 DONE (E-048: instrumentation boundary, Go fixed); item 5 DONE (E-049: real SIGKILL campaign, 0 violations); item 4 tooling in place, edit must change retained compiled code before official timings (owner 2026-11-11); items 2 and 4 timings and item 7 pending: approved seeds 20261121 and 20261131, guard must pass before each run.

The owner supplied an explicit M1-08 review directive in session, then preferred Rust and delegated enterprise readiness planning. Preserve its bounded scope:

1. `a91af1d` is already published and all 5 jobs passed on that exact SHA; do not push it again or force-push. Inspect the original local tree and remote before any integration or later push. Preserve the full original evidence; inspect sizes/content/sensitivity and create a separate sanitized reproducibility bundle or archive/manifest while keeping raw local output ignored. Retain seed 20261111, raw samples/distributions, commit/binary/input/fixture hashes, toolchains/flags, environment, commands, run order, correctness and refusal counts. Never discard the only complete original copy.
2. Repeat the controlled comparison with at least two additional recorded seeds and independent run sets, alternating Rust/Go order. Retain raw data and run-to-run variation for kernel latency/throughput, memory, cold start, process throughput and SQLite broker metrics. Useful throughput counts successful operations separately from refusals.
3. Investigate the Go duplicates-workload process overhead with equivalent instrumentation and unchanged workloads. Distinguish serialization/buffering, startup/shutdown, instrumentation boundaries, GC, connection cleanup, defects and harness cost; report a verified cause or explicit unresolved limitation.
4. Replace newline-only build timings with a reproducible behavior-preserving, compiler-relevant edit in disposable clean source trees and isolated caches. Verify actual recompilation/relinking and retain repeated timings and commands.
5. Implement targeted M1 chaos/interruption coverage using disposable resources and real child-process termination/restart where feasible. Verify no grant overuse, unauthorized effect or duplicate dispatch after uncertainty; durable receipt/reconciliation and fail-closed storage behavior. A simulated early return is not a process kill. Keep the process-local reconciliation limitation unresolved and do not claim real-host certification.
6. Every new official comparative run requires full environmental readiness at its start: temperature, clocks/throttling indicators, load, power/battery and governor, plus clean recorded source/toolchains/binaries. Stop if any guard fails. Never bypass safeguards, change privileged settings or stop user applications. The existing owner directive authorizes these bounded runs conditional on the guard; no repeated permission request is needed within that scope. Do not run them on a replacement cloud host as if they reproduced the original environment.
7. Update the scorecard with correctness/security, repeated measurements, resources, dependencies, reproducibility, maintenance, broker behavior and explicit limitations. Separate measurements, facts and judgments; recommend Rust versus Go once targeted evidence is complete. Await the final owner decision before accepting ADR-0002. ADR-0008 remains APPROVED IN PRINCIPLE and production/release NO-GO.

Enterprise control implementation (ENT-01..ENT-08) belongs to later milestones and does not replace these investigations. Update handoff/evidence before compaction. This documentation checkout has not performed new comparative measurements, real process kills or preservation of the original ignored evidence.

### Historical G. Unverified security obligations and blockers (never claim otherwise)

Independent human review of the 26 golden cases and all M1 fixtures (REL-01); review of the 288 V1 rules (M6-RULES); SR-06 real-host verification (M5-SR06; adversarial trials only on a VM or separate machine); 16 D-014 risks open; authenticated approval service and evaluator issuance, attestation and signatures; real snapshot immutability and credential isolation; trusted production clock and key management; real process-kill and power-loss recovery (ledger crash tests are early returns); real external exactly-once effects (adapter simulated); remaining adversarial and host-bypass tests; real-host enforcement. ADR-0002 OPEN; ADR-0008 APPROVED IN PRINCIPLE; release and production NO-GO.

**Historical pre-measurement environment ([M1-06-READINESS](M1-06-READINESS.md)), not current readiness:** reading 2026-11-10: full-power charger not connected (battery discharging on a 5 V / 3 A USB-C supply, about 15 W); governor back to `powersave` (owner restored it); 1-minute load 3.52 (IntelliJ, 22 Docker containers, Chrome, Claude sessions); CPU 60 C (needs a fresh check). The guard (`m1/bench/wbench/envinfo.py`) must pass; never bypass or relax it; never change CPU settings or stop the owner's processes.

### Historical H. Commands

```bash
# state
git branch --show-current && git fetch -q origin && git status --short
git log --oneline -8 && git rev-parse HEAD origin/v2/architecture-rebuild
gh run list --branch v2/architecture-rebuild --workflow v2-docs.yml --limit 3
# build and unit tests
source m1/tools/env.sh
(cd m1/rust && cargo build --release --locked && cargo test --release --locked)
(cd m1/go && T="libsqlite3 sqlite_omit_load_extension" && go vet -tags "$T" ./... && go build -trimpath -tags "$T" -o proto ./cmd/proto && go test -race -count=1 -tags "$T" ./...)
R=$PWD/m1/rust/target/release/proto; G=$PWD/m1/go/proto
# fixtures, both ledgers
for b in $R $G; do python3 m1/driver/parity.py --proto $b --manifest m1/fixtures/manifest.json --repeat 2; WRIT_PROTO=$b python3 m1/driver/parity.py --proto $PWD/m1/tools/sqlite-ledger-proto.sh --manifest m1/fixtures/manifest.json --repeat 2; python3 m1/driver/parity.py --proto $b --manifest m1/props/regressions/manifest.json; done
# language-neutral and oracle tests
WRIT_RUST=$R WRIT_GO=$G python3 -m unittest discover -s m1/ledger_tests -v
python3 -m unittest discover -s m1/props/tests -v
# properties (memory and SQLite) and mutation smoke
python3 m1/props/run.py --profile ci --seed 20261107 --rust $R --go $G --out /tmp/p.json
python3 m1/props/run.py --campaign broker --ledger sqlite --seed 20261107 --cases 300 --repeats 2 --rust $R --go $G --out /tmp/ps.json
python3 m1/props/mutants/smoke.py --real $R --seed 7 --cases 300 --out /tmp/sr.json; python3 m1/props/mutants/smoke.py --real $G --seed 7 --cases 300 --out /tmp/sg.json
# harness and other checks
WRIT_BENCH_RUST=$R WRIT_BENCH_GO=$G python3 -m unittest discover -s m1/bench/tests
python3 m1/bench/bench.py --dry-run --seed 20261107 --rust $R --go $G --out /tmp/dry.json
(cd m0 && .venv/bin/python -m pytest -q); python3 m1/fixtures/export_m0_fixtures.py --check; python3 -m unittest discover -s m1/driver/tests; python3 scripts/check-v2-docs.py
# environment (read only)
cat /sys/devices/system/cpu/cpufreq/policy*/scaling_governor | sort | uniq -c; cat /sys/class/power_supply/ACAD/online /sys/class/power_supply/BAT1/status /proc/loadavg
```

### Historical I. Requires owner approval

Every push (fast-forward only, never force); deleting files; changing frozen fixture expectations; any new decision or change to D-017..D-027; benchmark or build-time measurement runs outside the bounded M1-08 directive (guard must always pass); CPU or system settings; stopping the owner's processes; choosing Rust or Go; marking ADR-0002 or ADR-0008 ACCEPTED; anything touching `main`, V1 trees, the M0 harness or `hook-audit/`.

### Historical standing facts (2026-11-10)

1. **Objective:** Writ V2, a model- and domain-agnostic governance, retrieval and memory platform ([master plan](MASTER-IMPLEMENTATION-PLAN.md)).
2. **Key files:** [M0-GO-NO-GO](M0-GO-NO-GO.md), [M0-GO-SIGNOFF-PACKAGE](M0-GO-SIGNOFF-PACKAGE.md), [TASKS](TASKS.md), [DECISION-LOG](DECISION-LOG.md), [TEST-EVIDENCE](TEST-EVIDENCE.md), [SR-06-TRIAL-PLAN](../audit/m0/SR-06-TRIAL-PLAN.md), `m0/` harness, `docs/contracts/`.
3. **Do not reverse:** D-001..D-013 (accepted); D-014 ACCEPTED 2026-11-07 (development only; release standard revisited at release milestone); D-015, D-016. In particular D-008 precedence and scoped ids, D-009 no grant inheritance, D-010 adapter-sealed broker ingress with a key-free kernel, D-011 owner policy decisions (not review verdicts), D-012 full-request fingerprints and project-scoped evidence, D-013 artifact and signoff scope.
4. **Open gates:** 26 golden cases PENDING INDEPENDENT REVIEW (REL-01 before release); 288 rules unreviewed (M6-RULES before import); SR-06 NOT EXECUTED (M5-SR06; adversarial trials only on a VM or separate machine). 16 risks open with recommended dispositions, owner signature pending.
5. **Known items:** V1 undeclared deps PyYAML and tokenizers (R-V1PKG); V1 ONNX Runtime telemetry (R-V1TEL, V2-TEL); golden case 24 misnamed; RM-01 composite effects; production key management, signed policies, trusted clocks, TOCTOU and authenticated signoff provenance assigned to M3 to M6.
6. **Prohibited until further decisions:** public release, production deployment, privileged production workloads, unverified security or enforcement claims.
