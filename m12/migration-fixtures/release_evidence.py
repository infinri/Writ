"""Inventory the reviewed release evidence categories for a synthetic build."""

from dataclasses import asdict, dataclass
import hashlib
import json
import re


CONTRACT = "writ-release-evidence-fixture/1"
CATEGORIES = (
    "architecture_decision",
    "architecture_diagram",
    "benchmark_result",
    "code_artifact",
    "risk_register",
    "rollback_procedure",
    "security_evidence",
    "test_matrix",
)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Candidate:
    source_commit: str
    build_sha256: str
    profile: str

    def __post_init__(self):
        if type(self.source_commit) is not str or not re.fullmatch(r"[a-f0-9]{40}", self.source_commit):
            raise ValueError("expected the exact source commit")
        if type(self.build_sha256) is not str or not re.fullmatch(r"[a-f0-9]{64}", self.build_sha256):
            raise ValueError("expected the exact build digest")
        if self.profile not in ("local", "enterprise"):
            raise ValueError("expected a supported fixture profile")


def inventory(candidate, artifacts):
    """Describe one synthetic candidate and its complete evidence category set."""
    if type(candidate) is not Candidate:
        raise ValueError("expected an exact candidate binding")
    if set(artifacts) != set(CATEGORIES):
        raise ValueError("expected exactly the release evidence categories")
    if any(type(raw) is not bytes or not raw for raw in artifacts.values()):
        raise ValueError("expected nonempty evidence bytes")
    if sha256(artifacts["code_artifact"]) != candidate.build_sha256:
        raise ValueError("code bytes differ from the expected build")

    manifest = {
        "candidate": asdict(candidate),
        "contract": CONTRACT,
        "artifacts": [
            {"category": category, "sha256": sha256(artifacts[category]), "size": len(artifacts[category])}
            for category in CATEGORIES
        ],
    }
    return (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def verify_inventory(raw, artifacts, *, expected_candidate, expected_manifest_sha256):
    """Verify bytes and category completeness against a separate fixture binding."""
    if (type(raw) is not bytes or type(expected_manifest_sha256) is not str
            or sha256(raw) != expected_manifest_sha256):
        raise ValueError("manifest differs from the expected digest")
    if raw != inventory(expected_candidate, artifacts):
        raise ValueError("manifest differs from the expected candidate or evidence bytes")
