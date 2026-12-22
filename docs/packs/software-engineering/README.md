# V1 implementation inputs for the Software Engineering pack

The planning queue targets the unsigned `org.writ.software-engineering` 0.1.0 design fixture. It gives the package implementer a proposed use for every source identity in the V1 inventory, including exclusions. The package owner and named independent reviewers decide what ships. [Queue](v1-planning.csv) · [Target manifest](../examples/software-engineering.json)

The source is `writ-corpus.cypher` at `ebdafe5450b201339f81e717ed104e6bcfd3fe3e`, export SHA-256 `cc34b71a9c7c1eddc06b8ba296b78a3b2c3fec151847eee088399095134d9e96`. Join the 468 rows to M12 catalog records by `legacy_id`, `label` and `source_record_sha256`, under that exact origin. The source record hash covers the canonical source properties. The M12 preview preserves the graph and separates legacy enforcement claims. All 1,268 typed edges remain source references for review. Follow-up pack design must select both endpoints and review the meaning of each retained edge. V1 dispatch, gate and ordering edges carry no workflow or policy authority. [Pinned inventory](../../audit/m0/v1-corpus-manifest.json) · [Catalog transformation](../../../m12/migration-fixtures/import_v1.py)

## Rule selection

The [owner review packet](owner-rule-review.md) lists the individual held and excluded rules, their V1 bindings or scope rationale, and their decision worksheets.

The proposal takes the M0 software-engineering affinity as its initial domain boundary. This covers API design, architecture, code quality, database, frameworks, languages, performance, scaling, security and testing. The queue retains all first-pass dispositions verbatim. Its worksheet key identifies the existing batch CSV and companion Markdown in the M0 review directory.

| Proposed use | Rule count | Package work |
|---|---:|---|
| `advisory_text` | 213 | Submit the guidance for scoped advisory retrieval. The reviewer checks applicability, conflicts and surviving intent before import. |
| `evaluator_review` | 20 | Hold each legacy binding for an individual decision. A candidate that retains enforcement intent needs a scoped V2 evaluator, positive and negative fixtures, and a missing-enforcer case that yields UNVERIFIED. The independent reviewer must verify the deployed enforcement point. |
| `outside_package` | 55 | Refer the 41 workflow-core, ten general and four research-investigation rules to their respective owners. Retired mechanisms and unverified claims remain visible in the M0 proposal column. |

The named human reviewer records disposition, surviving intent, destination, conflicts, evidence, date and rationale in the existing worksheet. Pack selection and production enforcement require separate authority. The package implementer uses the M6 import, versioned evaluator registry, publication and ingress requirements for any accepted enforced rule. [Rule inventory](../../audit/m0/rule-disposition.csv) · [Review instructions](../../audit/m0/rule-review/README.md) · [Rule registry](../../../m6/rule-registry/README.md)

## Knowledge selection

| Proposed use | Knowledge count | Package work |
|---|---:|---|
| `advisory_text` | 27 | Adapt the identified engineering techniques, anti-patterns and skills into scoped prose. Review host-specific statements before drafting. |
| `advisory_summary` | 43 | Recheck each abstraction against every rule it summarizes. All its ABSTRACTS targets are advisory engineering candidates. An eventual change to a target's reviewed disposition requires revisiting the summary. |
| `hold_summary` | 19 | Withhold abstractions with out-of-scope or held constituents. Review or rewrite at source-rule granularity. |
| `index_design` | 14 | Use engineering category names to draft retrieval facets. Select members explicitly. |
| `workflow_design` | 37 | Use playbooks, phases and workflow-dependent guidance to draft typed steps, transitions and evidence. Preserve the existing PR review publish ceremony requirement. |
| `task_design` | 5 | Use the V1 explorer, planner, implementer, test writer and reviewer briefs to specify task inputs and outputs. Each V2 capability request and effect needs its own authority. |
| `example_design` | 9 | Adapt worked examples, pressure scenarios and counters into non-governing cases for later tests. Review expected outcomes separately. |
| `retire_host_mechanism` | 10 | Retain provenance for host-specific orchestration, session modes, injection and diagnostics. Re-express any surviving intent through the V2 owner. |
| `outside_package` | 16 | Route general communication, meta-authoring, research and excluded categories to their owners. |

For the first implementation slice, map the reviewer brief and review-request playbook to the existing `pr.review` workflow. Bind its findings artifact and source-line evaluator before packaging. Use the explorer brief and scoped investigation skill to draft the missing `code.investigate` workflow. Planning, implementation and test-writing still need task contracts, evidence, budgets and artifact schemas. The V1 tool lists, prompt floors and host commands remain historical inputs. [V1 roles](../../../agents/) · [Pack architecture](../../architecture/capability-packs.md)

Import and activation require owner-selected tenant and project, reviewed content, publisher trust, verified dependencies, schema and evaluator bindings, scoped broker policy and the applicable protected release gates. Historical decisions require owner review and Recall consent. Prior approvals remain archival. The queue carries planning metadata only.

Run the queue checks from the repository root with `python -m unittest discover -s docs/packs/software-engineering -p test_planning.py`. They verify source and worksheet joins, duplicate and missing identities, rule routing and abstraction boundaries against the pinned Git blob.
