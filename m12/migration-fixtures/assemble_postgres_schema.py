"""Package the enterprise schema owners separately from database logins and providers."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

from assemble_distribution import read_members
from assemble_profile import INVENTORY, add_product_bom, assemble_profile
from python_operator_runtime import ENTERPRISE_COMMANDS, ENTERPRISE_MODULES, RECALL_FILES
from release_evidence import sha256


# Only source artifacts intended for these owners. Never discover SQL by glob,
# since the same directory also contains tests that create principals and grants.
COORDINATOR = (
    "writer_admission", "history_projection", "ledger_foundation", "enterprise_accounting", "enterprise_lifecycle",
    "scanned_reconciliation", "observed_permit", "approval_requests", "ordinary_approval_context",
    "approval_expiry", "approval_window", "enterprise_identity", "enterprise_review", "sink_takeover", "sink_dispatch",
    "key_registry", "sealed_receipt", "acceptance_policy", "allow_reservation", "allow_dispatch",
    "m4_ceremony", "m4_grant_use", "m4_revocation", "m4_read_session", "workflow_authority", "audit_segments", "audit_retention", "security_owner_audit",
    "protected_promotion", "m4_grant_lineage", "promotion_bindings", "ordinary_transition", "delegated_promotion", "delegated_approval", "human_signoff", "quorum_promotion",
)
STAGING = ("stage_approval_requests", "stage_revocations", "stage_execution_receipts", "stage_receipt_accounting", "reconcile_source_set")


def stage_enterprise_products(stage, repo, commit, created, shared):
    git = ["git", "-C", repo]
    manifest = "m12/migration-fixtures/legacy-approval-operator-files.json"
    stopped = read_members(subprocess.check_output([*git, "show", commit + ":" + manifest]))
    groups = {
        "coordinator-schema": [f"m10/postgres/{name}.sql" for name in COORDINATOR] + ["LICENSE", "SECURITY.md", "m10/postgres/README.md"],
        "migration-statements": [f"m10/postgres/{name}.sql" for name in STAGING],
        "effect-sink-schema": ["m10/postgres/effect_sink.sql"],
        "stopped-ledger-operators": [*sorted(stopped), *RECALL_FILES],
        "enterprise-operators": ENTERPRISE_COMMANDS + ENTERPRISE_MODULES,
    }
    components = {}
    for owner, paths in groups.items():
        members = {}
        for path in paths:
            entry = subprocess.check_output([*git, "ls-tree", commit, "--", path]).split(b"\t")
            if len(entry) != 2 or entry[0].split()[:2] != [b"100644", b"blob"] or entry[1].rstrip(b"\n") != path.encode():
                raise ValueError("missing regular schema package input: " + path)
            raw = subprocess.check_output([*git, "cat-file", "blob", entry[0].split()[2]])
            if path in stopped and stopped[path] != {"mode": "0644", "sha256": sha256(raw)}:
                raise ValueError("stopped-ledger operator differs from the reviewed file list")
            target = stage / path
            if path in shared:
                if shared[path] != {"mode": "0644", "sha256": sha256(raw)}:
                    raise ValueError("shared operator differs from native inventory: " + path)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            members[path] = {"mode": "0644", "sha256": sha256(raw)}
        if not members:
            continue
        sbom = f"share/writ/{owner}.cdx.json"
        add_product_bom(stage, members, sbom, created)
        components[owner] = {"version": commit, "delivery": "shipped", "members": members, "sbom": sbom,
                             "licence_materials": ["LICENSE"], "licence_disposition": "Writ source under the packaged MIT licence."}
    return components


def assemble_schema(repo, commit, destination):
    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("expected exact source revision")
    git = ["git", "-C", repo]
    stamp = subprocess.check_output([*git, "show", "-s", "--format=%ct", commit])
    created = datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with TemporaryDirectory(prefix="writ-postgres-schema-") as temp:
        stage = Path(temp)
        components = stage_enterprise_products(stage, repo, commit, created, {})
        review = {"contract": "writ-distribution-profile/1", "source_commit": commit, "profile": "enterprise",
                  "target": "postgresql-17", "components": components}
        raw = (json.dumps(review, sort_keys=True, indent=2) + "\n").encode()
        (stage / INVENTORY).write_bytes(raw)
        return assemble_profile(stage, destination, expected=sha256(raw), commit=commit,
                                profile="enterprise", target="postgresql-17")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--repo", type=Path, default=Path.cwd())
    cli.add_argument("--source-commit", required=True)
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    try:
        sys.stdout.buffer.write(assemble_schema(args.repo, args.source_commit, args.output))
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        cli.exit(1, f"Enterprise schema assembly refused: {exc}\n")
