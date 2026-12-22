# Install Writ Core and run a package

## Linux development installation

Use a new, user-owned prefix. The installer builds the locked service and management client. The optional workshop also installs the declarative example, a Python CLI and the separate disposable signing tools under that prefix. It starts no services. The commands below run on Linux x86-64 with Bash, a native build toolchain and Python with venv and pip.

```bash
# On a fresh developer machine, install the repository-pinned Rust and SQLite inputs.
bash m1/tools/install-toolchains.sh
bash m1/tools/install-sqlite.sh
. m1/tools/env.sh

work=$(mktemp -d)
python3 -m venv "$work/validator"
"$work/validator/bin/python" -m pip install -r requirements-v2-docs.txt
export WRIT_CONTRACT_PYTHON="$work/validator/bin/python"

scripts/install-v2-core.sh "$work/core" --workshop
cp -R "$work/core/share/writ-core/examples/catalog" "$work/my-package"
cli="$work/core/bin/writ-pack-workshop"
"$cli" register "$work/state" "$work/my-package"
"$cli" run "$work/state" sample-pack 1.0.0 first locate basalt "$work/my-package/source.txt"
"$cli" result "$work/state" sample-pack 1.0.0 first
```

The matching digest equals `sha256sum "$work/my-package/source.txt"`. The disposable reader accepts a single UTF-8 document up to 16 KiB. A new run ID and a query absent from the document return an empty match list. Reusing the original ID and request returns the committed receipt across process restarts. Reusing the ID with changed request fields refuses. A later retrieval or a retry against another document needs a new ID.

For a Core-only install, omit `--workshop`. The installed commands are `bin/writ-serviced` and `bin/writ-manage-local`. The native archive and service installation procedures cover socket ownership, bootstrap, signed distribution inventory and private operator inputs. [Native delivery](../m12/migration-fixtures/README.md) · [Installed management client](../m9/management/README.md)

## Author and register

Copy the example directory. Edit its domain, task type, workflow ID and artifact type in `manifest.json`, and edit the matching output constraints in `artifact.schema.json`. The workflow's task type must appear in `task_types`. Keep the ordered `knowledge.search`, `record` steps for this execution profile. Supply one JSON artifact, no tool capabilities, empty evaluators and ephemeral memory. The package can narrow the artifact schema. The owner validates the actual artifact before committing. The owner selects the source independently of the manifest.

The workshop uses the preauthorized `sample-pack` namespace, scope `m6-lab/offline-proof`, test signing key, distinct scoped management roles and fixed test clock. Each registration creates a new private state directory. It publishes the custom contract, binds its returned digest into the signed envelope, installs the immutable version, then enables it under a separate ceremony. To inspect an interrupted registration, keep the state directory and use the existing lifecycle history and recovery operations. [Manifest contract](../docs/contracts/capability-pack.schema.json) · [Signed envelope](../docs/contracts/management/pack-envelope.schema.json) · [Lifecycle operations](../m6/management/README.md#run-capability-pack-administration)

## Governed owner integration

Use the deployment's pack namespace, key ID, publisher, contract identity and scope. The live owner composes `PackRegistry::new_service(...).with_knowledge(&reader)`, using the installation's M9 `KnowledgeReader` with its admitted M7 catalog and knowledge policy. Serve it through `governed_owner::Owner::Packs`. Supply the credential catalog, evaluator ledger capability, contract validator, publisher trust and current human approval channel as documented. The source installer supplies binaries. The deployment owner must provision and admit these authorities. [Owner integration](../m9/management/README.md#live-contract-and-pack-owners)

1. A contract author creates the custom artifact schema. A publisher previews and commits its publication. Include the returned contract digest in the pack envelope and have the authorized publisher key sign its canonical payload under the pack signature purpose.
2. In the same scope, preview and commit `packs.install`, inspect or verify the installed version, then preview and commit `packs.enable`. Each mutation binds the expected revision, human presentation, intent digest and idempotency key. Inspect the selection and history through the existing management client.
3. With the pack owner socket and UID configured, submit the following body to `writ-manage-local packs MANAGEMENT_DB CREDENTIAL_FILE` on stdin. The authenticated management Viewer or Operator needs access to the same project as the active version.

```json
{"version":"/manage/v1","scope":{"tenant":"museum","project":"collection"},"operation":"packs.run","pack_id":"org.museum.catalog","pack_version":"1.0.0","workflow_id":"locate","query":"basalt","run_id":"lookup-1"}
```

4. Use `packs.result` with the same scope, pack ID, version and run ID to retrieve your receipt. It identifies the subject, timestamp, registry, selection revision, signed envelope, request and knowledge result digests, task, workflow and ordered matching evidence digests. Read current source text and provenance through the separately authorized `knowledge.search` operation. Only digests of retrieved evidence are retained in the workflow receipt.

The registry holds the package and evaluator fences, checks publisher and contract eligibility, and rechecks the caller before committing. Unknown steps, human-gated workflows and effectful tools cannot execute through this reader. Privileged effects and authenticated signoff continue through their respective broker and approval paths. The new run table initializes atomically on first use in existing pack registries. It accepts up to 8,192 committed receipts per registry. Historical result reads survive disablement.

## Shared M11 scope

The demonstrated workload is a custom package retrieving scoped evidence and returning schema-checked references. Its shared requirements are source installation, package-authored declarations, verified registration and selection, bounded workflow execution, scoped retrieval, retry and audit. Software investigation, patch generation, test planning and PR review belong to the Software Engineer Package. Other domains supply their own tasks and criteria. Managed model loops, executable plugins and distributed scheduling remain deferred pending their own workload and approval. [Release and qualification boundaries](../docs/implementation/V2-PUBLIC-DEVELOPMENT.md)
