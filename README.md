# Writ V2 Core · experimental

Writ Core lets a package author declare a task, register its signed workflow in a tenant and project, retrieve knowledge, and inspect a durable result. Core owns authorization, package selection, retrieval boundaries and receipts. Packages own their domain vocabulary, workflows, artifacts and evaluation criteria.

[Install Core and run a custom package](m11/README.md) · [Branch and release plan](docs/implementation/V2-PUBLIC-DEVELOPMENT.md) · [Architecture](V2-ARCHITECTURE.md) · [Security](SECURITY.md)

The Linux source quickstart runs a museum catalog lookup from an empty development directory. It uses an operator-selected document and the opt-in disposable publisher and viewer identities. The native service and management client install separately from those workshop utilities. A governed deployment supplies its own authorities.

The Software Engineer Package has its own review queue and release decisions. Core installation requires no Claude Code plugin, Software Engineer Package, model account or V1 corpus. [Package inventory](docs/packs/software-engineering/owner-rule-review.md)

V1 users can continue using the tagged plugin release. The proposed V1 maintenance line is `release/1.x`. V2 stable acceptance and production qualification are open. [V1.12.0 documentation](https://github.com/infinri/Writ/tree/v1.12.0)
