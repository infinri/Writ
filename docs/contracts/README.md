# Writ V2 versioned contracts

## Published acceptance contracts

On 2026-12-12 the owner authorized publication of these exact reviewed versions under D-066. [Decision log](../implementation/DECISION-LOG.md)

| Production schema | Consumer and binding |
|---|---|
| [authenticated-acceptance-record/1](authenticated-acceptance-record-1.schema.json) | The broker verifies the acceptance service's MAC and passes the authenticated inner record to the kernel. Required human criteria refuse on this version. |
| [authenticated-acceptance-record/2](authenticated-acceptance-record-2.schema.json) | The broker and M4 signoff path additionally resolve authenticated human signoff references at use time. Version 1 keeps its original signing bytes and semantics. |
| [evaluator-registry-entry/1](evaluator-registry-entry.schema.json) | Registry administration, the controlled runner and broker promotion use the scoped, current evaluator and command binding. |
| [runner-attestation/1](runner-attestation.schema.json) | The controlled runner produces the mechanical attestation. The broker verifies its purpose-specific MAC, bindings, freshness and single consumption. |

The files retain the reviewed bytes, including their historical titles, schema identities under `/contracts/proposed/` and existing reference targets. Existing fixtures and version-specific verifiers continue to apply. Publication grants no runtime authority. D-038 keeps `evaluation-record-scope/1` historical, with evaluation scope sourced from the authenticated record. The quorum versions `authenticated-acceptance-record/3` and `runner-attestation/2` retain their D-061 development scope. [Enforcement and compatibility](../implementation/M3-ACCEPTANCE-CONTRACTS.md)

The other contracts below retain their individual design and implementation status.

## Execution and authority

- [Action Request](action-request.schema.json), [Decision](decision.schema.json), [Effect Receipt](effect-receipt.schema.json), [Audit Event](audit-event.schema.json), [Policy Manifest](policy-manifest.schema.json).
- M0-03a drafts: [Principal Proof](principal-proof.schema.json), [Approval Grant](approval-grant.schema.json), [Broker Permit](broker-permit.schema.json), [Policy Bundle](policy-bundle.schema.json). Digests use the canonical JSON form defined in `m0/writ_m0/canonical.py` ([D-006](../implementation/DECISION-LOG.md)). ApprovalGrant binds the sorted `requested_capabilities` set (SR-02). The M0 broker accepts ActionRequests only when sealed by a registered adapter ([D-010](../implementation/DECISION-LOG.md)); permits are single use (SR-07). BrokerPermit and EffectReceipt bind `request_fingerprint`, the canonical digest of the complete request (SR-10, SR-11, D-012). Evidence and Artifact require `project_id`; sources resolve per tenant and project, and evaluation fails for artifacts or signoffs outside the task's tenant, project and task (SR-05, SR-12, D-013).

## Draft management

The [request](management/draft-request.schema.json) and [response](management/draft-response.schema.json) contracts cover the [disposable /manage/v1 policy draft workflow](../../m6/management/README.md) under D-054.

## Model and domain independence

- [Model Capabilities](model-capabilities.schema.json), [Model Request](model-request.schema.json), [Model Event](model-event.schema.json).
- [Capability Pack](capability-pack.schema.json), [TaskSpec](task-spec.schema.json), [Artifact](artifact.schema.json), [Evidence](evidence.schema.json), [EvaluationRecord](evaluation-record.schema.json).
- Three [TaskSpec fixtures](fixtures/) demonstrate coding, research and noncode review without core file-specific fields. [Domain fixtures](fixtures/domains/) add artifacts, evidence and source catalogs for each, plus negative cases (fabricated citation, missing counterevidence). Evidence gained optional `evidence_kinds`, `stance`, `source_published_at` and `quoted_excerpt` so evaluators can verify claims instead of trusting producer status.

The example manifests use symbolic `writ://` artifact references. The runnable package profile binds a published artifact schema by digest in a signed envelope and validates the result before committing its receipt. Caller authentication and broker authorization remain separate checks. Consumers must validate model output locally even when a provider offers structured responses. [Package tutorial](../../m11/README.md) · [Management operations](../../m6/management/README.md#run-capability-pack-administration)

Use the qualification record for the target deployment before relying on a contract in production. [Profile qualification](../security/qualification.md)
