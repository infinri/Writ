# Writ V2 Core · experimental

Writ Core runs signed, declarative packages within a tenant and project. A package defines the task, workflow and artifact schema. Core verifies publication and selection, authorizes retrieval and records the result.

## Develop a custom package

Start with the [Linux x86-64 source quickstart](m11/README.md#linux-development-installation). It builds the native service and management client into a user-owned prefix. Add `--workshop` to install the example CLI and disposable signing tools.

1. Copy the museum catalog example to your own directory. Edit the task type and workflow ID in `manifest.json` and the corresponding artifact constraints in `artifact.schema.json`. [Example package](m11/examples/catalog)
2. Use the workshop’s `register` command with a fresh state directory. It publishes the schema, signs the package, installs its immutable version and enables it. The workshop supplies a test namespace, scoped identities and a fixed clock. [Authoring guide](m11/README.md#author-and-register)
3. Run the workflow against a document you select. Read the receipt with `result` using the same package version and run ID. Matching evidence appears as digests. Retrying the same request returns the committed receipt. [Run and readback commands](m11/README.md#linux-development-installation)

## Experimental limits

The execution profile supports an ordered `knowledge.search` and `record` workflow with one schema-checked JSON artifact. The workshop reader accepts one UTF-8 document up to 16 KiB. The registry holds up to 8,192 committed receipts. Executable plugins, model loops and distributed scheduling are deferred. Effectful tools and human-gated workflows are outside this execution profile.

A deployment must provision its own publisher trust, scoped credentials, knowledge policy and approval channel. Production qualification and stable release acceptance remain open. [Governed owner integration](m11/README.md#governed-owner-integration) · [Release criteria](docs/implementation/V2-PUBLIC-DEVELOPMENT.md) · [Architecture](V2-ARCHITECTURE.md) · [Security](SECURITY.md)

## Writ V1

The Claude Code integration uses the Python distribution `claude-writ`. The V1.12.0 tag contains its installation instructions and plugin sources. The preservation base for `release/1.x` is `82824dfc`. Software Engineer Package migration is a separate project. [V1 development and installation guide](v1/README.md) · [PyPI project](https://pypi.org/project/claude-writ/) · [V1.12.0 documentation](https://github.com/infinri/Writ/tree/v1.12.0) · [V1 demo](https://infinri.github.io/Writ/docs/demo.html)
