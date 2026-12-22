# M12 V1 migration dry-run fixtures

For native installation, image selection and rollback, use the [deployment guide](../../docs/operations/deployment.md). For a stopped-store restore and verification, use the [recovery guide](../../docs/operations/incident-and-recovery.md). This file retains the component procedures and their evidence.

This pure fixture applies the verified V1-to-V2 migration contract to a narrow synthetic JSON projection of the reviewed export. The caller provides an expected V1 commit, export SHA-256 and explicit tenant/project. The fixture classifies doctrine as advisory, enforcement metadata as quarantined, approval phrases as archival, and prior decisions as requiring review. It rejects unexpected fields, duplicate identities and unresolved edges. Relationships touching held material require review. Output contains source binding, scope, dispositions and lineage identifiers. [Migration contract](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/migration/v1-to-v2.md) · [Data model and import requirements](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/architecture/data-model.md)

Run from the workspace root.

```sh
python3 -B -m unittest discover -s m12/migration-fixtures -v
```

The fixture processes synthetic bytes and has no storage writer, Cypher executor, effect, approval or deployment API. Actual export review, scoped import receipts, dual comparison, signed release provenance, rehearsal, owner sign-off and rollback qualification remain separate M12 work.

## Release evidence inventory

The release-evidence fixture binds the delivery-governance artifact categories
to an exact source commit, build digest and deployment profile. Each category
has one nonempty byte stream in this fixture. Verification compares canonical
manifest bytes and content digests against a separate expected candidate
and manifest digest. [Master plan and delivery governance](../../docs/implementation/MASTER-IMPLEMENTATION-PLAN.md#13-delivery-governance)

An inventory pass establishes fixture byte integrity and completeness of the
listed categories. Artifact meaning, actual rollback rehearsal, signed owner
sign-off, independent findings, and production eligibility require the
existing release gates. The fixture has no signing or deployment API.

## Reconciliation and rollback fixture

`reconcile_export` validates the export again before comparing it with a
disposable V2 record projection. The report contains proposed additions, exact
replays, both sides of each lineage conflict, and V2-only rows. Lineage binds the
legacy identity to scope, source commit, export digest and transformed
disposition for both nodes and relationships. Replay is exact to one export.
A different export digest for an existing identity is a conflict even if its
disposition matches. A conflict makes all additions informational and
suppresses the inverse for the batch. For a
conflict-free batch, the inverse lists only new rows with their full expected
lineage in reverse order. A rollback executor must compare that lineage against current state before
removing a row. Relationships are added after their endpoints and listed
before them in the inverse. `prepare_rollback` binds an independently pinned
synthetic import receipt to the full reconciliation and checks exact creation
receipt and lineage on every current row it would remove. Dependent rows
created after import can block removal. The result is an ordered,
read-only set of preconditions. The immutable `apply_rollback` model rechecks those preconditions against
one state and returns the removals and committed rollback receipt together.
Replay identifies the exact import and reviewed comparison and preserves
rows created by later imports. A conflicting receipt or an incoming edge
from a later import prevents a new rollback. The disposable [SQLite executor](durable_rollback.py) implements the same
comparison, edge-first removal and receipt commit in one write transaction.
It opens a caller-owned scope, serializes concurrent retries, and returns the
stored receipt on exact replay after reopening. After an uncertain reply,
`confirm` compares the independently retained plan and import receipt with
durable state in a read-only transaction. An absent receipt returns no
confirmation and a conflicting receipt fails the check. The fixture tests interrupt
receipt insertion and verify that both the original rows and the ability to
retry survive. Import and rollback also verify the exact resulting projection and
receipt inside the transaction, so an ignored write cannot report success.
The protected migration still needs a reviewed store adapter
and exact release inputs.

`apply_import` runs a reviewed synthetic migration against the current
SQLite projection. It verifies the pinned export and comparison digest,
recomputes the comparison inside the write transaction, and commits new rows
and the import receipt together. An exact retry after reopening returns the
receipt while its owned projection remains intact. After a lost reply,
`confirm_import` opens a read-only transaction and compares an independently
retained plan digest and receipt ID with the scoped receipt and its exact
owned rows. It returns no confirmation for an absent receipt and rejects
conflicting or rolled-back state. Rollback checks the durable import binding
where present. A rolled-back receipt ID cannot import again. The fixture
covers stale review inputs and interruption before the import receipt commits.
When recovery needs to discover either outcome, `read_outcome` reads both
receipt stages and the owned projection in one read transaction. It returns
the exact rollback receipt when present, the exact active import receipt when
still committed, or no receipt when neither stage has a durable result.
Conflicting bindings or a mismatched projection require reconciliation.

The [legacy approval recovery design](LEGACY-APPROVAL-RECOVERY.md) covers
CO-M4X-04 and the exact records that must survive a collision recovery.

## Cargo input BOM fixture

`cargo_input_bom` produces canonical unsigned JSON for an independently pinned
Cargo lockfile digest, candidate source and build digest, build profile,
toolchain version, and target. It checks registry checksums and Git commit pins and includes
source-identified package versions in deterministic order.
`verify_cargo_input_bom` compares an independently pinned BOM digest and
reproduces the expected bytes. Cargo.lock describes the entire dependency
resolution. A target-specific shipped SBOM also needs the actual feature
graph, native and installation dependencies, license disposition and signed
release provenance.

## Managed curl runtime SBOM

`runtime_bom.py` converts the independently pinned M5b Linux x86-64 glibc
runtime profile into a reproducible CycloneDX 1.6 JSON inventory. It records
the staged curl executable and CA bundle and the exact loader and libraries
supplied by the distribution. The input lists the effective load-time
closure without direct dependency edges, and the BOM preserves that scope.
The standard-library encoder preserves the profile's SHA-256 digests. It
needs no package lookup or dependency install. [CycloneDX 1.6 schema](https://github.com/CycloneDX/specification/blob/1.6/schema/bom-1.6.schema.json)

Verify the runtime against the independently reviewed target profile
before generating the BOM. Pass the same exact source commit, profile
digest and UTC creation timestamp to reproduce or verify it.
[M5b runtime inspection and verification](../../m5/model-contracts/README.md#hosted-installation-inputs)

```sh
python3 -B m12/migration-fixtures/runtime_bom.py \
  --profile "$REVIEWED_RUNTIME_PROFILE" --profile-sha256 "$PROFILE_SHA256" \
  --source-commit "$SOURCE_COMMIT" --created "$RELEASE_TIMESTAMP" > curl-runtime.cdx.json
python3 -B m12/migration-fixtures/runtime_bom.py \
  --profile "$REVIEWED_RUNTIME_PROFILE" --profile-sha256 "$PROFILE_SHA256" \
  --source-commit "$SOURCE_COMMIT" --created "$RELEASE_TIMESTAMP" --verify curl-runtime.cdx.json
```

On the disposable Debian 13 sandbox, the staged curl and CA matched the
previously recorded file digests and the controlled loader trace verified
the generated profile. The resulting 35-file BOM was 13,670 bytes and
passed the official CycloneDX 1.6 schema. Other Writ runtime components,
target license disposition, dynamically loaded modules and signed
provenance are separate release inputs.

## Staged archive file inventory

The native Linux install rehearsal copies a locked `writ-serviced` build
into a private directory, compares the executable digest, initializes the
real stores as the configured non-root identity, and checks fresh
bootstrap status through the independent readback verifier. It uses
`sudo -n setpriv` to drop all supplementary groups before running the
installed executable. The optional public hosted ARM64 job runs it with
the exact commit, pinned Rust and pinned SQLite. For a local Linux build,
run `python3 -B rehearse_service_install.py <binary> --architecture x86_64`
from this directory. The Intel macOS hosted staging suite exercises the
native Python staging workflow. Native Rust service installation on macOS
requires platform support for the Linux-specific host and activation
contracts.

After staging a reviewed archive, generate its CycloneDX 1.6 file inventory
with the independently retained package SHA-256 and a fixed UTC timestamp.
The command reconstructs the canonical archive hash from the staged file
descriptors and hashes each member from the same bytes. The BOM records the
archive digest, each member digest, and each member size. Pass the same
inputs with `--verify staged.cdx.json` to check an existing inventory.

```sh
python3 -B m12/migration-fixtures/staged_bom.py \
  --stage-root "$STAGE_ROOT" --package-sha256 "$PACKAGE_SHA256" \
  --created "$RELEASE_TIMESTAMP" > staged.cdx.json
```

This inventory covers the files in the staged review archive. The shipped
SBOM also requires the actual installer, compiled Rust target closure,
native runtime inputs, and associated license and provenance evidence.

### Unsigned SBOM attestation preparation

Use the retained CycloneDX document and the same independently retained
archive digest to prepare an in-toto Statement v1. Preparation reproduces
the inventory from the stage and rejects mismatched bytes. The statement's
subject identifies the archive by its distribution filename and SHA-256,
and its CycloneDX predicate records exact staged-member coverage.

```sh
python3 -B m12/migration-fixtures/staged_attestation.py \
  --stage-root "$STAGE_ROOT" --package-sha256 "$PACKAGE_SHA256" \
  --archive-name "writ-release.tar" --created "$RELEASE_TIMESTAMP" \
  --bom staged.cdx.json > staged.intoto.json
```

Pass `--verify staged.intoto.json` with the same inputs to check the
retained statement. The protected release workflow still supplies build
provenance, signing identity, and the complete shipped SBOM.

## Reproducible release and migration review packet

The offline producer assembles the release inventory, Cargo input BOM and
scoped migration plan from one set of reviewed bindings. Prepare a JSON
binding file with the following exact objects.

| Object | Fields |
| --- | --- |
| `candidate` | `source_commit`, `build_sha256`, `profile` |
| `cargo` | `lock_sha256`, `toolchain`, `target` |
| `migration` | `source_commit`, `source_sha256`, `tenant`, `project` |
| `artifact_sha256` | One SHA-256 digest per release evidence category |

Place one regular file per category in a review directory, with the category
as the complete filename. The migration source is the reviewed V1 commit,
while the candidate source identifies the V2 release build. The binding file
and its artifact digests belong to the reviewer. Verify a previously reviewed
packet using its separately recorded digest and the same source bytes.

```sh
python3 -B m12/migration-fixtures/release_review.py \
  --bindings review.json --artifacts evidence --lockfile Cargo.lock \
  --export v1-export.json produce > review-packet.json
python3 -B m12/migration-fixtures/release_review.py \
  --bindings review.json --artifacts evidence --lockfile Cargo.lock \
  --export v1-export.json verify --packet review-packet.json \
  --packet-sha256 "$REVIEWED_PACKET_SHA256"
```

The packet records lineage and the proposed migration dispositions. The
rollback procedure is verified as exact evidence bytes. Actual rollback
execution, artifact signing, installation and protected release approval
retain their existing reviews.

The same inputs produce an unsigned USTAR release bundle with the exact
build artifact, Cargo lockfile, Cargo input BOM, release evidence inventory
and digest of the separately retained review packet. The migration export,
plan, and raw supporting evidence stay in the review environment. Each
archive entry has a fixed path, mode, owner and timestamp. Verification
compares the independently recorded archive digest and reproduces its exact
bytes from the bound inputs without extracting the supplied archive.

The `installed_release.stage_release` function stages the same verified
bundle in an existing directory owned by the staging user with no group or
other access. It materializes only the five
reproduced regular files, syncs the files and directory, and publishes under
the reviewed archive digest with a no-replace directory rename. Publication
requires filesystem support for Linux `renameat2` or macOS `renamex_np`.
A retry verifies the exact staged file set and bytes before returning the path. The resulting directory is a staging
artifact for a subsequent authorized installation step.

```sh
python3 -B m12/migration-fixtures/release_review.py \
  --bindings review.json --artifacts evidence --lockfile Cargo.lock \
  --export v1-export.json package > release.tar
python3 -B m12/migration-fixtures/release_review.py \
  --bindings review.json --artifacts evidence --lockfile Cargo.lock \
  --export v1-export.json verify-package --package release.tar \
  --package-sha256 "$REVIEWED_PACKAGE_SHA256"
python3 -B m12/migration-fixtures/release_review.py \
  --bindings review.json --artifacts evidence --lockfile Cargo.lock \
  --export v1-export.json stage-package --package release.tar \
  --package-sha256 "$REVIEWED_PACKAGE_SHA256" --stage-root "$PRIVATE_STAGE_ROOT"
```

`stage-package` prints the verified destination after publication or exact replay.

After release review, a local staging operator can use the original archive
and its independently retained digest without receiving the private inputs
used to produce it. The verifier hashes the archive before materializing the
five fixed regular files in a private temporary directory, then checks the
canonical staged bytes before atomic publication. An interrupted staging
operation can be retried with the same archive and digest.

```sh
python3 -B m12/migration-fixtures/installed_release.py \
  --stage-root "$PRIVATE_STAGE_ROOT" --package-sha256 "$REVIEWED_PACKAGE_SHA256" \
  --stage-archive release.tar
```

An installer or recovery operator can verify the staged directory using the
independently retained archive digest alone. The verifier checks the exact file
inventory and metadata and streams the deterministic USTAR representation into
SHA-256. The archive and private migration inputs are unnecessary for this
read-only check. Verify protected release approval through its existing gate.

```sh
python3 -B m12/migration-fixtures/installed_release.py \
  --stage-root "$PRIVATE_STAGE_ROOT" --package-sha256 "$REVIEWED_PACKAGE_SHA256"
```

## Linux installed component rehearsal

On Linux x86-64, the retained Rust 1.99.1 `writ-serviced` executable
with SHA-256
`74a312c02994daf7e1c85dbf1327fc2412ec2e15e34096239203cdc733e1da6e`
passed a disposable installation rehearsal. The 305 tracked lockfile,
workspace, service, host contract, and rehearsal inputs checked against
the retained build tree matched the current component sources byte for
byte. The retained build was reused for this run.

The rehearsal installed a copy of the service executable into a temporary
directory and ran under the unprivileged account with supplementary groups
cleared. It initialized SQLite and verified private loopback browser
delivery, abandoned-ceremony recovery, enrollment using a Chromium virtual
authenticator, and committed audit readback. The ten host packaging and
process tests also passed. They compile and stage the Linux host command
using the locked dependency outputs and connect to a synthetic Unix peer.
[Installed service rehearsal](../../m5/authenticator-trials/README.md#conventional-installed-bootstrap-rehearsal)
· [Host process tests](../../m5/host-contracts/test_command_main.py)

The full reference systemd installation requires the designated VM and
protected qualification. Production package activation, migration and
rollback require the reviewed target and owner disposition.
[Reference service installer](../../m5/reference-vm/service-install.sh)

## Native macOS hosted staging

The GitHub-hosted `macos-15-intel` job passed its exact-source verification
and Python migration and staging suite at
`7b4b9ad068d870ca5723b93503c27401f357eb88`. The workflow has no ARM64 job
and does not build or install native Writ Rust binaries. The public job
records the successful step. The public raw step-log URL returned HTTP 404.
[Workflow](../../.github/workflows/v2-macos-release.yml)
· [Hosted job](https://github.com/infinri/Writ/actions/runs/47918842095/job/146976020213)

The Intel macOS staging job now installs the locked Rust offline policy
compiler in a private runner prefix, checks its Mach-O architecture and runs
the installed program against the reviewed deny fixture and an invalid input.
The output bundle digest must match the existing seal. Native macOS
governed service installation would require a new supported platform decision.
D-045 M5-D2 approves one Linux governed profile. Other platforms may ship
accurately labeled advisory functionality and must refuse governed jobs and
writes. The governed Linux service requires authenticated peer credentials,
systemd socket activation, Linux process identity and the qualified host
containment and filesystem contracts.
[Approved scope](../../docs/implementation/DECISION-LOG.md)

On native glibc Linux, the installed service rehearsal accepts
`--source-commit` to emit a deterministic CycloneDX 1.6 inventory after
bootstrap readback. It verifies the platform ELF interpreter and records
the installed executable and each on-disk file selected by that interpreter
in a clean loader environment. The ARM64 CI log preserves the inventory
under the triggering commit. Static inputs such as bundled Rust code and
SQLite require separate build provenance. The kernel-supplied vDSO has no
distributable file.

## Native Rust service build inventory

On a clean native Linux checkout with pinned Rust and SQLite configured,
run the collector in place of the release build. Cargo's target directory
may be outside the checkout. Keep the evidence directory outside the
checkout and retain its three files together.

```sh
python3 -B m12/migration-fixtures/service_cargo_bom.py \
  --target aarch64-unknown-linux-gnu --source-commit "$GITHUB_SHA" \
  --evidence-dir "$RUNNER_TEMP/service-cargo" > "$RUNNER_TEMP/service.cdx.json"
```

The actual executable is at
`$CARGO_TARGET_DIR/aarch64-unknown-linux-gnu/release/writ-serviced`.
Use it for the installed-service rehearsal and compare its SHA-256 with
the CycloneDX metadata component. The collector also supports native
`x86_64-unknown-linux-gnu` and a development profile.

The inventory binds the executable digest, source commit, lockfile, compiler,
native target, requested profile, normal/build resolver feature tree, actual
Cargo unit features, build-message digest and final linker-map digest. Build
scripts, procedural macros and host compilation units have explicit roles.
A target unit may contribute no identifiable retained section. The inventory
separately identifies mapped Rust sysroot archives. Roles apply to individual
units, so one package can appear in multiple roles. Link-time inlining and
native objects bundled inside Rust archives require member-level attribution.
Use the installed ELF inventory for resolved load-time files. Both reports
are inputs to the final release inventory.

The native Linux Cargo service inventory reads the linked executable's
allocated sections with GNU `readelf -SW`. Both GNU ld and LLVM lld map
readers associate nonzero contributions from Rust and native static archives
with those sections, including initialized or zero-initialized data.
Additional mapped archives outside Cargo and the compiler sysroot receive a
file SHA-256. The linked executable hash binds the resulting inventory.
A Linux x86-64 pinned fixture build exercised the complete inventory command
and produced 14 components validated against the official CycloneDX 1.6
schema. The actual x86-64 Linux release-profile service built at `37bb057`
was 8,646,616 bytes with SHA-256
`9263a3dd76348f42c793d6341b442bc9dd13d8071de23fa32222aa9f3e405fd4`.
Its original build inventory contained 219 components and the installed
ELF inventory resolved three files. A private non-root installation
initialized its stores and verified bootstrap readback.

For the SQLite-backed service, the collector binds the mapped `sqlite3.o`
inside Cargo's `libsqlite3-sys` archive to the byte-identical member of
the configured native library. It checks the header's version and source ID
against the object, hashes that object and the input archive, and records
the native SQLite library as a separate component. Replaying the retained
real build and map under that check produced a 220-component, 245,907-byte
CycloneDX 1.6 inventory, validated against the official schema. The complete
release inventory still needs the actual shipped
packages, late-loaded inputs, license review and signed provenance.

## Installing and rolling back the offline policy compiler

The native advisory compiler is a single executable. Use a private,
operator-owned installation directory and an independently reviewed
executable digest. The same command supports first install, upgrade and
rollback. For rollback, supply the retained prior executable and its digest,
and use the currently installed candidate's digest as the expected current
value. On first install, use `empty` as the expected current value.

```sh
python3 -B m12/migration-fixtures/install_policy_compiler.py "$REVIEWED_EXECUTABLE" \
  --root "$PRIVATE_DIRECTORY" --sha256 "$REVIEWED_SHA256" --expected-current "$CURRENT_SHA256"
```

The installer serializes cooperating installers, hashes the staged bytes,
syncs the replacement and its directory, and reads back the installed
executable. A retry can confirm the expected bytes after directory sync was
interrupted. The Intel macOS CI job exercises the prior compiler from
`39fbd3fdc33d0b99c49802f016dd6295b937300d`, the current candidate and
rollback. It retains the exact binary hashes, source revisions, compiler
responses and candidate Mach-O load-command listing. The listing identifies
declared dynamic library dependencies. Shared-cache contents and late-loaded
components require separate runtime inventory evidence.

The Linux x86-64 rehearsal installed both real release-profile executables
and verified the rolled-back compiler returned the prior exact output.
Qualification of an Intel Mach-O pair requires its own native job result.

## Reproducibility of the Linux service, offline compiler and Control Center

At source `7700e2a8fd6296f964e81912732000e9975fe6b5`, two separate Linux
x86-64 checkouts built into empty per-run target directories with Rust
1.99.1, the reviewed offline registry and pinned SQLite 3.54.1-r2.
Both installed services initialized fresh stores and confirmed bootstrap
status. Measured artifact SHA-256 values were:

| Artifact | SHA-256 in both native Linux runs |
| --- | --- |
| Release-profile service | `9263a3dd76348f42c793d6341b442bc9dd13d8071de23fa32222aa9f3e405fd4` |
| Hybrid Control Center release-1 comparison package | `2cb60f0ec48b09b8aa7fa6e6fb5ffa925ebaf1d836571b1a66bf532465662e01` |
| Distribution-build offline policy compiler | `292307b1451847a97a5324bb88ede73ffdae77349c78acea807936472be0d5a0` |

All 220 service build components matched. Both installed ELF inventories
were byte-identical and resolved three files. The build inventory records
distinct hashes of its raw Cargo messages and link map, which include the
local paths from each build. Both sets of source evidence were retained.

The ordinary standalone compiler build from those checkouts produced different
symbol disambiguators because Cargo identified the kernel path dependency
outside the component workspace by its absolute location. The distribution
command exports the exact Git revision, keeps both member paths inside one
temporary workspace, and verifies the complete native normal/build feature
tree against the original isolated locked graph before compilation. The
kernel source, compiler source, embedded evidence and component Cargo lock
come from that same commit. Two fresh distribution builds returned the same
executable digest and produced the same sealed output as the standalone
builds. The Intel macOS workflow performs the two-build comparison before
its installed upgrade and rollback rehearsal.

```sh
python3 -B m12/migration-fixtures/build_policy_compiler.py --repo "$REPO" \
  --source-commit "$SOURCE_COMMIT" --output "$NEW_COMPILER_PATH"
```

These measurements cover the listed artifacts. Full release reproduction
still requires the final package set, platform-native evidence, audited
runtime inputs and signed provenance.

## Linux service distribution SBOM

The installed service inventory resolves each ELF file's `DT_NEEDED` entries
to the loader's observed files and records the program interpreter. Preserve
that CycloneDX document and the independently reviewed Cargo/link inventory.
Use their exact hashes and the distributed executable to produce a combined
service SBOM. The readback checks the executable hash, source commit, Linux
target, release profile, unique component references and runtime graph.

```sh
python3 -B m12/migration-fixtures/service_distribution_bom.py \
  --binary "$SERVICE" --source-commit "$SOURCE_COMMIT" --target "$TARGET" \
  --build-bom "$BUILD_BOM" --build-sha256 "$BUILD_BOM_SHA256" \
  --installed-bom "$INSTALLED_BOM" --installed-sha256 "$INSTALLED_BOM_SHA256" > service-distribution.cdx.json
```

At `7700e2a` the x86-64 service's combined document contained 223 components
and four dependency rows. It retains Cargo unit roles, the linked SQLite
object attribution, the three resolved ELF files and each input document's
digest. The 247,333 bytes passed the official CycloneDX 1.6 schema. This
covers the distributed Linux service executable. The five-file unsigned
review archive has one `code-artifact` slot. It defines no complete
multi-component product package set.

## Multi-file distribution assembly

Use `assemble_distribution.py --root STAGE --files FILES.json --output PAYLOAD.tar`
to assemble the reviewed regular files into one reproducible unsigned product
payload. The output fits the existing release review packet's `code_artifact`
slot. The delivery list maps each relative installation path to its independent
`sha256` and installation `mode` (`0644` for data or `0755` for an executable).
Build the list from the artifacts and licenses reviewed for the selected
profile. A digest mismatch aborts before publication. The command preserves
existing destinations and excludes unlisted build files.

The two retained Linux x86-64 build directories at the December 7 checkpoint
each supplied the pinned service and compiler as distinct archive members.
Both assembled archives hashed to
`733e9a22a4d692ed8b91688bfe28e04e941227dabcdae12e7c7b48be83df863f`.
This verifies the two-binary payload on the recorded inputs. The supported
profile still needs its complete runtime set, shipped SBOM and signed provenance.

Replace `--output` with `--inventory-for PAYLOAD_SHA256 --created UTC_TIMESTAMP`
to emit a CycloneDX 1.6 file inventory. The command reads the reviewed
inputs again and checks the digest of the complete reconstructed archive,
including member paths and modes, before emitting the inventory.

### Assemble the selected deployment profile

Place the independently reviewed inventory at `share/writ/profile.json` in the
input tree. `assemble_profile.py --root INPUTS --source-commit COMMIT --profile
PROFILE --target TARGET --inventory-sha256 PIN --output PACKAGE.tar` writes
the exact delivery list on stdout for the existing provenance verifier.
The `writ-distribution-profile/1` object binds `source_commit`, `profile`,
`target` and a `components` object keyed by product or provider name. Each
component has a `version`, `delivery` (`shipped` or `deployment-provided`),
`members` (the reviewed path/digest/mode mapping), a `sbom` path,
`licence_materials` paths and the reviewed `licence_disposition`.
A deployment-provided component has an empty member mapping. Its evidence
files must still have a unique owner in the delivery. Reviewers determine
whether the bill covers the actual installation and the terms apply to the
selected versions. The assembler verifies the pinned selection, the presence
of the reviewed CycloneDX inventories and licence material, and the bytes
of every member. Native service and operator packages can serve as components
with their own file SBOM and notice archives. Keep deployment credentials
outside the package.

The PostgreSQL 17 schema component has a source-bound package recipe.
`assemble_postgres_schema.py --source-commit COMMIT --output schema.tar`
emits the delivery list. Its profile inventory identifies the coordinator
DDL, migration statements and independent effect-sink DDL separately. Each
has its own file SBOM. The recipe selects specific SQL source files and the
project licence. The deployment owner supplies PostgreSQL and its operational
roles. On native Linux, `assemble_linux_delivery.py --profile enterprise` includes these owner components beside the service, compiler and management operators. Shared files have one owner in the combined manifest and must agree by exact digest. The existing signed image selector checks the whole inventory at each software patch or rollback. PostgreSQL, Neo4j and provider credentials remain deployment inputs.

The archive also ships the receipt conversion, stopped-ledger, controlled-effect
history and independent tombstone verification operators with their pinned
modules and schemas. The TLS campaign runs the staged operators and schema
against a disposable database. Installed services, identity providers, key custody, release approval
and sink admission have their own deployment evidence.

For a private offline installation image, stage a signed profile package as
described below. Use `select-image` with the same verifier arguments,
`--target TARGET --expected-generation N --expected-current DIGEST` to
select the complete staged software tree. Start with generation 0 and
`empty`. Each patch or rollback rechecks the target signature and the complete
staged tree. The selection file advances atomically. An interrupted identical
request can be retried. A stale request after rollback refuses even if its
expected binary digest has become current again. The command returns the
selected directory. Native Linux packages include the receiver at `m12/migration-fixtures/distribution_provenance.py`. Bootstrap verification uses a separately trusted copy. For a later patch or rollback the operator can run the receiver from the previously verified installation with the current, independently admitted public keyring and release inputs. Installed commands and their colocated resources can
then be exercised there. Deployment approval, compatible live schema and
service cutover are separate operations controlled by the release owner.

### Verify assembly provenance

The assembler's offline verifier reconstructs the reviewed USTAR payload,
checks the delivered archive, and verifies a detached OpenPGP signature over
an in-toto Statement v1 with a SLSA v1 provenance predicate. The statement
binds the archive name and digest, delivery-list bytes, Writ source revision,
profile and assembly builder ID. Obtain the expected values and current
public keyring digest and primary signer fingerprint from the release
authority independently of the delivery. The consumer checks those inputs
with GnuPG in a temporary home with network key lookup disabled.

```sh
python3 -B m12/migration-fixtures/distribution_provenance.py \
  --root "$STAGE" --files "$DELIVERY_LIST" --archive "$DELIVERED_ARCHIVE" \
  --sha256 "$PAYLOAD_SHA256" --source-commit "$SOURCE_COMMIT" \
  --profile "$PROFILE" --builder "$BUILDER_ID" verify \
  --keyring "$PUBLIC_KEYRING" --keyring-sha256 "$KEYRING_SHA256" \
  --signer "$PRIMARY_FINGERPRINT" --signature "$DETACHED_SIGNATURE"
```

The `prepare` subcommand emits the same unsigned statement from the reviewed
inputs. The protected builder must establish their provenance and the
release authority must admit the signer and current key state before use.
This predicate covers assembly. Component build provenance, licence
obligations, complete profile selection, release eligibility and the
protected patch and rollback drill have their own evidence.

### Stage a signed native distribution for the operator

Create a private directory owned by the installation operator. Supply the
release authority's independently expected source revision, profile, builder
ID, archive digest, keyring digest and primary signer fingerprint. The signed
statement binds the exact delivery list. A recipient only needs that list,
the archive, public keyring and detached signature.

```sh
python3 -B m12/migration-fixtures/distribution_provenance.py \
  --files "$DELIVERY_LIST" --archive "$DELIVERED_ARCHIVE" \
  --sha256 "$PAYLOAD_SHA256" --source-commit "$SOURCE_COMMIT" \
  --profile "$PROFILE" --builder "$BUILDER_ID" stage --stage-root "$PRIVATE_ROOT" \
  --keyring "$PUBLIC_KEYRING" --keyring-sha256 "$KEYRING_SHA256" \
  --signer "$PRIMARY_FINGERPRINT" --signature "$DETACHED_SIGNATURE"
```

The command verifies the detached signature and complete canonical archive,
reads back the installed bytes and modes, then atomically publishes the private
tree at `$PRIVATE_ROOT/$PAYLOAD_SHA256`. An exact retry returns the same
directory. `verify-stage` takes the same inputs to verify an existing tree.
It rejects missing or unexpected entries, changed bytes or modes, symbolic
links, hard-linked files and special files. The native CI runs the installer
and command smoke checks from this tree using a disposable conventional
test signature. Release signing, credential admission, service activation,
patch cutover and rollback retain their separate release gates.

### Distribute Cargo sources and third-party notices

Both native Linux build jobs run `service_cargo_notices.py` after linking
the service. The tarball includes the project's licence and notices from
the build's Git revision, a copy of every registry archive identified in
the native Cargo inventory, and separately readable notice files found in
those archives. The index preserves each crate's declared licence, review
properties and exact archive SHA-256. A crate with no separate notice file
retains its full source, including notices in source headers. The command
checks each selected package against the dependency gate's reviewed SBOM,
verifies archived bytes, and publishes the result without replacing an
existing destination. Include this tarball with the reviewed service
delivery list. The native jobs also bind the platform materials to the build
and installed BOMs. The archive contains the SHA3-pinned SQLite amalgamation,
the matching Rust library copyright and licence files, and the Debian package
copyrights and referenced common licence texts for the actual ELF inputs.
The native package records also identify each system source package and source version from the installed dpkg database. For example, a libc binary package can have a distinct glibc source name. The release owner can use these coordinates with the target distribution’s authenticated source archive when fulfilling applicable corresponding-source or relinking obligations.
Its platform index records the linked Rust archive hashes, installed ELF
hashes, package versions and licence paths. Other product components,
late-loaded modules and release signatures require their own evidence.

### Native Linux service and operator delivery

The existing x86-64 and ARM64 native jobs assemble
`native-delivery/writ-service-operators-<target>.tar`.
The unsigned archive installs five executables under `bin/`:

- `writ-serviced` matches the exact executable used for the stopped bootstrap rehearsal.
- `writ-approval-server` is the local human approval listener. The staged binary is checked for the production verifier and absence of test authenticator symbols and refuses missing configuration before it opens any ledger.
- `writ-policy-compile` comes from the source-bound offline distribution build.
- `writ-legacy-approval-lookup` uses its separately enabled stopped-candidate feature.
- `writ-manage-local` uses the local management workspace's isolated lock.

The archive includes the Python stopped-ledger staging and lookup prerequisites
at their reviewed relative paths, the compiler installer, scoped access-review
exporter, the two operator procedures, project licence and third-party notices.
The recipient can open the accompanying `third-party-licenses/` texts directly
from the archive, including the MPL terms referenced by the corresponding-source
offer. The native job generates `native-delivery.cdx.json` from the signed,
read-back stage. Its root digest identifies the complete delivery tar and its
file components cover each shipped member, including the licence texts.
The service's existing distribution SBOM and corresponding source and platform
notice archive are installed under `share/writ/`. The adjacent
`operator-notices.tar` binds each of the other four executables to its own
native Cargo units, link-map digest, exact workspace lock, installed ELF files
and resolved dependency edges. It references corresponding sources already
in the service notice archive by package identity and checksum. For additional
registry packages it includes the locked source archive, the crate's declared
licence and its readable notice files. SQLite object identity and Rust sysroot
hashes bind the shared platform notices. Additional installed library files
carry the native Debian package version and applicable licence texts. The build
inventory also records system objects and archives under the Linux library
directories that contribute bytes to allocated ELF sections. Each binary's
link map identifies its own inputs. The notice archives bind their digests to
the installed Debian package, version, copyright and referenced common licence
texts. This includes the C and GCC runtime startup objects linked into the
executable itself.

The assembler checks the source,
target and release profile, binds the notice indexes to those same build and
installation inventories and checks every delivered byte against its digest.
The native run extracts the archive, exercises the installed commands, rebuilds
the archive commitment from `files.json` and retains the unsigned in-toto statement.

The contract browser uses the release schemas embedded in the management binary. For example validation, the registry owner configures an absolute `WRIT_CONTRACT_PYTHON` from the protected installation. The archive ships its required top-level version in `requirements-v2-docs.txt`. Record this deployment-provided interpreter, installed validation packages, native extensions and their applicable terms in the selected deployment inventory. The management process runs the validator in isolated mode and checks the installed jsonschema version.

The delivery also ships the local configuration check, backup verifier and offline restore staging command with their Python modules. The Linux jobs run the archive, binding and staged SQLite readback checks against the selected installation.

The delivery includes the knowledge importer and the Recall worker for committed
source-erasure receipts, with their local modules. Its operator notice index identifies
the target system CPython, the shipped source files imported by each Python command,
the installed Python modules and executable mappings observed at startup, and their
native package versions, file digests and licence texts. Each command runs in a
separate system interpreter with site packages disabled. The shared notice archive includes startup observations for both native profiles. Enterprise assembly verifies the delivered migration, audit and recovery modules against their observations as well. The inventory includes the
standard-library modules used to collect those observations. A separate
`runtime/python-supplied.json` member records the complete isolated system
stdlib search tree, package ownership, digests and licences. It distinguishes
generated bytecode (with source path and cache digest) from package-owned files.
It records the interpreter and loadable stdlib ELF inputs, resolved direct
dependencies and additional ELF libraries provided by their installed packages,
including packaged providers. The records describe files available for late
loading. Only the per-command lists identify files actually observed at startup.
An installed but unusable optional Tk GUI extension may be recorded with its
declared dependencies and missing library when the CLI sources and observations
do not reference Tk. Other missing native dependencies refuse assembly.
The native job installs
and executes the advisory compiler from the extracted archive.

These files cover the listed operators and native service. Closure of ENT-04
still requires disposition of the licence obligations, attribution of deployment-specific
external modules, plugins and configured providers, the complete supported Control
Center and authenticated host/service installation, protected release
builder and signer, and patch and rollback evidence for the selected
distribution. The enterprise deployment additionally depends on the admitted
PostgreSQL broker/effect path, Neo4j service, identity and key providers.
The release dependency gate applies to both profiles.
[Deployment profiles](../../docs/operations/deployment.md) ·
[Release gates](../../docs/implementation/Writ-V2-sequencing-amendment.md)

## Import a V1 corpus into the V2 knowledge catalog

Use the installed `import_v1.py` with a read-only clone containing the
approved V1 commit and an independently retained SHA-256 of its data export.
The operator reads the committed `writ-corpus.cypher` blob without executing
Cypher. With a private operator directory and the scoped curator credential:

```sh
python3 import_v1.py export --repo "$V1_REPO" --source-commit "$V1_COMMIT" \
  --export-sha256 "$V1_SHA256" > corpus.cypher
python3 import_v1.py preview corpus.cypher --source-commit "$V1_COMMIT" \
  --export-sha256 "$V1_SHA256" --tenant "$TENANT" --project "$PROJECT"
python3 import_v1.py stage corpus.cypher --source-commit "$V1_COMMIT" \
  --export-sha256 "$V1_SHA256" --tenant "$TENANT" --project "$PROJECT" \
  --review-sha256 "$APPROVED_REVIEW_SHA256" --management-db "$MANAGEMENT_DB" \
  --credential "$CURATOR_CREDENTIAL"
```

The preview binds scope, exact export and a manifest of all transformed records.
The V1 freeze has project labels and lacks tenant labels. Assign its tenant
during review. Foreign tenant or project labels, duplicate IDs, unresolved
edges and unrecognized node classes refuse the entire transform before upload.
The record for each node contains scoped outgoing typed edges, V1 identity,
source commit, original property digest and advisory content. Enforcement
claims remain quarantined. Prior decisions and approval records retain lineage
and review commitments. Their text requires separate authority for disclosure
or Recall capture. Never import V1 authorization from a source record.

The curator uploads through the existing versioned local management service.
The receipt identifies the staged M7 catalog generation. An exact retry
recovers the original job after interruption. A cancelled job can be retried
with a new positive `--attempt`. Use `--predecessor` with the published source
reference for an authorized refresh. The existing independent M7 publisher
determines whether to select the staged generation. Until selection the prior
generation and retrieval state stay active. Relationships here are scoped
catalog provenance documents. Publishing a Neo4j projection or a separately
consented Recall record requires its own admitted owner. The importer keeps
source staleness/validation metadata and separately records each supplied
per-kind public ID. Source lifetime, consent and visibility policies that
the catalog cannot enforce cause the import to refuse before upload.

Read active doctrine relationships through the scoped Viewer operation:

```json
{"version":"/manage/v1","scope":{"tenant":"team","project":"writ"},"operation":"knowledge.doctrine.edges","job":"sha256:<import-job>","legacy_id":"<V1 dump ID>","limit":20}
```

Pass the envelope on stdin to `writ-manage-local knowledge MANAGEMENT_DB
CREDENTIAL`. The reader assembles both source and target from the active
catalog's content-addressed chunks, checks scope, job, source observation and
exact file digests, and returns the original V1 relation names. Archived and
review-held endpoints stay excluded. Up to 50 edges can be returned from
one node. The entire read uses at most 128 record lookups, 256 chunks and
512 KiB of content and refuses if the work exceeds those bounds. Source
withdrawal, unpublished generations and foreign jobs cannot return the graph.

## Compare a V1 observation with a V2 shadow decision

Capture the final V1 host verdict through an independently observed channel.
Bind the capture to the normalized V2 request at collection time. The
installed offline compiler runs the pure V2 kernel without a broker,
permit, grant, host call or effect adapter:

```sh
writ-policy-compile --shadow-decision "$CAPTURE_SHA256" - < capture.json
```

`CAPTURE_SHA256` is the independently retained `sha256:<hex>` of the exact
file. The closed capture object has `contract: "writ-shadow-decision/1"`,
`v2_input` (the normal kernel `request`, `bundle`, `state_revision`, and
`now`), and a `v1_observation` object. The latter contains the V1
`source_commit`, `tenant`, `project`, D-006 canonical `request_sha256`,
`evidence_sha256` of the retained host evidence and the normalized final
`outcome` (`allow`, `deny`, `require_approval` or `unobserved`). The
collector owns truthful attribution of the historical evidence. A missing
verdict or silent hook yields `unobserved`. Do not synthesize a host grant.
A match exits 0. A divergence or inconclusive disposition exits 1.
Malformed, mismatched, or oversized captures exit 2. Each completed comparison
includes the V2 decision, capture digest and V1 evidence reference; production
cutover and rollback decisions stay with the deployment owner.
