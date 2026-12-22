"""Run the frozen native V1 retrieval channels against an already provisioned test graph."""

import hashlib
import importlib.metadata
import importlib.util
import os
from pathlib import Path
import sys
from time import perf_counter_ns

from evaluate import (
    BASELINE, MAX_QUERY_BYTES, RUN_CONTRACT, digest, git_read, prepare, read_json,
    validate_input, validate_run,
)


FREEZE = (Path(__file__).resolve().parents[2] / "docs/audit/m0/live-host/"
          "2026-11-06-sandbox-readiness/evidence/writ-v1-freeze.txt")
ORIGINAL_IMAGE = "sha256:c7ab87d34c916d56441f7fc1b4bf2c8d034ea5ad1d4b40c36dabff8892d9ae43"


def verify_runtime(repo, model_dir, binding):
    if binding["source"] != BASELINE or binding["image"] != ORIGINAL_IMAGE:
        raise ValueError("unexpected V1 runtime source")
    if sys.version_info[:2] != (3, 11) or sys.version != binding["python"]:
        raise ValueError("the bound historical Python runtime is required")
    for line in FREEZE.read_text().splitlines():
        if "==" in line and not line.startswith("#"):
            name, expected = line.split("==")
            if importlib.metadata.version(name) != expected:
                raise ValueError(f"V1 runtime freeze mismatch for {name}")
    for name in ("model.onnx", "tokenizer.json"):
        with (model_dir / name).open("rb") as source:
            observed = "sha256:" + hashlib.file_digest(source, "sha256").hexdigest()
        if observed != binding["files"][name]:
            raise ValueError(f"V1 runtime input differs from its authenticated export: {name}")

    spec = importlib.util.find_spec("writ")
    if spec is None or spec.origin is None:
        raise ValueError("missing V1 installation")
    package = Path(spec.origin).resolve().parent
    verify_sources(repo, package)
    for name, module in list(sys.modules.items()):
        if name == "writ" or name.startswith("writ."):
            origin = getattr(module, "__file__", None)
            if not origin or not Path(origin).resolve().is_relative_to(package):
                raise ValueError(f"mixed V1 import origins for {name}")
            locations = getattr(module, "__path__", ())
            if any(not Path(location).resolve().is_relative_to(package) for location in locations):
                raise ValueError(f"mixed V1 package paths for {name}")


def verify_sources(repo, package):
    expected = {}
    for row in git_read(repo, "ls-tree", "-r", "-z", BASELINE, "--", "writ").split(b"\0"):
        if row:
            metadata, path = row.decode().split("\t", 1)
            if path.endswith(".py"):
                expected[path] = metadata.split()[2]
    observed = set()
    for root, directories, files in os.walk(package):
        for directory in directories:
            if (Path(root) / directory).is_symlink():
                raise ValueError("linked directory in V1 package")
        for name in files:
            path = Path(root) / name
            if path.suffix in {".so", ".pyd"} or (path.suffix == ".pyc" and path.parent.name != "__pycache__"):
                raise ValueError(f"unexpected native or sourceless V1 module: {path}")
            if path.suffix != ".py":
                continue
            relative = path.relative_to(package.parent).as_posix()
            if path.is_symlink() or relative not in expected:
                raise ValueError(f"unexpected V1 module: {relative}")
            source = path.read_bytes()
            git_blob = b"blob " + str(len(source)).encode() + b"\0" + source
            if hashlib.sha1(git_blob, usedforsecurity=False).hexdigest() != expected[relative]:
                raise ValueError(f"installed V1 source mismatch for {relative}")
            observed.add(relative)
    if observed != expected.keys():
        raise ValueError("incomplete V1 package")


def placed_document_ids(response, entries, project):
    # Native fit_documents_block returns the exact placed chunk IDs. It admits
    # a chunk only when its complete fenced block fits. Head text is rendered
    # presentation and can collide across distinct chunks.
    chunks = {}
    for chunk in response["chunks"]:
        if chunk["id"] in chunks or chunk["project"] != project or chunk["doc_id"] != chunk["path"]:
            raise ValueError("ambiguous or out-of-scope native document chunk")
        chunks[chunk["id"]] = chunk["doc_id"]
    placed = [entry["id"] for entry in entries]
    if len(placed) != len(set(placed)) or any(chunk not in chunks for chunk in placed):
        raise ValueError("invalid placed document chunk IDs")
    return [chunks[chunk] for chunk in placed]


def select_ids(ids, lane, corpus, workload):
    result = []
    remaining = workload["context_bytes"]
    for item in ids:
        if (lane, item) not in corpus:
            raise ValueError(f"native V1 returned an out-of-projection ID for {lane}: {item}")
        if len(result) == workload["max_matches"]:
            continue
        size = corpus[lane, item]
        if item not in result and size <= remaining:
            result.append(item)
            remaining -= size
    return result


async def run(raw, golden, *, repo, db, model_dir, binding_raw, binding_digest):
    """Caller supplies a frozen read-only V1 graph and an authenticated replay binding.

    Return one evaluator run. Use a fresh process and empty native index directories
    for each binding. Source and runtime checks precede native encoder construction.
    """
    if digest(binding_raw) != binding_digest:
        raise ValueError("V1 replay binding digest mismatch")
    binding = read_json(binding_raw)
    workload = read_json(raw)
    corpus = validate_input(workload, golden)
    if prepare(repo, golden) != workload:
        raise ValueError("full replay requires the exact frozen corpus projection and budgets")
    verify_runtime(repo, model_dir, binding)

    from writ.config import get_authority_preference_threshold, get_hnsw_cache_dir
    from writ.retrieval import pipeline
    from writ.retrieval.documents import assemble_document_pipeline, fit_documents_block
    from writ.retrieval.embeddings import OnnxEmbeddingModel
    from writ.retrieval.injection_ceiling import section_char_limit
    from writ.retrieval.trigger_index import MethodologyTriggerIndex
    from writ.shared.tokens import PROMPT_SECTION_TOKENS

    cache = Path(get_hnsw_cache_dir())
    for path in (cache, cache.parent / "bm25", cache.parent / "documents"):
        if path.exists() and any(path.iterdir()):
            raise ValueError("use fresh native rule and document index directories")
    start = perf_counter_ns()
    inputs = await pipeline.load_pipeline_inputs(db, with_documents=True)
    triggers = await MethodologyTriggerIndex.build_from_db(db)
    fingerprint = {**pipeline.pipeline_fingerprint(inputs),
                   "triggers": pipeline.fingerprint_digest(triggers.snapshot())}
    if fingerprint != binding["graph"]:
        raise ValueError("V1 graph differs from the frozen native retrieval generation")
    project = binding["document_project"]
    docs = {entry["id"] for entry in workload["corpus"] if entry["project"] == "docs"}
    ingested = {c["doc_id"] for c in inputs.chunks if c["project"] == project}
    if (not project or not ingested or not ingested <= docs
            or any(c["project"] != project for c in inputs.chunks)):
        raise ValueError("V1 graph lacks an in-scope project document collection")
    authority = get_authority_preference_threshold()
    if authority != binding["authority_preference_threshold"]:
        raise ValueError("V1 authority preference differs from its frozen configuration")
    rules = pipeline.assemble_pipeline(
        inputs, embedding_model=OnnxEmbeddingModel(model_dir),
        abstention_threshold=pipeline.RULE_INJECTION_ABSTENTION_THRESHOLD,
        authority_preference_threshold=authority,
    )
    documents = assemble_document_pipeline(inputs.chunks, embedding_model=rules.encoder)
    setup_ns = perf_counter_ns() - start
    results = []
    for case in workload["queries"]:
        start = perf_counter_ns()
        text, lane = case["query"], case["project"]
        status = "completed"
        if len(text.encode()) > MAX_QUERY_BYTES:
            ids = []
            status = "query_limit"
        elif lane == "rules":
            ids = [r["rule_id"] for r in rules.query(text, project=project)["rules"]]
        elif lane == "methodology":
            matched = triggers.match(mode="work", prompt=text,
                                     budget_tokens=PROMPT_SECTION_TOKENS["methodology"])
            ids = [n["id"] for n in matched["nodes"]]
        elif lane == "docs":
            response = documents.query(text, project=project, exclude_ids=set())
            _, entries = fit_documents_block(response, section_char_limit("documents"))
            ids = placed_document_ids(response, entries, project)
        else:
            raise ValueError(f"unknown query lane: {lane}")
        results.append({"case_id": case["case_id"], "status": status,
                        "ids": select_ids(ids, lane, corpus, workload),
                        "latency_ns": perf_counter_ns() - start})
    result = {"engine": f"v1-native-retrieval-work-mode/1/{BASELINE}/{binding_digest}",
              "contract": RUN_CONTRACT, "input_digest": digest(raw), "setup_ns": setup_ns,
              "results": results}
    validate_run(result, digest(raw), workload, corpus)
    return result
