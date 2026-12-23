# Deploying Writ Core

<a id="supported-deployment-profiles-target-only"></a>
<a id="deployment-topology"></a>

| Distribution | What the operator receives |
| --- | --- |
| Linux x86-64 source install | A user-owned prefix with the service and local management client. The optional workshop supplies disposable identities. The installer starts no service. |
| Native Linux local or enterprise archive | A target-specific service, approval server, compiler, management client, recovery tools, notices and profile inventory. `bin/writ` is the archive's copy of `bin/writ-manage-local`. Enterprise adds PostgreSQL schema and operator components. |

The native assembly targets x86-64 and ARM64 Linux. The release owner must qualify the selected target, dependencies, signer, host and recovery procedure before stable deployment. The macOS compiler rehearsal covers the advisory compiler only. [Native delivery and rehearsal evidence](../../m12/migration-fixtures/README.md)

<a id="security"></a>
<a id="licensing-and-vendor-costs"></a>

## Stage and verify a native archive

Run the following in Bash on Linux from a trusted checkout or a previously verified distribution containing the receiver. Supply the delivered archive, file list, detached signature and public keyring. Obtain the expected archive digest, source commit, profile (`local` or `enterprise`), builder ID, keyring digest and full uppercase primary signer fingerprint independently from the release authority. Use an existing private stage root owned by the receiving operator and absolute paths for the inputs.

```bash
receive() {
  local mode=$1
  shift
  /usr/bin/python3 -E -s -S -B m12/migration-fixtures/distribution_provenance.py \
    --files "$DELIVERY_LIST" --archive "$DELIVERED_ARCHIVE" --sha256 "$PAYLOAD_SHA256" \
    --source-commit "$SOURCE_COMMIT" --profile "$PROFILE" --builder "$BUILDER_ID" \
    "$mode" --stage-root "$PRIVATE_ROOT" --signature "$DETACHED_SIGNATURE" \
    --keyring "$PUBLIC_KEYRING" --keyring-sha256 "$KEYRING_SHA256" \
    --signer "$PRIMARY_FINGERPRINT" "$@"
}
receive stage
receive verify-stage
```

Each command prints the verified directory on success. `stage` publishes the tree at `$PRIVATE_ROOT/$PAYLOAD_SHA256`. `verify-stage` rechecks the signature, archive, installed inventory, file modes and bytes. Stop on a nonzero exit. An identical staging retry verifies the existing tree. For a licence review, use the service SBOM and notice archives under `share/writ/` together with the release owner’s disposition for deployment-provided components. [Third-party notices](../../THIRD-PARTY-NOTICES.md)

<a id="operating-limits"></a>

## Select an offline image

With the same receiver and inputs, set `TARGET` to the target recorded in the independently reviewed profile. For a new image, use `CURRENT_PACKAGE=empty` and `CURRENT_GENERATION=0`. For an update, use the expected current package digest and generation from the installation record.

```bash
receive select-image --target "$TARGET" \
  --expected-current "$CURRENT_PACKAGE" --expected-generation "$CURRENT_GENERATION"
```

Selection records the package and next generation in `$PRIVATE_ROOT/image-selection.json`. The deployer separately provisions protected configuration, Unix sockets, service identities, publisher trust and store access. The local service uses SQLite. The enterprise profile needs its admitted PostgreSQL and external providers. Live service activation and multi-worker failover require deployment-specific evidence. [Installed management procedures](../../m9/management/README.md) · [Enterprise readiness](../security/ENTERPRISE-READINESS.md)

<a id="schema-migration-and-upgrade"></a>
<a id="backup-and-dr"></a>

## Upgrade and rollback

Before a change, retain the prior signed delivery, its verification inputs and a tested recovery point for stateful owners. The receiver's `migration-preview` compares the staged candidate with the selected rollback image and lists SQL changes for operator review. Applying schema changes belongs to the database owner. [Migration preview inputs](../../m9/management/README.md#pending-schema-and-data-migration-preview)

To roll back the **offline software image**, point the receiver inputs at the prior signed release, verify its stage, then use `select-image` with the package and generation being replaced. This advances the generation again. It does not revert live database contents or restart processes. Check schema compatibility, audit continuity and outstanding effects before service cutover. [Incident and recovery](incident-and-recovery.md)
