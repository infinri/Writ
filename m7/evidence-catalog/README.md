# M7 evidence catalog and retrieval fixture

The `writ-evidence-catalog-fixture/1` Rust interface computes a digest over the original bytes with the kernel's SHA-256 implementation. Evidence addressing and provenance remain scoped to the exact tenant and project using the shared Writ identifier grammar. A lookup of several canonical `sha256:<hex>` digests returns a complete verified set or an error. Recording the same payload preserves distinct source observations without duplicating the payload.

Advisory text retrieval ranks UTF-8 evidence by the number of distinct case-insensitive lexical matches. Digest order breaks ties. It abstains when no result fits the supplied count and payload-byte budgets. The scope comes from the test caller. Retrieval outputs carry no authorization or verification status. Durable storage, caller authentication, Evidence 2.0 serialization, freshness decisions, and ranker acceptance remain separate integration work.

See [M7 and CO-M7-01](../../docs/implementation/TASKS.md).

Use the pinned Rust toolchain and an existing locked build of `writ-kernel`.

```sh
rustc --edition=2021 -D warnings --test m7/evidence-catalog/lib.rs \
  -L "dependency=$WRIT_TARGET/debug/deps" \
  --extern "writ_kernel=$WRIT_TARGET/debug/libwrit_kernel.rlib" \
  -o "$WRIT_TEST_DIR/evidence-catalog-tests"
"$WRIT_TEST_DIR/evidence-catalog-tests"
```
