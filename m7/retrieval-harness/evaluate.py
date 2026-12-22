"""Prepare the V1 golden query workload and score independent offline run records."""

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from math import ceil, log2
from pathlib import Path
from statistics import mean, median
import subprocess

BASELINE = "ebdafe5450b201339f81e717ed104e6bcfd3fe3e"
GOLDEN_DIGEST = "sha256:a9b387f2e47a4de13f6d2122c3b5fddfeeeb3f06506bb634cbbd10b9a67f2ee0"
HELD_OUT_DIGEST = "sha256:279a1418c9a14340eb924999c0bf616d8c3df62b076afa9eb90b99f855347e58"
HELD_OUT_EXPANSION_DIGEST = "sha256:f1136dd68cded7f783a528f6be364dce9ea28965ddbcaf127cedb2f802ead306"
INPUT_CONTRACT = "writ-retrieval-benchmark-input/1"
RUN_CONTRACT = "writ-retrieval-benchmark-run/1"
PROJECTION = "v1-corpus-text-projection/1"
MAX_QUERY_BYTES = 256
TEXT_FIELDS = (
    "name", "title", "statement", "trigger", "description", "summary",
    "body", "rationale", "trigger_keywords", "tags",
)


def digest(raw):
    return "sha256:" + sha256(raw).hexdigest()


def unique(pairs):
    output = {}
    for key, value in pairs:
        if key in output:
            raise ValueError(f"duplicate key {key}")
        output[key] = value
    return output


def read_json(raw):
    return json.loads(raw, object_pairs_hook=unique)


def git_read(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args])


def read_golden(raw):
    if digest(raw) != GOLDEN_DIGEST:
        raise ValueError("golden workload does not match the pinned M0 export")
    data = read_json(raw)
    if data["baseline_commit"] != BASELINE:
        raise ValueError("unexpected V1 source pin")
    return data


def read_held_out(golden, raw, *, expected_digest=None):
    workload_digest = digest(raw)
    permitted = ((HELD_OUT_DIGEST, HELD_OUT_EXPANSION_DIGEST)
                 if expected_digest is None else (expected_digest,))
    if workload_digest not in permitted:
        raise ValueError("workload does not match the pinned held-out labels")
    data = read_json(raw)
    if (type(data) is not dict or set(data) != {"contract", "cases"}
            or data["contract"] != "writ-retrieval-held-out/1"):
        raise ValueError("unexpected held-out label contract")
    if type(data["cases"]) is not list or not data["cases"]:
        raise ValueError("expected a nonempty held-out cohort")
    known_cases = list(golden["cases"])
    if workload_digest not in (HELD_OUT_DIGEST, HELD_OUT_EXPANSION_DIGEST):
        for filename, pinned in (("held-out.json", HELD_OUT_DIGEST),
                                 ("held-out-expansion.json", HELD_OUT_EXPANSION_DIGEST)):
            reference = Path(__file__).with_name(filename).read_bytes()
            if digest(reference) != pinned:
                raise ValueError("repository held-out labels differ from their pin")
            known_cases.extend(read_json(reference)["cases"])

    def normalized_query(query):
        return " ".join(query.casefold().split())

    known_ids = {case["case_id"] for case in known_cases}
    known_queries = {normalized_query(case["query"]) for case in known_cases}
    for case in data["cases"]:
        if (type(case) is not dict or set(case) != {"case_id", "set", "query", "expect", "expected_ids"}
                or any(type(case[key]) is not str or not case[key].strip()
                       for key in ("case_id", "set", "query"))
                or case["expect"] not in ("rank", "document", "abstain")):
            raise ValueError("invalid held-out case")
        targets = case["expected_ids"]
        if (type(targets) is not list or any(type(target) is not str or not target for target in targets)
                or len(set(targets)) != len(targets) or bool(targets) == (case["expect"] == "abstain")):
            raise ValueError("invalid held-out relevance labels")
        query = normalized_query(case["query"])
        if case["case_id"] in known_ids or query in known_queries:
            raise ValueError("held-out queries must have new identifiers and wording")
        known_ids.add(case["case_id"])
        known_queries.add(query)
    return {**golden, "cases": data["cases"], "held_out_digest": workload_digest}


def project_for(case):
    if case["expect"] == "document":
        return "docs"
    if case["set"].startswith("methodology/"):
        return "methodology"
    return "rules"


def queries_for(golden):
    return [
        {"case_id": case["case_id"], "query": case["query"], "project": project_for(case)}
        for case in golden["cases"]
    ]


def prepare(repo, golden):
    # Ordinary M0 parsing dependency. No graph service or V1 loader is used.
    from writ_m0.audit.cypher import parse_corpus

    for source in golden["lineage"]:
        blob = git_read(repo, "show", f"{BASELINE}:{source['path']}")
        if digest(blob) != "sha256:" + source["sha256"]:
            raise ValueError(f"V1 lineage mismatch for {source['path']}")
    corpus = []
    cypher = git_read(repo, "show", f"{BASELINE}:writ-corpus.cypher")
    for node in parse_corpus(cypher.decode("utf-8")).nodes:
        fields = [node.dump_id]
        for name in TEXT_FIELDS:
            value = node.props.get(name)
            if isinstance(value, str):
                fields.append(value)
            elif isinstance(value, list):
                fields.extend(item for item in value if isinstance(item, str))
        entry = {"id": node.dump_id, "project": "methodology", "text": "\n".join(fields)}
        corpus.append(entry)
        if node.label == "Rule":
            corpus.append({**entry, "project": "rules"})
    paths = git_read(repo, "ls-tree", "-r", "--name-only", "-z", BASELINE, "--", "docs")
    for path in paths.decode("utf-8").split("\0"):
        if path.endswith(".md"):
            text = git_read(repo, "show", f"{BASELINE}:{path}").decode("utf-8")
            corpus.append({"id": path, "project": "docs", "text": f"{path}\n{text}"})
    corpus.sort(key=lambda entry: (entry["project"], entry["id"]))
    return {
        "contract": INPUT_CONTRACT,
        "baseline_commit": BASELINE,
        "golden_digest": GOLDEN_DIGEST,
        **({"held_out_digest": golden["held_out_digest"]} if "held_out_digest" in golden else {}),
        "projection": PROJECTION,
        "tenant": "frozen-v1",
        "max_matches": 10,
        "context_bytes": 64 * 1024,
        "corpus": corpus,
        "queries": queries_for(golden),
    }


def validate_input(workload, golden):
    if (workload["contract"] != INPUT_CONTRACT or workload["golden_digest"] != GOLDEN_DIGEST
            or workload["baseline_commit"] != BASELINE or workload["projection"] != PROJECTION
            or workload["queries"] != queries_for(golden)
            or workload.get("held_out_digest") != golden.get("held_out_digest")):
        raise ValueError("workload does not match the frozen query set")
    for key in ("max_matches", "context_bytes"):
        if type(workload[key]) is not int or workload[key] <= 0:
            raise ValueError(f"invalid benchmark budget {key}")
    corpus = {}
    for entry in workload["corpus"]:
        key = entry["project"], entry["id"]
        if key in corpus:
            raise ValueError(f"duplicate corpus entry {key}")
        corpus[key] = len(entry["text"].encode("utf-8"))
    for case in golden["cases"]:
        for expected in case["expected_ids"]:
            key = project_for(case), expected
            if key not in corpus:
                raise ValueError(f"missing golden target from its projected corpus {key}")
    return corpus


def validate_run(record, input_digest, workload, corpus):
    if record["contract"] != RUN_CONTRACT or record["input_digest"] != input_digest:
        raise ValueError("run contract or exact workload digest mismatch")
    if not isinstance(record["engine"], str) or not record["engine"].strip():
        raise ValueError("missing engine provenance")
    queries = {case["case_id"]: case for case in workload["queries"]}
    results = {}
    for result in record["results"]:
        case_id = result["case_id"]
        if case_id in results or case_id not in queries:
            raise ValueError(f"duplicate or unknown run case {case_id}")
        project = queries[case_id]["project"]
        ids = result["ids"]
        if (type(ids) is not list or any(type(item) is not str for item in ids)
                or len(ids) != len(set(ids)) or len(ids) > workload["max_matches"]):
            raise ValueError(f"invalid result list for {case_id}")
        if result["status"] not in ("completed", "query_limit") or (result["status"] == "query_limit" and ids):
            raise ValueError(f"invalid run status for {case_id}")
        if result["status"] == "completed" and len(queries[case_id]["query"].encode("utf-8")) > MAX_QUERY_BYTES:
            raise ValueError(f"completed result exceeds query byte limit for {case_id}")
        if any((project, item) not in corpus for item in ids):
            raise ValueError(f"unknown or incorrectly scoped result for {case_id}")
        if sum(corpus[project, item] for item in ids) > workload["context_bytes"]:
            raise ValueError(f"result exceeds byte budget for {case_id}")
        results[case_id] = result
    if results.keys() != queries.keys():
        raise ValueError("run is missing golden queries")
    measurements = [record.get("setup_ns"), record.get("peak_rss_kib")]
    measurements.extend(result.get("latency_ns") for result in results.values())
    if any(value is not None and (type(value) is not int or value < 0) for value in measurements):
        raise ValueError("invalid performance measurements")
    return results


def quality(case, result):
    ids = result["ids"]
    if case["expect"] == "abstain":
        return {"abstained": int(result["status"] == "completed" and not ids)}
    relevant = set(case["expected_ids"])
    hits = [position for position, item in enumerate(ids, start=1) if item in relevant]
    ideal = sum(1 / log2(position + 1) for position in range(1, min(10, len(relevant)) + 1))
    return {
        "hit@5": int(bool(hits) and hits[0] <= 5),
        "rr@5": 1 / hits[0] if hits and hits[0] <= 5 else 0,
        "recall@10": sum(position <= 10 for position in hits) / len(relevant),
        "ndcg@10": sum(1 / log2(position + 1) for position in hits if position <= 10) / ideal,
    }


def first_relevant_rank(case, result):
    relevant = set(case["expected_ids"])
    return next((rank for rank, item in enumerate(result["ids"], 1) if item in relevant), None)


def summary(per_case):
    groups = defaultdict(lambda: defaultdict(list))
    for case, scores in per_case:
        for metric, score in scores.items():
            groups[case["set"]][metric].append(score)
    return {
        group: {metric: {"n": len(values), "mean": mean(values)} for metric, values in metrics.items()}
        for group, metrics in groups.items()
    }


def performance(record, results):
    latencies = [item.get("latency_ns") for item in results.values()]
    return {
        "setup_ns": record.get("setup_ns"),
        "peak_rss_kib": record.get("peak_rss_kib"),
        "p95_ns": sorted(latencies)[ceil(len(latencies) * 0.95) - 1]
        if latencies and all(value is not None for value in latencies) else None,
    }


def run_summary(record, results, scores):
    return {
        "engine": record["engine"],
        "quality": summary(scores),
        "performance": performance(record, results),
        "query_limit_cases": sorted(case_id for case_id, result in results.items()
                                    if result["status"] == "query_limit"),
    }


def repeated_performance(record, results, repeats, input_digest, workload, corpus):
    """Aggregate independent process samples only when ranking and refusal agree."""
    samples = [performance(record, results)]
    for repeat in repeats:
        observed = validate_run(repeat, input_digest, workload, corpus)
        if repeat["engine"] != record["engine"]:
            raise ValueError("repeat engine differs from initial run")
        if any((result["status"], result["ids"]) != (observed[case_id]["status"], observed[case_id]["ids"])
               for case_id, result in results.items()):
            raise ValueError("repeat ranking or refusal differs from initial run")
        samples.append(performance(repeat, observed))
    medians = {}
    for metric in samples[0]:
        values = [sample[metric] for sample in samples]
        medians[metric] = median(values) if all(value is not None for value in values) else None
    return {"samples": samples, "median": medians}


def score(workload_raw, golden, candidate, reference=None, *, candidate_repeats=(), reference_repeats=()):
    if reference is None and reference_repeats:
        raise ValueError("reference repeats require an initial reference run")
    workload = read_json(workload_raw)
    corpus = validate_input(workload, golden)
    input_digest = digest(workload_raw)
    candidate_results = validate_run(candidate, input_digest, workload, corpus)
    cases = golden["cases"]
    candidate_scores = [
        (case, quality(case, candidate_results[case["case_id"]])) for case in cases
    ]
    report = {
        "input_digest": input_digest,
        "projection": PROJECTION,
        "corpus_entries": len(corpus),
        "cases": len(cases),
        "candidate": run_summary(candidate, candidate_results, candidate_scores),
        "reference": None,
        "paired_candidate_minus_reference": None,
    }
    if candidate_repeats:
        report["candidate"]["repeated_performance"] = repeated_performance(
            candidate, candidate_results, candidate_repeats, input_digest, workload, corpus,
        )
    if reference is not None:
        reference_results = validate_run(reference, input_digest, workload, corpus)
        reference_scores = [
            (case, quality(case, reference_results[case["case_id"]])) for case in cases
        ]
        report["reference"] = run_summary(reference, reference_results, reference_scores)
        if reference_repeats:
            report["reference"]["repeated_performance"] = repeated_performance(
                reference, reference_results, reference_repeats, input_digest, workload, corpus,
            )
        report["paired_candidate_minus_reference"] = summary(
            (case, {metric: value - previous[metric] for metric, value in current.items()})
            for (case, current), (_, previous) in zip(candidate_scores, reference_scores, strict=True)
        )
        report["hit_at_5_changes"] = [
            {
                "case_id": case["case_id"],
                "set": case["set"],
                "candidate_ids": candidate_results[case["case_id"]]["ids"],
                "reference_ids": reference_results[case["case_id"]]["ids"],
                "expected_ids": case["expected_ids"],
                "change": current["hit@5"] - previous["hit@5"],
            }
            for (case, current), (_, previous) in zip(candidate_scores, reference_scores, strict=True)
            if current.get("hit@5") != previous.get("hit@5")
        ]
        rank_changes = []
        for case in cases:
            if case["expect"] == "abstain":
                continue
            case_id = case["case_id"]
            candidate_row, reference_row = candidate_results[case_id], reference_results[case_id]
            candidate_rank = first_relevant_rank(case, candidate_row)
            reference_rank = first_relevant_rank(case, reference_row)
            if (candidate_rank, candidate_row["status"]) == (reference_rank, reference_row["status"]):
                continue
            rank_changes.append({
                "case_id": case_id,
                "set": case["set"],
                "candidate_rank": candidate_rank,
                "reference_rank": reference_rank,
                "candidate_status": candidate_row["status"],
                "reference_status": reference_row["status"],
            })
        report["first_relevant_rank_changes"] = rank_changes
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--golden", required=True, type=Path)
    parser.add_argument("--held-out", type=Path)
    parser.add_argument("--held-out-digest", metavar="sha256:DIGEST")
    sub = parser.add_subparsers(dest="operation", required=True)
    prepare_parser = sub.add_parser("prepare")
    prepare_parser.add_argument("--repo", required=True, type=Path)
    score_parser = sub.add_parser("score")
    score_parser.add_argument("--input", required=True, type=Path)
    score_parser.add_argument("--candidate", required=True, type=Path)
    score_parser.add_argument("--reference", type=Path)
    score_parser.add_argument("--candidate-repeat", type=Path, action="append", default=[])
    score_parser.add_argument("--reference-repeat", type=Path, action="append", default=[])
    args = parser.parse_args()
    if args.held_out_digest and not args.held_out:
        parser.error("--held-out-digest requires --held-out")
    try:
        golden = read_golden(args.golden.read_bytes())
        if args.held_out:
            golden = read_held_out(golden, args.held_out.read_bytes(), expected_digest=args.held_out_digest)
        if args.operation == "prepare":
            result = prepare(args.repo, golden)
            validate_input(result, golden)
        else:
            reference = read_json(args.reference.read_bytes()) if args.reference else None
            result = score(
                args.input.read_bytes(), golden, read_json(args.candidate.read_bytes()), reference,
                candidate_repeats=[read_json(path.read_bytes()) for path in args.candidate_repeat],
                reference_repeats=[read_json(path.read_bytes()) for path in args.reference_repeat],
            )
    except (KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


if __name__ == "__main__":
    main()
