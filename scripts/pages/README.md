# Build the Writ documentation site

From the V2 repository root, use Python 3.12 or newer, Git, npm and a separate checkout of the V1 maintenance branch. The build reads tracked files. Stage new source files before previewing them. The V2 checkout needs commit `9ddfad14` for the old site’s raw download URLs.

```sh
preview=$(mktemp -d)
git clone --depth 1 --branch release/1.x https://github.com/infinri/Writ.git "$preview/v1"
python3 -m venv "$preview/python"
"$preview/python/bin/python" -m pip install -r scripts/pages/requirements.txt
mkdir "$preview/mermaid"
npm pack mermaid@11.15.0 --ignore-scripts --pack-destination "$preview"
tar -xzf "$preview/mermaid-11.15.0.tgz" -C "$preview/mermaid"
"$preview/python/bin/python" scripts/pages/build.py --v1 "$preview/v1" --output "$preview/Writ" --mermaid-dir "$preview/mermaid/package"
"$preview/python/bin/python" scripts/pages/test_site.py "$preview/Writ"
python3 -m http.server --bind 127.0.0.1 --directory "$preview" 8000
```

Open `http://127.0.0.1:8000/Writ/`. Use an empty output directory for each build.

The V2 home renders `docs/README.md`. The page inventory in `build.py` selects the other Markdown guides. Links to code and evidence outside that inventory point to the source revision. The V1 guide and architecture come from `release/1.x:v1/`; its demo and media come from the same revision’s `docs/`. The archive keeps its original third-party resources, including the diagram and graph scripts.

V2 Mermaid diagrams render with a pinned, locally hosted bundle in strict mode. The source remains readable if JavaScript is unavailable. Browser checks exercise rendering without external network access.

The build checks navigation, local links, heading anchors, CSS and media paths. The HTTP test serves every generated file under the project prefix and checks historical redirects, including architecture links ending in `#main`. External sites and CDN availability are outside these local checks. Pull requests build and validate the site without deploying. Pushes to `main` automatically deploy only after the build and HTTP smoke tests succeed. A manual run on `main` can also deploy when the publish option is selected; otherwise it only builds. The repository Pages source must be GitHub Actions, and the `github-pages` environment must permit deployment from `main`.
