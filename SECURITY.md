# Writ security policy

## Reporting

Send suspected vulnerabilities privately through GitHub private vulnerability reporting when enabled, or to the security contact for your installation. Include the Writ version or commit, affected profile, platform, component or package, observed impact and a way to reach you. Omit credentials and customer records. [Private vulnerability report](https://github.com/infinri/Writ/security/advisories/new)

## Coverage

Experimental V2 Core verifies signed packages and scopes their retrieval and receipts. The workshop uses disposable identities. Governed deployments supply trusted identity, publisher and approval authorities. A host can enforce only the effects it reliably mediates. Prompts, package declarations and retrieved content cannot grant permissions. Stable release, live host containment and hardware authenticator qualification remain open. For this revision, see `docs/security/qualification.md` in the source checkout.

## Response and release

The release owner assigns a triage owner and traces the affected versions to source, lockfiles, built components and the installation SBOM. Record exposure, available containment and dependency gates by profile. Review the patch, dependency and licence changes, and CI results for the exact source. Exercise the prior, patched and rolled-back installation with the same acceptance checks. For stateful services, verify the recovery point, schema compatibility, audit continuity and outstanding effects before approving a cutover or rollback.

Retain patch digests, tests, approvals and operator observations. Notify operators through the agreed incident channel and update the advisory with affected and fixed versions. Linux native delivery includes the operating guides under `docs/operations/` and the distribution procedure under `m12/migration-fixtures/`. Use the sources for the affected version when evaluating a release.

The signed-stage source scan applies rule `SEC-CRYPTO-KEY-001` to manifest-bound operator and schema sources. Its report identifies files, digests, rules and line numbers. Binary, upstream dependency, deployment-secret and repository-history scanning have separate coverage.
