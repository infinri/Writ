"""Replay the pinned V1 KeywordIndex on the common text projection."""

import argparse
from collections import defaultdict
from importlib.metadata import version
import json
from pathlib import Path
import resource
import sys
from time import perf_counter_ns
from types import ModuleType

from evaluate import (
    BASELINE, MAX_QUERY_BYTES, RUN_CONTRACT, digest, git_read, read_golden, read_held_out, read_json, validate_input,
)

KEYWORD_PATH = "writ/retrieval/keyword.py"
KEYWORD_DIGEST = "sha256:30544cae7793a908412eb9315d24a04e42cc185a9e775f3a6d5fc4e2c2fd803b"


def load_keyword_index(repo):
    source = git_read(repo, "show", f"{BASELINE}:{KEYWORD_PATH}")
    if digest(source) != KEYWORD_DIGEST:
        raise ValueError("V1 keyword source digest mismatch")
    module = ModuleType("writ_v1_benchmark_keyword")
    exec(compile(source, KEYWORD_PATH, "exec"), module.__dict__)
    return module.KeywordIndex


def run(raw, golden, keyword_index, dependency_version):
    workload = read_json(raw)
    corpus = validate_input(workload, golden)
    start = perf_counter_ns()
    projects = defaultdict(list)
    for entry in workload["corpus"]:
        projects[entry["project"]].append(entry)
    indexes = {}
    for project, entries in projects.items():
        index = keyword_index()
        count = len(entries)
        indexed_count = index.build([
            {"rule_id": entry["id"], "statement": entry["text"]} for entry in entries
        ])
        if indexed_count != count:
            raise ValueError(f"V1 did not index the full {project} projection")
        indexes[project] = index, count
    projects.clear()
    setup_ns = perf_counter_ns() - start
    results = []
    for case in workload["queries"]:
        start = perf_counter_ns()
        query = case["query"]
        indexed = indexes.get(case["project"])
        ids = []
        status = "completed"
        if len(query.encode("utf-8")) > MAX_QUERY_BYTES:
            status = "query_limit"
        elif indexed is not None:
            index, count = indexed
            remaining = workload["context_bytes"]
            for hit in index.search(query, limit=count):
                source = hit["rule_id"]
                size = corpus[case["project"], source]
                if size <= remaining:
                    ids.append(source)
                    remaining -= size
                    if len(ids) == workload["max_matches"]:
                        break
        results.append({
            "case_id": case["case_id"], "ids": ids, "status": status,
            "latency_ns": perf_counter_ns() - start,
        })
    return {
        "contract": RUN_CONTRACT,
        "input_digest": digest(raw),
        "engine": f"v1-keyword-projection/{BASELINE}/tantivy-{dependency_version}",
        "setup_ns": setup_ns,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if sys.platform == "linux" else None,
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "golden", "input"):
        parser.add_argument(f"--{name}", required=True, type=Path)
    parser.add_argument("--held-out", type=Path)
    parser.add_argument("--held-out-digest", metavar="sha256:DIGEST")
    args = parser.parse_args()
    if args.held_out_digest and not args.held_out:
        parser.error("--held-out-digest requires --held-out")
    golden = read_golden(args.golden.read_bytes())
    if args.held_out:
        golden = read_held_out(golden, args.held_out.read_bytes(), expected_digest=args.held_out_digest)
    try:
        keyword_index = load_keyword_index(args.repo)
    except ModuleNotFoundError as error:
        if error.name != "tantivy":
            raise
        parser.exit(1, "The reviewed V1 Tantivy wheel is required to run the V1 keyword arm.\n")
    report = run(args.input.read_bytes(), golden, keyword_index, version("tantivy"))
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
