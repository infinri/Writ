# V1 golden-query retrieval harness

The offline workload uses the M0 golden export and re-verifies its original
fixture blobs at V1 commit `ebdafe5450b201339f81e717ed104e6bcfd3fe3e`.
The text projection gives rule and negative queries the V1 rule nodes, methodology
queries all V1 graph nodes, and document queries all V1 `docs/` Markdown files.
Every record includes its source identifier. Both arms receive the same exact
input bytes, with a result cap of 10 and a context cap of 64 KiB per query.
The V2 candidate calls the in-memory M7 lexical ranker.

Run from the repository root. `WRIT_REPO` must name the checkout containing the
pinned Git objects, M0 parser and golden export. `WRIT_TARGET` must name a locked
build output with a `debug/libwrit_kernel.rlib` built by the pinned Rust 1.99.1
toolchain. `WRIT_TEST_DIR` is an existing writable output directory.

```sh
golden="$WRIT_REPO/docs/audit/m0/v1-golden-retrieval.json"
PYTHONPATH="$WRIT_REPO/m0" python3 -B m7/retrieval-harness/evaluate.py \
  --golden "$golden" prepare --repo "$WRIT_REPO" > "$WRIT_TEST_DIR/retrieval-input.json"
rustc --edition=2021 -D warnings -C opt-level=3 --crate-type=rlib \
  --crate-name evidence_catalog m7/evidence-catalog/lib.rs \
  -L "dependency=$WRIT_TARGET/debug/deps" \
  --extern "writ_kernel=$WRIT_TARGET/debug/libwrit_kernel.rlib" \
  -o "$WRIT_TEST_DIR/libevidence_catalog.rlib"
rustc --edition=2021 -D warnings -C opt-level=3 m7/retrieval-harness/lexical.rs \
  -L "dependency=$WRIT_TARGET/debug/deps" \
  --extern "writ_kernel=$WRIT_TARGET/debug/libwrit_kernel.rlib" \
  --extern "evidence_catalog=$WRIT_TEST_DIR/libevidence_catalog.rlib" \
  -o "$WRIT_TEST_DIR/retrieval-lexical"
"$WRIT_TEST_DIR/retrieval-lexical" < "$WRIT_TEST_DIR/retrieval-input.json" \
  > "$WRIT_TEST_DIR/retrieval-candidate.json"
python3 -B m7/retrieval-harness/evaluate.py --golden "$golden" score \
  --input "$WRIT_TEST_DIR/retrieval-input.json" \
  --candidate "$WRIT_TEST_DIR/retrieval-candidate.json"
python3 -B -m unittest discover -s m7/retrieval-harness
```

For a paired comparison, pass `--reference <path>` to `score`. A reference
adapter must produce a `writ-retrieval-benchmark-run/1` JSON record with
`engine`, the `input_digest` of the exact supplied file, and `results` containing
one row per frozen query. Each row has `case_id`, ordered source `ids`, and
`status` of `completed` or `query_limit`. Only a completed empty result counts
as abstention. Performance fields are optional. `latency_ns` is per query,
`setup_ns` is index or catalog construction time, and `peak_rss_kib` is the
process peak resident size. The candidate times one query call per case and
reports Linux `VmHWM` when available. The harness refuses missing or duplicate
cases, different input digests, unknown or out-of-project source IDs, and
outcomes that exceed the workload budget. It reports per-set hit@5, mean
reciprocal rank at 5, recall@10, nDCG@10, and negative abstention. A paired
report compares per-case scores on the same workload.

The development run covered 265 cases across 864 scoped records with input
digest `sha256:2662940b8b8217bab6d90c4a7d24e1feb99d143116efbb194de19f88819584be`.
The optimized fixture recorded 34.9 ms p95 and 10.6 MiB peak RSS in one sandbox
run. It hit 8 of 12 document targets in the first five results, abstained on
0 of 20 negatives, and rejected 9 queries exceeding its 256-byte fixture limit.
This projection and timing describe the lexical development candidate. The
parity gate still needs the actual V1 reference arm on identical inputs and
controlled measurements across representative sizes. The historical V1
benchmark uses distinct ranking, routing, and document ingestion semantics.

## Weighted-coverage lexical candidate

The optional `--weighted-coverage` arm indexes exact UTF-8 content in each
project independently. It drops common function words, assigns integer
weights based on document frequency and admits each result with at least a
quarter of the weighted query vocabulary. Unknown terms count toward the
coverage denominator. Ranking ties use the evidence digest, and both arms
use the same result, context-byte and query-length limits.

```sh
"$WRIT_TEST_DIR/retrieval-lexical" --weighted-coverage < "$WRIT_TEST_DIR/retrieval-input.json" \
  > "$WRIT_TEST_DIR/retrieval-weighted.json"
python3 -B m7/retrieval-harness/evaluate.py --golden "$golden" score \
  --input "$WRIT_TEST_DIR/retrieval-input.json" \
  --candidate "$WRIT_TEST_DIR/retrieval-weighted.json" \
  --reference "$WRIT_TEST_DIR/retrieval-candidate.json"
```

One sandbox run on the exact 265-query input above compared the following
results. Both arms rejected the same nine overlength queries.

| Measure | Plain lexical | Weighted coverage |
| --- | ---: | ---: |
| Negative abstention | 0/20 | 15/20 |
| Document hit@5 | 8/12 | 8/12 |
| Methodology direct hit@5 | 10/15 | 13/15 |
| Methodology rationalization hit@5 | 6/9 | 8/9 |
| Rule keyword hit@5 | 120/132 | 121/132 |
| Rule ambiguous hit@5 | 12/47 | 10/47 |
| Rule symptom hit@5 | 11/14 | 9/14 |
| Query p95 | 27.086 ms | 0.019 ms |
| Setup | 43.74 ms | 168.77 ms |
| Peak RSS | 10.57 MiB | 12.91 MiB |

The plain lexical arm scans and tokenizes the scoped texts per query. The
weighted arm builds postings during setup, so compare both query and setup
costs. The candidate parameters were explored on the golden workload.
Independent held-out queries, representative sizes and the V1 reference arm
remain necessary to evaluate generalization and parity. The comparison
does not select a retrieval technology.
