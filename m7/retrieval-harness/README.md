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
outcomes that exceed the workload budget. A query over 256 UTF-8 bytes
cannot report completion. It reports per-set hit@5, mean
reciprocal rank at 5, recall@10, nDCG@10, and negative abstention. A paired
report compares per-case scores on the same workload.

The default builds a query-specific index for the production ranker. Use `--indexed-lexical` to exercise the reusable production index. The `--weighted-coverage` mode reproduces the prior production ranking at `336a302`. With no publisher-supplied source windows, that prior implementation reproduced the mode’s ordered results and query-limit outcomes on all 265 golden, 12 original held-out and 11 expansion cases.

The following historical comparisons used the distinct-term-count scan or index as the plain lexical arm. To reproduce that baseline, build this adapter **and its evidence-catalog library** from revision `1d0bad6747b221e2af5b4edf830f53ad38a32d45` and supply the identical prepared input to each binary. The historical scan used no mode argument, and the historical index used `--indexed-lexical`. The installed weighted-coverage index abstained on 15/20 frozen negative queries compared to 0/20 for the historical scan. Golden direct methodology hit@5 rose from 10/15 to 13/15. Ambiguous rule hit@5 fell from 12/47 to 10/47, and symptom hit@5 fell from 11/14 to 9/14. The representative relevance study and authentic native V1 comparison remain open.

The development run covered 265 cases across 864 scoped records with input
digest `sha256:2662940b8b8217bab6d90c4a7d24e1feb99d143116efbb194de19f88819584be`.
The optimized fixture recorded 34.9 ms p95 and 10.6 MiB peak RSS in one sandbox
run. It hit 8 of 12 document targets in the first five results, abstained on
0 of 20 negatives, and rejected 9 queries exceeding its 256-byte fixture limit.
This projection and timing describe the lexical development candidate. The
parity gate still needs the actual V1 reference arm on identical inputs and
controlled measurements across representative sizes. The historical V1
benchmark uses distinct ranking, routing, and document ingestion semantics.

## Scoped confidence gate and first-stage BM25 ranking

The production reader uses a full-query primary and a scoped BM25 ranking (`k1=1.2`, `b=0.75`). The highest-scoring primary must satisfy the prior 25% rarity-weighted coverage threshold and fit the supplied byte and count budgets. Remaining slots accept other primary candidates or documents matching at least two distinct query terms and 25% of the indexed vocabulary weight. Repetition contributes to BM25 and counts once toward coverage. Source windows, ranking and the two coverage denominators all use the same selected generation. Missing or out-of-budget primary evidence leaves the result empty.

Three optimized Rust 1.99.1 replays per frozen input reproduced identical ordered IDs. All 288 per-query abstentions and query-limit dispositions matched the `336a302` indexed reader. The algorithm was fixed before replaying the 12 original held-out and 11 expansion queries. Those cohorts had been used in earlier work and remain small. No runtime input includes a case ID, label or expected target in the scoring path.

| Measure | 336a302 | Current reader |
|---|---:|---:|
| Golden ambiguous rule hit@5 | 10/47 | 12/47 |
| Golden symptom rule hit@5 | 9/14 | 11/14 |
| Golden keyword hit@5 | 121/132 | 124/132 |
| Golden document hit@5 | 8/12 | 11/12 |
| Golden direct methodology hit@5 | 13/15 | 15/15 |
| Golden rationalization hit@5 | 8/9 | 9/9 |
| Golden negative abstention | 15/20 | 15/20 |
| Original held-out ambiguous / symptom / documents hit@5 | 1/3, 1/3, 2/2 | 1/3, 1/3, 2/2 |
| Expansion ambiguous / symptom hit@5 | 1/4, 1/4 | 1/4, 1/4 |
| Original held-out / expansion negative abstention | 4/4, 3/3 | 4/4, 3/3 |

At `c0f9e1c`, thirteen golden cases gained a top-five hit, with no top-five losses. Forbidden-methodology reciprocal rank@5 fell from 0.833 to 0.444 across three golden queries. Anti-pattern and red-flag reciprocal rank@5 also fell, from 1.000 to 0.833 and from 0.833 to 0.792. Held-out symptom recall@10 improved from 0.167 to 0.333. The original native V1 comparison, representative independent judgments and deployment performance qualification remain open.

To reproduce, prepare the three inputs using the commands above and the held-out options below. Run `--indexed-lexical` and `--weighted-coverage` on each input. Pass the former run as `--candidate` and the latter as `--reference` to `score`, using the matching held-out option when applicable. A paired run of the prior `336a302` binary also supplies the reference. Compare each result's ordered IDs within repeated runs and its empty-result flag and status across versions.

## Bounded phrase reranking

The reader now checks the five leading budgeted hits for contiguous query words. The initial BM25 order stands unless another full-coverage primary clears the 20% combined-score margin documented in the [catalog](../evidence-catalog/README.md). The 8 KiB scan cap applies to each shortlisted payload. Result count, payload bytes, source filters, both coverage tests and the query-length limit still apply. We explored the shortlist scoring on the golden cohort, then replayed the fixed candidate on the two previously used held-out cohorts.

| Cohort with a changed mean reciprocal rank at 5 | Cases | `c0f9e1c` | Phrase reranking |
| --- | ---: | ---: | ---: |
| Golden methodology, forbidden | 3 | 0.444 | 0.833 |
| Golden methodology, anti-pattern | 4 | 0.833 | 1.000 |
| Golden methodology, red flag | 6 | 0.792 | 0.833 |
| Golden methodology, rationalization | 9 | 0.750 | 0.806 |
| Golden rules, ambiguous | 47 | 0.209 | 0.215 |

Six golden queries moved their first relevant result earlier. None moved it later. Eight of the 265 golden lists changed order. Both held-out cohorts (12 and 11 queries) reproduced the prior reader’s exact order. Across all 288 cases, top-five membership, ordered results below five and completion/query-limit status matched the prior reader. Negative abstention remained 15/20, 4/4 and 3/3. Ambiguous hit@5 remains 12/47 on golden and 1/3 and 1/4 on the two held-out cohorts.

The scan and reusable index produced the same ordered IDs and dispositions on all 288 cases. Three interleaved optimized Rust 1.99.1 replays per arm, pinned to the same CPU on a shared host, reproduced the orders. Median indexed query p95 rose from 24 to 126 µs on golden and from 50 to 360 µs on the original held-out set. Expansion median p95 was 38 and 32 µs respectively. Golden median process peak RSS was 13,972 and 13,908 KiB respectively. These are scoped workload measurements.

For replication, build the indexed adapter here and at `c0f9e1c` and run both on the same prepared inputs. Compare with `score --reference` and supply repeat records with `--candidate-repeat` and `--reference-repeat`. Representative independent judgments, native V1 comparison and deployment-scale performance qualification remain open.

### Phrase scan pruning

Each missing distinct content term bounds the number of query positions that can occur in a contiguous phrase. The reader skips scans whose best possible score cannot clear the existing margin, stops scans that attain their bound, and defers scoring secondary hits until a challenger can lead. An ASCII first/last-byte mask skips impossible word lookups. Possible matches and non-ASCII edges still use the exact Unicode word comparison.

Three interleaved runs per arm compared the optimized Rust 1.99.1 indexed reader with the reader at `bc8fbab` on the same frozen inputs, pinned to one shared sandbox CPU. Every ordered ID and status matched across the 265 golden, 12 original held-out and 11 expansion queries, including all prior abstentions. Golden median query p95 fell from 162 to 89 µs and original held-out from 432 to 265 µs. Expansion p95 rose from 31 to 42 µs. With only 11 or 12 queries, the held-out p95 is the slowest query in each run. These measurements apply to the local reader. Deployment qualification and the authenticated native V1 comparison remain open.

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

## Held-out check and cutoff ablation

An independently authored cohort can use the same held-out contract.
Retain its SHA-256 with the evaluator before candidate replay. Pass
`--held-out <path> --held-out-digest sha256:<hex>` to `prepare`, `score`,
and the V1 keyword adapter. The evaluator checks the exact label bytes,
new query identifiers and wording, label consistency and the presence of
each relevant target in the appropriate projection. Omitting the digest
selects the existing repository-pinned cohorts.

The 12-query held-out set uses newly authored query wording, the same pinned
V1 corpus and labels chosen before replay. It exercises ambiguous rules,
symptoms, documents and unrelated queries with overlapping vocabulary.
Its size and single author limit conclusions about generalization.

Use `--held-out m7/retrieval-harness/held-out.json` before the `prepare`
and `score` subcommands to run this set. Use
`retrieval-lexical --weighted-no-cutoff` to isolate the effect of excluding
results below the coverage threshold while keeping the same weighting,
tie-breaking and budgets. Paired reports include ordered IDs and expected
IDs for each hit@5 change. Neither ablation nor held-out replay changes
the weighted candidate's threshold.

The input digest was
`sha256:6d5fa01075a6c11f5b3e9a85854fb0b1d787d50f53c9b076d9bd09f36220b58c`.
Three separate process runs per arm produced the same ordered results.
Timing and peak RSS are medians of those three local runs. Setup includes
catalog construction and any postings. Query p95 is measured after setup.

| Held-out measure | Plain | Weighted | Weighted without cutoff |
| --- | ---: | ---: | ---: |
| Ambiguous hit@5 | 2/3 | 1/3 | 1/3 |
| Symptom hit@5 | 1/3 | 1/3 | 1/3 |
| Document hit@5 | 0/2 | 2/2 | 2/2 |
| Negative abstention | 0/4 | 4/4 | 0/4 |
| Query p95 | 84.359 ms | 0.031 ms | 0.027 ms |
| Setup | 46.22 ms | 174.00 ms | 170.68 ms |
| Peak RSS | 9.73 MiB | 12.39 MiB | 12.36 MiB |

On the original golden set, removing the cutoff moved ambiguous hit@5 from
10/47 to 19/47 and symptom hit@5 from 9/14 to 11/14, and reduced negative
abstention from 15/20 to 1/20. Of the five ambiguous and symptom queries
where plain hit@5 became a weighted miss, four recovered without the cutoff.
The fifth golden miss and the held-out ambiguous miss remained outside the
first five with the cutoff removed. These results point to both admission
and ranking as regression sources.

## V1 keyword reference arm

With an approved Tantivy wheel installed in a dedicated benchmark
environment, run the exact V1 `KeywordIndex` module from the pinned Git blob.

```sh
python3 -B m7/retrieval-harness/v1_keyword.py --repo "$WRIT_REPO" \
  --golden "$golden" --input "$WRIT_TEST_DIR/retrieval-input.json" \
  > "$WRIT_TEST_DIR/retrieval-v1-keyword.json"
```

Pass the result to `score --reference`. For the held-out set, pass the same
`--held-out` file to the V1 adapter. Both arms receive the same exact bytes
and apply the same scope, query-length, count and context limits. The V1
adapter puts each projected text in the original statement field. The report
records the exact V1 commit and Tantivy version. This arm measures V1 keyword
ranking on the common projection. The full V1 pipeline with its production
field mapping, vector ranking, routing and document ingestion still needs an
authenticated parity run. See the measured same-input keyword comparison below.

## Bounded term-frequency comparison

The optional `--weighted-frequency` arm folds simple ASCII plurals, gives
repeated body terms a bounded ranking boost, and admits a document when it
matches at least one quarter of weighted query vocabulary or three distinct
terms. Repetitions contribute once to coverage. The weighted-coverage arm
keeps its ranking and cutoff, and the adapter uses the same postings structure
in both indexed arms. Both apply the existing scope, count, byte and
query-length limits.

The additional `held-out-expansion.json` contains eleven single-author cases
labeled and pinned before replay. It uses the original V1 corpus and does not
replace the original held-out set. Use it with `--held-out` in `prepare` and
`score`, and use `--weighted-frequency` when running the candidate. The
prepared expansion input digest is
`sha256:b2468d63f10b9b2563372beec04536c5e14631fe4a1f1f282a99ebb6646ede87`.

Each arm ran three times per input with identical ordered IDs and refusals
within each set of repeats. Timings and peak RSS are medians of the three
processes. Both indexed arms rejected the same nine overlength golden cases
as plain lexical.

| Workload and measure | Plain | Weighted coverage | Weighted frequency |
| --- | ---: | ---: | ---: |
| Golden ambiguous hit@5 | 12/47 | 10/47 | 18/47 |
| Golden symptom hit@5 | 11/14 | 9/14 | 10/14 |
| Golden document hit@5 | 8/12 | 8/12 | 10/12 |
| Golden negative abstention | 0/20 | 15/20 | 11/20 |
| Original held-out ambiguous hit@5 | 2/3 | 1/3 | 1/3 |
| Original held-out symptom hit@5 | 1/3 | 1/3 | 1/3 |
| Original held-out negative abstention | 0/4 | 4/4 | 4/4 |
| Expansion ambiguous hit@5 | 2/4 | 1/4 | 2/4 |
| Expansion symptom hit@5 | 1/4 | 1/4 | 1/4 |
| Expansion negative abstention | 0/3 | 3/3 | 3/3 |
| Expansion query p95 | 13.244 ms | 0.014 ms | 0.014 ms |
| Expansion setup | 44.15 ms | 118.18 ms | 117.55 ms |
| Expansion peak RSS | 9.28 MiB | 13.39 MiB | 13.01 MiB |

The frequency variant improved reciprocal rank on the original held-out
ambiguous set from 0.167 to 0.333 and symptom recall@10 from 0.167 to 0.333.
The strongest ambiguity gains are on the golden set, and held-out symptom
hit@5 remains weak. The golden abstention regression warrants keeping the
candidate opt-in. An independently authored workload and the approved V1
Tantivy arm are still needed before a selection.

Capture each repeat in a fresh process. To validate and summarize repeats,
pass a primary record and one or more `--candidate-repeat` or
`--reference-repeat` records to `score`. Each repeat must match the input
digest, arm identity, ordered IDs, and refusal status. The report retains
each process's p95, setup time and peak RSS and includes their medians.
A missing measurement leaves that median unavailable.

The V1 source pin is present in the sandbox. A fresh request to the PyPI
metadata endpoint for Tantivy returned HTTP 403 under the local network
rule. The same-input V1 run still requires the approved wheel and recorded
hash. Candidate runs and scoring can proceed independently.

## Frequency ranking with unchanged coverage admission

The optional `--weighted-coverage-frequency` arm isolates the bounded
repetition boost. It uses the same tokens, 25% admission threshold, scopes
and budgets as weighted coverage. It uses neither plural folding nor the
three-term admission exception from weighted frequency. The boost changes
only result order. An empty eligible result remains empty under the same
byte budget because a result is admitted only if its full text fits.

All three arms ran in three fresh processes per workload from the same
Rust 1.99.1 fixture binary. Repeat analysis checked ordered IDs and refusal
status. The frozen input digests are the ones recorded above.

| Workload and measure | Weighted coverage | Frequency with unchanged admission | Weighted frequency |
| --- | ---: | ---: | ---: |
| Golden methodology direct hit@5 | 13/15 | 15/15 | 13/15 |
| Golden methodology forbidden reciprocal rank at 5 | 0.833 | 0.444 | 0.361 |
| Golden ambiguous hit@5 | 10/47 | 10/47 | 18/47 |
| Golden symptom reciprocal rank at 5 | 0.488 | 0.536 | 0.532 |
| Golden negative abstention | 15/20 | 15/20 | 11/20 |
| Held-out document hit@5 | 2/2 | 1/2 | 2/2 |
| Held-out negative abstention | 4/4 | 4/4 | 4/4 |
| Expansion ambiguous hit@5 | 1/4 | 1/4 | 2/4 |
| Expansion symptom hit@5 | 1/4 | 1/4 | 1/4 |
| Expansion negative abstention | 3/3 | 3/3 | 3/3 |
| Golden query p95 median | 20.268 µs | 19.387 µs | 23.324 µs |
| Golden setup median | 134.12 ms | 127.86 ms | 126.49 ms |
| Golden peak RSS median | 13.97 MiB | 13.92 MiB | 13.54 MiB |

All arms refused the same nine overlength golden queries. The isolated
repetition boost preserved the coverage arm's abstention on every case.
Earlier direct methodology hits improved, while forbidden methodology
ranking and held-out document ranking regressed. Keep this as a benchmark
arm. The default, existing modes, and retrieval technology decision stay
unchanged. These are fixture measurements against the frozen corpus.

## Inflection comparison

The optional `--weighted-frequency-inflection` arm adds bounded ASCII
`-ing` and `-ed` suffix folding to both indexed text and queries. It applies
the weighted-frequency admission rule, ranking and workload caps. The
unmodified weighted-frequency arm provides the comparison.

Three fresh Rust 1.99.1 processes per arm reproduced the same ranked IDs and
refusals on each frozen workload. The golden, original held-out and expansion
workloads contain 265, 12 and 11 queries, respectively, each over the same
864 scoped records. The frozen input digests matched the previous runs.
Both arms refused the same nine golden queries over the byte limit.

| Workload and measure | Weighted frequency | Frequency with inflection |
| --- | ---: | ---: |
| Golden ambiguous hit@5 | 18/47 | 18/47 |
| Golden ambiguous recall@10 | 0.447 | 0.468 |
| Golden symptom hit@5 | 10/14 | 10/14 |
| Golden symptom recall@10 | 0.786 | 0.714 |
| Golden keyword hit@5 | 123/132 | 124/132 |
| Golden document hit@5 and recall@10 | 10/12 | 9/12 |
| Golden negative abstention | 11/20 | 11/20 |
| Original held-out ambiguous hit@5 and recall@10 | 1/3 | 1/3 |
| Original held-out symptom hit@5 and recall@10 | 1/3 | 1/3 |
| Original held-out document hit@5 and recall@10 | 2/2 | 2/2 |
| Original held-out document reciprocal rank at 5 | 0.417 | 0.292 |
| Original held-out negative abstention | 4/4 | 4/4 |
| Expansion ambiguous hit@5 and recall@10 | 2/4 | 2/4 |
| Expansion symptom hit@5 and recall@10 | 1/4 | 2/4 |
| Expansion negative abstention | 3/3 | 3/3 |
| Golden query p95, median | 37.961 µs | 23.794 µs |
| Original held-out query p95, median | 28.092 µs | 41.117 µs |
| Expansion query p95, median | 15.849 µs | 19.677 µs |
| Golden setup, median | 153.36 ms | 136.10 ms |
| Golden peak RSS, median | 13,908 KiB | 13,696 KiB |

The expansion gain is `expansion-symptom-2`, where the expected
`ERR-RETRY-002` moved from an empty result to rank one. The golden gain is
`v1:Q28`, while `v1:D10` became a miss. Original held-out rule quality is
unchanged and document ordering regressed. The measurements support keeping
this arm exploratory. A separately authored query set and the V1 comparison
are still required before making a retrieval decision.

## Inflection after an empty result

`--weighted-frequency-inflection-fallback` preserves the complete
weighted-frequency result when it returns any match. It consults the
inflection index only after an empty result, using the same scope, byte and
result limits. This recovers inflection-only matches without disturbing
documents already ranked by weighted frequency.

Three fresh processes per arm reproduced all ordered IDs and query-limit
refusals on each of the three frozen inputs above. Expansion symptom hit@5
improved from 1/4 to 2/4 because `expansion-symptom-2` returned the expected
`ERR-RETRY-002` at rank one. Golden `v1:Q71` returned one unrelated rule and
still missed its target. All other ordered results were identical to
weighted frequency. Golden documents retained 10/12 hit@5, golden symptom
recall@10 retained 0.786, and held-out document reciprocal rank at 5 retained
0.417. Negative abstention stayed at 11/20, 4/4 and 3/3 across the three
workloads. Both arms refused the same nine overlength golden queries.

| Median across three process runs | Golden reference / fallback | Held-out reference / fallback | Expansion reference / fallback |
| --- | ---: | ---: | ---: |
| Query p95 | 22.052 / 22.903 µs | 21.110 / 24.356 µs | 12.293 / 13.776 µs |
| Setup | 129.75 / 160.02 ms | 134.25 / 160.16 ms | 129.92 / 169.94 ms |
| Peak RSS | 13,960 / 17,584 KiB | 13,304 / 16,932 KiB | 13,348 / 16,900 KiB |

Replay with the same prepared input files and Rust 1.99.1 fixture. For each
workload, capture three runs with `--weighted-frequency` and three with
`--weighted-frequency-inflection-fallback`. Compare using
`score --reference` and the paired repeat flags described above. The second
postings index raises setup time and memory. Golden abstention and weak
held-out ambiguity and symptom quality continue to limit selection.

The pinned V1 KeywordIndex source verified against SHA-256
`30544cae7793a908412eb9315d24a04e42cc185a9e775f3a6d5fc4e2c2fd803b`.
The [V1 environment freeze](../../docs/audit/m0/live-host/2026-11-06-sandbox-readiness/evidence/writ-v1-freeze.txt)
records `tantivy==0.27.0`.

## Measured same-input V1 comparison

The authenticated Tantivy 0.27.0 wheel was installed offline in a dedicated
Linux x86_64 CPython 3.14 environment. Its SHA-256 was
`2d5d5ac2f16038b7ea4cfc10839d20dbec87b5a96076b0984b493e410c1a8415`.
Each arm ran three times in fresh processes over the same 864-record
projection. V2 used `--weighted-frequency-inflection-fallback`. Both arms
refused the same nine overlength golden queries and completed every held-out
case. The input digests match the existing golden, held-out and expansion
digests above.

| Measure | Golden V1 / V2 | Held-out V1 / V2 | Expansion V1 / V2 |
| --- | ---: | ---: | ---: |
| Negative abstention | 0/20 / 11/20 | 0/4 / 4/4 | 0/3 / 3/3 |
| Ambiguous hit@5 | 23/47 / 18/47 | 3/3 / 1/3 | 2/4 / 2/4 |
| Symptom hit@5 | 11/14 / 10/14 | 1/3 / 1/3 | 2/4 / 2/4 |
| Document hit@5 | 11/12 / 10/12 | 2/2 / 2/2 | No document queries |
| Keyword hit@5 | 123/132 / 123/132 | No keyword queries | No keyword queries |
| Median query p95 | 16.32 ms / 26.69 µs | 13.55 ms / 33.63 µs | 13.77 ms / 25.91 µs |
| Median setup | 327 / 738 ms | 244 / 1,094 ms | 270 / 1,014 ms |
| Median peak RSS | 76,664 / 17,520 KiB | 76,528 / 16,932 KiB | 79,144 / 17,004 KiB |

V1 ordered IDs varied on up to 14 golden queries and one held-out query
relative to the first run. V2 ordered IDs were identical across repeats.
The table's quality counts were stable across all three paired comparisons.
Score each pair with `score --reference` to retain V1's returned ordering.
The repeat flags require identical ordered results and reject these V1
replays on the first two workloads. Timings are sandbox observations under
concurrent development load. V2's stronger abstention and lower query cost
coincide with lower golden ambiguous and document hit@5 and lower original
held-out ambiguous hit@5. Retrieval selection still requires the broader
parity and scale evidence, including production V1 routing, vector ranking
and document ingestion.

### Rank changes on the same input

The paired score report includes `first_relevant_rank_changes` with the rank
and completion status from each arm. A null rank with completed status means
the expected target was absent from the returned results. This exposes rank
changes within the top five and distinguishes misses from query-limit refusals.

A fresh replay on each of the three frozen byte streams reused the authenticated
V1 environment and the existing V2 fallback fixture binary. Golden ambiguous
hit@5 reproduced at 23/47 for V1 and 18/47 for V2. Of eight V1 hits that
fell out of the first five, `v1:Q168` and `v1:Q176` still returned their
targets at ranks six and eight. The other six expected targets were absent
from the returned results. Three V1 misses were V2 hits.

The golden document results reproduced 11/12 and 10/12 hit@5. V1 ranked
`docs/adr/ADR-trust-records.md` first for `v1:D4` and V2 omitted it.
`v1:D3`, `v1:D5`, `v1:D10` and `v1:D11` moved down within the
first five, while `v1:D6` and `v1:D8` moved up. Both original held-out
document queries remained hits, with one target moving from rank two to
three. The original held-out ambiguity gap reproduced at 3/3 versus 1/3.
V2 omitted both lost targets. The expansion ambiguity results stayed at 2/4
for both arms.

A V2-only ablation retained every query and corpus entry while raising
`max_matches` from 10 to 864 and `context_bytes` from 65,536 to 4,194,304,
one at a time and together. Raising the result count alone recovered
`v1:Q66` and `v1:Q190` at rank 13. Raising the context budget alone
returned the target for `v1:D4` at rank seven, still below hit@5. The other
four omitted golden ambiguous targets and both held-out targets remained
absent with both caps raised. The existing `--weighted-no-cutoff` arm
returned all six under the relaxed budgets. It also changes ranking and
normalization, so its results do not isolate the cutoff by itself. Use
`--weighted-frequency-inflection-fallback` on the modified inputs for the
three budget ablations. The normal same-input comparison retains the
original caps.

## Fallback index construction replay

The fallback arm now builds its verb-folded postings from the existing
plural-normalized postings. It combines overlapping document counts and
applies the existing count cap. The regression test compares the resulting
index with an independent direct-tokenization build.

Rebuild the fixture with pinned Rust 1.99.1 as above. Build the previous
version at `dc43a34` with the same compiler and kernel library. Run both
binaries with `--weighted-frequency-inflection-fallback` against each of
the three prepared frozen inputs. Alternate the binaries three times per
input and pass the prior arm as `score --reference`. Use the repeat flags
for both arms to check per-arm determinism. The paired replay preserved
ordered IDs and completion status for all 288 cases, including the nine
query-limit refusals. All inputs retained their recorded digests.

| Median of three before / after samples | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Setup | 143.31 / 126.77 ms | 141.89 / 124.46 ms | 155.86 / 127.81 ms |
| Query p95 | 22.853 / 20.369 µs | 22.362 / 21.159 µs | 13.205 / 14.447 µs |
| Peak RSS | 17,636 / 17,372 KiB | 16,920 / 16,832 KiB | 16,896 / 16,920 KiB |

A separate same-input replay alternated the authenticated Tantivy 0.27.0
V1 keyword arm and the updated candidate three times per workload. The
quality counts in the earlier comparison table reproduced. V1 led golden
ambiguity (23/47 to 18/47), symptom (11/14 to 10/14), and document hit@5
(11/12 to 10/12). V2 abstained on 11/20 negative golden queries, compared
with 0/20 for V1.

| Median of three V1 / V2 samples | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Setup | 64.09 / 128.67 ms | 46.15 / 131.06 ms | 51.78 / 160.15 ms |
| Query p95 | 960.131 / 20.639 µs | 1,245.957 / 21.521 µs | 1,332.740 / 12.864 µs |
| Peak RSS | 80,656 / 17,516 KiB | 79,956 / 16,860 KiB | 80,060 / 16,876 KiB |

These measurements cover the common text projection in the sandbox during
concurrent development. The V1 arm uses the pinned keyword module. The
production V1 pipeline, representative scales and independently authored
quality judgments remain necessary for a retrieval technology decision.

The next replay compared `4f6a765` with a fallback that shares unaffected
primary postings. It stores replacements only for terms whose document
lists change and empty replacements for terms removed by folding. The
independent direct-index comparison covers terms that fold into a token
whose own postings must move to a different stem.

Three alternating runs per arm under Rust 1.99.1 preserved ordered result
IDs and completion status across all 288 exact-input cases. The scorer
verified both repeats per arm against the corresponding first run.

| Median of three before / after samples | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Setup | 128.53 / 120.07 ms | 127.91 / 122.38 ms | 127.27 / 119.33 ms |
| Query p95 | 21.991 / 20.679 µs | 40.546 / 23.534 µs | 11.912 / 13.175 µs |
| Peak RSS | 17,556 / 14,952 KiB | 16,876 / 14,376 KiB | 16,852 / 14,360 KiB |

The measurement compares two V2 implementations on frozen offline
inputs. The expanded held-out workload had a higher median query p95
with shared postings.

## Ordered-pair comparison

Run the lexical adapter with `--weighted-frequency-ordered-pairs` and
compare it with `--weighted-frequency-inflection-fallback` on the same
prepared inputs. Each distinct adjacent pair of normalized query terms
present in an admitted primary result adds a fixed score increment.
The pair order is significant. The base coverage, inflection fallback,
and query and output budgets stay in force.

The scorer verified three runs per arm against each of the frozen
golden, held-out and expansion workloads. The 288 queries used the same
input digests as the prior comparison. Golden ambiguous hit@5 rose from
18/47 to 20/47 and methodology direct rose from 13/15 to 14/15. All other
hit@5 and abstention counts stayed the same, including golden document
hit@5 of 10/12, symptom hit@5 of 10/14 and abstention of 11/20. Original
held-out ambiguous hit@5 remained 1/3. The same-input V1 keyword figures
above still lead those ambiguity, symptom and document groups.

On the golden workload, the median query p95 moved from 27.8 to 42.0 µs
and peak RSS moved from 15,008 to 43,048 KiB. The additional index trades
memory and setup time for better ranking on some golden queries. It
remains an opt-in benchmark arm while representative scale, independently
authored judgments and the full V1 pipeline comparison are open.

The compact ordered-pair index stores each term once in its vocabulary
and uses integer IDs for pair keys. Query terms outside that vocabulary
still break adjacency. Three alternating runs per implementation on the
frozen inputs returned identical ordered IDs and statuses across all 288
cases. Measurements use pinned Rust 1.99.1 in the sandbox with other tests
running concurrently.

| Median before / after | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Peak RSS (KiB) | 42,952 / 29,992 | 42,316 / 29,400 | 42,400 / 29,428 |
| Query p95 (µs) | 36.36 / 40.38 | 47.40 / 42.32 | 33.86 / 31.98 |
| Setup (ms) | 357.62 / 413.39 | 356.00 / 322.87 | 540.10 / 447.79 |

The compact representation preserves the ranking gaps recorded above.
The latency and setup results are exploratory measurements under concurrent load.

A separate review found that compaction could give an ordered-pair boost
to a verb-folded fallback result. The corrected ranker limits the boost
to the primary ordered-pair mode. A focused regression checks the
fallback order, and the corrected candidate reproduced the original
ordered IDs and statuses for all 288 frozen cases.

The fresh same-input V1 keyword replay confirmed these golden hit@5 counts,
V2 followed by V1: ambiguous 20/47 and 23/47, symptom 10/14 and 11/14,
documents 10/12 and 11/12. Negative abstention was 11/20 and 0/20.
Original held-out ambiguous hit@5 was 1/3 and 3/3. Expanded held-out
ambiguous and symptom hit@5 tied at 2/4, with lower V2 recall@10.

## Markdown document title comparison

Use `--weighted-frequency-document-title` to replay a title-weighting
experiment against `--weighted-frequency-ordered-pairs`. In the document
scope, up to 40 lines after the source identifier are scanned for the first
level-one ATX heading. An exact normalized query term in the heading earns
one base term-weight increment. Coverage admission and the context-byte
budget still apply, including when reranking changes which document fits.
The comparison uses the same frozen inputs and no extra dependencies.

Three fresh runs per arm and workload reproduced the ordered results and
statuses within each arm. Document hit@5 stayed at 10/12 in the golden set.
Three expected documents moved to rank one, improving golden document
reciprocal rank at 5 from 0.694 to 0.833. Original held-out document hit@5
fell from 2/2 to 1/2 when a previously rank-three target dropped out.
All non-document ordered results and refusal statuses across the 288
queries matched. The held-out regression prevents adopting the title
bonus. Ambiguity and symptom gaps against V1 still require broader
evaluation.

| Median of three ordered-pair / title samples | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Query p95 (µs) | 43.04 / 37.07 | 4082.09 / 43.73 | 38.56 / 26.75 |
| Setup (ms) | 506.52 / 471.11 | 601.81 / 599.63 | 626.98 / 625.93 |
| Peak RSS (KiB) | 30,088 / 30,064 | 29,400 / 29,484 | 29,452 / 29,464 |

Workloads ran concurrently under Rust 1.99.1. Two held-out ordered-pair
runs had millisecond-scale p95 timing spikes. The table records sandbox
observations and gives no basis for a production latency claim.

## Title ranking after candidate selection

Use `--weighted-frequency-admitted-document-title` to apply the same title
score after the ordered-pair ranker selects candidates within the count and
byte budgets. The full-score title experiment changed which documents could
fit, including the previously retrieved live-reload ADR. This arm changes
only the order of the selected documents. All non-document queries continue
to use the ordered-pair arm, and the inflection fallback keeps its existing
behavior.

Three alternating runs per arm reproduced each arm's ordered IDs and
completion statuses on the same 288 frozen queries. The selected IDs and
completion statuses were identical across arms. Five golden document
result orders changed. Three expected documents moved to rank one, lifting
golden document reciprocal rank at 5 from 0.694 to 0.833 and nDCG@10 from
0.730 to 0.833. Golden document hit@5 stayed 10/12. Both original held-out
document orders were identical to the ordered-pair arm, retaining the 2/2
hit@5. These results leave the ambiguity and symptom gaps and the full
V1 pipeline and independent judgment requirements open.

| Median ordered-pair / title after selection | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Query p95 (µs) | 36.73 / 50.58 | 66.24 / 53.75 | 19.63 / 28.08 |
| Setup (ms) | 266.95 / 192.58 | 181.42 / 196.74 | 179.18 / 179.62 |
| Peak RSS (KiB) | 30,076 / 30,084 | 29,388 / 29,548 | 29,488 / 29,496 |

These are Rust 1.99.1 sandbox observations under concurrent development.
The arm remains opt-in pending representative retrieval measurements.

## Active generation lexical index

Run the same adapter with `--indexed-lexical` and compare it with the default
lexical scan. The indexed arm activates each project's manifest and builds
its reusable verified index during setup. It keeps the same lexical score,
byte and count budgets and digest tie-break. The index is a standard-library
term dictionary with 32-bit posting IDs, to avoid a new runtime dependency
and avoid rescanning and tokenizing evidence on every query.

Three alternating fresh processes per arm returned identical ordered IDs
and completion statuses on all 288 frozen cases across the golden, original
held-out and expansion workloads. Medians below use the harness percentile
calculation. Runs used Rust 1.99.1, a cached kernel library and shared sandbox
resources. Setup includes manifest activation and verification in the indexed arm.

| Median scan / index | Golden | Held-out | Expansion |
| --- | ---: | ---: | ---: |
| Query p95 (µs) | 57,788 / 56.3 | 85,042 / 59.0 | 13,174 / 63.5 |
| Setup (ms) | 89.00 / 374.40 | 43.63 / 227.52 | 46.95 / 230.67 |
| Peak RSS (KiB) | 11,004 / 13,156 | 10,132 / 12,532 | 9,700 / 12,412 |

These measurements establish a faster implementation of the baseline
lexical algorithm on the measured inputs. Its quality remains at baseline,
including 0/20 golden negative abstentions and 8/12 document hit@5. The
experimental rankers remain isolated. Production-scale sizing, the full
V1 pipeline comparison and independently authored relevance judgments
remain open.

## Durable catalog scale and dense queries

The checkpoint reader can require both a retained revision and its digest
before constructing the scoped advisory index. An open snapshot pins the
generation across later writer commits. A new reader requesting the older
checkpoint receives a stale-revision result. The index uses a contiguous
counter array when posting visits meet or exceed the document count and
uses sparse counters otherwise. Both paths use the same lexical score,
digest tie-break and result budget. The exact ordered results and refusal
statuses were reproduced on all 288 frozen queries.

A local scale run used one scoped generation of distinct synthetic
documents of approximately 1 KiB each. Every query included a common term
and one of 100 cluster terms, with ten results and a 64 KiB context cap.
The query samples below are medians of three alternating fresh processes
per implementation. Each process reopened the same on-disk checkpoint,
constructed the index and issued 1,000 queries. Rust 1.99.1 used
optimizations, and other development workloads shared the sandbox.

| Documents | Checkpoint bytes | Query p95 before / after | Queries/s before / after | Peak RSS before / after (KiB) |
| --- | ---: | ---: | ---: | ---: |
| 500 | 590,468 | 47.3 / 20.8 µs | 12,040 / 30,266 | 3,928 / 3,892 |
| 5,000 | 5,912,518 | 691 / 354 µs | 1,771 / 3,452 | 19,832 / 19,860 |
| 25,000 | 29,600,518 | 5.83 / 3.23 ms | 250 / 408 | 81,408 / 81,364 |

The 25,000-document batch took 4.13 seconds to ingest and activate in one
checkpoint. In the updated arm its median verified reopen and index setup
times were 1.48 seconds and 1.23 seconds. The scale workload measures the
durable catalog and baseline lexical index under deliberately dense
matching. Independently judged relevance, the full V1 pipeline comparison
and production data and service integration remain open.

A fresh optimized Rust ordered-pair run against the retained same-input
V1 keyword results reproduced the golden hit@5 gaps. V2 and V1 scored
20/47 and 23/47 for ambiguity, 10/14 and 11/14 for symptoms, and 10/12
and 11/12 for documents. V2 abstained on 11/20 negatives and the V1
keyword arm abstained on 0/20. The dense counter change preserves the
active lexical algorithm and leaves the quality decision open.

The index now assigns document IDs in digest order and uses a heap to
emit the highest scores first. It stops when the requested result count
is met while still skipping candidates that exceed the remaining context.
Against `77c2e9b`, the exact ordered IDs and statuses again matched on all
288 frozen queries. Three pinned optimized runs per arm on the same
25,000-record checkpoint measured median query p95 of 5.07 ms before and
0.236 ms after, median throughput of 339 and 6,121 queries/s, and median
peak RSS of 81,440 and 81,444 KiB. The individual after p95 values ranged
from 0.235 to 1.209 ms while database tests shared the sandbox.

## Length-normalized BM25 trial

Run the offline adapter with `--bm25` on the same prepared inputs as
`--weighted-frequency-admitted-document-title`. The candidate computes
BM25 separately in each project, using full post-stopword term counts,
positive Robertson IDF, fixed k1 of 1.2 and b of 0.75. It uses the frequency
arm's plural normalization, query coverage admission, digest tie-break and
byte and count limits. The trial used the same parameters across all cohorts.

| Frozen golden measure | Admitted-title arm | BM25 |
| --- | ---: | ---: |
| Ambiguous rule hit@5 | 20/47 | 22/47 |
| Symptom rule hit@5 | 10/14 | 10/14 |
| Keyword rule hit@5 | 123/132 | 125/132 |
| Document hit@5 | 10/12 | 11/12 |
| Negative abstention | 11/20 | 11/20 |

Ambiguous-rule nDCG@10 improved from 0.382 to 0.418 on the golden cohort.
Symptom nDCG@10 fell from 0.601 to 0.523. On the original held-out cohort,
both arms hit 1/3 ambiguous cases, 1/3 symptoms and 2/2 documents, and
abstained on 4/4 negatives. Expansion symptom hit@5 fell from 2/4 to 1/4.
Expansion ambiguous hit@5 stayed at 2/4 while nDCG@10 fell from 0.500 to
0.358. Both arms abstained on all three expansion negatives.

The BM25 run matched the admitted-title arm's statuses on all 288 cases
and its ordered results on 77. Fresh optimized Rust 1.99.1 runs also
reproduced all 288 historical ordered results and statuses for each of the
historical lexical index and admitted-title arm. The standalone `--bm25` arm uses
its original admission rule. The production index uses the complete-query confidence
threshold described above. Representative independent judgments remain outstanding.

## Native V1 replay

`v1_native.run` accepts a caller-owned read-only connection to a disposable
frozen V1 graph, the authenticated original runtime inputs, and the exact
workload consumed by the evaluator. It invokes V1's five-stage rule pipeline
with the daemon's abstention threshold, methodology trigger index, and
document pipeline with native chunk placement. Each query starts with an
empty exclusion history. It maps placed chunks back to source document IDs
in order and applies the shared result count and projected-byte budget.
For this Markdown corpus, V1's document ID and source path must agree.
V1 fits each full fenced chunk before returning its placed ID. The adapter
consumes those IDs directly, so repeated heading text cannot change the
document attribution.
A native ID outside its lane prevents scoring. This measures the native
retrieval channels. Session orchestration and hook delivery are separate.

The historical Debian bookworm x86-64 CPython 3.11 runtime and its original
MiniLM export were built into image
`sha256:c7ab87d34c916d56441f7fc1b4bf2c8d034ea5ad1d4b40c36dabff8892d9ae43`.
The native encoder uses the ONNX CPU provider and pads and truncates to
128 tokens. The export script named `sentence-transformers/all-MiniLM-L6-v2`
without an upstream revision. The original image identity and authenticated
SHA-256 digests of `/home/tester/.cache/writ/models/onnx/model.onnx` and
`tokenizer.json` identify the exact pair. Obtain the interpreter identity
and runtime closure through the same approved transfer. The adapter checks
every pinned distribution in the retained freeze and the installed V1 Python
source blobs against commit `ebdafe5450b201339f81e717ed104e6bcfd3fe3e`.
[Historical runtime and build evidence](../../docs/audit/m0/live-host/2026-11-06-sandbox-readiness/README.md)

For a replay, prepare an isolated, immutable native graph from the frozen
corpus and the V1 document ingestion of its Markdown files. Retain the graph
import provenance and V1 fingerprint before the trial. Use fresh V1 cache
directories to prevent reuse of vectors from another encoder. The authenticated
JSON replay binding contains these fields:

* `source` and `image` are the full commit and image digest above.
* `python` is the exact original interpreter's `sys.version`. `files` maps
  `model.onnx` and `tokenizer.json` to their independently retained
  `sha256:<hex>` digests.
* `graph` is V1's `pipeline_fingerprint(inputs)` with the `triggers`
  fingerprint used in its generation builder. `document_project` identifies
  the native document ingestion project. `authority_preference_threshold`
  is the native configuration value.

The frozen queries supply query text alone. The methodology arm chooses V1's
`work` workflow mode uniformly, with no action, prior displayed IDs or
prior token consumption. Its engine name identifies this scenario. Other
workflow modes or prior session state can yield different native results.
The primary and expansion held-out cohorts have no methodology cases.

In the bound runtime, include this harness and the V2 `m0` directory on
`sys.path`. With the prepared V1 connection open on the current event loop:

```python
from evaluate import read_golden
from v1_native import run

golden = read_golden(golden_path.read_bytes())
result = await run(input_path.read_bytes(), golden, repo=repo, db=connection,
                   model_dir=model_dir, binding_raw=binding_path.read_bytes(),
                   binding_digest=reviewed_binding_digest)
```

For held-out runs, first apply the evaluator's `read_held_out` to the golden
record and pinned held-out bytes. Serialize the returned dictionary to JSON
and pass it to `evaluate.py score --reference`. No native retrieval result
has been recorded from this adapter. End-to-end runtime compatibility and
scoring require the original model pair, runtime closure and native graph.

The December 7 authenticated dependency handoff contains no V1 model,
tokenizer, runtime export or OCI layers. The recorded build used an
unversioned model revision, an ephemeral exporter environment with unpinned
PyTorch and Transformers and a range for Optimum. The build deleted the
exporter and upstream model cache. Its log records output filenames and
sizes. The retained V1 application freeze describes the serving environment
and does not identify the exporter wheels. These records cannot authenticate
an exact reconstruction from current upstream files. A matching original
image or independently bound export remains necessary for the replay.
Without recovery, equal-corpus native V1 quality parity remains unmeasured.
Accepting different baseline evidence would require a formal owner amendment
to the M7 parity gate. [Recorded build](../../docs/audit/m0/live-host/2026-11-06-sandbox-readiness/evidence/build2.log)
· [M7 gate](../../docs/implementation/Writ-V2-sequencing-amendment.md)
