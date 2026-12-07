"""Measure bounded Recall traversals on a synthetic, single-scope graph."""

import argparse
from hashlib import sha256
import json
from math import ceil
from pathlib import Path
import resource
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from uuid import uuid4

from durable_recall import SQLiteRecall
from management_fixture import RecallManagement
from neo4j_graph import LocalNeo4jQueryApi, Neo4jBoundedGraphPort, Neo4jGraphPort
from projection_fixture import ViewBinding, projected_advisory_walk
from recall_fixture import Consent, Edge, Memory, Provenance, Scope


def workload(count, project="recall"):
    scope = Scope("benchmark", project)
    names = [f"memory-{index}" for index in range(count)]
    provenance = Provenance("fixture", "sha256:" + "a" * 64, 1)
    memories = []
    for name in names:
        text = f"Synthetic Recall observation for {name}"
        consent = Consent(scope, f"consent-{name}", "person", name, 1, provenance,
                          sha256(text.encode()).hexdigest(), 1, 40)
        memories.append(Memory(consent, text, 20))
    edges = [
        Edge(scope, source, 1, target, 1, "related-to", provenance)
        for source, target in zip(names, names[1:])
    ]
    return scope, names, memories, edges


def measure(mode, count, samples, directory, *, query=None):
    neo4j = mode in ("neo4j", "neo4j-bounded")
    project = f"recall-{uuid4().hex}" if neo4j else "recall"
    scope, names, memories, edges = workload(count, project)
    path = directory / "recall.sqlite"
    start = perf_counter_ns()
    if mode == "sqlite" or neo4j:
        store = SQLiteRecall.create(path, scope, "benchmark-store")
        store.reconcile(0, memories, edges, operation_id="seed")
    else:
        store = RecallManagement(scope, "benchmark-store")
        store.reconcile(memories, edges)
    graph = store
    if neo4j:
        port = Neo4jBoundedGraphPort if mode == "neo4j-bounded" else Neo4jGraphPort
        graph = port(query, store)
        graph.initialize_schema()
        snapshot = store.projection_snapshot(
            ViewBinding(scope, "benchmark-store", 1), 8, max_nodes=count, max_edges=len(edges),
        )
        graph.publish(snapshot)
    setup_ns = perf_counter_ns() - start
    durations = []
    results = []
    for index in range(samples):
        origin = (index * 17) % (count - 4)
        start = perf_counter_ns()
        result = projected_advisory_walk(
            graph, store, scope, names[origin], 8,
            max_depth=4, max_nodes=5, max_edges=8,
        )
        durations.append(perf_counter_ns() - start)
        found = [memory.consent.memory_id for memory in result.result.memories]
        if not result.available or found != names[origin:origin + 5] or len(result.result.edges) != 4:
            raise ValueError("graph result differs from the expected ordered chain")
        results.append(found)
    return {
        "mode": mode,
        "python": sys.version.split()[0],
        "sqlite": sqlite3.sqlite_version if mode != "memory" else None,
        "memories": count,
        "edges": len(edges),
        "samples": samples,
        "setup_ns": setup_ns,
        "query_ns": durations,
        "query_p95_ns": sorted(durations)[ceil(0.95 * samples) - 1],
        "file_bytes": path.stat().st_size if mode != "memory" else None,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if sys.platform == "linux" else None,
        "ordered_results_sha256": sha256(json.dumps(results, separators=(",", ":")).encode()).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("memory", "sqlite", "neo4j", "neo4j-bounded"))
    parser.add_argument("--nodes", type=int, choices=(32, 256, 1024), required=True)
    parser.add_argument("--samples", type=int, default=30)
    parser.add_argument("--neo4j-port", type=int)
    parser.add_argument("--neo4j-password-file", type=Path)
    args = parser.parse_args()
    if not 1 <= args.samples <= 1000:
        parser.error("--samples must be between 1 and 1000")
    query = None
    if args.mode in ("neo4j", "neo4j-bounded"):
        if args.neo4j_port is None or args.neo4j_password_file is None:
            parser.error("neo4j mode requires --neo4j-port and --neo4j-password-file")
        query = LocalNeo4jQueryApi(args.neo4j_port, "neo4j", args.neo4j_password_file.read_text().strip())
    with TemporaryDirectory() as directory:
        print(json.dumps(measure(args.mode, args.nodes, args.samples, Path(directory), query=query), sort_keys=True))


if __name__ == "__main__":
    main()
