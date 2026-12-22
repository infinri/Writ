# Writ V2 Core

Writ Core runs signed, declarative packages within a tenant and project. The experimental runner can search an authorized source and record a schema-checked JSON artifact. The submitting caller can retrieve the receipt using the package ID, version and run ID.

## Get started

1. Build the service and management client in a user-owned directory on Linux x86-64. Choose the workshop option to install the example package and its disposable signing tools. [Install Core from source](docs/getting-started/install.md)
2. Customize the museum catalog example, register your package, search a document and verify the digest in the receipt. [Author and run a package](m11/README.md)

The workshop supplies test identities and a fixed clock. A governed deployment supplies its own trust, scoped credentials, approval channel and knowledge reader. Production host qualification and stable release acceptance remain open. [Documentation](docs/README.md) · [Architecture](V2-ARCHITECTURE.md) · [Security](SECURITY.md) · [Release criteria](docs/implementation/V2-PUBLIC-DEVELOPMENT.md)

## Writ V1

The released Claude Code integration uses the Python distribution `claude-writ`. Its installation instructions and plugin documentation are maintained on `release/1.x`. [V1 guide](https://github.com/infinri/Writ/blob/release/1.x/v1/README.md)
