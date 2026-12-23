/* Render trusted repository Mermaid sources locally; keep readable source on failure. */
(async function () {
    const blocks = [...document.querySelectorAll("main pre > code.language-mermaid")];
    if (!blocks.length || !window.mermaid) return;
    const mermaid = window.mermaid;
    mermaid.initialize({
        startOnLoad: false,
        securityLevel: "strict",
        theme: "base",
        themeVariables: {
            darkMode: true, background: "#140909", primaryColor: "#210D0D",
            primaryTextColor: "#DED0B8", primaryBorderColor: "#A20D0B",
            lineColor: "#B8A69A", secondaryColor: "#1B0C0C",
            tertiaryColor: "#140909", textColor: "#DED0B8",
            edgeLabelBackground: "#140909", fontFamily: "Source Sans 3, system-ui, sans-serif",
            fontSize: "16px"
        },
        flowchart: { htmlLabels: false, useMaxWidth: false },
        sequence: { useMaxWidth: false }
    });
    await document.fonts.ready;
    for (const [index, code] of blocks.entries()) {
        const source = code.textContent;
        const figure = document.createElement("figure");
        figure.className = "diagram";
        figure.tabIndex = 0;
        figure.setAttribute("aria-label", "Diagram " + (index + 1) + " (scroll horizontally if needed)");
        try {
            const {svg} = await mermaid.render("writ-diagram-" + index, source);
            figure.innerHTML = svg;
            figure.dataset.diagramRendered = "true";
            const graphic = figure.querySelector("svg");
            if (!graphic) throw new Error("Missing SVG");
            const details = document.createElement("details");
            details.className = "diagram-source";
            const summary = document.createElement("summary");
            summary.textContent = "Diagram source";
            details.append(summary, code.parentElement.cloneNode(true));
            code.parentElement.replaceWith(figure, details);
        } catch (error) {
            figure.remove();
            code.parentElement.dataset.diagramError = "true";
            console.error("Writ diagram failed", error);
        }
    }
})();
