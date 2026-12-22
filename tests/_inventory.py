"""Repo populations, derived from their single source.

WHY THIS EXISTS. Four count pins broke during the Maat program, each costing a full suite
run to find, and the cause was DUPLICATION rather than the pins themselves: the hook
registration count was asserted in 4 test files and the hook event count in 7. Adding one
doctor check meant editing a count, a second count, a name set, and a test whose NAME said
"seventeen". Four edits for one change, three of them copies.

So each population gets ONE canonical assertion, kept where the test's declared job is to
review that number (`test_phase51_doc_counts.py` calls itself a "source-derived count
regression gate"), and every other site derives from here and asserts agreement. Growth then
touches production plus at most one test line.

THE TRIPWIRES ARE NOT REMOVED. This module exists to delete copies, not checks. A silent
population change must still fail the suite, and `test_count_pin_discipline.py` asserts that
the canonical tripwire still pins the real number.

THE RISK, and it is the reason every derivation here is asserted non-empty by
`test_count_pin_discipline.py`: a derivation that silently returned nothing would make every
dependent assertion pass on any tree, which is worse than the duplicated literals it
replaced. A vacuous test is a lie that reads like coverage.
"""
from __future__ import annotations

import ast
import functools
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HOOKS_JSON = REPO / "hooks" / "hooks.json"
HOOK_SCRIPTS_DIR = REPO / "hooks" / "scripts"
TESTS = REPO / "tests"

# The THREE ways a hook script can refuse, and there are only three. Each pattern is matched
# against source lines that are not whole-line comments, so a script that merely DESCRIBES a
# deny in its header (writ-debug-code-gate.sh says "Emits a deny permissionDecision" on line
# 7) is classified on its code, not its prose.
_REFUSAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    # 1. The single-source PreToolUse funnels in bin/lib/common.sh.
    ("emit_deny_or_ask", re.compile(r"\b(emit_deny|emit_ask)\b")),
    # 2. A non-zero bash exit status. Zero is an allow, so the digit is part of the pattern.
    ("nonzero_exit", re.compile(r"^\s*exit\s+[1-9][0-9]*\s*(?:#.*)?$")),
    # 3. A permissionDecision of deny or ask, hand-built inside an embedded python block.
    #    Both quoting styles, because the scripts use single quotes inside heredocs and
    #    double quotes outside them.
    ("permission_decision", re.compile(
        r"""permissionDecision["']?\s*:\s*["'](deny|ask)["']"""
    )),
)


def _hooks_manifest() -> dict:
    return json.loads(HOOKS_JSON.read_text(encoding="utf-8"))


def hook_events() -> list[str]:
    """The Claude Code event names `hooks/hooks.json` registers for.

    The template contract in `test_settings_template_sync.py` is the canonical assertion on
    this population's SIZE; this returns the names so other sites can agree with the source
    instead of restating a number.
    """
    return sorted((_hooks_manifest().get("hooks") or {}).keys())


def hook_registrations() -> list[tuple[str, str]]:
    """(event, command) for every registered hook command.

    Counting `command` leaves is exactly how `test_phase51_doc_counts.py` derives the
    canonical number, so the two cannot disagree about what a registration is.
    """
    out: list[tuple[str, str]] = []
    for event, entries in (_hooks_manifest().get("hooks") or {}).items():
        for entry in entries or []:
            for hook in (entry.get("hooks") or []):
                command = hook.get("command")
                if command:
                    out.append((event, command))
    return out


def hook_script_names() -> list[str]:
    """Basenames without `.sh` for every registered hook script.

    Separate from `hook_registrations` because one script can be registered for several
    events, so the two counts legitimately differ and conflating them was how an earlier
    scan reported 41 hooks against 44 registrations.
    """
    names: set[str] = set()
    for _event, command in hook_registrations():
        for token in str(command).replace('"', "").split():
            if token.endswith(".sh"):
                names.add(token.rsplit("/", 1)[-1][:-3])
    return sorted(names)


def matcher_tools_for_script(script_name: str) -> list[str]:
    """The PreToolUse matcher's tool names for a registered hook script, split on `|`.

    Derived from `hooks/hooks.json` rather than copied as a literal (e.g. `["Grep",
    "Read", "Glob"]` hand-typed into a test), so a property test's tool FACTOR stays
    locked to the real registration. Hand-listing it would let a future matcher edit
    (a tool added or removed from `writ-debug-code-gate.sh`'s registration) leave the
    test matrix silently narrower or stale than what Claude Code actually invokes the
    hook for, the same duplication problem this module exists to delete (see the
    module docstring's four-broken-pins story).

    Returns [] when `script_name` is not registered under any event, so a caller can
    fail loudly on an empty result rather than silently testing zero tools.
    """
    for _event, entries in (_hooks_manifest().get("hooks") or {}).items():
        for entry in entries or []:
            for hook in (entry.get("hooks") or []):
                command = str(hook.get("command") or "")
                if command.rstrip().rstrip('"').endswith(f"/{script_name}"):
                    matcher = entry.get("matcher") or ""
                    return [t for t in matcher.split("|") if t]
    return []


def _refusal_markers(source: str) -> list[str]:
    """Which of the three refusal mechanisms this script's CODE uses, in pattern order."""
    lines = [ln for ln in source.splitlines() if not ln.lstrip().startswith("#")]
    found: list[str] = []
    for name, pattern in _REFUSAL_PATTERNS:
        if any(pattern.search(ln) for ln in lines):
            found.append(name)
    return found


def refusing_script_markers() -> dict[str, list[str]]:
    """Every hook script that can refuse, mapped to the mechanisms it refuses WITH.

    Derived from `hooks/scripts/*.sh` source, never from a list. The mechanisms are returned
    alongside the names so a triager reading a red completeness test can see WHY a script was
    classified as refusing without re-deriving it by hand.
    """
    out: dict[str, list[str]] = {}
    for path in sorted(HOOK_SCRIPTS_DIR.glob("*.sh")):
        markers = _refusal_markers(path.read_text(encoding="utf-8", errors="replace"))
        if markers:
            out[path.name] = markers
    return out


def derive_refusing_scripts() -> list[str]:
    """The canonical refusing-script population, derived from hook source.

    ONE HOME for this population. The negative-controls fire drill declares a census of
    refusals per script, and a census compared against a literal list copied into a drill
    module would go stale the moment a new refusing script landed: that is the exact
    duplication this module exists to delete.

    THE DERIVATION IS DELIBERATELY NOT NARROWED TO WHAT IS ALREADY COVERED. A script that
    refuses and is not declared anywhere must make the completeness test RED, because that
    red is the only signal a new, untested refusal exists. Filtering this function down to
    the declared set would make every future gap invisible, which is worse than the gap.
    """
    return sorted(refusing_script_markers())


# ── OUT-capture coverage (plan.md dfacff61-23d5-474e-846c-2e2f0f0ea482, Decision 2) ──
#
# Three source-derived populations that keep hook-reply capture structural. The funnel
# `emit_hook_reply` lives in `bin/lib/common.sh`, which is OUTSIDE the scanned directory,
# so the one place allowed to print an envelope needs no allowlist entry.
_ENVELOPE_KEY = "hookSpecificOutput"
_FUNNEL_HELPERS = re.compile(r"\b(emit_deny|emit_ask)\b")
# `cat <<EOF` / `python3 <<'PY'` / `<<-DELIM`: the body streams from the next line to the
# delimiter, so it belongs to the opening line's emission text rather than being read as a
# command of its own.
_HEREDOC_START = re.compile(r"<<-?\s*(?P<q>['\"]?)(?P<delim>\w+)(?P=q)")
# A redirect operator with its optional file descriptor. Not `hooks_lint._REDIRECT`, which
# matches `2>>"$SINK"` and would wave through two real emissions in this tree: a
# stderr-only redirect leaves stdout exactly where it was.
_REDIRECT_OP = re.compile(r"(?P<fd>[0-9]?)>{1,2}")
_UNESCAPED_QUOTE = re.compile(r'(?<!\\)"')
_ASSIGNMENT = re.compile(r"^\s*(?:local\s+|export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)=")
# An assignment whose value STARTS with the substitution, so the substitution is what the
# variable receives. `WRIT_AC="text $(basename x)" python3 ...` does not match: there the
# `=` is followed by a quote, and the command after it keeps its own stdout.
_CAPTURING_ASSIGNMENT = re.compile(
    r"^\s*(?:local\s+|export\s+)?[A-Za-z_][A-Za-z0-9_]*=(?P<open>\$\(|`)"
)
_STDOUT_COMMAND = re.compile(r"^\s*(echo|printf)\b")


def _blanked_lines(source: str) -> list[str]:
    """Whole-line comments blanked IN PLACE, keeping every line number intact.

    `_refusal_markers` above drops comment lines because it only asks whether a pattern
    occurs anywhere. CHECK 3 reports (script, line), so dropping would shift every number
    it reports. Same predicate, different disposal.

    Split on "\\n" and NOT with `str.splitlines()`, which also breaks on U+2028 and would
    report every line after one off by one: `writ-pre-write-dispatch.sh` holds a literal
    U+2028 inside a python string, at line 308 as of the write-path spawn-reduction
    cycle (it was line 200 before). The LINE NUMBER drifts with every edit to that hook
    and nothing asserts it, so re-derive it rather than trusting it; what does not drift
    is that a real file in this tree contains the character, which is the whole reason
    this function does not use `str.splitlines()`.
    """
    return ["" if ln.lstrip().startswith("#") else ln for ln in source.split("\n")]


def _blanked_source(path: Path) -> str:
    return "\n".join(_blanked_lines(path.read_text(encoding="utf-8", errors="replace")))


def direct_blackbox_out_calls() -> list[str]:
    """CHECK 1: hook scripts that still call `blackbox_log out` themselves.

    Exact, with no false-positive surface. A hook that cannot reach the logger cannot
    record something other than what it sent, so byte identity holds by construction
    rather than by review. Must be empty.
    """
    return [
        path.name
        for path in sorted(HOOK_SCRIPTS_DIR.glob("*.sh"))
        if "blackbox_log out" in _blanked_source(path)
    ]


def envelope_emitting_scripts(*, scripts_dir: Path = HOOK_SCRIPTS_DIR) -> list[str]:
    """CHECK 2: hook scripts that build a hookSpecificOutput envelope or refuse through
    the shared deny/ask helpers.

    THE ANTI-VACUITY POPULATION. It is asserted NON-EMPTY in
    `test_count_pin_discipline.py`, because a scanner whose matching silently broke would
    empty this out and make every emptiness assertion beside it pass on any tree. That is
    the positive signal a check that only ever asserts emptiness cannot give.
    """
    out: list[str] = []
    for path in sorted(scripts_dir.glob("*.sh")):
        src = _blanked_source(path)
        if _ENVELOPE_KEY in src or _FUNNEL_HELPERS.search(src):
            out.append(path.name)
    return out


def _has_odd_quotes(text: str) -> bool:
    return len(_UNESCAPED_QUOTE.findall(text)) % 2 == 1


def _substitution_tail(opening: str, start: int, opener: str) -> str | None:
    """Whatever follows the substitution opened at `start`, or None when it does not
    close on this line, which is the multi-line case where the emission sits INSIDE it."""
    if opener == "`":
        close = opening.find("`", start)
        return None if close < 0 else opening[close + 1:]
    depth = 1
    for index in range(start, len(opening)):
        if opening[index] == "(":
            depth += 1
        elif opening[index] == ")":
            depth -= 1
            if depth == 0:
                return opening[index + 1:]
    return None


def _is_captured(opening: str) -> bool:
    """The emission's OWN output is consumed by an assignment, so it is a value rather
    than a reply. This is what exempts every converted site and the three read-only uses
    (reading permissionDecision back out, mutating an envelope, building into a variable)
    without an exception each.

    NOT "a `$(` appears somewhere on the line". That weaker rule read an env-var PREFIX
    holding a substitution, `VAR="text $(basename x)" python3 <<PY`, as a capture: there
    the substitution feeds a SEPARATE command and the heredoc's own output still goes
    straight to stdout. Two live emissions had exactly that shape before this cycle
    converted them, and CHECK 2 cannot see it either once the script reaches the funnel
    on any other line, so a converted script gaining a new bare emission would have gone
    green on all three checks.
    """
    match = _CAPTURING_ASSIGNMENT.match(opening)
    if not match:
        return False
    tail = _substitution_tail(opening, match.end(), match.group("open"))
    return tail is None or tail.strip() == ""


def _is_stdout_redirected(opening: str) -> bool:
    """A STDOUT redirect only. `2>>"$SINK"` is a stderr sink and leaves the envelope on
    stdout, so it must not exempt the line."""
    return any(m.group("fd") in ("", "1") for m in _REDIRECT_OP.finditer(opening))


def _emission_end(lines: list[str], start: int) -> int:
    """The last line of the command that opens at `start`.

    Three continuations, applied in order, because a single command can use all three:
    a backslash line join, an odd count of unescaped double quotes (how a `python3 -c "`
    block runs on to the line that closes the quote), and a heredoc body running to its
    delimiter.
    """
    end = start
    last = len(lines) - 1
    while end < last and lines[end].rstrip().endswith("\\"):
        end += 1
    if _has_odd_quotes("\n".join(lines[start:end + 1])):
        j = end + 1
        while j <= last and '"' not in lines[j]:
            j += 1
        if j <= last:
            end = j
    match = _HEREDOC_START.search("\n".join(lines[start:end + 1]))
    if match:
        delim = match.group("delim")
        j = end + 1
        while j <= last and lines[j].strip() != delim:
            j += 1
        if j <= last:
            end = j
    return end


def _scan_script(path: Path) -> list[tuple[str, int]]:
    lines = _blanked_lines(path.read_text(encoding="utf-8", errors="replace"))
    findings: list[tuple[str, int]] = []
    envelope_vars: set[str] = set()
    index = 0
    while index < len(lines):
        opening = lines[index]
        if not opening.strip():
            index += 1
            continue
        end = _emission_end(lines, index)
        block = "\n".join(lines[index:end + 1])
        if _ENVELOPE_KEY in block:
            if _is_captured(opening):
                assigned = _ASSIGNMENT.match(opening)
                if assigned:
                    envelope_vars.add(assigned.group("name"))
            elif not _is_stdout_redirected(opening):
                findings.append((path.name, index + 1))
        elif (envelope_vars and _STDOUT_COMMAND.match(opening)
                and not _is_captured(opening) and not _is_stdout_redirected(opening)):
            for name in envelope_vars:
                if re.search(r"\$\{?" + re.escape(name) + r"\b", block):
                    findings.append((path.name, index + 1))
                    break
        index = end + 1
    return findings


def bare_envelope_emissions(
    *, scripts_dir: Path = HOOK_SCRIPTS_DIR
) -> list[tuple[str, int]]:
    """CHECK 3, the heuristic: (script, line) for every envelope emission that reaches
    stdout without going through the funnel.

    It catches the shape the two exact checks miss, a bare emission added to a script
    that already calls the funnel. `scripts_dir` is a keyword rather than a constant so
    the precision of the matching can be pinned against synthetic fixtures per shape,
    the same parameterization `writ/hooks_lint.py::lint_hooks` uses for `plugin_root`.

    WHAT IT DOES NOT COVER, stated rather than implied: an emission whose capture cannot
    be decided from its own opening line, such as an envelope printed by a shell function
    defined elsewhere and called bare. CHECK 2 catches that only when it lands in a
    script that never reaches the funnel.
    """
    findings: list[tuple[str, int]] = []
    for path in sorted(scripts_dir.glob("*.sh")):
        findings.extend(_scan_script(path))
    return sorted(set(findings))


# ── Exit-code capture coverage (plan.md dfacff61-23d5-474e-846c-2e2f0f0ea482) ──
#
# Two more source-derived populations, holding refusal-exit capture by DERIVATION rather
# than by a list of exit sites. The one enumerated list in this tree,
# `tests/firedrill/_census.py`, declares 7 of the 10 real non-zero exit sites, which is the
# measured cost of registering each one; a shared trap needs no registration for the
# eleventh.


def direct_blackbox_exit_calls() -> list[str]:
    """Hook scripts that call `blackbox_log exit` themselves. Must be empty.

    The exit-row sibling of `direct_blackbox_out_calls`, and the same argument: the shared
    exit trap in `bin/lib/common.sh` is the one writer, so a hook that cannot reach the logger
    cannot record an exit code other than the one it actually returned.
    """
    return [
        path.name
        for path in sorted(HOOK_SCRIPTS_DIR.glob("*.sh"))
        if "blackbox_log exit" in _blanked_source(path)
    ]


def nonzero_exit_scripts() -> list[str]:
    """Hook scripts with a non-zero exit site, filtered out of `refusing_script_markers()`.

    Derived from that population's OWN `nonzero_exit` marker rather than re-scanning, so the
    two cannot disagree about what a non-zero exit is. It is asserted NON-EMPTY by
    `test_blackbox_record_schema.py`, because a silently-empty derivation would make the
    subset check beside it (every member is auto-instrumented by `common.sh`, so its exit
    reaches the shared trap) pass on any tree.

    KNOWN LIMIT OF THE DERIVATION, stated rather than worked around: `_REFUSAL_PATTERNS`'s
    `nonzero_exit` regex matches a LITERAL digit, so `exit "$WARN_EXIT"`
    (`validate-rules.sh` lines 255 and 263) does not match it. `validate-rules.sh` is in the
    population anyway through its two `exit 2` sites, so no script is missed today. Widening
    that regex is deliberately NOT done here: it is shared with the fire drill's completeness
    check, and changing it changes that check's meaning too.
    """
    return sorted(
        name for name, markers in refusing_script_markers().items()
        if "nonzero_exit" in markers
    )


def doctor_check_names() -> list[str]:
    """The doctor's checks, in registry order, straight from `doctor._CHECKS`.

    Returned as a LIST rather than a set so a test can assert order and count without
    holding either one as a literal.
    """
    from writ.session import doctor

    return [name for name, _fn in doctor._CHECKS]


# ── Documentation style ratchet (plan.md dfacff61-23d5-474e-846c-2e2f0f0ea482) ──
#
# The user's standing rule: no em dash, and no double hyphen standing in for one; hyphens
# only to join words, with commas, colons, semicolons or parentheses for clause breaks.
# `hooks/scripts/writ-comms-output-gate.sh` enforces it on the assistant's REPLY text, which
# is a population disjoint from this one: that gate never reads a file, so a document written
# with the pattern in its body passes it cleanly. These two derivations cover files at rest.

_HYPHEN = chr(0x2D)
# A space, two hyphens, a space. Assembled from `_HYPHEN` rather than typed, the same way the
# runtime gate builds its dash constants with `chr(...)`, so this module's own source stays
# clean of the sequence it forbids. Bare long-option flags are excluded for free: `--verbose`
# has no trailing space inside the match, so naming a CLI flag in prose is not a violation.
_EMDASH_SUBSTITUTE = re.compile(" " + (_HYPHEN * 2) + " ")
# An opening or closing fence, either delimiter, indented or not. Matching the same line
# shape for both is what lets the marker pairing below track a block.
_FENCE = re.compile(r"^\s*(?:`{3,}|~{3,})")
_INLINE_SPAN = re.compile(r"`[^`]*`")


def _is_style_sweep_excluded(rel: str) -> bool:
    """The four exclusion CATEGORIES, each with its reason, because a bare list rots.

    Anything tracked, markdown and not named here is guarded by default.
    """
    # Rendered from the graph's ROL nodes and byte-compared against that export by
    # `tests/test_fix5_role_coverage.py`, so a prose edit here reads as drift.
    if rel.startswith("agents/"):
        return True
    # Mechanically appended by the session-end hook's printf, which re-emits the pattern on
    # every append no matter how often the file is swept.
    if rel == ".claude/session-metrics.md":
        return True
    # A LIVE FORMAT SPEC, not documentation. `_FILES_LINE_RE` in
    # `writ/session/approval_workflow.py` parses every plan's `## Files` bullet on that exact
    # separator, and `tests/test_plan_template.py` both asserts the substring and runs the
    # real `_validate_phase_a` against the template itself, so sweeping it would make the
    # shipped template fail the validator it documents.
    if rel == "templates/plan-template.md":
        return True
    # DEFERRED to increment 2, NOT permanently exempt. These paths quote verbatim harness
    # output, including the real "PreToolUse:Agent hook error" string with the separator
    # before "Failed with non-blocking status code", so sweeping them would falsify recorded
    # evidence and break the grep a future triager runs against the real error text.
    if rel.startswith(("docs/pressure-runs/", "v1/docs/pressure-runs/")):
        return True
    return False


def _unterminated_fence_line(text: str) -> int | None:
    """The 1-based line of a fence marker that never closes, or None when every fence pairs.

    THE UNSCANNABLE PREDICATE, kept separate from the scan so the decision to refuse is one
    readable line at the call site. "No finding" and "could not read the tail" have to be
    distinguishable from the caller's own behavior rather than from a separate probe someone
    remembers to run: an unclosed fence is an ordinary markdown typo, and this guard exists
    for files nobody has written yet.
    """
    open_at: int | None = None
    for number, line in enumerate(text.split("\n"), start=1):
        if _FENCE.match(line):
            open_at = None if open_at is not None else number
    return open_at


def _prose_lines(text: str) -> list[str]:
    """CLOSED fenced blocks and inline code spans blanked IN PLACE, one entry per source line.

    Blanked rather than deleted so reported line numbers stay true: a fence above a
    violation must not shift the line the violation is reported on, which is the same reason
    `_blanked_lines` above exists.

    ONLY A CLOSED FENCE EXEMPTS ITS BODY. Pairing markers, instead of toggling a flag, is
    what keeps an unclosed fence from blanking every remaining line in the file: the earlier
    toggle turned one stray fence marker into a scanner that returned [] for a real violation
    in the tail and read as clean. The exemption is a property of a COMPLETE block, so an
    incomplete one degrades to prose here rather than to silence.

    That degradation is a SECOND line of defense, not the primary one. `emdash_substitute_hits`
    refuses such a file outright through `_unterminated_fence_line`, because a clean tail after
    an unclosed fence would otherwise still look clean. This helper is written so that a future
    caller which skips that check gets over-reporting rather than under-reporting, which is the
    safe direction for a ratchet.

    Split on "\\n" and NOT with `str.splitlines()`, which also breaks on U+2028 and would
    report every line after one of those off by one.
    """
    lines = text.split("\n")
    fenced: set[int] = set()
    open_index: int | None = None
    for index, line in enumerate(lines):
        if not _FENCE.match(line):
            continue
        if open_index is None:
            open_index = index
        else:
            fenced.update(range(open_index, index + 1))
            open_index = None
    if open_index is not None:
        # The unterminated marker itself is still a marker, so it carries no prose; its body
        # is deliberately left OUT of `fenced` and scanned.
        fenced.add(open_index)
    return [
        "" if index in fenced else _INLINE_SPAN.sub("", line)
        for index, line in enumerate(lines)
    ]


def style_swept_docs(*, repo: Path = REPO) -> list[str]:
    """The guarded documentation population: every TRACKED markdown path, minus four
    categories, as repo-relative strings.

    THE POPULATION COMES FROM `git ls-files`, NEVER FROM A FILESYSTEM WALK, and that is a
    correctness requirement rather than a preference. Both search tools available when this
    was written are wrong in opposite directions: the shell's wrapped grep silently DROPPED
    `templates/plan-template.md`, the highest-risk path in the sweep, and the agent-side
    search tool omits the whole `bible/` tree on a root search while silently INCLUDING
    gitignored content (`RESUME.md`, the root `plan.md`, nine `plan-*.ARCHIVED.md`: about 355
    lines). An unscoped recursive walk also reaches `.venv/lib/python3.12/site-packages`,
    which inflated one measurement from 2,406 to 5,696. Tracked-ness is the only definition
    of "ours" that neither over- nor under-counts, so `tests/test_doc_style_ratchet.py` pins
    that a known-gitignored path carrying the pattern is absent from this list.

    NEW DOCUMENTATION IS IN THE POPULATION BY DEFAULT. That default is what makes this a
    ratchet instead of a snapshot; the exclusions below are categories with reasons, never an
    enumeration of today's files.
    """
    listed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=str(repo), capture_output=True, text=True, check=True,
    ).stdout
    out: list[str] = []
    for rel in listed.split("\0"):
        if not rel or not rel.endswith(".md") or _is_style_sweep_excluded(rel):
            continue
        # Tracked AND still on disk. An index entry for a file deleted but not yet
        # committed would otherwise raise on read, turning a scan into an error.
        if (repo / rel).is_file():
            out.append(rel)
    return sorted(out)


@functools.cache
def _pinned_audit_rule_fields() -> dict[str, dict]:
    from m0.writ_m0.audit import cypher, rules, v1source

    corpus = cypher.parse_corpus(v1source.read_text(rules.CORPUS))
    return {node.props["rule_id"]: node.props for node in corpus.by_label("Rule")}


def _verified_rule_quotations(text: str) -> set[int]:
    """Verbatim generated corpus fields under their own rule IDs in M0 packets."""
    records = _pinned_audit_rule_fields()
    labels = {"Statement": "statement", "Trigger": "trigger", "V1 enforcement text": "enforcement"}
    quoted = set()
    record = {}
    for number, line in enumerate(text.split("\n"), start=1):
        if line.startswith("## "):
            record = records.get(line[3:], {})
        elif match := re.fullmatch(r"- \*\*([^:]+):\*\* (.+)", line):
            label, value = match.groups()
            if label in labels and record.get(labels[label]) == value:
                quoted.add(number)
    return quoted


def emdash_substitute_hits(
    *, docs: list[Path] | None = None, repo: Path = REPO
) -> list[tuple[Path | str, int]]:
    """(path, 1-based line) for every double-hyphen em-dash substitute in PROSE. Must be
    empty for the derived population, which is the ratchet.

    AN UNSCANNABLE FILE RAISES; IT NEVER RETURNS []. A fence that never closes is the one
    construct here that can suppress arbitrarily many lines, and the earlier toggle turned a
    single stray marker into a scanner that blanked the rest of the file, so a real violation
    in the tail returned [] and read as clean. Silence is the one failure mode this guard
    cannot have, so the file is refused loudly instead, with the opener's line in the message.

    WHY LOUD REFUSAL RATHER THAN SCANNING THE TAIL AS PROSE (both were on the table): an
    unterminated fence whose tail happens to be clean would still return [] under the
    scan-the-tail shape, so the defect would be invisible in exactly the case where nothing
    else flags it. Refusal is detectable from this function's own behavior for EVERY
    unterminated fence, not only the ones that happen to hide an occurrence. The cost, stated
    rather than hidden: the scan stops at the first unscannable file instead of reporting all
    of them, which is acceptable because the fix (close the fence) is unambiguous and is also
    the fix the markdown itself needs.

    CODE SPANS ARE EXEMPT BY PROPERTY, NOT BY A LIST ENTRY. Closed fenced blocks and inline
    spans are blanked before the scan, exactly as
    `hooks/scripts/writ-comms-output-gate.sh:96-98` already does for the reply channel. That
    is what exempts a doc which documents this very rule by quoting the pattern in backticks,
    with no exclusion entry and no staleness: the carve-out is a consequence of the rule, so
    every future doc gets it too.

    `docs` is a keyword so the scanner's precision can be pinned against synthetic files
    under `tmp_path`, the same parameterization `envelope_emitting_scripts(*, scripts_dir=)`
    uses. It also keeps the exemption tests independent of any live document's wording,
    which the standing directive against asserting on documentation prose requires.

    KNOWN LIMITS, stated rather than worked around. The population is markdown, so
    `writ.toml.example` is swept by this cycle but not guarded by it; widening to other
    extensions pulls in source comments and string literals, which are load-bearing. And
    only the double-hyphen substitute is scanned, not the em dash and en dash glyphs the
    runtime gate also refuses, because those two populations were never measured here.
    """
    if docs is None:
        docs = [repo / rel for rel in style_swept_docs(repo=repo)]
    findings: list[tuple[Path | str, int]] = []
    for doc in docs:
        text = Path(doc).read_text(encoding="utf-8", errors="replace")
        unterminated = _unterminated_fence_line(text)
        if unterminated is not None:
            raise ValueError(
                f"cannot scan {doc} for em-dash substitutes: the fence opened at line "
                f"{unterminated} never closes, so no line after it can be read as prose or "
                f"as code. Close the fence, or delete the stray marker; until then this file "
                f"cannot be certified clean and must not be reported as such."
            )
        # Audit packets quote the pinned corpus verbatim. Scan all surrounding
        # prose and preserve the existing refusal on malformed Markdown.
        quoted = set()
        if (_EMDASH_SUBSTITUTE.search(text) and Path(doc).parent == repo / "docs/audit/m0/rule-review"
                and re.fullmatch(r"batch-[0-9]+\.md", Path(doc).name)):
            quoted = _verified_rule_quotations(text)
        for number, line in enumerate(_prose_lines(text), start=1):
            if number not in quoted and _EMDASH_SUBSTITUTE.search(line):
                findings.append((doc, number))
    return sorted(findings, key=lambda finding: (str(finding[0]), finding[1]))


def route_tuples() -> list[tuple[str, str]]:
    """The live (method, path) set from the FastAPI app.

    Same derivation as `test_server_split_seam.py::_current_route_tuples`, which is where
    the frozen baseline is reviewed; that file keeps its baseline LIST as the review gate and
    no longer restates its length as a number.
    """
    from writ.server import app

    return sorted(
        (method, route.path)
        for route in app.routes
        for method in (getattr(route, "methods", None) or [""])
    )


# ── The write-gate regression population (plan.md dfacff61-23d5-474e-846c-2e2f0f0ea482) ──
#
# The cycle that shipped as e881c6d had four regressions from one cause: its Verification
# section listed the regression modules BY HAND, and the list omitted
# `tests/test_mode_infrastructure.py::TestModeCanWrite` and
# `tests/test_phase3_centralization.py::TestCanWrite`, the two modules whose entire subject
# is the can-write decision. Nothing could have noticed, because the population was not
# derived from the property. These three derivations derive it.
#
# TWO ARMS PLUS A UNION, and the split is mechanical rather than aesthetic. A caller wants
# the union: one list of files for one pytest process. The arms stay separately observable
# because the guards in `test_count_pin_discipline.py` get their discriminating power from
# that. Several modules match BOTH arms today, so in a single merged population a mutation
# that broke one whole arm's pattern set would leave those dual-matched modules in place,
# and a floor or witness assertion made against the merged set would still pass with half
# the population silently gone.
#
# THE PREDICATE IS AUTHORED; ONLY THE POPULATION IS DERIVED, which is the same distinction
# `_REFUSAL_PATTERNS` above already draws: a derivation derives the POPULATION from the
# source tree, and its predicate is code. So every authored alternative carries its own
# executable witness on a synthetic tree, and no alternative can be deleted silently.
#
# NO COUNT IS PINNED ANYWHERE. This population grows with every new test module, and a
# count pin on a growing population is the exact breakage this module exists to delete.
_CAN_WRITE_SURFACE = re.compile(r"_can_write_check|cmd_can_write|call_can_write|can-write")
_WRITE_GATE_HOOKS = re.compile(
    r"writ-bash-write-gate|pre-write-check|writ-state-write-gate|writ-pre-write-dispatch"
)


def _matching_test_modules(pattern: re.Pattern[str], tests_dir: Path) -> list[str]:
    """Collected test modules whose RAW text matches, as sorted relative POSIX paths.

    RAW TEXT: comments are not blanked and docstrings are not stripped, and the polarity is
    inverted from every other scanner in this module. CHECK 1, CHECK 2, CHECK 3 and the
    style ratchet report VIOLATIONS, where a comment match is a false alarm that blocks a
    correct change, which is why `_refusal_markers` and `_blanked_source` exist for them.
    This population SELECTS TESTS TO RUN: a false positive costs a few seconds of runtime,
    a false negative costs a shipped regression, and four shipped regressions are the reason
    these derivations exist. So `_blanked_source` is deliberately NOT reused here, and
    `test_count_pin_discipline.py::TestCommentAndDocstringMentionsCountTowardMembership`
    holds that decision as an executable assertion rather than as prose.

    `rglob`, NOT `glob`. `pyproject.toml` sets no `testpaths` and no `python_files`, so
    pytest collects on the default `test_*.py` pattern, which reaches the two test
    sub-packages (`tests/firedrill/`, `tests/plugin/`). Narrowing to `glob` is a
    one-character edit that silently drops both while leaving 60-odd members in place, so
    non-emptiness, the synthetic per-pattern cases and the import oracle would all stay
    green; the subdirectory floor is the only guard that sees it.

    `test_*.py` is also what keeps this file OUT of its own populations, structurally rather
    than through an exclusion entry: `_inventory.py` is not a module pytest collects, so the
    file that defines the patterns cannot be pulled in by defining them. Non-test helpers
    under `tests/` are excluded by that same glob even when they name a pattern
    (`tests/firedrill/_census.py` names `writ-state-write-gate` twice).

    Paths come back relative to `tests_dir.parent`, so the default yields the repo-relative
    `tests/test_bash_write_gate.py` that a caller can paste straight into a pytest
    invocation, and a synthetic tree under `tmp_path` still yields a readable relative path
    instead of raising on a directory outside the repo.
    """
    root = Path(tests_dir).parent
    return sorted(
        path.relative_to(root).as_posix()
        for path in Path(tests_dir).rglob("test_*.py")
        if pattern.search(path.read_text(encoding="utf-8", errors="replace"))
    )


def can_write_surface_modules(*, tests_dir: Path = TESTS) -> list[str]:
    """Test modules that name the can-write decision surface.

    FOUR AUTHORED ALTERNATIVES, and they name the real surface rather than a guess at it:
    `writ/session/gates.py` holds the single decision function `_can_write_check` (whose
    docstring says it is "Used by both cmd_can_write (CLI) and /pre-write-check (HTTP
    endpoint)"), `cmd_can_write` in the same module is the CLI entry,
    `writ/session/cli_dispatch.py` registers the `can-write` subcommand, and
    `tests/fixtures/session_state.py` exposes `call_can_write` as the shared in-process
    caller.

    THIS ARM HAS AN INDEPENDENT ORACLE, and the hook arm cannot have one. Fixtures here are
    imported by name per module rather than registered in a root conftest, which
    `tests/fixtures/session_state.py` states as this repo's convention, so the dependency is
    carried by a resolvable import statement.
    `test_count_pin_discipline.py::_call_can_write_importers` therefore witnesses membership
    by resolving `ast.ImportFrom` nodes, a mechanism this regex does not share, instead of
    restating the scan it checks.

    THE RESIDUAL HOLE, stated because nothing in the derivation keeps it closed: a test that
    reached the gate through a fixture whose name matches no alternative would be a FALSE
    NEGATIVE. Measured when this was written, the hole is empty: `tests/conftest.py`,
    `tests/plugin/conftest.py` and `tests/firedrill/conftest.py` define no can-write fixture.

    `tests_dir` is a keyword for the reason `envelope_emitting_scripts(*, scripts_dir=)` and
    `style_swept_docs(*, repo=)` give: the precision of the matching gets pinned per
    alternative against synthetic fixtures under `tmp_path`, never against a real module's
    current wording.
    """
    return _matching_test_modules(_CAN_WRITE_SURFACE, tests_dir)


def write_gate_hook_modules(*, tests_dir: Path = TESTS) -> list[str]:
    """Test modules that name a write-gate hook script or the endpoint one of them calls.

    `writ-pre-write-dispatch` is a MEASURED correction to the three-string set an earlier
    hand scan used, not a defensive addition. It is the PreToolUse hook Claude Code invokes
    on every Write and Edit, 26 test modules name it, and fifteen of those were in neither
    recorded scan, including `tests/test_pre_write_dispatch_line_split.py` and
    `tests/test_debug_gating.py`: precisely the modules a write-gate change should run.
    With it, the union reconciles with the recorded measurement of 71 modules, which the
    three-string set does not (it gives 56).

    TWO CANDIDATE DERIVATIONS FOR THIS PREDICATE WERE REJECTED, both wrong in a way that
    reads as rigorous:

    1. Derive the names from `hooks/hooks.json` matchers containing `Write`, `Edit` or
       `NotebookEdit`. Wrong direction twice over: a matcher describes the TOOL, not whether
       the script consults a write decision, so it admits `validate-design-doc.sh`,
       `validate-test-file.sh` and `pre-validate-file.sh` while MISSING
       `writ-bash-write-gate.sh`, which is registered on `Bash`. The population would blur
       from "the write gate" to "anything on the write path" and still lose the arm's first
       member.
    2. Derive them from hook source naming the CLI subcommand or the route
       (`hooks/scripts/*.sh` matching `can-write` or `pre-write-check`). That yields
       `writ-bash-write-gate.sh` and `writ-pre-write-dispatch.sh` only, and drops
       `writ-state-write-gate.sh`, which decides Write and Edit refusals with its own logic
       and never names the can-write surface. Under-inclusion is the failure mode these
       derivations exist to remove.

    NO ORACLE IS POSSIBLE FOR THIS ARM, and saying so is better than dressing up a
    tautology. Test modules reach these hook scripts by spawning a path built from a string,
    so the only machine-readable trace of that dependency IS the string this scan looks for.
    An assertion written with the same regex would restate it. A floor is the strongest
    instrument available here, which is why the directory floor exists and why each
    alternative is witnessed separately on a synthetic tree instead.

    A WITNESS FLOOR MADE OF REAL MODULE NAMES was rejected on measurement: the natural
    witness for `writ-state-write-gate` is `tests/test_gate_token_protection.py`, whose
    docstring also names `writ-bash-write-gate`, so dropping the state-gate alternative
    would leave that witness in the population and the floor would pass. Each synthetic
    fixture names exactly one alternative, so it has no such masking.
    """
    return _matching_test_modules(_WRITE_GATE_HOOKS, tests_dir)


def write_gate_regression_modules(*, tests_dir: Path = TESTS) -> list[str]:
    """The caller-facing population: every test module a write-gate change should run.

    A SET UNION OF THE TWO ARMS, never a third regex combining all eight alternatives. The
    merged regex returns the same members today and would silently diverge the moment either
    arm changed, so this is computed FROM the arms and
    `test_count_pin_discipline.py::TestUnionEqualsTheSetUnionOfBothArms` pins the
    RELATIONSHIP rather than a number. That contract earns its place: a union that quietly
    returned a single arm passes non-emptiness, passes every synthetic per-pattern case and
    passes the import oracle, so nothing else would see it.

    The union exists so a caller never has to know there are two arms. One line:

        .venv/bin/python -c "import tests._inventory as inv; print(' '.join(inv.write_gate_regression_modules()))"

    WHAT THIS CANNOT DO, stated rather than implied: nothing here forces a future plan to
    CALL it, and a derivation whose only consumer is a plan's prose is dead code. What it
    does is make the population self-defending, so the answer cannot be silently narrow when
    it IS called, and make the call one line so a hand-written list has no excuse. The teeth
    are the four guards in `test_count_pin_discipline.py` (per-pattern precision, the import
    oracle, the subdirectory floor, the union contract), not enforcement.
    """
    return sorted(
        set(can_write_surface_modules(tests_dir=tests_dir))
        | set(write_gate_hook_modules(tests_dir=tests_dir))
    )


# ── Exec-boundary payload census (plan.md dfacff61-23d5-474e-846c-2e2f0f0ea482) ──
#
# The ADR's own census rotted in one cycle: it claimed "one other site with this
# shape" and "every other match passes its payload on stdin or passes bounded
# values", and verification found both halves false. This derivation replaces the
# prose with a MECHANISM: a payload-derived value is one that flows from the hook's
# payload interface (the identifiers `load_hook_env` defines, `HOOK_ENVELOPE` /
# `HOOK_COMMAND` / `HOOK_FILE_PATH`, plus any variable a script assigns from a bare
# `$(cat)` of its own stdin) into a `python3` invocation's argv or env, directly or
# through a chain of ordinary bash assignments. `tests/test_exec_boundary_census.py`
# holds the population found here against an authored MAP of site to (status,
# reason), so a site that disappears, or a `fixed` entry the detector still sees
# crossing, reddens that test rather than this one.
_EXB_PY3_TOKEN = re.compile(r"(?<![\w./-])python3(?![\w.-])")
_EXB_HEREDOC_MARK = re.compile(r"<<-?\s*(?P<q>['\"]?)(?P<delim>\w+)(?P=q)")
_EXB_BARE_CAT_ASSIGN = re.compile(
    r"^\s*(?:local\s+|export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)=\$\(\s*cat\s*\)\s*$"
)
_EXB_ASSIGN_TARGETS = re.compile(
    r"(?:^\s*|[;&|(]\s*|&&\s*|\|\|\s*)(?:local\s+|export\s+)?"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?:\+?=(?!=))"
)
_EXB_PRINTF_V = re.compile(r"\bprintf\s+-v\s+(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b")
_EXB_MAPFILE = re.compile(r"\bmapfile\s+(?:-t\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\b")
_EXB_PIPE_SEP = re.compile(r"(?<!\|)\|(?!\|)")
# The three names `load_hook_env` defines that carry MODEL-CONTROLLED, unbounded
# text: the whole envelope, the Bash command, and the resolved write path. The
# other names that function sets (HOOK_SESSION_ID, HOOK_TOOL_NAME, ...) are
# internally bounded (session ids are capped at 128 characters) and are not roots.
_EXB_PAYLOAD_ROOTS = ("HOOK_ENVELOPE", "HOOK_COMMAND", "HOOK_FILE_PATH")


def _exb_var_ref(name: str) -> re.Pattern[str]:
    return re.compile(r"\$\{?" + re.escape(name) + r"\b")


def _exb_payload_roots(source: str) -> set[str]:
    roots = {n for n in _EXB_PAYLOAD_ROOTS if _exb_var_ref(n).search(source)}
    for line in source.split("\n"):
        m = _EXB_BARE_CAT_ASSIGN.match(line)
        if m:
            roots.add(m.group("name"))
    return roots


def _exb_assignment_targets(line: str) -> set[str]:
    """Every variable NAME a single line assigns, across the three assignment
    shapes this tree actually uses: `NAME=...`, `printf -v NAME`, `mapfile NAME`.
    Anchored so a python source line living INSIDE a `-c "..."` string (`data =
    json.loads(raw)`, indented, `=` surrounded by spaces) never matches: bash
    assignment has no space before `=`, and the `^` branch requires the name at
    the line's own start (after only whitespace), which an indented python
    statement is not.
    """
    names = {m.group("name") for m in _EXB_ASSIGN_TARGETS.finditer(line)}
    names |= {m.group("name") for m in _EXB_PRINTF_V.finditer(line)}
    names |= {m.group("name") for m in _EXB_MAPFILE.finditer(line)}
    return names


def _exb_dash_c_span_end(lines: list[str], start: int) -> int:
    """The last line of a (possibly multi-line) double-quoted argument opened at
    `lines[start]`: extends while the accumulated text carries an ODD count of
    unescaped `"`, the same continuation `_emission_end` above tracks for a
    `python3 -c` block. A no-op (`end == start`) when the line's own quotes
    already balance, so calling this unconditionally on every assignment-opening
    line is safe."""
    text = lines[start]
    end = start
    last = len(lines) - 1
    while len(re.findall(r'(?<!\\)"', text)) % 2 == 1 and end < last:
        end += 1
        text += "\n" + lines[end]
    return end


def _exb_assignment_spans(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end) 0-based indices for every assignment STATEMENT. `end` extends
    past `start` only when that line itself opens an assignment (so an unrelated
    multi-line quote elsewhere in the file can never merge two unrelated spans)."""
    spans: list[tuple[int, int]] = []
    n = len(lines)
    i = 0
    while i < n:
        end = _exb_dash_c_span_end(lines, i) if _exb_assignment_targets(lines[i]) else i
        spans.append((i, end))
        i = end + 1
    return spans


def _exb_derived_vars(source: str, roots: set[str]) -> set[str]:
    """Transitive closure over assignment statements: a name joins the derived set
    when its OWN assignment statement (its opening line, plus any `-c "..."`
    continuation it opens) references a root or an already-derived name. Iterates
    to a fixed point, so a value copied through several plain assignments is still
    traced -- this tree's own write door needs it: `writ-pre-write-dispatch.sh`'s
    `DISPATCH_BLOB` reads `$CHECK_BODY`, itself three assignments removed from the
    `STDIN_DATA` root (`STDIN_DATA` -> `PARSED_INPUT` -> `_PARSE_LINES` ->
    `CHECK_BODY`), not one.
    """
    lines = source.split("\n")
    spans = _exb_assignment_spans(lines)
    derived: set[str] = set()
    changed = True
    while changed:
        changed = False
        watched = roots | derived
        if not watched:
            break
        watched_re = re.compile(
            r"\$\{?(?:" + "|".join(re.escape(w) for w in sorted(watched, key=len, reverse=True)) + r")\b"
        )
        for start, end in spans:
            names: set[str] = set()
            for ln in lines[start:end + 1]:
                names |= _exb_assignment_targets(ln)
            names -= watched
            if not names:
                continue
            text = "\n".join(lines[start:end + 1])
            if watched_re.search(text) and not names <= derived:
                derived |= names
                changed = True
    return derived


def _exb_trim_before_pipe(text: str) -> str:
    """Drop everything up to and including the LAST single `|` in `text`: a value
    piped INTO python3 (`echo "$HOOK_ENVELOPE" | python3 -c "..."`) crosses to
    `echo`'s argv, not python3's, and is a different site with a different fix."""
    matches = list(_EXB_PIPE_SEP.finditer(text))
    if not matches:
        return text
    return text[matches[-1].end():]


def _exb_heredoc_skip(lines: list[str], body_start: int, delim: str) -> int:
    """The index AFTER a heredoc's terminator line. Applied to EVERY heredoc this
    scan meets, quoted or not: a heredoc body is the payload's STDIN destination,
    which the ADR treats as the unbounded, safe channel regardless of what it
    interpolates, so this derivation does not descend into it looking for a nested
    crossing (a documented limit, not an oversight -- see the module return value's
    docstring)."""
    j = body_start
    while j < len(lines) and lines[j].strip() != delim:
        j += 1
    return j + 1


def exec_boundary_payload_sites(*, scripts_dir: Path = HOOK_SCRIPTS_DIR) -> dict[str, dict[str, object]]:
    """Every `python3` invocation in `scripts_dir` whose ARGV or ENV carries a
    payload-derived value, as `"<script>:<line>"` -> `{"script", "line", "text"}`.

    `text` is the exact span this scan DECIDED on: the composed `before + after`
    the watched-variable search ran against, with `before` already trimmed at the
    last pipe. A caller anchoring on a crossing's own code checks its anchor
    against that, never against a fresh read of the file, so a mention of the
    retired transport in a COMMENT cannot satisfy an anchor: comment lines never
    reach this composition at all.

    `scripts_dir` is a keyword for the reason `envelope_emitting_scripts(*,
    scripts_dir=)` gives: the detector's precision is pinned against synthetic
    fixtures under `tmp_path` in `tests/test_exec_boundary_census.py`, never against
    a real script's current wording. Call it a second time with `scripts_dir=REPO /
    "bin" / "lib"` to reach `common.sh`, which sits outside `hooks/scripts/` (the
    ADR's own census sentence was scoped to that directory and missed
    `common.sh:1811` for exactly that reason); the two calls are never merged
    inside this function; a caller wanting both composes the two dicts.

    KNOWN LIMIT, stated rather than worked around: a value that crosses only
    inside an UNQUOTED heredoc's own nested command substitution is not traced,
    because every heredoc body here is skipped uniformly regardless of quoting
    (see `_exb_heredoc_skip`).

    THE EXAMPLE THIS PARAGRAPH USED TO NAME IS GONE, and the retirement is the
    point rather than housekeeping. It named `writ-memory-policy-guard.sh`'s
    inner `python3 -c "...sys.argv[1]..." "$CONTENT"`, spliced into an outer
    `<<PY` body, and said the site was catalogued in the census by file:line
    because this derivation could not see it. That splice was a LIVE
    decision-flipping fail-open (an oversized memory write allowed silently),
    and it has been removed: the content now goes on a pipe and the program to
    `bin/lib/memory-policy-scan.py`. Naming a fixed site as the standing example
    of an open limit is how a docstring starts arguing the opposite of the truth,
    so the limit keeps its statement and loses its instance.

    The limit is no longer the only thing standing between that shape and a
    green run either: `nested_program_splice_sites` below DERIVES exactly this
    mechanism (an unquoted interpreter heredoc whose body interpolates), which is
    what a hand-catalogued file:line could never do. The two derivations are
    deliberately separate: this one answers "does a payload cross an exec
    boundary", that one answers "does bash rewrite the program before the
    interpreter reads it", and a site can be either without being both.
    """
    sites: dict[str, dict[str, object]] = {}
    for path in sorted(Path(scripts_dir).glob("*.sh")):
        source = path.read_text(encoding="utf-8", errors="replace")
        lines = source.split("\n")
        roots = _exb_payload_roots(source)
        if not roots:
            continue
        watched = sorted(roots | _exb_derived_vars(source, roots), key=len, reverse=True)
        if not watched:
            continue
        watched_re = re.compile(r"\$\{?(?:" + "|".join(re.escape(w) for w in watched) + r")\b")
        n = len(lines)
        i = 0
        while i < n:
            text = lines[i]
            end = i
            while text.endswith("\\") and end < n - 1:
                end += 1
                text = text[:-1] + " " + lines[end]
            if text.lstrip().startswith("#"):
                i = end + 1
                continue
            py_match = _EXB_PY3_TOKEN.search(text)
            heredoc = _EXB_HEREDOC_MARK.search(text)
            if heredoc and (not py_match or py_match.start() < heredoc.start()):
                if py_match:
                    before = _exb_trim_before_pipe(text[:py_match.start()])
                    after = text[py_match.start():heredoc.start()]
                    if watched_re.search(before + after):
                        sites[f"{path.name}:{i + 1}"] = {
                            "script": path.name,
                            "line": i + 1,
                            "text": before + after,
                        }
                i = _exb_heredoc_skip(lines, end + 1, heredoc.group("delim"))
                continue
            if py_match:
                span_end = _exb_dash_c_span_end(lines, end)
                before = _exb_trim_before_pipe(text[:py_match.start()])
                after = text[py_match.start():]
                if span_end != end:
                    after += "\n" + "\n".join(lines[end + 1:span_end + 1])
                if watched_re.search(before + after):
                    sites[f"{path.name}:{i + 1}"] = {
                        "script": path.name,
                        "line": i + 1,
                        "text": before + after,
                    }
                i = span_end + 1
                continue
            i = end + 1
    return sites


# ── Nested-program splice sites (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# The mechanism the memory-policy-guard cycle removes: an UNQUOTED interpreter heredoc
# (`python3 <<PY`, not `<<'PY'`) whose BODY bash itself expands before python ever starts,
# because an unquoted heredoc delimiter undergoes the same expansions as double-quoted
# text. A `$(...)` inside the body is a nested command substitution spliced into the
# outer program's TEXT (the live bug this cycle fixes, `writ-memory-policy-guard.sh:52`
# and `:71`); a bare `$VAR` or `${VAR}` is the LATENT hazard the plan names but does not
# ship a fix for, because no shipped pattern contains one today. Both are the same
# MECHANISM -- text the shell rewrites before the interpreter reads it -- so one detector
# finds both.
#
# ENUMERATED BY HAND FIRST, then derived, matching this module's own convention
# (`can_write_surface_modules`'s docstring states the same discipline): `hooks/scripts/*.sh`
# holds exactly three unquoted `python3 <<DELIM` sites whose body interpolates --
# `writ-memory-policy-guard.sh` lines 52 and 71 (both fixed this cycle) and
# `writ-pressure-audit.sh:19` (recorded, not fixed; see the map in
# `tests/test_exec_boundary_census.py`). `bin/lib/*.sh` holds none. MEASURED (not
# reasoned): running this derivation over both roots before this cycle's implementation
# lands returns exactly those three keys and nothing else.
_NPS_HEREDOC_MARK = re.compile(r"<<-?\s*(?P<q>['\"]?)(?P<delim>\w+)(?P=q)")
_NPS_PY_TOKEN = re.compile(r"(?<![\w./-])python3(?![\w.-])")
# A `${`, a `$(`, a backtick, or a bare `$VAR` (a `$` immediately followed by an
# identifier-starting character). Deliberately NOT a bare trailing `$`: bash cannot start
# an expansion on a `$` with nothing after it, so it survives an unquoted heredoc
# unchanged, and a detector that flagged it would report a hazard that cannot fire --
# exactly the distinction the plan draws between the live splice and the latent one.
_NPS_INTERPOLATION = re.compile(r"\$\{|\$\(|`|\$[A-Za-z_][A-Za-z0-9_]*")


def nested_program_splice_sites(*, scripts_dir: Path = HOOK_SCRIPTS_DIR) -> dict[str, dict[str, object]]:
    """Every unquoted interpreter heredoc whose body interpolates, as `"<script>:<line>"`
    -> `{"script", "line", "text"}`, the line being the heredoc's OPENING line (where
    `python3` and `<<DELIM` both appear on the same logical line), not a line inside the
    body.

    `text` is the opening line plus the whole body, because the INTERPOLATION lives in
    the body: a record carrying only the opening line could never let a caller anchor on
    the splice its own prose is about.

    `scripts_dir` is a keyword for the reason `exec_boundary_payload_sites(*,
    scripts_dir=)` gives: the detector's precision is pinned against synthetic fixtures
    under `tmp_path` in `tests/test_exec_boundary_census.py`, never against a real
    script's current wording. Call it a second time with `scripts_dir=REPO / "bin" /
    "lib"` to cover that root too; the two calls are never merged inside this function,
    matching `exec_boundary_payload_sites`'s own split.

    A HEREDOC WHOSE DELIMITER IS QUOTED (`<<'PY'`, `<<"PY"`) IS NEVER FLAGGED, no matter
    what its body contains: bash does not expand anything inside a quoted heredoc, so a
    `$(` or `$VAR` there is inert text, exactly as it would be inside a single-quoted
    string. This is the same distinction `_exb_heredoc_skip` above states it does NOT
    need to draw, because that derivation skips every heredoc body uniformly regardless
    of quoting; this one exists BECAUSE the quoting is exactly what matters here.

    ONLY A `python3` INVOCATION IS IN SCOPE. The population this cycle enumerated by
    hand is three `python3 <<DELIM` sites and nothing else; widening to every
    interpreter this tree might one day heredoc into is unmeasured and left for that
    day, matching `can_write_surface_modules`'s own "residual hole, stated because
    nothing keeps it closed" discipline.
    """
    sites: dict[str, dict[str, object]] = {}
    for path in sorted(Path(scripts_dir).glob("*.sh")):
        lines = _blanked_lines(path.read_text(encoding="utf-8", errors="replace"))
        n = len(lines)
        i = 0
        while i < n:
            line = lines[i]
            heredoc = _NPS_HEREDOC_MARK.search(line)
            if heredoc and _NPS_PY_TOKEN.search(line):
                delim = heredoc.group("delim")
                quoted = bool(heredoc.group("q"))
                body_start = i + 1
                j = body_start
                while j < n and lines[j].strip() != delim:
                    j += 1
                body = "\n".join(lines[body_start:j])
                if not quoted and _NPS_INTERPOLATION.search(body):
                    sites[f"{path.name}:{i + 1}"] = {
                        "script": path.name,
                        "line": i + 1,
                        "text": line + "\n" + body,
                    }
                i = j + 1
                continue
            i += 1
    return sites


# ── Daemon-starting hooks (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# The production side of the daemon-leak cycle. A hook that can reach a daemon launch and
# does not consult `WRIT_NO_AUTOSTART` will spawn a real daemon on whatever WRIT_PORT it
# was handed, which is how a throwaway port ends up squatted by a live daemon for hours.
#
# TWO LAUNCH SHAPES, and they are mechanisms rather than names: the shared flock-guarded
# entry point `writ_ensure_server` (`scripts/lib/writ-server-lib.sh`), and a bare
# `nohup ... serve`, which is what that entry point does internally and what a hook would
# have to write for itself to bypass it.
#
# THE SCOPE BOUNDARY `hooks/scripts/` IS STRUCTURAL, NOT AN EXEMPTION LIST. Those are the
# scripts Claude Code invokes automatically on events, so a launch there fires without
# anybody asking for it; `scripts/bootstrap.sh` and `scripts/ensure-server.sh` exist
# BECAUSE an operator asked for a daemon, and guarding them would break their only job.
#
# ENUMERATED BY HAND FIRST, then derived, the discipline `can_write_surface_modules`
# states: the population today is `writ-rag-inject.sh` (guarded, the check on line 48)
# and `session-start-bootstrap.sh` (its `writ_ensure_server` on line 107 was the unguarded
# one this cycle closed). `writ-worktree-safety.sh` and `writ-bash-write-gate.sh` both
# name `nohup` in a wrapper-prefix table and neither can launch anything, which is why the
# `nohup` alternative requires a `serve` token on the same command.
_DSH_LAUNCH_PATTERNS = (
    re.compile(r"\bwrit_ensure_server\b"),
    re.compile(r"\bnohup\b.*\bserve\b"),
)
_DSH_GUARD = re.compile(r"\bWRIT_NO_AUTOSTART\b")
_DSH_IF = re.compile(r"^\s*if\b")
_DSH_ELIF = re.compile(r"^\s*elif\b")
_DSH_ELSE = re.compile(r"^\s*else\b")
_DSH_FI = re.compile(r"^\s*fi\b")


def _dsh_launch_match(block: str) -> re.Match[str] | None:
    for pattern in _DSH_LAUNCH_PATTERNS:
        match = pattern.search(block)
        if match:
            return match
    return None


def _dsh_guard_verdict(source: str) -> bool | None:
    """None when this script cannot reach a daemon launch; otherwise whether EVERY launch
    it can reach is conditioned on `WRIT_NO_AUTOSTART`.

    THE GUARD IS READ AS A MECHANISM, NOT AS A MENTION OF THE NAME. A launch counts as
    guarded when an OPEN `if`/`elif` condition around it tests the variable, or when the
    variable is tested earlier in the launch's own command list (the one-line
    `[ -z "${WRIT_NO_AUTOSTART:-}" ] && writ_ensure_server` shape). Naming the variable in
    a comment cannot satisfy it: whole-line comments are blanked by `_blanked_lines`, and a
    trailing comment sits AFTER the launch token, where this predicate does not look. An
    `else` branch clears the condition it belongs to rather than inheriting it, because a
    launch reached only when the guard IS set is the opposite of guarded.

    Command spans come from `_emission_end`, so a launch on the third line of a
    backslash-continued command (`writ-rag-inject.sh` writes it that way) is found, and
    the `if` bookkeeping is not thrown off by shell keywords appearing inside a heredoc
    body or a `python3 -c "..."` block.

    KNOWN OVER-REPORTING, MEASURED rather than reasoned, and stated in the direction it
    really fails. A launch token inside a heredoc BODY is matched, not skipped:
    `_emission_end` folds the body into the same block as the command that opens it and
    this scan searches the whole block, so an inert `nohup something serve --port 1 &`
    sitting in a python string inside `<<'PY'` is classified as a real launch and, having
    no conditional around it, reads as UNGUARDED. Measured against a synthetic script:
    `{'probe-heredoc.sh': False}`, and the same for a `writ_ensure_server` token in the
    same position. An earlier revision of this paragraph claimed the opposite ("not seen
    at all"), which was wrong in the more dangerous direction: it promised a MISS where
    the code produces a FALSE POSITIVE.

    The real population is unaffected today, because both of its entries carry a genuine
    launch and both read True, so this is a false-positive surface for a FUTURE hook
    rather than a live miscount.
    `tests/test_daemon_leak_guard.py::TestDaemonStartingHooksReadsIntoHeredocBodies` pins
    the behaviour so the next person to add an interpreter heredoc meets a documented
    property instead of a mystery red. Teaching the walk to genuinely skip a quoted
    heredoc body is a change to the block scan itself, which this cycle's plan does not
    cover.
    """
    lines = _blanked_lines(source)
    conditions: list[str] = []
    verdicts: list[bool] = []
    index = 0
    while index < len(lines):
        end = _emission_end(lines, index)
        block = "\n".join(lines[index:end + 1])
        opening = lines[index]
        match = _dsh_launch_match(block)
        if match:
            verdicts.append(
                bool(_DSH_GUARD.search(block[:match.start()]))
                or any(_DSH_GUARD.search(condition) for condition in conditions)
            )
        if _DSH_IF.match(opening):
            conditions.append(block)
        elif conditions and _DSH_ELIF.match(opening):
            conditions[-1] = block
        elif conditions and _DSH_ELSE.match(opening):
            conditions[-1] = ""
        elif conditions and _DSH_FI.match(opening):
            conditions.pop()
        index = end + 1
    if not verdicts:
        return None
    return all(verdicts)


def daemon_starting_hooks(*, scripts_dir: Path = HOOK_SCRIPTS_DIR) -> dict[str, bool]:
    """Every hook script that can reach a daemon launch, mapped to whether that launch
    consults `WRIT_NO_AUTOSTART`.

    A MAP, NOT A BOOLEAN OVER THE TREE, and that is the load-bearing choice. A hook that
    DECAYS (keeps its launch, loses its guard) stays in the population with a False value
    and fails the completeness assertion by name, where a whole-tree AND would report the
    same red for any cause and a filtered list of "the unguarded ones" would let a hook
    drop out of the population silently by losing its launch instead of gaining a guard.

    `scripts_dir` is a keyword for the reason `envelope_emitting_scripts(*, scripts_dir=)`
    gives: the derivation's precision is pinned against synthetic fixtures under
    `tmp_path` in `tests/test_daemon_leak_guard.py`, never against the real tree's current
    wording alone. That module also asserts this map NON-EMPTY against the real
    `hooks/scripts/`, because a derivation that silently returned `{}` would make the
    completeness assertion beside it pass on any tree.
    """
    out: dict[str, bool] = {}
    for path in sorted(Path(scripts_dir).glob("*.sh")):
        verdict = _dsh_guard_verdict(path.read_text(encoding="utf-8", errors="replace"))
        if verdict is not None:
            out[path.name] = verdict
    return out


# ── Raw Bash tokenizer sites (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# `shlex.split(text, posix=False)` ends a token at the closing quote of a span that
# started it, so one shell word arrives as two tokens and every consumer downstream reads
# a fragment. `writ/session/bash_tokens.py` calls itself SINGLE SOURCE but never calls
# shlex: it post-processes an already-split list, so the RAW call is duplicated in both
# hooks OUTSIDE the mirror markers, where the mirror tests cannot see it.
#
# KEYED ON THE CALL, NOT ON A SCRIPT NAME. The population is every hook script that makes
# the call at all, and the value is whether EVERY such call is wrapped. A hook that keeps
# its call and loses the wrap reads False and fails by name.
#
# WHOLE-LINE COMMENTS ARE BLANKED, because both hooks DESCRIBE the call in prose several
# times (writ-bash-write-gate.sh names it on lines 553, 1101 and 1328) and a mention is
# not a call.
#
# KNOWN FAIL-CLOSED LIMIT, stated in the direction it really fails: the wrap must be on
# the SAME line as the call. A call broken across lines reads as UNWRAPPED, which reports
# a False for a site that may be correct. That is a demand to look, never a silent pass,
# and both production call sites are written on one line for exactly this reason.
#
# A MENTION IN A DOCSTRING IS NOT A CALL EITHER, and blanking `#` comments does not reach
# one. The shared MIRROR block documents the very defect this guard exists for, so its
# `rejoin_glued_words` docstring SHOWS the raw call three times (`writ-bash-write-gate.sh`
# lines 1541, 1546 and 1548; `writ-worktree-safety.sh` 398, 403 and 405). Those lines are
# python string data, not `#` comments, so the comment blanking above leaves them standing
# and BOTH hooks read False while both real call sites are correctly wrapped. MEASURED,
# which is why this is written as a mechanism and not as a list of line numbers.
#
# SO THE PREDICATE READS CODE THROUGH `ast`, the standard `python_shlex_split_callers`
# below already sets ("so the call SHAPE is what counts"). The hooks' python lives inside
# `python3 <<'PY'` heredocs, so each body is extracted, parsed, and every STRING LITERAL
# it contains becomes a PROSE span; a regex match inside a prose span is a mention and is
# skipped. Shell cannot call `shlex.split` at all, so scoping to python bodies loses no
# real call site.
#
# EXCLUDING THE MIRROR SPAN WOULD HAVE BEEN THE WRONG FIX, and the reason is measured
# rather than argued: the zero-import contract holds for the standalone module
# `writ/session/bash_tokens.py`, NOT for the two pasted hook copies. In
# `writ-bash-write-gate.sh` the heredoc opens at line 1166, its first line is
# `import os, re, shlex, sys`, and the mirror block runs INSIDE that same program, so
# `shlex` is in scope there at runtime and a real call added inside the markers would
# execute normally. Skipping the span would convert today's false POSITIVE into a
# permanent blind spot, which is the worse direction.
#
# FAIL-CLOSED AT EVERY UNCERTAINTY, stated in the direction it really fails: a heredoc
# body that does not parse as python contributes NO prose spans, so every match inside it
# counts as a CALL and the script reads False. A guard that cannot tell demands a look; it
# never passes quietly. `_blanked_lines` is REUSED here (never modified: five other guards
# call it and its docstring pins line-number stability) to find heredoc OPENERS, because
# an opener named inside a comment hijacks the scan otherwise. MEASURED: the prose at
# `writ-bash-write-gate.sh` line 220 names `cat <<'EOF' > docs/notes.txt`, and scanning
# raw lines started a body there that swallowed the rest of the file, leaving the real
# program unparsed and both verdicts False for the wrong reason.
_BTS_CALL = re.compile(r"shlex\.split\(")
_BTS_WRAP = "rejoin_glued_words("
_BTS_HEREDOC = re.compile(r"<<-?\s*(?P<q>['\"]?)(?P<word>[A-Za-z_][A-Za-z0-9_]*)(?P=q)")


def _bts_python_bodies(source: str) -> list[tuple[str, int]]:
    """(body text, index of the body's FIRST line) for every heredoc in `source`.

    Openers are looked for in the COMMENT-BLANKED view and bodies are sliced from the RAW
    one, so a documented opener cannot start a body while a real body keeps its exact
    text. Both delimiter spellings are accepted (`<<'PY'` in the hooks, bare `<<PY` in the
    synthetic fixtures) and an unterminated heredoc simply runs to end of file.
    """
    lines = source.split("\n")
    openers = _blanked_lines(source)
    bodies: list[tuple[str, int]] = []
    i = 0
    while i < len(lines):
        match = _BTS_HEREDOC.search(openers[i])
        if match is None:
            i += 1
            continue
        word = match.group("word")
        start = i + 1
        end = start
        while end < len(lines) and lines[end].strip() != word:
            end += 1
        bodies.append(("\n".join(lines[start:end]), start))
        i = end + 1
    return bodies


def _bts_prose_spans(source: str) -> dict[int, list[tuple[int, int]]]:
    """Line index -> the (start col, end col) ranges on it that are python STRING DATA.

    Only bodies that PARSE contribute, which is the fail-closed half: an unparsed body
    yields nothing here, so its mentions count as calls.
    """
    spans: dict[int, list[tuple[int, int]]] = {}
    for body, offset in _bts_python_bodies(source):
        try:
            tree = ast.parse(body)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
                continue
            if node.end_lineno is None:
                continue
            for lineno in range(node.lineno, node.end_lineno + 1):
                low = node.col_offset if lineno == node.lineno else 0
                high = node.end_col_offset if lineno == node.end_lineno else sys.maxsize
                spans.setdefault(offset + lineno - 1, []).append((low, high))
    return spans


def _bts_verdict(source: str) -> bool | None:
    """None when this script never calls shlex.split; otherwise whether EVERY call it
    makes is nested inside a rejoin_glued_words(...) call on the same line.

    A match that sits inside a `#` comment or inside a python string literal is a MENTION
    and does not enter the verdict at all, so a script that only DESCRIBES the call stays
    out of the population rather than reading False.
    """
    spans = _bts_prose_spans(source)
    verdicts: list[bool] = []
    for index, line in enumerate(_blanked_lines(source)):
        for match in _BTS_CALL.finditer(line):
            if any(low <= match.start() < high for low, high in spans.get(index, ())):
                continue
            verdicts.append(_BTS_WRAP in line[:match.start()])
    if not verdicts:
        return None
    return all(verdicts)


def bash_token_split_sites(*, scripts_dir: Path = HOOK_SCRIPTS_DIR) -> dict[str, bool]:
    """Every hook script that tokenizes Bash text with `shlex.split`, mapped to whether
    every one of its calls is wrapped by the adjacency repair.

    `scripts_dir` is a keyword for the reason `daemon_starting_hooks(*, scripts_dir=)`
    gives: the derivation's precision is pinned against SYNTHETIC scripts under `tmp_path`
    in tests/test_bash_quote_adjacency_gate.py, never against the real tree's current
    wording alone. That module also asserts this map NON-EMPTY against the real
    hooks/scripts/, because a derivation that silently returned {} would make the
    completeness assertion beside it pass on any tree.
    """
    out: dict[str, bool] = {}
    for path in sorted(Path(scripts_dir).glob("*.sh")):
        verdict = _bts_verdict(path.read_text(encoding="utf-8", errors="replace"))
        if verdict is not None:
            out[path.name] = verdict
    return out


def python_shlex_split_callers(*, package_dir: Path = REPO / "writ") -> dict[str, int]:
    """Every module under `writ/` that CALLS shlex.split, mapped to how many calls it
    makes. EMPTY today, and that is the point: the map above is scoped to hooks/scripts/,
    so without this a future tokenizer added under writ/ would not merely read False, it
    would never be in a population at all. Read through `ast`, so the call SHAPE is what
    counts and the several docstring mentions in writ/session/bash_tokens.py (lines 3, 7
    and 86) are not miscounted as calls.
    """
    out: dict[str, int] = {}
    for path in sorted(Path(package_dir).rglob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        count = 0
        for node in ast.walk(tree):
            func = getattr(node, "func", None)
            if (isinstance(node, ast.Call)
                    and isinstance(func, ast.Attribute) and func.attr == "split"
                    and isinstance(func.value, ast.Name) and func.value.id == "shlex"):
                count += 1
        if count:
            out[str(path.relative_to(REPO))] = count
    return out


# ── EXPAND marker sites (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──────────
#
# `expand_word` moves into THREE places this cycle: the canonical module
# `writ/session/bash_expand.py`, and an inline byte-identical copy in each of the
# two Bash hooks that need it (writ-bash-write-gate.sh already carries the authored
# text; writ-worktree-safety.sh gains its own copy). Each copy is wrapped in
# `# EXPAND BEGIN expand_word` / `# EXPAND END expand_word` markers -- the same
# marker-delimited-block convention `bash_token_split_sites` above already uses for
# the MIRROR family, one marker name over so the two ratchets cannot be conflated.
#
# DERIVED, not the three-file tuple this paragraph just named: a fourth copy pasted
# somewhere this population does not scan would otherwise need a human to notice
# and update a literal list, which is the exact duplication this module exists to
# delete (see the module docstring). `tests/` is EXCLUDED on purpose -- this
# module's own source, and tests/test_bash_expansion_boundary_gate.py's docstrings
# and synthetic fixtures, may quote or discuss the marker text without becoming a
# "copy" the identity check then compares against production sources.
EXPAND_MARK_BEGIN = "# EXPAND BEGIN expand_word"
EXPAND_MARK_END = "# EXPAND END expand_word"
_EXPAND_SCAN_ROOTS = (REPO / "writ", REPO / "hooks", REPO / "bin", REPO / "scripts")


def _expand_block(text: str) -> str | None:
    """The text between the EXPAND markers in TEXT, or None when TEXT carries no
    BEGIN marker at all. Mirrors tests/test_bash_control_operator_split.py's own
    `_mirror_block`, one marker family over: `.strip("\\n")` so a leading/trailing
    blank line from the marker's own line break never counts as a byte difference
    between an otherwise identical pair of copies."""
    try:
        start = text.index(EXPAND_MARK_BEGIN) + len(EXPAND_MARK_BEGIN)
    except ValueError:
        return None
    end = text.index(EXPAND_MARK_END, start)
    return text[start:end].strip("\n")


def expand_word_copy_sites(*, roots: tuple[Path, ...] = _EXPAND_SCAN_ROOTS) -> dict[str, str]:
    """Every `.py`/`.sh` file under `roots` carrying an EXPAND BEGIN marker, mapped
    to the block text between it and the matching END marker.

    `roots` is a keyword for the same reason `daemon_starting_hooks(*,
    scripts_dir=)` gives: tests/test_bash_expansion_boundary_gate.py pins this
    derivation's precision against SYNTHETIC files under `tmp_path`, never against
    the real tree's current wording alone, and also asserts the real-tree map
    non-empty and its file names a superset of the three this cycle's plan names --
    a derivation that silently returned `{}` would make every dependent identity
    assertion pass on any tree.
    """
    out: dict[str, str] = {}
    for root in roots:
        if not root.is_dir():
            continue
        paths = list(root.rglob("*.py")) + list(root.rglob("*.sh"))
        for path in sorted(paths):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="strict")
            except (UnicodeDecodeError, OSError):
                continue
            block = _expand_block(text)
            if block is not None:
                out[str(path)] = block
    return out


# ── Daemon-reachability skip sites (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# THE CONVENTION THIS EXISTS TO STOP REGROWING: a test class that skips because "the Writ
# server is unreachable" on the SUITE port, which `tests/conftest.py` forces and which
# `pytest_sessionstart` deliberately starts nothing on, so every test behind that skip has
# never executed once. Ten such modules were converted in one cycle, and before the
# population was derived it had been hand-listed three times in one session with a
# different answer each time: a site can produce three runtime skips (three parametrized
# cases), or two (an import-time class mark), or ZERO (a start that succeeds), so a census
# of what FIRED is not the population.
#
# IT KEYS ON THE ADDRESS. Not on a class name (`...Live` is the symptom, and a name-keyed
# guard is the defect this repo has already paid for), not on the reason string, and not on
# `/health` either: `tests/test_phase15_companion_endpoint.py` reached its skip through an
# `except (URLError, OSError)` around `/methodology-companion` and never probed health at
# all, so a health-keyed detector missed it. Eight differently-named local predicates
# (`_server_up`, `_test_daemon_up`, `_daemon_up`, `_health`, `_port_busy`,
# `daemon_cache_dir`, `_daemon_health`, `_ensure_aligned_daemon`) resolved to that ONE
# address, which is the argument for keying on what a condition RESOLVES to rather than on
# what it is called.
#
# WHAT IT MUST NOT CATCH, and the discrimination is MECHANICAL rather than a reason string.
# Roughly forty other sites skip on "Neo4j unreachable" and every one is legitimate:
# `tests/_corpus.py` states the posture (unreachable is the only legitimate skip, and
# reachable-but-empty must FAIL), and a daemon differs from a database only in that a test
# can START one. A Neo4j condition resolves through `tests/_corpus.py::neo4j_reachable` to
# `writ.config.get_neo4j_uri()`, and a driver exception carries no HTTP address, so neither
# reaches the suite address. Three further non-members, each measured against the source
# rather than read off its wording: a socket BIND failure from `HTTPServer(("127.0.0.1",
# free_port()), ...)`, a missing-TOOL `skipif(shutil.which(...) is None)`, and an absent
# optional dependency. `tests/test_daemon_skip_ownership.py` plants the first two of those
# on a synthetic tree and asserts NON-membership, so a future widening reddens immediately
# instead of quietly enrolling forty legitimate skips.
_DAEMON_HELPER = TESTS / "_daemon.py"

# THE TWO ALTERNATIVES a reaching condition can resolve THROUGH, and both are names rather
# than addresses because an address is what they produce. `_port` is the live resolver in
# `tests/_daemon.py` (a function, not a constant, so the suite's port is honoured whenever
# the module was imported); `TEST_DAEMON_PORT` is the constant `tests/conftest.py` assigns
# it from, imported by `tests/test_daemon_test_port.py` today. The suite port LITERAL is
# read from that same constant's VALUE below and is never spelled here, so a change to the
# suite port cannot leave a stale digit in this detector.
_SUITE_ADDRESS_RESOLVERS = ("_port", "TEST_DAEMON_PORT")

# The three owners that already exist, matched over RAW module text for the reason
# `write_gate_hook_modules` gives for its own arm: a module's owner is a DEPENDENCY it
# carries, and the only machine-readable trace of it is the name it imports. The SITE is a
# code SHAPE and is read off the AST instead, because a mention in prose is not a skip.
_SANCTIONED_OWNER_MARKERS = (
    "start_isolated_daemon",
    "tests._hook_runner",
    "tests._prompt_turn",
    "tests.fixtures.server_routes",
)

# A module that reaches a daemon START without a sanctioned owner. Its integration tests DO
# execute, so its defect is a different one (four copies of one hand-rolled start on the
# SUITE port, all four sharing one defective stop, all four retired by plan.md
# 2412ba38-51e1-4b73-895b-7b240a3c21d3) and it is not the unowned arm.
_SELF_STARTED_MARKERS = (
    "ensure-server.sh",
    "writ_ensure_server",
    "ensure_daemon_aligned",
    "start_test_daemon",
)

# `pytest.skip` and `pytest.mark.skipif` in the spellings the suite actually writes, plus
# the bare `from pytest import skip` form. Matched on the dotted call name so a `self.skip`
# or an unrelated `.skipif` attribute on some other object cannot enter the population.
_SKIP_CALLS = ("pytest.skip", "skip")
_SKIPIF_CALLS = ("pytest.mark.skipif", "mark.skipif", "skipif")


def _suite_port_literals() -> set[object]:
    """The suite port as both a string and an int, from `tests.conftest.TEST_DAEMON_PORT`.

    IMPORTED INSIDE THE FUNCTION, not at module top level, for the same reason
    `tests/_daemon.py` and `tests/_hook_runner.py` keep a stdlib-only top level: importing
    the root conftest applies the suite's env isolation, and `import tests._inventory` is a
    one-liner an operator runs outside pytest (see `write_gate_regression_modules`).

    BOTH TYPES, because a module can name the port either way: `tests/_daemon.py::_port`
    returns the string form out of the environment, while a module that binds its own
    constant writes the int (`ALT_PORT = <suite port>`, the shape
    `tests/test_fix2_cache_alignment.py` carried until plan.md
    2412ba38-51e1-4b73-895b-7b240a3c21d3 moved its four self-heal tests onto an
    OS-assigned port). NO LIVE MODULE BINDS SUCH A CONSTANT TODAY, so the int arm is
    kept for the next one rather than for a current member: a resolver narrowed to the
    string form would go quiet on the shape it was written for.
    """
    from tests.conftest import TEST_DAEMON_PORT

    return {TEST_DAEMON_PORT, int(TEST_DAEMON_PORT)}


def _daemon_probe_names(*, helper: Path = _DAEMON_HELPER) -> set[str]:
    """Every function in `tests/_daemon.py` whose call reaches the port resolver.

    DERIVED BY SCANNING THAT MODULE, never typed as a list, which is the difference between
    a probe set that stays true and one that goes stale the next time a helper is added
    there. Transitive: `daemon_cache_dir` -> `_daemon_health` -> `_health_url` -> `_port`
    is four hops and every one of them is a suite-address probe, while `_isolated_health`,
    `start_isolated_daemon` and `stop_isolated_daemon` take a port as an ARGUMENT and reach
    the resolver at no depth, which is exactly why an owned isolated daemon's start-failure
    skip is not a suite-address site.
    """
    tree = ast.parse(Path(helper).read_text(encoding="utf-8", errors="replace"))
    called: dict[str, set[str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            called[node.name] = {
                child.func.id
                for child in ast.walk(node)
                if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
            }
    reaching = {name for name in _SUITE_ADDRESS_RESOLVERS if name in called}
    changed = True
    while changed:
        changed = False
        for name, callees in called.items():
            if name not in reaching and callees & reaching:
                reaching.add(name)
                changed = True
    return reaching


def _dotted_call_name(func: ast.AST) -> str:
    parts: list[str] = []
    node = func
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _referenced_names(node: ast.AST) -> set[str]:
    """Every identifier an expression or body mentions, as bare names.

    ATTRIBUTES CONTRIBUTE THEIR LAST SEGMENT, so `self._ensure_aligned_daemon(...)` resolves
    through the method of that name. That was how
    `tests/test_methodology_companion_orchestrator.py` reached its skip, and a Name-only walk
    would have missed it; plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3 converted that module
    onto a sanctioned owner, so the rule has no live subject today and is kept for the next
    class-based module that dispatches its probe through a method.
    """
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
    return names


def _names_the_suite_port(node: ast.AST, literals: set[object]) -> bool:
    """Whether a subtree contains the suite port as a literal.

    EXACT EQUALITY against the two forms, so a docstring that merely mentions the port in a
    sentence is not a match: the constant compared against is the whole string, not a
    substring of the prose around it.
    """
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and not isinstance(child.value, bool):
            try:
                if child.value in literals:
                    return True
            except TypeError:
                continue
    return False


def _resolves_to_suite_address(
    node: ast.AST, names: set[str], literals: set[object]
) -> bool:
    return bool(_referenced_names(node) & names) or _names_the_suite_port(node, literals)


def _suite_address_names(
    tree: ast.Module, probes: set[str], literals: set[object]
) -> set[str]:
    """Every name IN ONE MODULE that resolves to the suite address, to a fixpoint.

    Resolution goes through what the plan calls one level and what the code has to compute
    as a closure, because the levels compose in real modules: a name imported from
    `tests/_daemon.py`, a `def` (at any nesting, including a method) whose body mentions
    such a name, and an assignment whose VALUE mentions one, e.g.
    `SERVER = f"http://localhost:{_port()}"` and then `_server_up()` reading SERVER and then
    `up = _server_up()`. The loop runs to a fixpoint rather than in source order, so a
    helper defined below its caller resolves the same as one defined above it.

    A LOCAL ASSIGNMENT COUNTS, and it has to: the condition at the skip is often a plain
    local (`started_daemon = self._ensure_aligned_daemon(...)`, then
    `if not started_daemon:`), and requiring a module-level binding would have missed three
    of the four self-started modules this rule was derived from, all four since converted by
    plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in probes:
                    names.add(alias.asname or alias.name)
    definitions: list[tuple[list[str], ast.AST]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            definitions.append(([node.name], node))
        elif isinstance(node, ast.Assign):
            definitions.append(
                ([t.id for t in node.targets if isinstance(t, ast.Name)], node.value)
            )
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = [node.target.id] if isinstance(node.target, ast.Name) else []
            definitions.append((target, node.value))
    changed = True
    while changed:
        changed = False
        for targets, body in definitions:
            pending = [name for name in targets if name not in names]
            if not pending:
                continue
            if _resolves_to_suite_address(body, names, literals):
                names.update(pending)
                changed = True
    return names


def _skip_call_lines(body: list[ast.stmt]) -> set[int]:
    lines: set[int] = set()
    for statement in body:
        for child in ast.walk(statement):
            if isinstance(child, ast.Call) and _dotted_call_name(child.func) in _SKIP_CALLS:
                lines.add(child.lineno)
    return lines


def _daemon_skip_site_lines(
    tree: ast.Module, names: set[str], literals: set[object]
) -> list[int]:
    """The 1-based line of every skip whose REACHING CONDITION is the suite address.

    TWO RECOGNIZED SHAPES, because both occur in the tree:

    1. An `if <probe>` guard, or a `skipif(<probe>)` evaluated at import time (a decorator,
       a `pytestmark`, or a mark bound to a module constant and applied to a class).
    2. A `pytest.skip` inside an `except` handler around a request to that address. This is
       the shape a health-keyed detector cannot see, and the one
       `tests/test_phase15_companion_endpoint.py` carried.

    THE EXCEPTION TYPES ARE NOT PART OF THE PREDICATE. What makes the second shape a member
    is that the `try` body reaches the suite address; keying on `URLError`/`OSError` would
    be keying on a name again, and a handler catching bare `Exception` around the same
    request is the same defect.
    """
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            if _resolves_to_suite_address(node.test, names, literals):
                lines |= _skip_call_lines(node.body) | _skip_call_lines(node.orelse)
        elif isinstance(node, ast.Try):
            handled = set()
            for handler in node.handlers:
                handled |= _skip_call_lines(handler.body)
            if handled and any(
                _resolves_to_suite_address(statement, names, literals)
                for statement in node.body
            ):
                lines |= handled
        elif isinstance(node, ast.Call) and _dotted_call_name(node.func) in _SKIPIF_CALLS:
            arguments: list[ast.AST] = list(node.args) + [kw.value for kw in node.keywords]
            if any(
                _resolves_to_suite_address(argument, names, literals)
                for argument in arguments
            ):
                lines.add(node.lineno)
    return sorted(lines)


def _daemon_skip_owner(source: str) -> str | None:
    """`"sanctioned"` | `"self-started"` | None for a module that carries a site.

    SANCTIONED WINS when a module carries both markers, which is the plan's own definition
    ("self-started: reaches a daemon START but NOT through a sanctioned owner"). It was
    derived from a measured case rather than chosen: `tests/test_fix2_cache_alignment.py`
    took the shared owner for one converted test while four self-heal tests still hand-rolled
    a suite-port start, so its owner verdict described the MODULE while the self-started
    finding was recorded against the start mechanism those copies shared. plan.md
    2412ba38-51e1-4b73-895b-7b240a3c21d3 moved that module's start onto an OS-assigned port,
    so the precedence rule now has no live subject and stays for the next module that mixes
    the two.
    """
    if any(marker in source for marker in _SANCTIONED_OWNER_MARKERS):
        return "sanctioned"
    if any(marker in source for marker in _SELF_STARTED_MARKERS):
        return "self-started"
    return None


def daemon_reachability_scanned_modules(*, tests_dir: Path = TESTS) -> list[str]:
    """Every test module the detector below WALKS, matched or not, as POSIX paths relative
    to `tests_dir` ITSELF (the same keying `daemon_reachability_skip_sites` uses).

    ONE WALK, TWO VIEWS. `daemon_reachability_skip_sites` ITERATES this list rather than
    re-deriving its own glob, so the matched map and this population cannot disagree about
    what was scanned. A second `rglob` beside the first would be a MODEL of the walk, and a
    model is blind to the walk it models.

    IT EXISTS BECAUSE THE NON-VACUITY FLOOR HAD TO MOVE, and that re-base is not a
    weakening. The floor protects exactly one fact: an emptiness verdict over the unowned
    arm came from a scan that LOOKED. It used to prove that by requiring the matched map
    non-empty, which requires some live module to STAY defective; plan.md
    2412ba38-51e1-4b73-895b-7b240a3c21d3 converted the last four members, so the matched map
    is now `{}` on the real tree by success and a floor resting on a match would have gone
    red for the right reason. Resting on the scan instead, it still catches every way the
    detector can go blind (a narrowed glob, a wrong default `tests_dir`, a scan that reaches
    nothing) and survives the population being FIXED.
    """
    root = Path(tests_dir)
    return [path.relative_to(root).as_posix() for path in sorted(root.rglob("test_*.py"))]


def daemon_reachability_skip_sites(
    *, tests_dir: Path = TESTS
) -> dict[str, dict[str, object]]:
    """Every collected test module carrying a suite-port-gated skip, as
    `"<module>"` -> `{"owner": "sanctioned" | "self-started" | None, "sites": [<line>, ...]}`.

    A MAP, NOT A LIST OF OFFENDERS, and that is the load-bearing choice rather than a
    convenience. A module that keeps its skip site and loses its owner (a decayed
    conversion, or a new `TestSomethingLive` written next month) MOVES INTO the unowned arm
    and fails BY NAME, where a filtered list of "the unowned ones" would let it drop out of
    the population silently. `tests/test_daemon_skip_ownership.py` holds that property by
    deleting a planted module's owner import and rescanning.

    THE UNOWNED ARM (`owner is None`) IS THE DEFECT: the module probes an address and starts
    nothing, so every test behind the site has never executed. The two owned states are not
    defects here, and each has its own reason: a sanctioned module's skip is a start-failure
    carrying the daemon's own stated reason, and a self-started module's tests DO run.

    NON-EMPTINESS IS SOMEONE ELSE'S ASSERTION, deliberately. This returns `{}` for a tree
    with no qualifying module, including an empty one, because an emptiness assertion over
    the unowned arm passes just as well on a scan that matched NOTHING; the floor that makes
    it non-vacuous lives beside it in `tests/test_daemon_skip_ownership.py` and rests on
    `daemon_reachability_scanned_modules`, because after plan.md
    2412ba38-51e1-4b73-895b-7b240a3c21d3 this map is `{}` ON THE REAL TREE BY SUCCESS: the
    four modules that populated it were converted, so a floor keyed on a MATCH would demand
    a live module stay defective forever.

    Keys are POSIX paths relative to `tests_dir` ITSELF (not its parent, unlike
    `_matching_test_modules`, whose callers paste them into a pytest invocation), so a
    synthetic tree under `tmp_path` keys on the bare filename planted there.

    THE WALK IS `daemon_reachability_scanned_modules`'s, `rglob("test_*.py")` for the reason
    `_matching_test_modules` records: pytest collects on that default pattern and it reaches
    `tests/firedrill/` and `tests/plugin/`, and it is also what keeps this module and every
    non-test helper under `tests/` out of the population structurally rather than by an
    exclusion entry.
    """
    probes = set(_SUITE_ADDRESS_RESOLVERS) | _daemon_probe_names()
    literals = _suite_port_literals()
    root = Path(tests_dir)
    sites: dict[str, dict[str, object]] = {}
    for module in daemon_reachability_scanned_modules(tests_dir=root):
        source = (root / module).read_text(encoding="utf-8", errors="replace")
        tree = ast.parse(source)
        names = _suite_address_names(tree, probes, literals)
        lines = _daemon_skip_site_lines(tree, names, literals)
        if not lines:
            continue
        sites[module] = {
            "owner": _daemon_skip_owner(source),
            "sites": lines,
        }
    return sites


# ── The D2 ratchet (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3, decision 6) ──
#
# Four modules hand-rolled a daemon stop as `pkill -f "writ serve --port N"`, a literal that
# matches exactly ONE of the three launch spellings `scripts/lib/writ-server-lib.sh:93-99`
# can produce, so a miss left a daemon squatting the port every later module resolves. All
# four copies are retired; this is what stops a fifth, because retiring a population and
# leaving nothing to stop its regrowth is how this one grew in the first place.
#
# IT KEYS ON THE MECHANISM, NOT ON THE PATTERN STRING. A command list whose FIRST element is
# the constant "pkill" is a process kill being spawned, however its `-f` argument is spelled,
# so the next hand-rolled stop is a member before anyone reads its regex. It deliberately
# does NOT catch `shutil.which("pkill")`, which is a missing-TOOL probe and stays legitimate
# in `tests/test_fix2_cache_alignment.py`'s class mark; that discrimination is planted on a
# synthetic tree in `tests/test_daemon_skip_ownership.py` rather than argued.
#
# THE WALK IS `rglob("*.py")`, NOT `test_*.py`, and the difference is load-bearing rather
# than incidental: `tests/_daemon.py` is not a collected module and is the ONE legitimate
# spawner (it builds its pattern from `_serve_pattern` and VERIFIES the result through
# `_wait_for_isolated_down` instead of trusting the signal), so a collected-modules-only
# glob would structurally miss the only member the real tree is supposed to have.
_PKILL_PROGRAM = "pkill"


def _pkill_command_lines(tree: ast.Module) -> list[int]:
    """The 1-based line of every list or tuple literal whose first element is `"pkill"`."""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
            first = node.elts[0]
            if isinstance(first, ast.Constant) and first.value == _PKILL_PROGRAM:
                lines.add(node.lineno)
    return sorted(lines)


def pkill_invocation_sites(*, tests_dir: Path = TESTS) -> dict[str, list[int]]:
    """Every module under `tests/` that SPAWNS `pkill`, as `"<module>"` -> `[<line>, ...]`.

    Keys are POSIX paths relative to `tests_dir` ITSELF, the same keying
    `daemon_reachability_skip_sites` uses, so a synthetic tree under `tmp_path` keys on the
    bare filename planted there.

    THE ASSERTION BELONGS ON THE KEY SET, NEVER ON THE LINE NUMBERS. The lines travel so a
    failure can say where to look, but any edit to `tests/_daemon.py` moves them, and a
    guard that reddens on an unrelated edit is a guard someone deletes.
    """
    root = Path(tests_dir)
    sites: dict[str, list[int]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        lines = _pkill_command_lines(tree)
        if lines:
            sites[path.relative_to(root).as_posix()] = lines
    return sites


# ── Gate-token minting modules (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# THE POPULATION IS "CAN MINT A REAL /tmp GATE TOKEN FROM PYTHON", and the value is WHICH
# NEUTRALIZER holds it. A kind rather than a bool, for the reason `daemon_starting_hooks`
# gives for its own map: a module that changes hands (loses its prefix declaration, keeps
# an unrelated `os.remove`) reads DIFFERENTLY instead of silently staying True, and a
# module that loses its neutralizer altogether stays in the population and fails by name.
#
# TWO ARMS, BOTH FAIL TOWARD INCLUSION:
#   A1  a call to `mint_gate_token` or `write_bound_gate_token`, the two python writers.
#   A2  a FUNCTION whose body BOTH names a token path (`gate_token_path`, or a string
#       literal containing the filename prefix) AND makes a write call. Function scope is
#       the whole discrimination: `tests/test_advance_phase_token_claim.py:98-100` builds
#       a path and opens it for writing inside one test, which is a real hand-rolled mint,
#       while `tests/test_production_audit_stream_isolation.py:222-244` and
#       `tests/test_phase3_approval_flow.py:74-76` only assert that the string appears in
#       somebody else's source. A module-scope OR of the two facts cannot tell them apart.
#
# WHAT THIS MAP CANNOT SEE, STATED IN THE DIRECTION IT FAILS. THREE gaps, and "fail toward
# inclusion" above describes how each ARM decides once a candidate is in front of it, not a
# promise that nothing can be missed.
#
#   1. SHELL-DRIVEN MINTS. Whether a subprocess of `auto-approve-gate.sh` reaches its mint
#      at line 333 or 429 is a fact about the caller's runtime path, not about source text.
#      Enrolling them by source trace would mean enrolling every module that names the hook
#      (`rg -l "auto-approve-gate.sh" tests/` returns 24, of which the measured leakers are
#      two), which would demand a declaration from ~22 modules that are not broken.
#   2. CONSUMPTION. A module whose every mint is spent by a successful advance carries no
#      removal in source and reads `none` correctly, because the file survives the moment
#      the advance refuses.
#   3. A COMPUTED FILE MODE. `_gtm_has_write_call` recognizes `open(path, "w")` only when
#      the mode is a string LITERAL, so arm A2 is blind to a hand-rolled mint that builds
#      its mode through a variable or an expression (`open(path, mode)`). That direction is
#      a MISS, not a false positive: such a module would be absent from the population
#      rather than misclassified inside it. Nothing in the tree writes a token that way
#      today, and the alternative (treating every `open()` in a function that names a token
#      path as a write) would pull in the read-back assertions that check a minted file's
#      contents. Left as a stated limit rather than papered over, because arm A1 already
#      catches every mint that goes through the two real writers, which is all of them
#      today.
#
# All three are covered by the RUNTIME layer in `tests/_gate_token_leak.py`, which watches
# the filesystem and does not care how a file arrived.
#
# HELPER MODULES ARE OUT OF THE POPULATION by the `test_*.py` naming filter, structurally
# rather than by an exclusion entry: `tests/fixtures/session_state.py` calls the mint at
# line 132, but it runs no tests, so its mints belong to whichever module calls it.
#
# THE KEY IS THE MODULE, NOT THE NODE ID, because after this cycle the MECHANISM is
# module-scoped: `GATE_TOKEN_SESSION_PREFIX` is a module constant and the sweeper applies
# to every test in the module. A node-id key would invent a granularity the mechanism does
# not have and go stale on every test rename. The offending TEST is still named, more
# precisely, by the runtime layer: it prints the leaked paths, and the session id inside a
# leaked path is what identifies the case.
_GTM_MINTERS = ("mint_gate_token", "write_bound_gate_token")
_GTM_PATH_HELPER = "gate_token_path"
_GTM_PATH_LITERAL = "writ-gate-token-"
_GTM_PREFIX_CONST = "GATE_TOKEN_SESSION_PREFIX"
_GTM_LEAK_FIXTURES = ("_no_leaked_gate_tokens", "_mint_cleanup")
_GTM_REMOVERS = ("remove", "unlink")
_GTM_WRITE_METHODS = ("write_text",)


def _gtm_called_name(node: ast.AST) -> str:
    """The simple name of whatever `node` calls: `f()` -> "f", `a.b.f()` -> "f".

    The LAST segment only, deliberately. A module reaches the same writer as
    `mint_gate_token(...)`, `gate_token.mint_gate_token(...)` or through an aliased import,
    and keying on the dotted spelling would put each of those in a different population.
    """
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _gtm_str_constants(node: ast.AST) -> list[str]:
    """Every string literal inside `node`, f-string segments included.

    f-strings matter: `f"writ-gate-token-{sid}"` is a `JoinedStr` whose literal half is an
    ordinary `Constant`, and that is how most hand-rolled paths in this tree are written.
    """
    return [
        sub.value
        for sub in ast.walk(node)
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
    ]


def _gtm_names_a_token_path(node: ast.AST) -> bool:
    """True when `node` names the path helper or spells the filename prefix itself."""
    for sub in ast.walk(node):
        if isinstance(sub, (ast.Name, ast.Attribute)) and _gtm_called_name(sub) == _GTM_PATH_HELPER:
            return True
    return any(_GTM_PATH_LITERAL in text for text in _gtm_str_constants(node))


def _gtm_has_write_call(node: ast.AST) -> bool:
    """True when `node` opens a file for writing or calls a `write_text`-style writer.

    `open(...)` counts only with a write MODE, read from the second positional argument or
    the `mode=` keyword, so `open(path)` and `open(path, "r")` (the shape a test that only
    READS a token uses) stay out.

    THE MODE MUST BE A STRING LITERAL, which is gap 3 in the header above: `open(path,
    mode)` is invisible here, so arm A2 MISSES a mint that computes its mode rather than
    misclassifying it. Recognizing a non-literal mode would mean treating every `open()`
    beside a token path as a write, which pulls in the read-back assertions that check a
    minted file's contents.
    """
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        name = _gtm_called_name(sub.func)
        if name in _GTM_WRITE_METHODS:
            return True
        if name != "open":
            continue
        modes = [arg for arg in sub.args[1:2]]
        modes += [kw.value for kw in sub.keywords if kw.arg == "mode"]
        for mode in modes:
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str):
                if "w" in mode.value or "a" in mode.value or "x" in mode.value:
                    return True
    return False


def _gtm_is_minter(tree: ast.Module) -> bool:
    """Arm A1 or arm A2: can anything in this module put a real token file on disk."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _gtm_called_name(node.func) in _GTM_MINTERS:
            return True
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if _gtm_names_a_token_path(node) and _gtm_has_write_call(node):
            return True
    return False


def _gtm_declares_prefix(tree: ast.Module) -> bool:
    """True when the module assigns `GATE_TOKEN_SESSION_PREFIX` at MODULE level.

    Module level is the mechanism, not a style point: the sweeper reads the constant off
    `request.module`, so a name bound inside a function or a class body is invisible to it
    and must not read as neutralized.
    """
    for statement in tree.body:
        targets: list[ast.AST] = []
        if isinstance(statement, ast.Assign):
            targets = list(statement.targets)
        elif isinstance(statement, ast.AnnAssign):
            targets = [statement.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id == _GTM_PREFIX_CONST:
                return True
    return False


def _gtm_carries_leak_fixture(tree: ast.Module) -> bool:
    """True when the module DEFINES or IMPORTS one of the strict per-test cleanup helpers."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in _GTM_LEAK_FIXTURES:
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name in _GTM_LEAK_FIXTURES or alias.asname in _GTM_LEAK_FIXTURES:
                    return True
    return False


def _gtm_removes_a_token(tree: ast.Module) -> bool:
    """True when the module both names a token path and calls a remover on something.

    The pairing is what keeps this honest: a module that unlinks a cache file and happens
    to mention a token path in prose is not cleaning up a token, and neither is one that
    names the path but removes nothing.
    """
    if not _gtm_names_a_token_path(tree):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _gtm_called_name(node.func) in _GTM_REMOVERS:
            return True
    return False


def _gtm_patches_the_path(tree: ast.Module) -> bool:
    """True when a `setattr`-style patch names `gate_token_path`, so the mint never
    reaches the real /tmp at all. Both spellings count: the dotted string monkeypatch
    takes, and a direct reference to the helper object."""
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _gtm_called_name(node.func) == "setattr"):
            continue
        for argument in list(node.args) + [kw.value for kw in node.keywords]:
            if _gtm_called_name(argument) == _GTM_PATH_HELPER:
                return True
            if any(_GTM_PATH_HELPER in text for text in _gtm_str_constants(argument)):
                return True
    return False


def _gtm_kind(tree: ast.Module) -> str:
    """Which neutralizer holds this module, in plan.md's stated precedence.

    Precedence, highest first: `prefix-sweeper`, `leak-fixture`, `explicit-remove`,
    `path-patched`, `none`. A module carrying two is reported by the STRONGEST, because
    that is the one a reader has to break to make it leak again.
    """
    if _gtm_declares_prefix(tree):
        return "prefix-sweeper"
    if _gtm_carries_leak_fixture(tree):
        return "leak-fixture"
    if _gtm_removes_a_token(tree):
        return "explicit-remove"
    if _gtm_patches_the_path(tree):
        return "path-patched"
    return "none"


def gate_token_minting_modules(*, tests_dir: Path = TESTS) -> dict[str, str]:
    """Every collected test module that can mint a real `/tmp` gate token FROM PYTHON,
    mapped to the neutralizer it carries: `"prefix-sweeper"`, `"leak-fixture"`,
    `"explicit-remove"`, `"path-patched"` or `"none"`.

    `tests_dir` is a keyword for the reason `daemon_starting_hooks(*, scripts_dir=)` and
    `bash_token_split_sites(*, scripts_dir=)` carry theirs: every discrimination this
    derivation makes is pinned against SYNTHETIC modules under `tmp_path` in
    `tests/test_gate_token_leak_guard.py`, never against the real tree's current wording
    alone. That module also asserts this map NON-EMPTY against the real `tests/`, because
    a derivation that silently returned `{}` would make the no-member-is-`none` assertion
    beside it pass on any tree at all -- the vacuous-detector failure this module's own
    header says the repo has hit three times.

    Keys are POSIX paths relative to `tests_dir` ITSELF, the same keying
    `pkill_invocation_sites` uses, so a synthetic tree under `tmp_path` keys on the bare
    filename planted there. The walk is `rglob("test_*.py")`, which is what pytest
    collects on, so it reaches `tests/firedrill/` and `tests/plugin/` and keeps every
    non-test helper under `tests/` out of the population structurally.
    """
    root = Path(tests_dir)
    out: dict[str, str] = {}
    for path in sorted(root.rglob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        if not _gtm_is_minter(tree):
            continue
        out[path.relative_to(root).as_posix()] = _gtm_kind(tree)
    return out


# ── Gate-token mint WRAPPING (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3, Decision 2) ──
#
# A THIRD QUESTION, asked of ONE module rather than of the tree, and it exists because
# `gate_token_minting_modules` cannot answer it. That map says which NEUTRALIZER a module
# carries, and a module reads `"leak-fixture"` the moment it so much as imports
# `_mint_cleanup`. For `tests/test_phase_advance_unified.py` that is exactly the claim the
# plan refuses to accept on its own: the module mints at FIVE sites in four different id
# shapes, so "it imports the helper" is compatible with four of the five still being bare.
# This derivation names the sites instead, so the assertion is over the population of
# mints rather than over the presence of an import.
_GTM_MINT_WRAPPERS = ("_mint_cleanup",)


def gate_token_mint_wrapping(module_path: Path) -> tuple[list[int], list[int]]:
    """The line numbers of the gate-token mints in ONE module, split into those that sit
    inside a `_mint_cleanup` block and those that do not.

    BOTH LISTS ARE RETURNED, and the wrapped one is what stops this reading clean on a
    module with no mints at all: a caller asserting only `unwrapped == []` would pass on
    an empty file. Line CONTAINMENT is the test rather than direct parentage, because two
    of the five real sites mint inside a nested closure and one wraps a `return`.

    KEYED ON THE HELPER, NOT ON `with`. Only a `with` whose context expression CALLS a
    name in `_GTM_MINT_WRAPPERS` opens a span, so a mint inside an unrelated context
    manager still reads unwrapped -- the mutation `tests/test_gate_token_leak_guard.py`
    drives to prove this is not "is this Call inside any With node".
    """
    tree = ast.parse(Path(module_path).read_text(encoding="utf-8", errors="replace"))
    spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        if not any(
            isinstance(item.context_expr, ast.Call)
            and _gtm_called_name(item.context_expr.func) in _GTM_MINT_WRAPPERS
            for item in node.items
        ):
            continue
        spans.append((node.lineno, node.end_lineno or node.lineno))
    wrapped: list[int] = []
    unwrapped: list[int] = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and _gtm_called_name(node.func) in _GTM_MINTERS):
            continue
        if any(start <= node.lineno <= end for start, end in spans):
            wrapped.append(node.lineno)
        else:
            unwrapped.append(node.lineno)
    return sorted(wrapped), sorted(unwrapped)


# ── Shared `session_id` fixture importers (plan.md 2412ba38-..., Decision 1) ──
#
# THE POPULATION THAT CAN COLLIDE ON ONE DEFAULT. `tests/fixtures/session_state.py`'s
# `session_id` fixture is imported EXPLICITLY per module rather than registered in a root
# conftest, so the set of modules sharing its default is a set of import edges and nothing
# else. Before this cycle that default was one literal, and two members of this population
# wrote the same `/tmp/writ-gate-token-<sid>` path; the default is now derived from the
# requesting module, and this population is what the derived ids are checked for collision
# ACROSS (`tests/test_gate_token_leak_guard.py`), so a fifth importer is covered by being
# added to the tree rather than to a list.
#
# MODULE LEVEL ONLY, and that is the mechanism rather than a style rule: pytest registers a
# fixture from the name bound in the module's own namespace, so an import inside a function
# body registers nothing. `tests/test_w5_fixture_dedup_c.py:197` is exactly that shape -- it
# imports the three shared objects inside one test to assert they are callable -- and it
# shares no default with anyone. A walk that counted it would report a collision risk for a
# module that cannot take the fixture at all.
_SSI_FIXTURE_MODULE = "tests.fixtures.session_state"
_SSI_FIXTURE_NAME = "session_id"


def shared_session_id_importers(*, tests_dir: Path = TESTS) -> list[str]:
    """Every collected test module that imports the SHARED `session_id` fixture, as sorted
    POSIX paths relative to `tests_dir`.

    `tests_dir` is a keyword for the reason `gate_token_minting_modules(*, tests_dir=)`
    carries its own: every discrimination here is pinned against SYNTHETIC modules under
    `tmp_path`, never against the real tree's current wording alone, and that module also
    asserts this population NON-EMPTY against the real `tests/`.

    THE MODULE IS PART OF THE MATCH. A `session_id` imported from anywhere else is a
    different fixture with a different default and cannot collide on this one, so the
    import's own module path is compared, not just the imported name.
    """
    root = Path(tests_dir)
    out: list[str] = []
    for path in sorted(root.rglob("test_*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for statement in tree.body:
            if not isinstance(statement, ast.ImportFrom) or statement.module != _SSI_FIXTURE_MODULE:
                continue
            if any(alias.name == _SSI_FIXTURE_NAME for alias in statement.names):
                out.append(path.relative_to(root).as_posix())
                break
    return sorted(out)


# ── Gate-token DIRECTORY deleters (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# A DIFFERENT PROPERTY FROM THE MAP ABOVE, AND DELIBERATELY ITS OWN MAP. That one answers
# "does this module neutralize its OWN mint", and it already rates `"leak-fixture"` as a
# neutralizer, which stays true. This one answers "when this module deletes a gate-token
# file it DISCOVERED by listing a shared directory, can it tell that file from a live
# session's own approval". Folding confinement into the other map's five-value precedence
# would change the meaning of an existing value and break the synthetic pins that hold it.
# One map, one property.
#
# THE POPULATION IS THE MECHANISM, NOT A FIXTURE NAME, because a sixth copy is free to
# call itself anything. A function enters through either arm:
#
#   A-direct     ONE function that does all three: names the token namespace (a reference
#                to `gate_token_path`, or a string constant carrying the filename prefix,
#                via `_gtm_names_a_token_path`), obtains paths from a DIRECTORY LISTING
#                (`glob`, `iglob`, `listdir`, `scandir`, `rglob`), and calls a remover
#                (`_GTM_REMOVERS`). The conjunction is what keeps it honest, and it is what
#                structurally excludes the SAFE pattern: `_mint_cleanup`
#                (`tests/test_gate_token_protection.py:100-107` and its four siblings)
#                removes a path it NAMED and lists nothing, so it never enters at all. It
#                also excludes `tests/test_gate_token_leak_guard.py`, which globs for
#                sentinels and removes named paths but never both in one function.
#   A-delegated  a call to `confined_leak_sweep`, which does the listing and the removal on
#                the caller's behalf. This arm is not optional and it is not a convenience:
#                after the four fixtures were rewired onto that one decision, NONE of them
#                spells a glob or an `os.remove` any more, so an A-direct-only derivation
#                would return `{}` against the real tree and every assertion about this map
#                would pass on any tree at all. Measured by running it, not read.
#
#   B (import)   a module that BINDS an arm-A function defined in another collected test
#                module. `tests/test_phase_machine_reset.py:37` registers the fixture by
#                importing it rather than copying its body, and a derivation matching only
#                copied text would miss exactly that member. Resolution goes through the
#                IMPORTED MODULE's stem, not the bare name: four modules define a function
#                called `_no_leaked_gate_tokens`, so a name-only match would resolve to an
#                arbitrary one of them.
#
# VALUES. An arm-A function that also calls `confined_leak_sweep` or
# `could_be_a_live_session` reads `"confined"`; one that does not reads `"unconfined"`; a
# module whose arm-A functions disagree reads `"unconfined"`, because the copy that cannot
# discriminate is the one a reader has to fix. An arm-B module reads
# `f"inherits:{stem}"`.
#
# KNOWN AND DELIBERATE BOUNDARY: `tests/_gate_token_leak.py::sweep_prefix` lists and
# removes in one function and would be arm A, but the walk collects `test_*.py` only, so it
# is out. That is correct rather than lucky -- it deletes only inside a namespace a module
# DECLARED and `prefix_is_safe` validated, which is the sanctioned form -- and
# `docs/adr/ADR-gate-token-leak-guard.md` records it so the omission is not read later as
# an oversight.
_GTD_LISTERS = ("glob", "iglob", "listdir", "scandir", "rglob")
_GTD_DELEGATED_SWEEPERS = ("confined_leak_sweep",)
_GTD_DISCRIMINATORS = ("confined_leak_sweep", "could_be_a_live_session")


def _gtd_calls_any(node: ast.AST, names: tuple[str, ...]) -> bool:
    """True when anything inside `node` CALLS one of `names`, matched on the last name
    segment per `_gtm_called_name`, so `glob.glob(...)`, `iglob(...)` and an aliased import
    all land in the same population."""
    for sub in ast.walk(node):
        if isinstance(sub, ast.Call) and _gtm_called_name(sub.func) in names:
            return True
    return False


def _gtd_is_directory_deleter(func: ast.AST) -> bool:
    """Arm A: can this ONE function delete a gate-token file it discovered by listing."""
    if _gtd_calls_any(func, _GTD_DELEGATED_SWEEPERS):
        return True
    return (
        _gtm_names_a_token_path(func)
        and _gtd_calls_any(func, _GTD_LISTERS)
        and _gtd_calls_any(func, _GTM_REMOVERS)
    )


def _gtd_deleting_functions(tree: ast.Module) -> list[ast.AST]:
    """Every arm-A function in the module, nested definitions included: a fixture defined
    inside a class body or a helper closure deletes just as effectively as a module-level
    one."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _gtd_is_directory_deleter(node)
    ]


def _gtd_kind(functions: list[ast.AST]) -> str:
    """`"confined"` only when EVERY arm-A function in the module discriminates."""
    for func in functions:
        if not _gtd_calls_any(func, _GTD_DISCRIMINATORS):
            return "unconfined"
    return "confined"


def _gtd_inherited_stem(tree: ast.Module, definers: dict[str, set[str]]) -> str:
    """Arm B: the stem of the module this one IMPORTS an arm-A function from, or `""`.

    `from tests.test_gate_token_binding import _no_leaked_gate_tokens` and the bare
    `from test_defines_the_deleter import _the_directory_deleter` a synthetic tree writes
    both resolve through the last segment of the imported module, so the answer names the
    module that actually defines the deleter rather than whichever module happens to share
    the function's name.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.module:
            continue
        stem = node.module.rsplit(".", 1)[-1]
        defined = definers.get(stem)
        if not defined:
            continue
        if any(alias.name in defined for alias in node.names):
            return stem
    return ""


def gate_token_directory_deleters(*, tests_dir: Path = TESTS) -> dict[str, str]:
    """Every collected test module that can delete a gate-token file it DISCOVERED by
    listing a directory, mapped to `"confined"`, `"unconfined"`, or
    `f"inherits:{module_stem}"`.

    `tests_dir` is a keyword for the reason `gate_token_minting_modules(*, tests_dir=)` and
    `daemon_starting_hooks(*, scripts_dir=)` carry theirs: every discrimination here is
    pinned against SYNTHETIC modules under `tmp_path` in
    `tests/test_gate_token_deleter_confinement.py`, never against the real tree's current
    wording alone. That module also asserts this map NON-EMPTY against the real `tests/`,
    because a derivation that silently returned `{}` would make the no-member-is-
    `"unconfined"` assertion beside it pass on any tree at all.

    Keys are POSIX paths relative to `tests_dir` ITSELF and the walk is `rglob("test_*.py")`,
    matching `gate_token_minting_modules` exactly, so a synthetic tree under `tmp_path` keys
    on the bare filename planted there and non-test helpers under `tests/` stay out
    structurally.
    """
    root = Path(tests_dir)
    trees: dict[Path, ast.Module] = {}
    for path in sorted(root.rglob("test_*.py")):
        try:
            trees[path] = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
    out: dict[str, str] = {}
    definers: dict[str, set[str]] = {}
    for path, tree in trees.items():
        functions = _gtd_deleting_functions(tree)
        if not functions:
            continue
        out[path.relative_to(root).as_posix()] = _gtd_kind(functions)
        definers[path.stem] = {
            func.name for func in functions if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
    for path, tree in trees.items():
        key = path.relative_to(root).as_posix()
        if key in out:
            continue
        stem = _gtd_inherited_stem(tree, definers)
        if stem:
            out[key] = f"inherits:{stem}"
    return out


# --------------------------------------------------------------------------- #
# The corpus floor: label to node count, derived from the tracked corpus dump.
# --------------------------------------------------------------------------- #
#
# THE SOURCE IS THE DUMP, NOT `bible/`. HANDBOOK.md states the ownership: Neo4j is
# canonical, `writ-corpus.cypher` is the tracked shipped form of the corpus, and `bible/`
# is a derived, local, untracked export refreshed with `writ export-cypher`. The dump is
# present in every checkout, is what CI replays and what `tests/_graph.py::replay_dump`
# uses; `bible/` is gitignored, so a floor derived from it would be underivable on CI and
# on the disposable test instance.
_CORPUS_CREATE_PREFIX = "CREATE (:"
_CORPUS_NODE_LINE = re.compile(r"^CREATE \(:(?P<label>[A-Za-z_][A-Za-z0-9_]*) \{")


def corpus_floor(*, dump: Path | None = None) -> dict[str, int]:
    """Node count by label for every label the tracked corpus dump creates.

    The LABEL LIST comes from the corpus too, which is the second-order half of the
    defect this replaces: `tests/_corpus.py::_LABELS` was hand-written and named neither
    `Abstraction` nor `Category`, so nothing could floor them, and a label type added to
    the corpus later would have been invisible the same way.

    THE ONE SHAPE THAT COULD MAKE THIS UNDER-COUNT IN SILENCE is a multi-label node
    (`CREATE (:A:B {`), which the single-label pattern does not match and would drop from
    the population without a trace. So the sum of the derived map is reconciled against
    the number of node-creating lines the scan SAW, and a disagreement raises naming the
    lines it could not classify. Both sides of that comparison are derived, so the
    reconciliation introduces no count literal.

    `dump` is a keyword for the reason `envelope_emitting_scripts(*, scripts_dir=)` and
    `style_swept_docs(*, repo=)` carry theirs: this derivation's precision is pinned
    against synthetic dumps under `tmp_path` in `tests/test_count_pin_discipline.py`,
    never against the live corpus's current size. The default resolves through
    `tests._graph.DUMP_FILENAME` inside the body, so there is one spelling of the dump's
    name and no import cycle.
    """
    if dump is None:
        from tests._graph import DUMP_FILENAME

        dump = REPO / DUMP_FILENAME
    path = Path(dump)
    if not path.is_file():
        raise FileNotFoundError(
            f"cannot derive the corpus floor: no tracked corpus dump at {path}. Every "
            f"graph-dependent test's completeness check reads this population, so an "
            f"absent dump is a missing precondition rather than an empty corpus. "
            f"Regenerate it with `writ export-cypher` from a checkout whose graph holds "
            f"the corpus, or check the file out again; it is tracked."
        )
    counts: dict[str, int] = {}
    seen = 0
    unclassified: list[str] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.startswith(_CORPUS_CREATE_PREFIX):
            continue
        seen += 1
        match = _CORPUS_NODE_LINE.match(line)
        if match is None:
            unclassified.append(line)
            continue
        counts[match.group("label")] = counts.get(match.group("label"), 0) + 1
    if sum(counts.values()) != seen:
        raise ValueError(
            f"cannot derive the corpus floor from {path}: it creates {seen} node(s) but "
            f"only {sum(counts.values())} of them carry a single label this scan can "
            f"attribute, so the missing ones would drop out of the floor in silence. "
            f"A multi-label node (CREATE (:A:B {{) is the shape that does this. The "
            f"line(s) it could not classify:\n" + "\n".join(unclassified)
        )
    return counts


# ── The prompt-parse field frame (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# TWO ARTIFACTS, TWO DERIVATIONS, and they exist so the parity check in
# `tests/test_prompt_parse_field_frame.py` compares two REAL sources instead of one source
# and a model of the other. The keystone this repo already paid for: a cross-path parity
# guard that hand-rolled one of the two paths it compared proved only that the code matched
# a model of the route, and the real route had been wrong for months.
#
# The producer is `bin/lib/writ-prompt-parse.py`, whose ONE f-string print defines the
# positional record. The consumer is `hooks/scripts/writ-rag-inject.sh`, whose assignment
# lines over `$PARSED` define how that record is read back. Neither derivation knows the
# other's field names; the shell-name to parser-name mapping is the human-authored contract
# and it lives in the TEST module, not here, so a careless edit in this file cannot move the
# anchor to agree with a broken derivation.
#
# NO COUNT IS PINNED. Both populations are four members today and neither number appears
# here; the test derives its field count from its own contract.
PROMPT_PARSE_PY = REPO / "bin" / "lib" / "writ-prompt-parse.py"
RAG_INJECT_SH = HOOK_SCRIPTS_DIR / "writ-rag-inject.sh"

# `NAME=$(...)` at the start of a line, which is the only shape the hook uses to read a
# field out of the parse output. Anchored on the whole line so a mention of `$PARSED` in a
# comment or inside a larger expression is not read as a field assignment.
_PARSED_ASSIGNMENT = re.compile(
    r"^(?P<name>[A-Z_][A-Z0-9_]*)=\$\((?P<body>.*)\)$"
)
_PARSED_REF = "$PARSED"


def prompt_parse_field_order(*, path: Path | None = None) -> list[str]:
    """The parser's printed field order, as the variable names in its record f-string.

    Read from the AST rather than by regex, so the order returned is the order the
    interpreter will print and not the order some line of source happens to mention. The
    exception arm's `print('\\n\\n\\n')` is a plain constant, not an f-string, so it is
    not a record and is skipped; that arm is order-invariant by construction and the test
    module asserts exactly that.

    LOUD, NEVER SILENTLY EMPTY. Anything that is not one f-string print of newline-joined
    plain names raises, because a derivation that returned `[]` here would make the parity
    assertion pass against any tree at all, which is the vacuity this module exists to
    prevent.

    `path` is a keyword for the reason `envelope_emitting_scripts(*, scripts_dir=)` gives:
    the detector's own conditionality is proven against mutated COPIES under `tmp_path`,
    never by editing the real file.
    """
    source = Path(path or PROMPT_PARSE_PY)
    records: list[list[str]] = []
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
            continue
        if node.func.id != "print" or len(node.args) != 1:
            continue
        arg = node.args[0]
        if not isinstance(arg, ast.JoinedStr):
            continue
        names: list[str] = []
        separators: list[str] = []
        for part in arg.values:
            if isinstance(part, ast.FormattedValue):
                if not isinstance(part.value, ast.Name):
                    raise ValueError(
                        f"cannot derive the field order from {source}: the record f-string "
                        f"holds an expression this scan cannot name "
                        f"({ast.dump(part.value)}). Every field must be a plain variable, "
                        f"or the consumer's positional read has nothing to agree with."
                    )
                names.append(part.value.id)
            elif isinstance(part, ast.Constant):
                separators.append(part.value)
        if separators != ["\n"] * (len(names) - 1):
            raise ValueError(
                f"cannot derive the field order from {source}: the record f-string joins "
                f"its {len(names)} field(s) with {separators!r} rather than one newline "
                f"between each. The consumer slices by line, so any other separator means "
                f"the frame this derivation reports is not the frame that is printed."
            )
        records.append(names)
    if len(records) != 1:
        raise ValueError(
            f"cannot derive the field order from {source}: expected exactly one f-string "
            f"print (the positional record), found {len(records)}: {records!r}"
        )
    return records[0]


def rag_inject_field_slices(*, path: Path | None = None) -> dict[str, str]:
    """`{shell variable name: the command substitution body that fills it}` for every field
    the hook reads out of the parser's output, in the order the hook reads them.

    A MAP, NOT A LIST, per the house rule that a population held by name fails loudly when
    it DECAYS: a renamed variable or a deleted assignment changes the key set, and the test
    module asserts that key set against its contract, so a shrunken population cannot pass
    as a smaller correct one.

    The body is returned verbatim (`echo "$PARSED" | sed -n '2p'`), which is what makes the
    test able to EXECUTE the hook's own slicing over the real parser's real output instead
    of reimplementing it, and what makes the spawn budget assertable as a membership
    predicate over the commands that body actually spends.
    """
    source = Path(path or RAG_INJECT_SH)
    slices: dict[str, str] = {}
    for line in source.read_text(encoding="utf-8").splitlines():
        match = _PARSED_ASSIGNMENT.match(line.strip())
        if match is None or _PARSED_REF not in match.group("body"):
            continue
        slices[match.group("name")] = match.group("body")
    return slices


# ── The hook's inline `python3 -c` blocks (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# `tests/test_friction_rows_jq.py::PY_BUILDER` is a hand-maintained COPY of the hook's
# python row builder, and that module's parity oracle compares the jq filter against the
# copy. If the copy drifts, the oracle validates a fiction, which is this repository's "a
# test that models a path is blind to it" failure. This derivation returns the hook's own
# blocks so the copy can be compared against the text the hook really runs.
#
# A MAP KEYED BY THE SHELL VARIABLE EACH BLOCK FILLS, never a list: a renamed variable or a
# deleted block then fails BY NAME rather than shrinking the population every parity
# assertion rests on.
#
# THE TERMINATORS ARE NOT UNIFORM, which is why the closing quote is found by scanning for
# the next unescaped `"` rather than by a column heuristic: the row builder's block closes
# with a quote at column 0, and the request builder's closes mid-line at `}))" 2>/dev/null)`.
# The opening line is indented for three of the four, so the assignment cannot be anchored at
# column 0 either.
_INLINE_PY_OPEN = re.compile(
    r"^[ \t]*(?:local[ \t]+|export[ \t]+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)="
    r"\$\((?P<prefix>[^\n]*?)python3[ \t]+-c[ \t]+\"",
    re.MULTILINE,
)


def _closing_quote(text: str, start: int) -> int:
    """The index of the `"` that closes the double-quoted argument opened before `start`."""
    index = start
    while index < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == '"':
            return index
        index += 1
    return -1


def rag_inject_python_blocks(*, path: Path | None = None) -> dict[str, str]:
    """`{shell variable name: the program text bash hands to `python3 -c`}` for every inline
    python block in the hook.

    THE VALUE IS THE EXACT STRING THE INTERPRETER RECEIVES, leading newline included, so a
    caller can compare it byte for byte against a copy and run it unchanged. Anything less
    exact would make the comparison a statement about a normalised form rather than about
    the program that runs on the prompt path.

    LOUD, NEVER SILENTLY SHORT: a block whose quoted argument never closes raises, because a
    derivation that skipped it would quietly drop a member and let a drifted copy pass.

    `path` is a keyword for the reason `rag_inject_field_slices(*, path=)` gives: the
    detector's own conditionality is proven against mutated COPIES under `tmp_path`, never by
    editing the real hook.
    """
    source = Path(path or RAG_INJECT_SH)
    text = source.read_text(encoding="utf-8")
    blocks: dict[str, str] = {}
    for match in _INLINE_PY_OPEN.finditer(text):
        closing = _closing_quote(text, match.end())
        if closing < 0:
            raise ValueError(
                f"cannot derive the inline python blocks from {source}: the `python3 -c` "
                f"argument opened at character {match.end()} for {match.group('name')} has "
                f"no closing quote, so the program bash passes to the interpreter cannot be "
                f"read back."
            )
        blocks[match.group("name")] = text[match.end():closing]
    return blocks


# ── The session facade's import table (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# `bin/lib/writ-session.py` is a deliberate re-export facade for the POL-6 split packages and
# it said so only in prose. `__all__` says it in a form a reader and pyflakes both understand,
# and `tests/test_session_facade_exports.py` judges that declaration against this table.
SESSION_FACADE_PY = REPO / "bin" / "lib" / "writ-session.py"


def session_facade_imports(*, path: Path | None = None) -> dict[str, str]:
    """`{bound name: the module it comes from}` for every MODULE-LEVEL import in the facade.

    MODULE-LEVEL ONLY, and the distinction is measured rather than stylistic: the facade's
    `main()` does `from writ.session.cli_dispatch import dispatch` at call time, so a whole
    -tree `ast.walk` returns one more name than the file re-exports, and `__all__` would then
    declare a name the module never binds at module level.

    Plain imports are in the table too (`import os` yields `{"os": "os"}`), because the
    consumer has to tell a re-export of the session package apart from a leftover the file's
    own body never references, and it cannot do that from a table that holds only one kind.

    `path` is a keyword for the reason `rag_inject_field_slices(*, path=)` gives: the
    detector's conditionality is proven against mutated COPIES under `tmp_path`.
    """
    source = Path(path or SESSION_FACADE_PY)
    table: dict[str, str] = {}
    for node in ast.parse(source.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                table[alias.asname or alias.name] = module
        elif isinstance(node, ast.Import):
            for alias in node.names:
                table[alias.asname or alias.name.split(".")[0]] = alias.name
    return table


# ── Refusal sites that tell the user to type a phrase (plan.md
# 2412ba38-51e1-4b73-895b-7b240a3c21d3, finding 1) ───────────────────────────────────
#
# A refusal that names a phrase the mint no longer accepts is a deadlock rather than a
# control: the user who follows the instruction is not refused twice, they are refused
# forever, because nothing they were told to do can change the state. Three live refusals
# were measured in that condition, which is why this is a POPULATION and not three
# assertions.
#
# THE ROOTS ARE CODE, NEVER MARKDOWN. This repo forbids tests that assert on documentation
# prose (a standing user ruling), and a derivation that reached into README.md or
# HANDBOOK.md would be exactly that test wearing a different hat.
_PHRASE_SCAN_SPEC: tuple[tuple[Path, str], ...] = (
    (REPO / "hooks" / "scripts", "*.sh"),
    (REPO / "writ", "**/*.py"),
    (REPO / "bin" / "lib", "*.py"),
)

# A directive ADDRESSED AT THE USER, which is a different thing from an instruction to the
# agent about what to tell the user. `reply <Q>X<Q>` (optionally `reply exactly <Q>X<Q>`)
# names what the user types; so do `user to say <Q>X<Q>` and `user says <Q>X<Q>`. `<Q>` is a
# plain double quote, a backslash-escaped double quote (the bash refusal strings), or a
# backtick (the python ones).
#
# THE `say:` FORMS ARE EXCLUDED STRUCTURALLY, not by an allowlist. `writ/session/gates.py`
# and `hooks/scripts/validate-exit-plan.sh` both carry `Say "Say approved to proceed"`,
# which instructs the AGENT; neither carries a `reply` verb, and `user and say:` is not
# `user to say`, so the anchor set and the required whitespace-then-quote sequence keep both
# out. An allowlist entry would have had to name each site, and would have gone stale the
# moment one moved.
#
# ONE PARSER, TWO CALLERS. `user_directed_phrase_sites` reads source lines and
# `tests/firedrill/test_grant_phrase_refusals.py` reads the reason a hook actually emitted;
# a second copy of this regex is how the two would come to disagree about what a directive
# IS, and this repo has already paid twice for a duplicated parser.
_USER_DIRECTED_PHRASE_RE = re.compile(
    r"""
    (?: \breply\b | \buser\s+to\s+say\b | \buser\s+says\b )
    [ \t]+ (?: exactly [ \t]+ )?
    (?: \\" | " | ` )
    ( [^"`\\\n]+ )
    (?: \\" | " | ` )
    """,
    re.VERBOSE,
)


def user_directed_phrases(text: str) -> list[str]:
    """Every phrase `text` tells the user to type, in the order they appear.

    Pure and line-agnostic, so the same grammar judges a source line and a
    `permissionDecisionReason` a hook emitted at runtime.
    """
    return [match.group(1).strip() for match in _USER_DIRECTED_PHRASE_RE.finditer(text)]


def user_directed_phrase_sites(
    *, spec: tuple[tuple[Path, str], ...] | None = None, base: Path | None = None
) -> dict[str, str]:
    """`{"<relpath>:<line>": the phrase quoted there}` for every user-directed directive.

    DERIVED, so a fourth refusal added next month is judged without anyone remembering to
    register it, and it fails by NAME rather than by arithmetic. No count literal exists
    anywhere in this population.

    FIRST MATCH PER LINE. Every directive in this repo occupies a line of its own today; a
    line carrying two would report only the first, and the declared-site check below is what
    catches a derivation that went blind for any reason.

    `spec` and `base` are keywords for the reason `rag_inject_field_slices(*, path=)` gives:
    the detector's own conditionality is proven against synthetic sources under `tmp_path`,
    never by editing the real tree.
    """
    root_base = Path(base or REPO)
    sites: dict[str, str] = {}
    for root, pattern in spec or _PHRASE_SCAN_SPEC:
        if not root.is_dir():
            continue
        for path in sorted(root.glob(pattern)):
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            try:
                rel = path.relative_to(root_base).as_posix()
            except ValueError:
                rel = path.as_posix()
            for number, line in enumerate(text.splitlines(), start=1):
                phrases = user_directed_phrases(line)
                if phrases:
                    sites[f"{rel}:{number}"] = phrases[0]
    return sites


# The sites this cycle MEASURED, each anchored on a stable clause of the refusal that owns
# it. A derivation that matched nothing would pass vacuously, which is this repo's own
# recorded failure (a hardcoded population is blind, and so is an empty derived one), so
# every id here must resolve to a derived site in the named file whose line carries the
# anchor.
#
# TRIAGE RULE FOR A RED HERE, stated where whoever meets it will read it, the way
# `tests/firedrill/_census.py` states its own: a red means the derivation went blind or the
# refusal was reworded. Re-point the anchor at the sentence the refusal now emits. Deleting
# the entry, or widening the grammar until it goes green, is the loosening this map exists
# to stop.
#
# NEW SITES ARE NOT REQUIRED TO BE DECLARED. They are derived automatically and judged by
# the live minting predicates; this map only proves the derivation can still see the four
# sites that are known to exist.
DECLARED_PHRASE_SITES: dict[str, tuple[str, str]] = {
    "state-write-gate": (
        "hooks/scripts/writ-state-write-gate.sh",
        "is Writ gate state. Approvals, mode",
    ),
    "bash-write-state-text": (
        "hooks/scripts/writ-bash-write-gate.sh",
        "it names Writ gate state",
    ),
    "bash-write-state-target": (
        "hooks/scripts/writ-bash-write-gate.sh",
        "it writes to Writ gate state",
    ),
    "test-skeletons-no-test": (
        "writ/session/approval_workflow.py",
        "names no test file",
    ),
}


# ── Wiping benchmark entrypoints (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# The 2026-08-05 incident class, held as a POPULATION rather than as two path literals:
# a benchmark module that calls `clear_all()` empties the whole graph, and nothing in the
# command text that invokes it says so. Two consumers read this one derivation, the gate's
# deny matrix in `tests/test_bash_irreversible_gate.py` and the structural pins in
# `tests/test_benchmark_invocation_guard.py`, so "which benchmarks wipe" has one answer
# instead of two lists that can drift apart.
#
# AST, NOT TEXT, and the difference is a real file in this tree. `benchmarks/
# _corpus_safety.py` names `clear_all()` four times, every one of them inside a docstring,
# and it is the module that REFUSES an unsafe wipe: a text scan files the safety module
# with the destroyers. The hook's own predicate IS text and does match that docstring; that
# over-refusal is deliberate and is pinned in the gate's owner module rather than
# discovered later, because nobody invokes the safety module and fail-closed is the right
# direction at a gate.
#
# NO COUNT IS PINNED HERE AND NONE MAY BE. Every consumer keys its assertions by path, so a
# third wiping benchmark joins the matrix by existing. Non-emptiness is asserted by
# `tests/test_benchmark_invocation_guard.py` rather than by
# `test_count_pin_discipline.py::test_each_derivation_is_non_empty`, whose floor is three
# members and whose subject is the populations that module already owns.
_WIPE_CALL = "clear_all"


def _wipe_call_lines(tree: ast.Module) -> list[int]:
    """1-based lines of every REAL call to `clear_all`, in source order.

    A call, not a mention: `ast.Call` whose callee is `clear_all` or `<obj>.clear_all`.
    A docstring, a comment and a bare attribute reference are all invisible to this,
    which is the whole reason the derivation parses instead of greps.
    """
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name == _WIPE_CALL:
            lines.add(node.lineno)
    return sorted(lines)


def wiping_benchmark_entrypoints(
    *, benchmarks_dir: Path = REPO / "benchmarks"
) -> dict[str, list[int]]:
    """`{"<repo-relative path>": [line, ...]}` for every benchmark module that wipes
    the whole graph.

    Keyed by PATH so a member that loses its guard, or a new member that never had one,
    fails BY NAME rather than by a count that moved.

    `benchmarks_dir` is a keyword for the reason `envelope_emitting_scripts(*,
    scripts_dir=)` gives: the derivation's precision is pinned against synthetic modules
    under `tmp_path`, never against a real benchmark's current wording.
    """
    root = Path(benchmarks_dir)
    out: dict[str, list[int]] = {}
    for path in sorted(root.glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        lines = _wipe_call_lines(tree)
        if lines:
            try:
                rel = path.relative_to(REPO).as_posix()
            except ValueError:
                rel = path.as_posix()
            out[rel] = lines
    return out


# ── Sub-agent seeder reachability (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# The property is PER TOOL, not per script: a sub-agent confined to one tool is governed only
# if some script registered for that tool can reach the seeder. Held as two derivations so
# no test hardcodes a hook or tool name, which is how the third gap (ExitPlanMode) was found
# alongside Grep and Glob instead of being excused by an allowlist entry.
_PRETOOLUSE_EVENT = "PreToolUse"

# A matcher that names no tool matches every tool. Claude Code spells that three ways, and a
# wildcard entry's script therefore covers every tool the manifest names elsewhere.
_WILDCARD_MATCHERS = ("", "*", ".*")

# The two ways a hook script can reach `seed_subagent_cache`. `load_hook_env` calls
# `_writ_seed_subagent_cache` for its 22 callers; a hook that has already consumed stdin
# cannot use it and calls the field-taking entry point instead.
_SEEDER_REACHING_CALL = re.compile(r"\b(?:load_hook_env|writ_seed_subagent_from_fields)\b")


def pretooluse_tool_scripts(*, manifest_path: Path = HOOKS_JSON) -> dict[str, list[str]]:
    """`{tool: [script basename, ...]}` for every tool named by a PreToolUse matcher.

    Each matcher is split on `|`, which is how Claude Code spells a multi-tool
    registration. A WILDCARD matcher is treated as covering every named tool, so a
    catch-all registration counts as coverage for all of them rather than creating a
    phantom tool named `*`.

    `manifest_path` is a keyword for the reason `envelope_emitting_scripts(*, scripts_dir=)`
    gives: the derivation's own precision is proved against a synthetic manifest under
    `tmp_path`, never against the repo's current registrations, which are the thing under
    test rather than the oracle for it.
    """
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    named: dict[str, set[str]] = {}
    wildcard: set[str] = set()
    for entry in (manifest.get("hooks") or {}).get(_PRETOOLUSE_EVENT) or []:
        scripts = set()
        for hook in (entry.get("hooks") or []):
            for token in str(hook.get("command") or "").replace('"', "").split():
                if token.endswith(".sh"):
                    scripts.add(token.rsplit("/", 1)[-1])
        if not scripts:
            continue
        matcher = str(entry.get("matcher") or "")
        if matcher in _WILDCARD_MATCHERS:
            wildcard |= scripts
            continue
        for tool in matcher.split("|"):
            if tool:
                named.setdefault(tool, set()).update(scripts)
    return {tool: sorted(scripts | wildcard) for tool, scripts in sorted(named.items())}


def seeder_reaching_scripts(*, scripts_dir: Path = HOOK_SCRIPTS_DIR) -> list[str]:
    """Hook script basenames whose NON-COMMENT source reaches the sub-agent seeder.

    COMMENTS ARE BLANKED, and that is not a detail: before this cycle
    `writ-debug-code-gate.sh` named `load_hook_env` only in a comment explaining why it
    CANNOT call it, and `writ-pre-write-dispatch.sh` still mentions it twice in prose. A text
    scan that read those would report the exact gap this population exists to expose as
    covered, which is the same reason `_refusal_markers` classifies on code rather than
    header prose.
    """
    return [
        path.name
        for path in sorted(Path(scripts_dir).glob("*.sh"))
        if _SEEDER_REACHING_CALL.search(_blanked_source(path))
    ]


# ── Tab-record `cut -f` sites (plan.md 2412ba38-51e1-4b73-895b-7b240a3c21d3) ──
#
# `bin/lib/gate_advance_outcome.py` prints ONE tab-separated record whose fixed fields come
# first and whose last field is the unbounded, possibly multi-line error. `cut` applies its
# field selection to EVERY line it reads, so a fixed field read off the whole record makes a
# multi-line error smear into the verdict: `$OUTCOME` became `rejected` plus the rest of the
# message, matched none of the outcome words, and the turn reported a daemon outage instead
# of the refusal. The property is one sentence: the FIXED fields are read from the first line
# only, and the trailing unbounded field is not.
#
# DERIVED, never a file list. A per-file assertion goes stale the moment a sixth site lands,
# and this repo has already paid for a hardcoded population that was blind rather than merely
# out of date. `tests/` is deliberately OUTSIDE the spec: a test may legitimately run a
# modeled `cut` expression inside a `bash -c` string, and scanning it would judge a model.
_CUT_SCAN_SPEC: tuple[tuple[Path, str], ...] = (
    (REPO / "hooks" / "scripts", "*.sh"),
    (REPO / "bin" / "lib", "*.sh"),
)

# `NAME=${PARENT%%$'\n'*}`: the no-process first-line slice this tree already uses at
# auto-approve-gate.sh's TIER and EVIDENCE reads and at writ-memory-policy-guard.sh's verdict.
_FIRST_LINE_SLICE = re.compile(
    r"^\s*(?:local\s+|export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)="
    r"\$\{(?P<parent>[A-Za-z_][A-Za-z0-9_]*)%%\$'\\n'\*\}"
)
# The other first-line MECHANISM, and both must be recognized or the derivation reports a
# guarded site as unguarded: a pipeline whose head is restricted with `head -1`/`head -n 1`.
_HEAD_FIRST_LINE = re.compile(r"\bhead\s+(?:-1|-n\s+1)(?=\s|$|\|)")
_CAPTURED_ASSIGNMENT = re.compile(
    r"^\s*(?:local\s+|export\s+)?(?P<name>[A-Za-z_][A-Za-z0-9_]*)=(?:\$\(|`)"
)
# A `cut` carrying a `-f` selector, whatever other flags sit between the two (`cut -s -f1`).
# Non-greedy and stopping at `|` or `)` so the scan cannot run past the end of the pipeline.
_CUT_FIELD_SELECTOR = re.compile(r"\bcut\b[^|)\n]*?-f\s*(?P<selector>[0-9][0-9,\-]*)")
# A variable EXPANSION, which is what a `cut` pipeline reads its record from. `$(` does not
# match: the character after the dollar must open a name.
_VAR_EXPANSION = re.compile(r"\$\{?(?P<name>[A-Za-z_][A-Za-z0-9_]*)\}?")
# An escaped line feed inside the text a record is BUILT from, which is the file saying in
# its own source that this record can carry more than one line.
_RECORD_LINE_BREAK = re.compile(r"\\n")


def first_line_variables(source: str) -> dict[str, str]:
    """`{name: parent}` for every variable `source` assigns as a first-line restriction.

    Both MECHANISMS, because the rule is about the restriction and not about one spelling of
    it: a `%%$'\\n'*` slice records the variable it sliced (the record's raw root), and an
    assignment whose command substitution pipes through `head -1` records an empty parent,
    since the pipeline and not another variable is what was restricted.
    """
    variables: dict[str, str] = {}
    for line in _blanked_lines(source):
        sliced = _FIRST_LINE_SLICE.match(line)
        if sliced:
            variables[sliced.group("name")] = sliced.group("parent")
            continue
        captured = _CAPTURED_ASSIGNMENT.match(line)
        if captured and _HEAD_FIRST_LINE.search(line):
            variables.setdefault(captured.group("name"), "")
    return variables


def _record_statement_shows_a_line_break(lines: list[str], name: str) -> bool:
    """True when the file's own construction of `name` shows a line feed in the record.

    Backslash continuations are followed, because `PHASE_FIELDS=` spans four lines here and a
    statement read one line at a time would answer about a fragment of itself.
    """
    assignment = re.compile(rf"^\s*(?:local\s+|export\s+)?{re.escape(name)}=")
    for index, line in enumerate(lines):
        if not assignment.match(line):
            continue
        statement = line
        cursor = index
        while statement.rstrip().endswith("\\") and cursor + 1 < len(lines):
            cursor += 1
            statement += lines[cursor]
        if _RECORD_LINE_BREAK.search(statement):
            return True
    return False


def _cut_sites_in(lines: list[str], rel: str) -> dict[str, dict]:
    """Every `cut -f` site in one already-blanked file, keyed `"<relpath>:<line>"`."""
    variables = first_line_variables("\n".join(lines))
    sites: dict[str, dict] = {}
    for number, line in enumerate(lines, start=1):
        # FIRST MATCH PER LINE. Every site in this tree owns a line of its own, and the
        # declared-site check is what catches a derivation that went blind for any reason.
        found = _CUT_FIELD_SELECTOR.search(line)
        if not found:
            continue
        pipeline = line[: found.start()]
        read = [match.group("name") for match in _VAR_EXPANSION.finditer(pipeline)]
        source_variable = read[-1] if read else ""
        selector = found.group("selector")
        if _HEAD_FIRST_LINE.search(pipeline):
            guard = "head"
        elif source_variable in variables:
            guard = "slice" if variables[source_variable] else "head"
        else:
            guard = ""
        sites[f"{rel}:{number}"] = {
            "path": rel,
            "line": number,
            "selector": selector,
            # An open range IS the unbounded field; anything else names bounded fields only.
            "kind": "trailing" if selector.endswith("-") else "fixed",
            "source": source_variable,
            # The RAW record a site reads, so a read of a first-line derivative and a read of
            # the raw value are recognized as parsing the same record.
            "record": variables.get(source_variable) or source_variable,
            "guard": guard,
            "text": line.strip(),
        }
    records = {site["record"] for site in sites.values()}
    unbounded = {site["record"] for site in sites.values() if site["kind"] == "trailing"}
    unbounded |= {
        name for name in records if name and _record_statement_shows_a_line_break(lines, name)
    }
    for site in sites.values():
        site["unbounded_record"] = site["record"] in unbounded
    return sites


def tab_record_cut_sites(
    *, spec: tuple[tuple[Path, str], ...] | None = None, base: Path | None = None
) -> dict[str, dict]:
    """`{"<relpath>:<line>": {...}}` for every `cut` invocation carrying a `-f` selector.

    Each site records the `selector` it reads, its `kind` (`fixed` when the selector names
    only bounded fields, `trailing` when it ends in an open range), the `source` variable the
    pipeline reads, the `record` that variable resolves to (a first-line derivative resolves
    to its raw parent, so both reads of one record are one family), the `guard` that restricts
    it to line one (`slice`, `head`, or empty), and whether that record has an
    `unbounded_record` tail.

    UNBOUNDED IS THE SCOPE, and it is measured two ways because the property only exists for
    a record built the way `gate_advance_outcome.py` builds one, fixed fields first and one
    unbounded possibly multi-line field last. A record is unbounded when some site reads an
    open range from it, or when the file's own construction of it shows a line break. The
    seven `cut -s -f<n>` reads of `PHASE_FIELDS` are a CLOSED record by both measures: every
    field is bounded, nothing reads an open range, and no line feed is built into it.

    `spec` and `base` are keywords for the reason `user_directed_phrase_sites(*, spec=)`
    gives: the derivation's own conditionality is proven against synthetic sources under
    `tmp_path`, never by editing the real tree.
    """
    root_base = Path(base or REPO)
    sites: dict[str, dict] = {}
    for root, pattern in spec or _CUT_SCAN_SPEC:
        if not root.is_dir():
            continue
        for path in sorted(root.glob(pattern)):
            if not path.is_file():
                continue
            try:
                rel = path.relative_to(root_base).as_posix()
            except ValueError:
                rel = path.as_posix()
            lines = _blanked_lines(path.read_text(encoding="utf-8", errors="replace"))
            sites.update(_cut_sites_in(lines, rel))
    return sites


def unguarded_fixed_field_cuts(
    *, spec: tuple[tuple[Path, str], ...] | None = None, base: Path | None = None
) -> dict[str, dict]:
    """The `fixed` sites of an unbounded record whose input is not restricted to line one.

    This is the defect itself, and it must be empty: a fixed field read from the whole record
    receives every later line of the error too, and no comparison against an outcome word can
    then match.
    """
    return {
        key: site
        for key, site in tab_record_cut_sites(spec=spec, base=base).items()
        if site["kind"] == "fixed" and site["unbounded_record"] and not site["guard"]
    }


def truncating_trailing_cuts(
    *, spec: tuple[tuple[Path, str], ...] | None = None, base: Path | None = None
) -> dict[str, dict]:
    """The `trailing` reads that ARE line-restricted, within a record family that also has a
    fixed-field read.

    The opposite error, and it must be empty too: the trailing field is the unbounded error,
    and guarding it the way the fixed fields are guarded would silently truncate every
    multi-line refusal to its first line. SCOPED TO A RECORD FAMILY so the rule fires on the
    shape this defect lives in and cannot false-red on an unrelated open-range `cut` that has
    no fixed-field sibling and therefore is not this record shape at all.
    """
    sites = tab_record_cut_sites(spec=spec, base=base)
    families = {
        (site["path"], site["record"]) for site in sites.values() if site["kind"] == "fixed"
    }
    return {
        key: site
        for key, site in sites.items()
        if site["kind"] == "trailing"
        and site["guard"]
        and (site["path"], site["record"]) in families
    }


# The sites this cycle MEASURED, each anchored on a stable clause of its own line, in the
# shape `DECLARED_PHRASE_SITES` uses: the LINE is resolved from the derivation rather than
# written down, because a line literal here would go stale on the next edit above it while
# the anchor says what the site IS.
#
# TRIAGE RULE FOR A RED HERE: the derivation went blind, or the site was rewritten. Re-point
# the anchor at the expression that site now carries. Deleting the entry, or widening the
# grammar until it goes green, is the loosening this map exists to stop.
#
# NEW SITES ARE NOT REQUIRED TO BE DECLARED. They are derived automatically and judged by the
# two finding predicates above; this map only proves the derivation can still see the sites
# that are known to exist, INCLUDING one read of the closed `PHASE_FIELDS` record.
#
# WHICH NARROWING THIS MAP ACTUALLY CATCHES, measured rather than assumed. There are two ways
# to narrow the derivation, and this map catches only one of them:
#   DISCOVERY narrowing (the scan stops visiting the file, or the line) -- CAUGHT HERE. The
#   `PHASE_FIELDS` entry stops resolving by path and line, and the declared-site test reds.
#   CLASSIFICATION narrowing (the scan still finds every site, but `unbounded_record` is
#   hardcoded to something like `record == "OUTCOME_RAW"`) -- NOT caught here. Every declared
#   entry still resolves and both real-tree finding sets stay empty, because the real tree is
#   clean either way. What catches that is the synthetic mutation tree in
#   tests/test_tab_record_cut_guard.py, whose fixtures deliberately name their variable `RAW`
#   rather than `OUTCOME_RAW`, so a derivation keyed to this file's variable names sees
#   nothing there and its four mutation directions red.
# Both were verified by mutation. Trusting this map alone for the second case is the mistake
# this paragraph exists to prevent.
DECLARED_CUT_SITES: dict[str, tuple[str, str]] = {
    "advance-outcome-verdict": (
        "hooks/scripts/auto-approve-gate.sh",
        'OUTCOME=$(printf \'%s\' "$OUTCOME_LINE" | cut -f1)',
    ),
    "advance-outcome-validated": (
        "hooks/scripts/auto-approve-gate.sh",
        'VALIDATED=$(printf \'%s\' "$OUTCOME_LINE" | cut -f3)',
    ),
    "advance-outcome-token-spent": (
        "hooks/scripts/auto-approve-gate.sh",
        'TOKEN_SPENT=$(printf \'%s\' "$OUTCOME_LINE" | cut -f4)',
    ),
    "advance-outcome-phase": (
        "hooks/scripts/auto-approve-gate.sh",
        'ADVANCED_TO=$(printf \'%s\' "$OUTCOME_LINE" | cut -f2)',
    ),
    "advance-outcome-error": (
        "hooks/scripts/auto-approve-gate.sh",
        'GATE_ERROR=$(printf \'%s\' "$OUTCOME_RAW" | cut -f5-)',
    ),
    "phase-fields-next-gate": (
        "hooks/scripts/auto-approve-gate.sh",
        'NEXT_GATE=$(printf \'%s\' "$PHASE_FIELDS" | cut -s -f3)',
    ),
}
