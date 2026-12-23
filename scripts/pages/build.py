"""Render Writ Pages from the V2 checkout and a separate release/1.x checkout."""
import argparse
from functools import cache, partial
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
import posixpath
import re
import shutil
import subprocess
import tarfile
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import markdown

REPO = "https://github.com/infinri/Writ"
LAST_COPY_ONLY_SITE = "9ddfad1404c7169821c5fede9af2ff9606a99979"
ARCHIVE = {
    "index": "architecture", "models": "model-agnostic-runtime",
    "capability-packs": "capability-packs", "tasks-and-evaluation": "agent-orchestration",
    "execution": "execution-and-state", "policy": "authorization-and-approvals",
    "knowledge-graph": "retrieval-and-memory", "retrieval-pipeline": "retrieval-and-memory",
    "data-model": "data-model", "injection-channels": "host-adapters",
    "corpus-roundtrip": "../migration/v1-to-v2", "roadmap": "../implementation/MASTER-IMPLEMENTATION-PLAN",
    "security": "../security/threat-model", "extensions": "extensibility",
}
V2_PAGES = [
    "docs/README.md", "README.md", "V2-ARCHITECTURE.md", "SECURITY.md", "CONTRIBUTING.md",
    "GOVERNANCE.md", "CHANGELOG.md", "m11/README.md", "docs/contracts/README.md",
    "scripts/pages/README.md", "docs/packs/README.md", "docs/implementation/V2-PUBLIC-DEVELOPMENT.md",
    "docs/implementation/MASTER-IMPLEMENTATION-PLAN.md",
]
V2_SECTIONS = ("getting-started", "architecture", "operations", "interfaces", "security", "migration")


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args])


def relative(page, target):
    return posixpath.relpath(target, posixpath.dirname(page) or ".")


class HTML(HTMLParser):
    """Rewrite actual URL attributes, preserving verbatim code, scripts and entities."""
    def __init__(self, resolve=lambda url: url):
        super().__init__(convert_charrefs=False)
        self.resolve = resolve
        self.output = []
        self.ids = set()
        self.urls = []
        self.redirect_target = None

    def start(self, tag, attrs, end):
        fields = []
        for key, value in attrs:
            if value is None:
                fields.append(key)
                continue
            if tag == "meta" and key == "content" and dict(attrs).get("http-equiv", "").lower() == "refresh":
                delay, separator, url = value.partition(";url=")
                if not separator or delay != "0":
                    raise ValueError(f"invalid redirect {value}")
                self.redirect_target = url
                self.urls.append(url)
            if key in ("href", "src", "poster"):
                value = self.resolve(value)
                self.urls.append(value)
            if key == "id" or (tag == "a" and key == "name"):
                if value in self.ids:
                    raise ValueError(f"duplicate anchor {value!r}")
                self.ids.add(value)
            fields.append(f'{key}="{escape(value, quote=True)}"')
        self.output.append("<" + " ".join([tag, *fields]) + end)

    def handle_starttag(self, tag, attrs): self.start(tag, attrs, ">")
    def handle_startendtag(self, tag, attrs): self.start(tag, attrs, "/>")
    def handle_endtag(self, tag): self.output.append(f"</{tag}>")
    def handle_data(self, data): self.output.append(data)
    def handle_entityref(self, name): self.output.append(f"&{name};")
    def handle_charref(self, name): self.output.append(f"&#{name};")
    def handle_comment(self, data): self.output.append(f"<!--{data}-->")
    def handle_decl(self, decl): self.output.append(f"<!{decl}>")


def render(text):
    # Match repository heading links, including GitHub's suffix for repeated headings.
    used = set()

    def slug(value, _separator):
        base = re.sub(r"[^\w -]", "", value.lower()).replace(" ", "-")
        anchor = base
        suffix = 0
        while anchor in used:
            suffix += 1
            anchor = f"{base}-{suffix}"
        used.add(anchor)
        return anchor

    return markdown.markdown(text, extensions=["markdown.extensions." + name for name in ("fenced_code", "tables", "toc", "sane_lists")],
                             extension_configs={"markdown.extensions.toc": {"slugify": slug}})


class Edition:
    def __init__(self, root, legacy):
        self.root = root
        self.legacy = legacy
        self.sha = git(root, "rev-parse", "HEAD").decode().strip()
        self.files = set(git(root, "ls-files", "-z").decode().split("\0")[:-1])
        if legacy:
            self.routes = {p: str(Path(p).with_suffix(".html")) for p in self.files
                           if p.startswith("v1/") and p.endswith(".md")}
            self.routes["v1/README.md"] = "v1/index.html"
            self.routes["docs/demo.html"] = "v1/docs/demo.html"
            for p in self.files:
                if p.startswith("v1/docs/") and not p.endswith(".md"):
                    self.routes[p] = p
                if p.startswith("docs/assets/"):
                    self.routes[p] = "v1/" + p
        else:
            pages = V2_PAGES + sorted(p for p in self.files if p.endswith(".md")
                                      and any(p.startswith(f"docs/{s}/") for s in V2_SECTIONS))
            self.routes = {p: "v2/" + str(Path(p).with_suffix(".html")) for p in pages}
            self.routes["docs/README.md"] = "index.html"
            for p in self.files:
                if p.startswith("docs/branding/") and not p.endswith(".md"):
                    self.routes[p] = "assets/brand/" + p.removeprefix("docs/branding/")

    def url(self, source, page, raw):
        url = urlsplit(raw)
        path = unquote(url.path)
        if url.netloc == "infinri.github.io" and path.startswith("/Writ/"):
            target = path.removeprefix("/Writ/") or "index.html"
            if self.legacy and target.startswith("docs/"):
                target = "v1/" + target
            return urlunsplit(("", "", relative(page, target), url.query, url.fragment))
        if raw == REPO + "/blob/release/1.x/v1/README.md":
            return relative(page, "v1/index.html")
        if self.legacy and raw == REPO + "#quick-start":
            return relative(page, "v1/index.html") + "#quick-start"
        if self.legacy and raw == REPO:
            return f"{REPO}/tree/{self.sha}"
        # A V1 guide linking to the default branch means the maintenance edition.
        prefix = "/infinri/Writ/blob/main/"
        if self.legacy and url.netloc == "github.com" and path.startswith(prefix):
            target = path.removeprefix(prefix)
            if "v1/" + target in self.files:
                target = "v1/" + target
        elif url.scheme or url.netloc or not path:
            return raw
        else:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
        if source == "docs/demo.html" and target.startswith("docs/architecture/"):
            target = "v1/" + target
        if target in self.routes:
            href = relative(page, self.routes[target])
        elif target + "/README.md" in self.routes:
            href = relative(page, self.routes[target + "/README.md"])
        else:
            kind = "blob" if target in self.files else "tree"
            if kind == "tree" and not any(p.startswith(target + "/") for p in self.files):
                raise ValueError(f"{source}: missing source target {raw}")
            href = f"{REPO}/{kind}/{self.sha}/{quote(target)}"
        return href + ("?" + url.query if url.query else "") + ("#" + url.fragment if url.fragment else "")


def write(out, route, text):
    path = out / route
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def title_for(text):
    match = re.search(r"^# (.+)$", text, re.MULTILINE)
    if not match:
        raise ValueError("Markdown page lacks a title")
    return match[1].strip()


def brand_logo(page):
    brand = relative(page, "assets/brand/infinri-logo.webp")
    return (f'<a class="company-brand" href="https://infinri.com/" aria-label="Infinri website">'
            f'<img src="{brand}" alt="Infinri" width="802" height="929"></a>')


def page_html(edition, title, page, body, source=None):
    links = ([("V1 guide", "v1/index.html"), ("Install", "v1/docs/install.html"),
              ("Demo", "v1/docs/demo.html"), ("Contents", "v1/contents.html"), ("V2 docs", "index.html")] if edition.legacy else
             [("V2 guides", "index.html"), ("Install", "v2/docs/getting-started/install.html"),
              ("Packages", "v2/m11/README.html"), ("CLI and API", "v2/docs/interfaces/README.html"),
              ("Contents", "v2/contents.html"), ("V1 archive", "v1/index.html")])
    nav = " ".join(f'<a href="{relative(page, target)}"' + (' aria-current="page"' if page == target else '') + f'>{label}</a>' for label, target in links)
    footer = (f'<a href="{REPO}/blob/{edition.sha}/{quote(source)}">View source</a>'
              if source else "")
    favicon = relative(page, "assets/brand/favicon.png")
    logo = brand_logo(page)
    home = relative(page, "v1/index.html" if edition.legacy else "index.html")
    product = f'<a class="product-brand" href="{home}">Writ <span>{"V1" if edition.legacy else "V2"}</span></a>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · Writ</title><link rel="icon" type="image/png" href="{favicon}">
<link rel="stylesheet" href="{relative(page, 'assets/site.css')}"></head>
<body><a class="skip-link" href="#main">Skip to content</a>
<header class="site-header"><div class="header-inner"><div class="brand-lockup">{logo}{product}</div>
<nav aria-label="Documentation">{nav}</nav></div></header>
<main id="main" class="site-content">{body}</main><footer class="site-footer"><div class="footer-inner">{logo}<span>Writ · an open-source project by Infinri</span>{footer}</div></footer></body></html>
"""



def archive_chrome(body, page, source):
    """Brand archived HTML without replacing its historical content or diagrams."""
    css = relative(page, "assets/archive-brand.css")
    favicon = relative(page, "assets/brand/favicon.png")
    head = f'<link rel="stylesheet" href="{css}">'
    # Prefer the official favicon even if the historical page supplied one.
    body = re.sub(r'<link\b[^>]*\brel=["\'](?:shortcut )?icon["\'][^>]*>', "", body, flags=re.I)
    head += f'<link rel="icon" type="image/png" href="{favicon}">'
    body = re.sub(r"</head>", lambda m: head + m.group(), body, count=1, flags=re.I)
    logo = brand_logo(page)
    header = (f'<div class="writ-archive-brand"><div class="writ-archive-lockup">{logo}'
              f'<a class="writ-archive-product" href="{relative(page, "v1/index.html")}">Writ V1</a></div>'
              f'<nav aria-label="Versions"><a href="{relative(page, "v1/index.html")}">V1 guide</a>'
              f'<a href="{relative(page, "index.html")}">V2 documentation</a></nav></div>')
    kind = "demo" if source == "docs/demo.html" else "reference"
    body = re.sub(r"<body\b([^>]*)>", lambda m: f'<body{m[1]} data-writ-archive="{kind}">' + header,
                  body, count=1, flags=re.I)
    footer = f'<div class="writ-archive-brand writ-archive-footer">{logo}<span>Writ V1 · Infinri</span></div>'
    return re.sub(r"</body>", lambda m: footer + m.group(), body, count=1, flags=re.I)


def publish(edition, out):
    sections = {}
    for source, page in sorted(edition.routes.items()):
        src = edition.root / source
        dest = out / page
        dest.parent.mkdir(parents=True, exist_ok=True)
        if src.suffix not in (".html", ".md"):
            shutil.copyfile(src, dest)
            continue
        text = src.read_text()
        parser = HTML(partial(edition.url, source, page))
        parser.feed(render(text) if src.suffix == ".md" else text)
        parser.close()
        body = "".join(parser.output)
        if src.suffix == ".md":
            title = title_for(text)
            body = page_html(edition, title, page, body, source)
        else:
            # The former /docs/architecture/ pages linked to #main from their skip links.
            if "main" not in parser.ids:
                body = re.sub(r"<main\b(?![^>]*\bid=)", '<main id="main"', body, count=1)
            title = unescape(re.search(r"<title>(.*?)</title>", text, re.I | re.S)[1])
            body = archive_chrome(body, page, source)
        write(out, page, body)
        category = source.removeprefix("v1/").split("/")
        section = category[1] if len(category) > 2 and category[0] == "docs" else "Project guides"
        sections.setdefault(section.replace("-", " ").title(), []).append((title, page))
    contents = "v1/contents.html" if edition.legacy else "v2/contents.html"
    title = "V1 documentation contents" if edition.legacy else "V2 documentation contents"
    body = f"<h1>{title}</h1>"
    for section, entries in sorted(sections.items()):
        body += f"<h2>{escape(section)}</h2><ul>"
        for label, path in sorted(entries):
            body += f'<li><a href="{relative(contents, path)}">{escape(label)}</a></li>'
        body += "</ul>"
    write(out, contents, page_html(edition, title, contents, body))


def redirect(out, old, new):
    url = escape(relative(old, new), quote=True)
    write(out, old, f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
          f'<noscript><meta http-equiv="refresh" content="0;url={url}"></noscript>'
          f'<script defer src="{relative(old, "assets/redirect.js")}"></script><title>Writ documentation</title></head>'
          f'<body><a href="{url}">Continue to Writ documentation</a></body></html>')


def compatibility(v1, v2, out):
    # Retain downloads from the old copy-only build. New evidence files are
    # linked at their Git revision instead of being published automatically.
    with subprocess.Popen(["git", "-C", v2.root, "archive", LAST_COPY_ONLY_SITE, "docs"],
                          stdout=subprocess.PIPE) as proc, tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
        for item in archive:
            if not item.isfile() or item.name.endswith(".html"):
                continue
            dest = out / "v2" / item.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            if item.name.startswith("docs/assets/"):
                shutil.copyfile(v1.root / item.name, dest)
            elif item.name in v2.files:
                shutil.copyfile(v2.root / item.name, dest)
            else:
                with dest.open("wb") as stream:
                    shutil.copyfileobj(archive.extractfile(item), stream)
            if item.name in v1.files:
                original = "v1/" + item.name
                old = out / item.name
                old.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(v1.root / (original if original in v1.files else item.name), old)
    if proc.returncode:
        raise ValueError(f"could not read legacy downloads at {LAST_COPY_ONLY_SITE}")
    for stem, topic in ARCHIVE.items():
        src = posixpath.normpath(f"docs/architecture/{topic}.md")
        old = f"docs/architecture/{stem}.html"
        current = v2.routes[src]
        if "v2/" + old != current:
            redirect(out, "v2/" + old, current)
        redirect(out, old, v1.routes.get("v1/" + old, current))
    for page in ("docs/demo.html", "v2/docs/demo.html"):
        redirect(out, page, "v1/docs/demo.html")
    # Preserve V1 guide and asset bookmarks under the old /docs/ prefix.
    for source, route in v1.routes.items():
        if not source.startswith("v1/docs/"):
            continue
        alias = source.removeprefix("v1/")
        if source.endswith(".html"):
            continue  # The historical architecture routes were mapped above.
        old = out / alias
        old.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(v1.root / source, old)
        if source.endswith(".md"):
            redirect(out, str(Path(alias).with_suffix(".html")), route)
    redirect(out, "docs/index.html", "v1/index.html")
    redirect(out, "v2/docs/index.html", "index.html")
    redirect(out, "v2/index.html", "index.html")
    css = out / "v2/docs/architecture/assets/v2.css"
    css.parent.mkdir(parents=True, exist_ok=True)
    css.write_text((out / "assets/site.css").read_text().replace('url("brand/', f'url("{relative("v2/docs/architecture/assets/v2.css", "assets/brand")}/'), encoding="utf-8")


@cache
def markdown_anchors(path):
    parser = HTML()
    parser.feed(render(path.read_text()))
    parser.close()
    return parser.ids


def check_repository_link(raw, editions):
    url = urlsplit(raw)
    for edition in editions:
        for kind in ("blob", "tree"):
            prefix = f"{REPO}/{kind}/{edition.sha}/"
            if not raw.startswith(prefix):
                continue
            source = unquote(url.path.split(f"/{edition.sha}/", 1)[1]).rstrip("/")
            target = edition.root / source
            if kind == "blob" and source not in edition.files:
                return "missing source file"
            if kind == "tree" and not target.is_dir():
                return "missing source directory"
            if url.fragment and source.endswith(".md") and unquote(url.fragment) not in markdown_anchors(target):
                return "missing source anchor"
    return None


def validate(out, editions):
    docs = {}
    for file in out.rglob("*.html"):
        parser = HTML()
        parser.feed(file.read_text())
        parser.close()
        docs[file] = (parser.ids, parser.urls)
    errors = []
    resources = dict(docs)
    for css in out.rglob("*.css"):
        resources[css] = (set(), [url.strip(" \"'") for url in re.findall(r"url\(([^)]+)\)", css.read_text())])
    for page, (_, urls) in resources.items():
        for raw in urls:
            url = urlsplit(raw)
            if url.scheme or url.netloc:
                if url.scheme not in ("https", "http", "mailto", "data") or url.netloc == "infinri.github.io":
                    errors.append(f"{page.relative_to(out)}: unexpected URL {raw}")
                issue = check_repository_link(raw, editions)
                if issue:
                    errors.append(f"{page.relative_to(out)}: {issue} {raw}")
                continue
            target = (page.parent / unquote(url.path)).resolve() if url.path else page
            if target.is_dir():
                target /= "index.html"
            if not target.is_relative_to(out) or not target.is_file():
                errors.append(f"{page.relative_to(out)}: missing {raw}")
            elif target.suffix in {".css", ".js", ".mp4", ".jpg", ".gif", ".png", ".webp", ".woff2"} and not target.stat().st_size:
                errors.append(f"{page.relative_to(out)}: empty asset {raw}")
            elif url.fragment and target in docs and unquote(url.fragment) not in docs[target][0]:
                errors.append(f"{page.relative_to(out)}: missing anchor {raw}")
    if errors:
        raise ValueError("\n".join(errors))
    print(f"Validated {len(docs)} HTML pages and redirects, {sum(len(x[1]) for x in docs.values())} URL references")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--v1", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        parser.error("use an empty output directory")
    v1 = Edition(args.v1.resolve(), True)
    v2 = Edition(Path(__file__).resolve().parents[2], False)
    (out / "assets").mkdir()
    for asset in ("site.css", "archive-brand.css", "redirect.js"):
        shutil.copyfile(Path(__file__).with_name(asset), out / "assets" / asset)
    publish(v2, out)
    publish(v1, out)
    compatibility(v1, v2, out)
    (out / ".nojekyll").touch()
    validate(out, [v1, v2])


if __name__ == "__main__":
    main()
