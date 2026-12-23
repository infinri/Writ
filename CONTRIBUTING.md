# Contributing to Writ

Develop experimental V2 Core on topic branches based on `main`. Use `release/1.x` for V1 maintenance. Core and domain packages have separate publishers and acceptance criteria. [Component map](docs/architecture/repository-layout.md) · [Governance](GOVERNANCE.md) · [Release criteria](docs/implementation/V2-PUBLIC-DEVELOPMENT.md)

## Change the component that owns the behavior

Identify the contract, owner and invariant before changing behavior. Keep authorization at the boundary that performs the effect. Authenticate the caller independently of request text, retain a hard denial across retries and refuse privileged work when required policy or authority is unavailable. Treat model output, package declarations and retrieved content as untrusted. [Security invariants](docs/security/invariants.md) · [Architecture](docs/architecture/architecture.md)

Version breaking contract changes and provide migration fixtures and a rollback path. Keep published schema bytes, identifiers and version-specific fixtures available to existing consumers. For domain or provider changes, exercise the relevant capability, scope and refusal cases. New stores, queues, services and policy languages need a measured requirement and an ADR. Feature flags need an owner, default, expiry and removal plan. [Contracts](docs/contracts/README.md) · [Decisions](docs/decisions/)

## Run the checks for your change

From the repository root, use a Python environment with the dependencies in `requirements-v2-docs.txt`. For documentation and contract changes, run:

```sh
python3 -B scripts/check-v2-docs.py
python3 -B -m unittest discover -s docs/contracts/management
python3 -B -m unittest discover -s docs/contracts/proposed
python3 -B -m unittest discover -s m6/publication/contracts
```

The checker validates repository links and contract fixtures. Run changed command examples in a disposable environment. For runtime changes, use the owning component’s tests and the pinned toolchain. Include a negative case for an enforcement change and measurements for a changed hot path. Run V1 graph-backed checks only against disposable data. `make docs` and `make docs-check` validate V2. In a checkout with full history, `make v1-docs-check` compares the candidate plugin and corpus against the [pinned V1 references](scripts/v1-docs-revision). Regenerate V1 pages on `release/1.x`. [Source installation](docs/getting-started/install.md) · [CI commands](.github/workflows/v2-docs.yml) · [Make targets](Makefile)

## Prepare a change for review

Identify the affected profile, milestone or invariant, implementation entry point and compatibility impact. Report the commands run, observed results, failures and remaining qualification. For milestone work, retain the decision, evidence and handoff at their existing paths. Update the reader-facing Markdown and contract references affected by the change. Preserve historical source pins and migration inputs when reorganizing prose. Build the combined site to verify navigation across editions. [Local Pages build](scripts/pages/README.md) · [Evidence](docs/implementation/TEST-EVIDENCE.md) · [Migration guide](docs/migration/v1-to-v2.md)
