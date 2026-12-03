"""Plan scoped backup retention from a verified offline inventory."""

from dataclasses import dataclass
import re

from backup_fixture import BackupIdentity, RestorePlan, sha256
from install_fixture import canonical
from operations_fixture import LocalConfig

CONTRACT = "writ-m9-backup-retention-fixture/1"


@dataclass(frozen=True)
class RetentionPlan:
    inventory_sha256: str
    keep: tuple[str, ...]
    expire: tuple[str, ...]

    def api_payload(self):
        return {
            "contract": CONTRACT,
            "retained_count": len(self.keep),
            "expiry_candidate_count": len(self.expire),
        }

    def cli_json(self):
        return canonical(self.api_payload()).decode("ascii")


def plan_retention(config, inventory, *, scope, protected=()):
    """Keep the newest configured generations and any exact recovery pins."""
    if type(config) is not LocalConfig:
        raise ValueError("expected validated fixture configuration")
    if (type(scope) is not tuple or len(scope) != 2
            or any(type(part) is not str or not re.fullmatch(r"[a-z][a-z0-9._-]{0,95}", part)
                   for part in scope)):
        raise ValueError("invalid backup scope")
    if type(inventory) is not tuple or type(protected) is not tuple:
        raise ValueError("expected fixed backup inventory and recovery pins")

    entries = {}
    manifests = set()
    for backup in inventory:
        if type(backup) is not RestorePlan or type(backup.identity) is not BackupIdentity:
            raise ValueError("expected verified restore plan")
        identity = backup.identity
        digest = backup.manifest_sha256
        if (identity.tenant, identity.project) != scope:
            raise ValueError("backup scope differs from retention scope")
        if type(digest) is not str or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("invalid backup manifest digest")
        if identity.generation in entries or digest in manifests:
            raise ValueError("ambiguous backup inventory")
        entries[identity.generation] = digest
        manifests.add(digest)

    if any(type(digest) is not str or digest not in manifests for digest in protected):
        raise ValueError("recovery pin differs from supplied backup inventory")
    pins = set(protected)
    ordered = sorted(entries.items(), reverse=True)
    retained = pins | {digest for _, digest in ordered[:config.backup_keep]}
    inventory_sha256 = sha256(canonical({
        "contract": CONTRACT,
        "scope": scope,
        "generations": ordered,
        "backup_keep": config.backup_keep,
        "recovery_pins": sorted(pins),
    }))
    return RetentionPlan(
        inventory_sha256,
        tuple(digest for _, digest in ordered if digest in retained),
        tuple(digest for _, digest in ordered if digest not in retained),
    )
