# M6 rule registry compiler fixture

The `writ-rule-registry-fixture/1` Rust interface validates the typed PolicyManifest 2.0 fields used to bind a rule to a local evaluator, an implementation digest, an enforcement point, and the fixture IDs exercised at that point. The evaluator registration must cover every action in the manifest. The whole compilation fails if a binding is missing, an import lacks review, an advisory rule appears in the enforcement registry, or equal-priority rules overlap on exact tenant, class, and action. Output and diagnostics have deterministic order.

The evaluator registrations and import review IDs are fixture inputs. Authorization, signatures, semantic conflict analysis of evaluator results, history, live enforcement, and signed acceptance-policy publication remain outside the fixture.

See the [M6 policy lifecycle](../../docs/implementation/MASTER-IMPLEMENTATION-PLAN.md) and [PolicyManifest schema](../../docs/contracts/policy-manifest.schema.json).

Use the pinned Rust toolchain and an existing locked build of `writ-kernel`.

```sh
rustc --edition=2021 -D warnings --test m6/rule-registry/lib.rs \
  -L "dependency=$WRIT_TARGET/debug/deps" \
  --extern "writ_kernel=$WRIT_TARGET/debug/libwrit_kernel.rlib" \
  -o "$WRIT_TEST_DIR/rule-registry-tests"
"$WRIT_TEST_DIR/rule-registry-tests"
```
