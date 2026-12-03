"""Report whether the committed M6 fixture evidence binds the current sources."""

import hashlib
import json
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
PROFILES = ("mediation", "host-coverage")


def source_digest(publication, profile):
    stem = publication / "fixtures" / profile
    paths = stem.with_suffix(".sources").read_text().splitlines()
    if not paths or len(paths) != len(set(paths)):
        raise ValueError(f"{profile}: empty or duplicate source manifest")
    source_ids = subprocess.check_output(["sha256sum", "--", *paths], cwd=publication)
    return f"sha256:{hashlib.sha256(source_ids).hexdigest()}"


def check(profile):
    stem = HERE / "fixtures" / profile
    current = source_digest(HERE, profile)
    sealed = stem.with_suffix(".seal").read_text().strip()
    result = json.loads(stem.with_name(f"{profile}-result.json").read_text())
    recorded = result["implementation_digest"]
    if current == sealed == recorded:
        print(f"{profile}: source digest matches fixture seal and test record")
        return True
    print(f"{profile}: current {current}; seal {sealed}; test record {recorded}")
    return False


if __name__ == "__main__":
    # Exhaust both profiles so the operator can prepare both replays together.
    raise SystemExit(0 if all([check(profile) for profile in PROFILES]) else 1)
