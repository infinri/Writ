"""Archived V1 documentation used by candidate compatibility tests."""
from functools import cache
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile
import tempfile

REPO = Path(__file__).resolve().parents[1]
_TEMP = tempfile.TemporaryDirectory(prefix="writ-v1-docs-")


@cache
def archived_docs() -> Path:
    revision = (REPO / "scripts/v1-docs-revision").read_text().strip()
    archive = subprocess.check_output(["git", "archive", revision, "v1"], cwd=REPO)
    root = Path(_TEMP.name)
    with tarfile.open(fileobj=BytesIO(archive)) as files:
        files.extractall(root, filter="data")
    # V1 entry pages also link to these files in the candidate repository.
    for name in ("LICENSE", "pyproject.toml", "benchmarks"):
        (root / name).symlink_to(REPO / name)
    return root / "v1"
