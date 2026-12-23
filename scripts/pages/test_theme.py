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
            # V2 diagrams must render locally. Historic V1 CDN resources are optional.
            page.route("https://**/*", lambda route: route.abort())
            signature = None
            header_height = None
            for route in (
                "", "v2/docs/architecture/architecture.html", "v2/README.html",
                "v2/V2-ARCHITECTURE.html", "v2/docs/architecture/agent-orchestration.html",
                "v2/docs/architecture/retrieval-and-memory.html", "v1/",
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
                assert page.locator(".site-header").count() == 1, route
                assert page.locator(".site-footer").count() == 1, route
                assert page.locator(".topbar, .writ-archive-brand").count() == 0, route
                assert computed(page, ".site-header", "background-color") == "rgb(11, 9, 9)", route
                menu = page.locator(".site-nav")
                current_signature = menu.locator("summary, a").evaluate_all(
                    "nodes => nodes.map(n => [n.textContent, n.href || null])"
                )
                height = page.locator(".site-header").bounding_box()["height"]
                if signature is None:
                    signature, header_height = current_signature, height
                assert current_signature == signature, route
                assert abs(height - header_height) <= 2, (route, width, height, header_height)
                assert computed(page, ".site-header", "position") == "sticky", route
                if page.evaluate("document.documentElement.scrollHeight - innerHeight") > 200:
                    page.evaluate("window.scrollTo(0, 200)")
                    page.wait_for_function("window.scrollY >= 190")
                    assert abs(page.locator(".site-header").bounding_box()["y"]) <= 1, (route, width)
                    page.evaluate("window.scrollTo(0, 0)")
                expected_diagrams = {
                    "": 1, "v2/docs/architecture/architecture.html": 3,
                    "v2/README.html": 3, "v2/V2-ARCHITECTURE.html": 1,
                    "v2/docs/architecture/agent-orchestration.html": 1,
                    "v2/docs/architecture/retrieval-and-memory.html": 1,
                }.get(route, 0)
                if expected_diagrams:
                    page.wait_for_function(
                        "count => document.querySelectorAll('figure[data-diagram-rendered=true] svg').length >= count",
                        arg=expected_diagrams, timeout=30000
                    )
                    assert page.locator("[data-diagram-error]").count() == 0, route
                    assert page.locator("figure.diagram svg").count() >= expected_diagrams, route
                    assert page.locator("figure.diagram svg").first.is_visible(), route
                v1_menu = menu.get_by_text("V1 documentation", exact=True)
                v1_menu.click()
                assert menu.get_by_text("Graph explorer", exact=True).is_visible(), route
                v2_menu = menu.get_by_text("V2 documentation", exact=True)
                v2_menu.click()
                assert menu.get_by_text("All V2 documentation", exact=True).is_visible(), route
                assert not menu.get_by_text("Graph explorer", exact=True).is_visible(), route
                v2_menu.click()
                if route == "v1/docs/demo.html":
                    assert page.locator("main.archive-demo video").count() == 1, route
                    assert page.locator(".site-nav > a[aria-current=page]").inner_text() == "Demo", route
                if "/architecture/" in route and route.startswith("v1/"):
                    if page.locator(".fig-body").count():
                        assert computed(page, ".fig-body", "background-color") == PAPER, route
                    if page.locator(".graph-canvas-wrap").count():
                        assert computed(page, ".graph-canvas-wrap", "background-color") == PAPER, route
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (route, width)
            # Follow the same shared menu across editions, using the public URLs.
            page.goto(base, wait_until="load")
            page.locator(".site-nav").get_by_text("V1 documentation", exact=True).click()
            page.locator(".site-nav").get_by_text("Architecture overview", exact=True).click()
            assert page.url.endswith("/v1/docs/architecture/index.html")
            page.locator(".site-nav").get_by_text("Demo", exact=True).click()
            assert page.url.endswith("/v1/docs/demo.html")
            page.locator(".site-nav").get_by_text("V2 documentation", exact=True).click()
            page.locator(".site-nav").get_by_text("Overview", exact=True).click()
            assert page.url == base + "index.html"
            page.close()
        browser.close()
    print("Browser theme, sticky header and diagram checks passed on 14 routes at desktop and mobile widths")


if __name__ == "__main__":
    check_theme(Path(sys.argv[1]).resolve())
