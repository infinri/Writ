# Review a V1 corpus for V2

V1 users can continue to use the Claude Code integration on `release/1.x`. The V2 importer reads a committed V1 corpus, previews its transformation and can stage the reviewed records for a scoped knowledge publisher. It does not upgrade a running V1 installation. [V1 maintenance guide](https://github.com/infinri/Writ/blob/release/1.x/v1/README.md) · [Importer](../../m12/migration-fixtures/import_v1.py)

## Preview the audited export

Run this example from the repository root in a checkout containing the M0 baseline commit and its corpus blob. The manifest pins the export at `ebdafe54`. The later V1 preservation base, `82824dfc`, identifies a different checkpoint. The audited nodes name project `writ` and have no tenant label. The example uses tenant `preview` for local review. [Corpus manifest](../audit/m0/v1-corpus-manifest.json) · [V1 architecture baseline](../audit/V1-ARCHITECTURE-BASELINE.md)

```sh
review_dir=$(mktemp -d)
importer=m12/migration-fixtures/import_v1.py
source_commit=ebdafe5450b201339f81e717ed104e6bcfd3fe3e
export_sha=cc34b71a9c7c1eddc06b8ba296b78a3b2c3fec151847eee088399095134d9e96

python3 -B "$importer" export --repo . --source-commit "$source_commit" \
  --export-sha256 "$export_sha" > "$review_dir/corpus.cypher"
python3 -B "$importer" preview "$review_dir/corpus.cypher" \
  --source-commit "$source_commit" --export-sha256 "$export_sha" \
  --tenant preview --project writ
```

The preview reports 468 nodes and 1,268 relationships, the source and manifest digests, the destination scope and a `review_sha256`. It reads the export as data without executing Cypher or contacting a management service. A different destination scope produces a different review digest.

## Review the records

| Source material | V2 treatment |
| --- | --- |
| Rules, descriptions and typed edges | Retain source identity and property digests for scoped advisory knowledge. Quarantine legacy enforcement claims. The importer rejects unknown properties, unsupported relationships, duplicate identities and foreign scopes. |
| Historical approvals and decisions | Preserve the source commitment. Approval records are archival, decisions require review, and both omit the private text. A new grant or Recall entry needs its own authority. |
| Hook behavior, tests and retrieval expectations | Keep the frozen inventories, regression fixtures, golden queries and signed or checksummed evidence with their original revision. The review worksheets record proposed dispositions for later owners. [Audit inventory](../audit/m0/SUMMARY.md) · [Rule review](../audit/m0/rule-review/README.md) |

## Stage a reviewed generation

The source owner selects the destination tenant and project, reviews the preview for that scope and retains its digest. A curator can then run `stage` with the approved digest, the management database and a scoped credential. When working from source, pass `--management` with the path to the installed `writ-manage-local`. The receipt identifies the staged catalog generation. An independent publisher selects the active generation. The installed operator guide covers exact retries, cancelled attempts and refresh using a published predecessor. [Staging procedure](../../m12/migration-fixtures/README.md#import-a-v1-corpus-into-the-v2-knowledge-catalog)

## Cutover and rollback

Catalog staging leaves runtime cutover, policy enforcement and Recall consent with their respective owners. For a shadow comparison, designate one authority for actual effects and use the other path only for observation. Before switching a governed workload, verify the selected profile, recovery point, audit continuity and outstanding effects, and record the owner’s rollback decision. [Incident and recovery guide](../operations/incident-and-recovery.md) · [Release criteria](../implementation/V2-PUBLIC-DEVELOPMENT.md)
