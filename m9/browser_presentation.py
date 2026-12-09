"""Read-only Basic and Advanced presentation of already authorized management results."""
import html
from html.parser import HTMLParser
import json

# These are display fields. Identifiers, free-form records and provenance stay in
# the original Advanced result; the operation owner still controls the response.
LABELS = {
    "status", "recorded status", "state", "event type", "action", "time", "effect state",
    "class", "component", "type", "phase", "count", "title", "severity", "role", "level",
    "coverage", "authority level", "record type", "review status", "confidence", "consent",
    "health", "total", "version", "revision", "bytes received", "expected bytes", "expected files",
    "eligible", "legal hold", "held", "open references", "impact", "outcome", "reason",
    "rollback generation", "changed sql statements", "migration statement", "reviewed source records", "reviewed source relationships",
    "decision", "result", "message", "recovery", "operation", "active", "retention", "warnings",
}


def facts(value, output):
    if len(output) >= 30:
        return
    if isinstance(value, dict):
        for name, item in value.items():
            label = name.replace("_", " ").lower()
            if label in LABELS and isinstance(item, (bool, int, str)):
                append(output, label, item)
            elif isinstance(item, (dict, list)):
                facts(item, output)
    elif isinstance(value, list):
        for item in value:
            facts(item, output)
            if len(output) >= 30:
                break


def append(output, label, value):
    text = str(value)
    if (len(output) < 30 and text and len(text) <= 200
            and not text.startswith(("sha256:", "{", "[")) and (label, text) not in output):
        output.append((label, text))


class DisplayFacts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.output = []
        self.label = ""
        self.element = ""
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("dt", "dd", "pre"):
            self.element, self.parts = tag, []

    def handle_data(self, data):
        if self.element:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag != self.element:
            return
        text = "".join(self.parts).strip()
        if tag == "dt":
            self.label = text.lower()
        elif tag == "dd" and self.label in LABELS:
            append(self.output, self.label, text)
        elif tag == "pre":
            try:
                facts(json.loads(text), self.output)
            except (ValueError, RecursionError):
                pass
        self.element = ""


def disclosure(content, fields, advanced):
    summary = "".join("<dt>"+html.escape(label.capitalize())+"</dt><dd>"+html.escape(value)+"</dd>"
                      for label, value in fields)
    return (("<dl>"+summary+"</dl>" if summary else "") + "<details" + (" open" if advanced else "")
            + "><summary>Advanced record details</summary>"+content+"</details>")


def json_result(result, advanced):
    fields = []
    facts(result, fields)
    return disclosure("<pre>"+html.escape(json.dumps(result, indent=2, ensure_ascii=False))+"</pre>", fields, advanced)


def read_result(page, advanced):
    opening = b'<div id="result-details">'
    closing = b'</div>\n</section>'
    start = page.find(opening)
    end = page.rfind(closing)
    if start < 0 or end < start:
        return page
    start += len(opening)
    content = page[start:end].decode()
    parser = DisplayFacts()
    parser.feed(content)
    return page[:start] + disclosure(content, parser.output, advanced).encode() + page[end:]


def chooser(csrf, advanced):
    target = "basic" if advanced else "advanced"
    return (f'<form method="post" action="/appearance"><input type="hidden" name="csrf" value="{csrf}">'
            f'<input type="hidden" name="mode" value="{target}"><button>Use {target.capitalize()} view</button></form>')


TOPICS = {
    "keys": "Check the key purpose, validity window and current custody evidence before requesting rotation or revocation.",
    "administration": "Select the current project and review the affected account, role or retention facts before confirming a change.",
    "integrations": "Inspect the installed binding and available release digests. Selection requires an artifact admitted by the installer.",
    "approvals": "Open the admitted approval channel. Review the original request and complete the human ceremony there.",
    "audit": "Use the scope, action and time filters to find an event. Use its trace or request to inspect related decisions and effects.",
    "knowledge": "Search within the current scope. Inspect a result’s provenance, filters and source health.",
    "curate": "Select a source and inspect its current revision. Review the impact of a change, then inspect its job and reconciliation result.",
    "memory": "Inspect the memory's source and current revision. Review the previous and proposed state before confirming a change.",
    "policy": "Validate the selected draft, compare its simulation results and review the applicable publication requirements.",
    "contracts": "Inspect the selected schema and version. Validate an example or review compatibility before changing a scoped definition.",
    "packs": "Inspect the scoped installed version and its history. Lifecycle changes require the pack owner's proof.",
    "operations": "Inspect the time of the observation and the affected component. Follow a warning to the associated evidence.",
    "settings": "Review the selected installation and the effect of a settings change before confirming it.",
    "search": "Search within the current tenant and project. Open an authorized result to inspect its source.",
    "identity": "Check your current credential and its expiry. Ask the credential owner about a role or access change.",
}
def help_topic(family):
    topic = TOPICS.get(family, "Choose a task in the current project. Open Advanced record details to inspect technical evidence.")
    return ('<aside><details><summary>Help for this screen</summary><p>' + html.escape(topic) +
            '</p><a href="/management-help.html">Error messages and recovery</a></details></aside>')
