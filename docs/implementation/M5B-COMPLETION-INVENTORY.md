# M5b engineering and acceptance inventory

The recovered development baseline is `d661438`. It includes dependency
checkpoint `bac12a55` and passed all six ordinary hosted jobs. The
implementation column describes the available components, including
subsequent offline development. [Baseline CI](https://github.com/infinri/Writ/actions/runs/47228207531)

Recovery for the current cycle confirmed `3e917332e1a48c9eaa341c4c70e4725d82faf930`
locally and remotely, with all six hosted verification jobs successful at
that exact commit. This is historical CI for the recovered baseline.
[Recovered baseline CI](https://github.com/infinri/Writ/actions/runs/47241843594)

| Task | Implemented and conventionally exercised | Ordinary implementation and testing remaining | Protected integration, specialist qualification and owner actions |
| --- | --- | --- | --- |
| M5b-00 | Contract and integration sequencing recorded in D-047. | Track evidence against each downstream task. | M5a prerequisites apply independently to the features that consume them. |
| M5b-01 | Proposed HostAdapter envelopes, coverage and outcome schemas, and Rust mapping and portability fixtures. The lead reviewed the three proposed schemas and their fixtures on development source `31473ea717b513efc6afb19f4c2518849d304a9a`. The pinned schema, normalizer and kernel tests verify governed unknown-tool denial, advisory ungoverned reporting, exclusion of host identity from grant selection and refusal of direct promotion. | Development contract review complete at the M5-START-PLAN §6.2 stopping condition. | Observed coverage still requires the pinned-host trials under M5b-03/08. |
| M5b-02 | Development MCP shim, strict effect-reply decoder and recording-peer forwarding. Locked Linux build and 11 cases, including stdio negotiation at 2025-11-25, passed in the sandbox. | Repeat locked verification for a release candidate when designated. | Combined dependency review and separate D-048 release disposition. The Chrono exception has a defined scope and expiration. |
| M5b-03 | The advisory hook, MCP forwarding, closed create-only decoder and service sealing are implemented. The trusted in-process handler uses the registered root, checked immutable snapshot and sole reconciled broker. The SQLite regression covers normal and failed effects, altered-session rejection and recovery. | The next engineering step is installation wiring to the authenticated host listener and its real filesystem adapter. Both consume the verified M5a service, keys and root. | Obtain M5a-04/05/09 verification and the J-2/J-8 listener disposition, register the admitted peer and effect root, then exercise the installed hook/MCP paths on pinned Claude Code. Publish observed coverage of mediated and unmediated tools. Independent review covers identity, interleavings and side effects. |
| M5b-04 | One-shot CLI entry point with reviewed installation identity input, argument normalization and result delivery. A single authenticated exchange handles submission or scoped receipt readback, classifies uncertain results and retains the original idempotency key. The packager atomically stages a bound executable from locked build outputs at a new path and refuses existing destinations. Process tests exercise exact-key restart reconciliation with a recording peer and check the stable operator result and exit codes. | Run the installed transport and restart rehearsal on the reviewed endpoint once it is designated. | Trusted endpoint selection and deployment remain bound to the J-2/J-8 disposition. Governed request processing also depends on M5b-03. |
| M5b-05 | Closed tool arguments, eligible deterministic provider routing, bounded correlated streams and independent usage reconciliation. Managed streaming combines eligibility, a transport callback and a shared fallback budget. An observed cancellation is terminal even when accounting remains uncertain. The optional Linux client loads installation-owned routing configuration, checks local provider and meter identities, and bounds streaming, cancellation and independent usage lookups. Requesting-side SQLite accounting claims unique request IDs, commits exact reservations before transport and records immutable final readings before reuse. A restart can reconcile an exact attempt without readmitting generation. OpenAI Chat Completions translation covers bounded request encoding, streamed text and tool calls, and provider-reported totals. The Linux HTTPS transport enforces its exact configured destination and scoped routing, rejects redirects, interrupts blocked I/O and shares a generation deadline across fallback. Its local provider-unit preflight counts the exact serialized request through a configured counter, and HTTPS requires a journal-backed budget before dispatch. Loopback TLS tests cover outage fallback, exact meter lookups, destination selection, cancellation, and an incomplete transfer. Exact-attempt charge readback recovers an uncertain charge after restart without rerunning inference. The isolated SQLite meter persists immutable final charges from a caller-verified measurement and answers authenticated, bounded read-only lookup connections. Versioned hosted installation settings, exact-digest curl staging and reference count validation are implemented. The packaged executable and hosted settings run through the loopback TLS fixture. Typed HTTPS failures survive normalization and are reported after independent accounting when a final measurement is available. | Select the target model, tokenizer and framing contract, then implement or adopt the production counter and verify reference counts. Select the reviewed target curl build, its runtime libraries and trust bundle. Connect the separately authenticated usage producer with exact attempt correlation and rehearse the installed production peer. | Independent review of data egress, platform HTTPS binding and usage claims. The external-host path remains independent of managed providers. |
| M5b-06 | Scoped exact-generation session and delegation replay, canonical chain fingerprint and isolated SQLite lifecycle persistence with exact-revision recovery and atomic ordered history import. Tests cover substituted history, exact retries after later revisions, and rollback after a partial write. | Review authoritative store placement, source provenance, authenticated lifecycle writers and lifecycle recovery. Implement reviewed versioned proof encoding, grant, approval and transition bindings, and use-time validation. Exercise these through trusted service entry points, including reissue and substituted parents. | Enforce authenticated delegation only after M5b-03, M5a-05 and proof review. Independent review covers lifecycle authority and all separation-dependent relying parties. |
| M5b-07 | The reviewed staging preflight and evidence template cover the source, Claude executable, adapter and two settings files. The ordinary CLI dry run verified the four file digests and refusal of changed, hidden or substituted inputs. | The next hookup and rehearsal require the admitted M5b-03 adapter and M5a-03 guest, the verified Claude 2.1.318 artifact and both installed settings. | The owner designates the guest and operator. Stage and inspect the actual installation before a credentialed trial. The live 69-case campaign and section 9 remain M5b-08. |
| M5b-08 | No completed live measurements recorded for this candidate. | Address ordinary product defects revealed by preflight and live trials. | Named operator runs the approved 69 priority cases and section 9 in the designated guest with a dedicated revocable credential. |
| M5b-09 | Real-authenticator checklist and sanitized evidence index checks. The service has exclusive stopped-ledger admin bootstrap, subject-bound bootstrap audit readback, a browser enrollment workflow and scoped trial readback. The private loopback delivery helper can bind the same port after a completed ceremony. Offline tests cover delivery, evidence indexing and readback. A disposable installed-binary rehearsal used actual SQLite, the private delivery helper and Chromium virtual WebAuthn to verify interrupted bootstrap recovery and committed audit readback. | Rehearse the reviewed private channel and approved packaging in the designated guest. | Verified M5a-04 service environment and approval channel. Owner supplies named devices and browser versions. |
| M5b-10 | Hardware trial inputs prepared. | Complete the operator rehearsal and resolve demonstrated product defects. | Owner operates roaming FIDO2 and platform passkey in disposable state. Independent review validates host binding, loopback behavior and real user verification. |
| M5b-11 | Architecture and boundary review inputs available. | Resolve engineering defects and record fixes against the reviewed candidate. | Independent SME reviews the adapter boundary and authenticated delegation. |
| M5b-12 | Development evidence and open work inventoried. | Assemble exact-source build inputs, CI, test results, limitations and rollback instructions for the candidate. | Attach protected and independent results with exact artifact and attempt bindings. |
| M5b-GATE | M5b remains unaccepted. | Finish ordinary implementation and testing above. | The M5a gate and M5b acceptance criteria require owner disposition. |

## Conventional verification

- For M5b-01, the Draft 2020-12 schema suite passed with jsonschema 4.23.0.
  Rust 1.99.1 built the kernel and RPC crates from the locked manifest. The
  normalizer suite passed with warnings denied, including strict malformed
  and oversized input refusal, the paired kernel decisions, and forged
  authority and transition refusals. The development contract applies to
  fixture behavior. M5b-03 owns the observed coverage matrix.
- For M5b-03, an absent root route produced an error and no receipt in the
  SQLite ledger. The registered route applied the sealed request through a
  controlled SQLite adapter and returned the stored receipt key as an opaque
  digest. Reopening both stores and reconciling replayed the original outcome
  even when a new invocation of that adapter would have failed. A new
  connection with the same key and a different sealed session was refused.
  A separately submitted adapter failure returned its own receipt with scoped
  `observed_failure` readback.
  The normal `Running` registration path refused missing, mismatched,
  duplicate or malformed roots. An exact root on the unverified deployment
  refused readiness before installing the callback. A conventional cross-client
  check passed byte-identical frames from the Claude normalizer and actual
  CLI argument parser to the in-process service, which refused unverified
  snapshots. The runner-only socket refused each frame and scoped readback
  showed no receipt. Installing the host write path still requires
  M5a-04/05/09 verification and the reviewed J-2/J-8 listener decision.

- On Linux amd64, the staged profile launcher checked the executable, CA
  and reviewed ELF closure before executing the tested curl with the reviewed
  interpreter and search settings. The installed hosted client passed the
  loopback outage and fallback rehearsal with independent meter readback.
  Two local staged certificates exercised rotation, refusal of the other
  generation and rollback. The managed workspace passed 72 tests, pinned
  formatting and strict Clippy. Target image provenance and the provider's
  attested model, framing, count and final usage contracts remain open.
  [Production input decision](../../m5/model-contracts/PRODUCTION-DECISIONS.md)
- Thirteen SQLite/meter boundary tests passed, including discovery of
  outstanding requests under the durable namespace after restart.
  Eighteen scoped lifecycle tests passed, including atomic commit or rollback
  of a workflow fact and its checked transition, and refusal after a partial
  write. Installation still needs the admitted writers, proof verification
  and relying-party bindings in M5b-03 and M5a-05.
  [Recovery](../../m5/model-contracts/README.md#durable-requesting-side-reservations) ·
  [Lifecycle transaction contract](../../m5/host-contracts/DURABLE-DELEGATION.md)

- Version 2 runtime settings and the requesting SQLite store bind requests to
  a durable meter namespace before dispatch. The runtime refuses mismatched
  settings before reserving. Restart readback refuses a different namespace
  or a legacy request without a retained binding before connecting. Existing
  reservations remain accessible for exact reconciliation with independently
  verified usage. [Meter namespace contract](../../m5/model-contracts/PRODUCTION-DECISIONS.md#durable-meter-namespace)
- The managed model workspace passed 69 tests, pinned formatting, locked
  offline build and strict Clippy with Rust 1.99.1. Version 2 hosted settings
  use the checksum-verified packaged CA bundle and an explicit empty CA
  directory. Loopback TLS verification confirms that the additional trust
  directory honored by version 1 is excluded by version 2. A missing or
  populated directory prevents connection and reservation. Target-package
  provenance, dynamic library closure and target trust rotation are still
  open. [Trust decision and loopback measurements](../../m5/model-contracts/PRODUCTION-DECISIONS.md#explicit-ca-trust)
- The locked offline model workspace passed 66 tests, formatting and strict
  Clippy. The HTTPS regression covers a provider rejection with an independently
  recorded final charge bound to its original attempt.
- A pinned Rust 1.99.1 debug build passed four advisory hook packaging tests
  and ten host command process tests, including listener restart, lost
  acknowledgments and refusal to replace an existing host command package.
- The installed bootstrap rehearsal passed using a debug service build, Python
  3.14 and Chromium 156.0.8078.79 in the sandbox. It checked exact-subject
  readback before enrollment, after interruption and after the committed
  ceremony. The browser used CDP virtual authentication with simulated user
  verification. Only a loopback delivery helper and stopped-ledger maintenance
  commands ran against temporary state. [Rehearsal command](../../m5/authenticator-trials/README.md#conventional-installed-bootstrap-rehearsal)

The recovered private records corroborate the in-unit `ENOSYS` failure and
bind the installed worker fragment to its source. Attribution still requires
the guest's exact systemd package build and invocation-scoped restrictions.
The read-only J-2/J-8 observation requires verified worker readiness.

## Work classification

**1** product implementation complete for the implemented slice above.
**2** conventional testing complete for the implemented slice.
**3** ordinary engineering or conventional testing outstanding.
**4** protected integration dependency.
**5** independent specialist qualification.
**6** owner operation.

| Task | Classification |
| --- | --- |
| M5b-00 | 1, 3, 4 |
| M5b-01 | 1, 2 |
| M5b-02 | 1, 2, 3, 5, 6 |
| M5b-03 | 1, 2, 4, 5 |
| M5b-04 | 1, 2, 3, 4 |
| M5b-05 | 1, 2, 3, 4, 5 |
| M5b-06 | 1, 2, 3, 4, 5 |
| M5b-07 | 1, 2, 4, 6 |
| M5b-08 | 4, 6 |
| M5b-09 | 1, 2, 3, 4, 6 |
| M5b-10 | 1, 2, 3, 4, 5, 6 |
| M5b-11 | 3, 5 |
| M5b-12 | 1, 3, 4, 5 |
| M5b-GATE | 4, 5, 6 |

[Listener decision and startup evidence](M5B-LISTENER-DECISION.md) ·
[Acceptance task register](TASKS.md) ·
[Continuing engineering evidence](M5-CONTINUATION-REVIEW.md)
