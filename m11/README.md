# Author and run a custom package

Build an archive lookup package from the museum catalog example. It searches one document and returns the digest of the matching evidence in a JSON artifact.

## Linux development installation

Install Core with the workshop option. Continue in the same Bash shell with the disposable directory `$work`, the prefix `$work/core` and `WRIT_CONTRACT_PYTHON` set by the installation guide. [Linux source installation](../docs/getting-started/install.md)

## Author and register

Copy the installed example. Give it an archive-specific task and workflow, and narrow its output schema to at most one match.

```bash
cli="$work/core/bin/writ-pack-workshop"
package="$work/my-package"
state="$work/state"
cp -R "$work/core/share/writ-core/examples/catalog" "$package"

python3 - "$package" <<'PY'
import json
import sys
from pathlib import Path

package = Path(sys.argv[1])
manifest_path = package / "manifest.json"
manifest = json.loads(manifest_path.read_text())
manifest["domain"] = "archive"
manifest["task_types"] = ["archive.find"]
manifest["workflows"][0].update(workflow_id="find-source", task_type="archive.find")
manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")

schema_path = package / "artifact.schema.json"
schema = json.loads(schema_path.read_text())
schema["properties"]["matches"]["maxItems"] = 1
schema_path.write_text(json.dumps(schema, indent=2) + "\n")
PY

"$cli" register "$state" "$package"
```

Pass a state path that does not exist. The workshop creates it during registration. The workshop publishes the artifact schema, signs an envelope containing its digest, installs version `1.0.0` and enables it. Keep the example's `sample-pack` identity and publisher fields for this exercise. The workshop provides disposable signing and approval identities, the scope `m6-lab/offline-proof` and a fixed clock. [Manifest schema](../docs/contracts/capability-pack.schema.json) · [Envelope schema](../docs/contracts/management/pack-envelope.schema.json) · [Lifecycle operations](../m6/management/README.md#run-capability-pack-administration)

## Run and read the receipt

Pass the workflow ID you declared and a nonblank query of up to 256 UTF-8 bytes. The last argument selects one regular UTF-8 file of up to 16 KiB. The package manifest cannot choose this file.

```bash
source_file="$package/source.txt"
"$cli" run "$state" sample-pack 1.0.0 lookup-1 find-source basalt "$source_file"
"$cli" result "$state" sample-pack 1.0.0 lookup-1
sha256sum "$source_file"
```

The `run` and `result` commands return the same receipt, with `workflow_id` set to `find-source` and `task_type` set to `archive.find`. Its `artifact.matches` array contains one string, `sha256:` followed by the first field printed by `sha256sum`.

```bash
"$cli" run "$state" sample-pack 1.0.0 lookup-1 find-source basalt "$source_file"
"$cli" run "$state" sample-pack 1.0.0 lookup-2 find-source tapestry "$source_file"
```

The first command returns the original receipt without reading the file again. Run IDs belong to the caller within the registry. Reusing one with a different package, version, workflow or query returns `REVISION_CONFLICT`. Use a new ID to search again, including after a source edit. The sample contains no `tapestry`, so `lookup-2` returns `{"matches":[]}` in its artifact.

## Governed owner integration

A deployment supplies publisher trust, scoped credentials, the contract validator, evaluator ledger, approval channel and an authorized knowledge reader. Bind the published artifact contract digest into the signed envelope, then preview and commit installation and enablement in the target scope. The management client submits `packs.run` to the configured pack owner with the package ID, version, workflow ID, query and run ID. Fetch the receipt with `packs.result` using the same scope, caller, package version and run ID. Historical receipts remain readable after disablement. [Owner provisioning](../m9/management/README.md#live-contract-and-pack-owners) · [Management requests](../m6/management/README.md#run-capability-pack-administration)

## Shared M11 scope

The experimental runner executes `knowledge.search` then `record`, returning one schema-checked JSON artifact. Use ephemeral memory, empty tool and evaluator lists, and no human gates in this workflow. Each registry accepts up to 8,192 committed receipts. Managed model loops, executable plugins and distributed scheduling remain deferred. Production host and release qualification remain open. [Release and qualification criteria](../docs/implementation/V2-PUBLIC-DEVELOPMENT.md)
