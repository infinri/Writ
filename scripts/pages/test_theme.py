"""Browser-level theme regression checks on the rendered documentation artifact."""
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright
from test_site import serve

DARK = "rgb(9, 7, 7)"
PAPER = "rgb(244, 239, 231)"
CHAMPAGNE = "rgb(222, 208, 184)"


def computed(page, selector, prop):
    return page.locator(selector).first.evaluate(
        "(node, prop) => getComputedStyle(node).getPropertyValue(prop)", prop
    )


def check_theme(root):
    with serve(root) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        for width in (1440, 390):
            page = browser.new_page(viewport={"width": width, "height": 900})
            # Theme tests are entirely local: CDN-driven diagram content is
            # historically optional and must not determine whether CSS passes.
            page.route("https://**/*", lambda route: route.abort())
            for route in (
                "", "v2/docs/architecture/architecture.html", "v1/",
                "v1/docs/demo.html",
                "v1/docs/architecture/index.html",
                "v1/docs/architecture/data-model.html",
                "v1/docs/architecture/retrieval-pipeline.html",
                "v1/docs/architecture/injection-channels.html",
                "v1/docs/architecture/corpus-roundtrip.html",
                "v1/docs/architecture/knowledge-graph.html",
            ):
                page.goto(base + route, wait_until="load")
                page.evaluate("document.fonts.ready")
                assert computed(page, "body", "background-color") == DARK, route
                assert "Cinzel" in computed(page, "h1", "font-family"), route
                assert computed(page, "h1", "color") == CHAMPAGNE, route
                assert page.locator(".company-brand img").first.evaluate(
                    "image => image.complete && image.naturalWidth > 0"
                ), route
                if "/architecture/" in route and route.startswith("v1/"):
                    assert computed(page, ".topbar", "background-color") == "rgba(11, 9, 9, 0.97)", route
                    assert computed(page, ".topbar nav [aria-current=page]", "background-color") == "rgb(33, 13, 13)", route
                    if page.locator(".fig-body").count():
                        assert computed(page, ".fig-body", "background-color") == PAPER, route
                    if page.locator(".graph-canvas-wrap").count():
                        assert computed(page, ".graph-canvas-wrap", "background-color") == PAPER, route
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (route, width)
            page.close()
        browser.close()
    print("Browser theme checks passed on 10 routes at desktop and mobile widths")


if __name__ == "__main__":
    check_theme(Path(sys.argv[1]).resolve())
