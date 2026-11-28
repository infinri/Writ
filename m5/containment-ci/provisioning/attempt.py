"""Validate and render the canonical owner-admission attempt record."""
import argparse
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "host-supervised"))
from gate_evidence import check_binding, encode, parse


def render(record):
    check_binding(record)
    return {
        "binding": record,
        "guest_marker": f"writ-disposable-vm/1\nname=writ-ci-{record['run_id']}\n",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    with parser.parse_args().record.open("rb") as source:
        print(encode(render(parse(source.read(65537)))).decode("ascii"), end="")
