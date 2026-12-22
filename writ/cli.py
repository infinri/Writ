"""Writ CLI -- typer entrypoint for all writ commands."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import typer

from writ.config import get_neo4j_uri, get_neo4j_user, get_neo4j_password

if TYPE_CHECKING:
    from writ.session.gate_token import GateIdentity

DEFAULT_BIBLE_DIR = "bible/"
DEFAULT_HOST = "localhost"
DEFAULT_PORT = 8765

app = typer.Typer(
    name="writ",
    help="Hybrid RAG knowledge retrieval service for AI coding rule enforcement.",
)


@asynccontextmanager
async def _writ_db():
    """Open a Neo4j connection from config and always close it. Single source for
    the per-command connection lifecycle (was duplicated across ~14 commands).
    Neo4jConnection import stays deferred so DB-free commands (e.g. serve) don't
    pull the driver at CLI startup. A refused development password exits 78 with the
    remedy instead of a traceback."""
    from writ.config import DEV_REFUSAL_EXIT_CODE, DevPasswordRefused
    from writ.graph.db import Neo4jConnection
    try:
        db = Neo4jConnection(get_neo4j_uri(), get_neo4j_user(), get_neo4j_password())
    except DevPasswordRefused as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=DEV_REFUSAL_EXIT_CODE) from None
    try:
        yield db
    finally:
        await db.close()


RELOAD_PATH = "/retrieval/reload"
# Bounded per socket operation (connect, send, receive), so the worst case is a few of
# these. A cache-miss rebuild can outlast this, and the reload then completes in the
# daemon after the CLI has moved on; GET /health shows the generation it reached.
RELOAD_TIMEOUT_SECONDS = 5.0


def _reload_problem(status: int, text: str, delivered: bool) -> str | None:
    """None when the daemon confirmed the reload, else what went wrong, in a few words."""
    if status == 0:
        if delivered:
            return (f"the daemon did not answer within {RELOAD_TIMEOUT_SECONDS:g} s; it may "
                    "still be rebuilding, GET /health shows its generation")
        return "nothing is listening on the daemon socket"
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return f"HTTP {status}: unexpected answer"
    if status == 200 and body.get("status") in ("swapped", "unchanged"):
        return None
    return str(body.get("error") or f"HTTP {status}")


def _notify_daemon_reload() -> None:
    """Ask the running daemon to serve this command's graph write now. Never raises.

    Program item 2: the daemon builds its retrieval indexes from the graph, so a CLI write
    reached retrieval only after a restart. Uses the shared daemon client
    (bin/lib/writ_daemon_client.py, loaded the way writ/session/feedback.py loads it),
    socket-only because the reload route refuses TCP. Silent when no daemon socket exists
    and when the reload is confirmed; one stderr line otherwise. The exit code never
    changes: the command's own write has already succeeded. WRIT_DAEMON_RELOAD=0 skips the
    request (the test suite sets it so a test-run write never reaches the operator's daemon).
    """
    if os.environ.get("WRIT_DAEMON_RELOAD", "").strip() == "0":
        return
    try:
        from writ.config import get_daemon_socket_path
        from writ.session.feedback import _daemon_client

        client = _daemon_client()
        socket_path = get_daemon_socket_path()
        if not client.socket_available(socket_path):
            return
        problem = _reload_problem(*client.post_json_outcome(
            RELOAD_PATH, {}, socket_path=socket_path,
            timeout=RELOAD_TIMEOUT_SECONDS, tcp_fallback=False,
        ))
    except Exception as exc:  # noqa: BLE001 - a notice must never fail a command that succeeded
        problem = f"{type(exc).__name__}: {exc}"
    if problem:
        typer.echo(
            f"Notice: the Writ daemon did not reload ({problem}). It serves the previous "
            "rules until its next reload or restart.",
            err=True,
        )


@app.command(name="analyze-friction")
def analyze_friction(
    log: Path | None = typer.Option(
        None,
        help="Path to a single friction log. Default: the project's split "
             "audit+friction+metrics streams, including rotated archives.",
    ),
    since: int = typer.Option(0, help="Only include events from the last N days (0 = all)."),
    top: int = typer.Option(10, help="Cap top-N rankings."),
    rotate: bool = typer.Option(False, help="Rotate log to .1 if it exceeds 5MB, then exit."),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON instead of text."),
    rule: str | None = typer.Option(None, "--rule", help="Filter events to a single rule_id."),
    rule_effectiveness: bool = typer.Option(False, "--rule-effectiveness", help="Per-rule denial-stick-rate (Phase 5)."),
    skill_usage: bool = typer.Option(False, "--skill-usage", help="Skill loads vs playbook completion (Phase 5)."),
    playbook_compliance: bool = typer.Option(False, "--playbook-compliance", help="Per-playbook in-order compliance (Phase 5)."),
    graduation_candidates: bool = typer.Option(False, "--graduation-candidates", help="Rules ready to graduate (Phase 5)."),
    trim_candidates: bool = typer.Option(False, "--trim-candidates", help="Rules / skills with low activation (Phase 5)."),
    quality_judge_false_positives: bool = typer.Option(False, "--quality-judge-false-positives", help="Per-rubric override rates (Phase 5)."),
) -> None:
    """Summarize workflow-friction.log: event counts, hook p95s, top rules, gate activity.

    Phase 5 flags select a single analyzer and emit a focused report. They
    are mutually exclusive with each other and with the default summary.
    """
    from writ.analysis.friction import (
        load_events, resolve_log_path, summarize, format_report, rotate_if_needed,
    )

    if rotate:
        # --rotate acts on ONE file, so it keeps the legacy single-log resolution
        # (explicit --log, then WRIT_FRICTION_LOG, then ./workflow-friction.log)
        # rather than the split streams the analysis paths now read. The stream
        # tree has its own sweep: `writ logs rotate`.
        target = resolve_log_path(log)
        rotated = rotate_if_needed(target)
        typer.echo(f"{'rotated' if rotated else 'no rotation needed'}: {target}")
        return

    # Phase 5: mutual exclusion of analyzer flags.
    phase5_flags = {
        "--rule-effectiveness": rule_effectiveness,
        "--skill-usage": skill_usage,
        "--playbook-compliance": playbook_compliance,
        "--graduation-candidates": graduation_candidates,
        "--trim-candidates": trim_candidates,
        "--quality-judge-false-positives": quality_judge_false_positives,
    }
    active = [name for name, on in phase5_flags.items() if on]
    if len(active) > 1:
        typer.echo(
            f"Error: flags {', '.join(active)} are mutually exclusive. Use one at a time.",
            err=True,
        )
        raise typer.Exit(code=2)

    if active:
        _run_phase5_report(active[0], log, since, top, json_output)
        return

    if json_output or rule:
        _render_phase4_summary(log, rule, json_output)
        return

    events = load_events(log)
    since_days = since if since > 0 else None
    summary = summarize(events, top=top, since_days=since_days)
    typer.echo(format_report(summary))


def _run_phase5_report(flag: str, log: Path | None, since: int, top: int, json_output: bool) -> None:
    """Phase 5: run the single analyzer selected by `flag` and emit its focused report.

    D-CLI-REGISTRY: per-flag (analyzer, default_since_days, headers, row->cells) live in one
    table, replacing a 6-way if/elif. default_since_days=None means the analyzer takes no
    since_days arg (graduation-candidates); `since or default` preserves the per-flag default
    when --since is 0.
    """
    from writ.analysis.friction import (
        parse_log,
        analyze_rule_effectiveness, analyze_skill_usage,
        analyze_playbook_compliance, analyze_graduation_candidates,
        analyze_trim_candidates, analyze_quality_judge_false_positives,
    )
    events = parse_log(log)
    since_days = since if since > 0 else 0
    analyzers = {
        "--rule-effectiveness": (
            analyze_rule_effectiveness, 30,
            ["rule_id", "activations", "stuck", "stick_rate", "rationalizations"],
            lambda r: [r.rule_id, r.activations, r.stuck_denials,
                       f"{r.denial_stick_rate:.2f}", r.rationalizations],
        ),
        "--skill-usage": (
            analyze_skill_usage, 60,
            ["skill_id", "loads", "completions", "completion_rate"],
            lambda r: [r.skill_id, r.loads, r.completions, f"{r.completion_rate:.2f}"],
        ),
        "--playbook-compliance": (
            analyze_playbook_compliance, 30,
            ["playbook_id", "runs", "compliant", "skip_points"],
            lambda r: [r.playbook_id, r.runs, r.compliant_runs,
                       ", ".join(r.common_skip_points)],
        ),
        "--graduation-candidates": (
            analyze_graduation_candidates, None,
            ["rule_id", "days_stable", "current", "recommended", "stick_rate"],
            lambda r: [r.rule_id, r.days_stable, r.current_tier, r.recommended_tier,
                       f"{r.denial_stick_rate:.2f}"],
        ),
        "--trim-candidates": (
            analyze_trim_candidates, 90,
            ["entity", "type", "activations", "last_seen", "recommendation"],
            lambda r: [r.entity_id, r.entity_type, r.activations_in_window,
                       r.last_activation or "-", r.recommendation],
        ),
        "--quality-judge-false-positives": (
            analyze_quality_judge_false_positives, 30,
            ["rubric", "fails", "overrides", "override_rate"],
            lambda r: [r.rubric, r.total_fails, r.overrides, f"{r.override_rate:.2f}"],
        ),
    }
    analyzer, default_days, headers, extract = analyzers[flag]
    if default_days is None:
        rows: list = analyzer(events, top=top)
    else:
        rows = analyzer(events, since_days=since_days or default_days, top=top)
    cells = [extract(r) for r in rows]

    if json_output:
        typer.echo(json.dumps([r.model_dump() for r in rows]))
    else:
        typer.echo(" | ".join(str(h) for h in headers))
        typer.echo("-" * 60)
        for row in cells:
            typer.echo(" | ".join(str(c) for c in row))


def _render_phase4_summary(log: Path | None, rule: str | None, json_output: bool) -> None:
    """Phase 4 path: Pydantic-validated events with --json / --rule filters."""
    from writ.analysis.friction import parse_log, aggregate_by_rule, aggregate_by_event
    events = parse_log(log)
    if rule:
        events = [e for e in events if e.rule_id == rule]
    payload = {
        "by_rule": aggregate_by_rule(events),
        "by_event": aggregate_by_event(events),
        "total": len(events),
    }
    if json_output:
        typer.echo(json.dumps(payload))
    else:
        typer.echo(f"Events matching rule={rule}: {payload['total']}")
        for rid, n in payload["by_rule"].items():
            typer.echo(f"  {rid}: {n}")
        for evt, n in payload["by_event"].items():
            typer.echo(f"  event={evt}: {n}")


@app.command(name="audit-session")
def audit_session(
    session_id: str = typer.Argument(..., help="The session id to audit."),
    log: Path | None = typer.Option(
        None,
        help="Path to a single friction log. Default: the project's split "
             "audit+friction+metrics streams, including rotated archives.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit structured JSON instead of text."),
) -> None:
    """Per-session timeline + summary from workflow-friction.log.

    Filters the friction log to one session_id and presents:
      - Phase progression (planning -> testing -> implementation -> complete)
      - Mode + orchestrator state
      - Rule / skill / playbook loads with counts
      - Gate denials with the offending rule_id
      - Subagent dispatches
      - Always-on bundle injections
      - Token consumption breakdown by query_source

    Structured per-session audit -- filterable, machine-parseable,
    persists across compactions and session boundaries.
    """
    import json as _json

    from writ.analysis.friction import (
        aggregate_session,
        load_events,
        render_audit_json,
        render_audit_text,
    )

    events = load_events(log)
    session_events = [e for e in events if e.get("session") == session_id]

    if not session_events:
        if json_output:
            typer.echo(_json.dumps({
                "session": session_id,
                "event_count": 0,
                "message": "no events found for this session",
            }))
        else:
            typer.echo(f"No events found for session {session_id} in {log}.")
        return

    agg = aggregate_session(session_events)
    if json_output:
        typer.echo(render_audit_json(session_id, session_events, agg))
    else:
        typer.echo(render_audit_text(session_id, session_events, agg))


@app.command(name="token-audit")
def token_audit(
    transcript: str = typer.Argument(..., help="Path to a Claude Code transcript jsonl."),
    friction: str = typer.Option(None, help="Optional workflow-friction.log for Writ attribution."),
    model: str = typer.Option(
        None, help="Fallback model id, used only for responses whose record carries no model"),
    as_json: bool = typer.Option(False, "--json", help="Emit the scorecard as JSON."),
    project: str = typer.Option(
        None, help="Log project whose metrics stream holds subagent_usage summaries "
                   "(default: resolved from the current directory)."),
) -> None:
    """FOOTPRINT observer (WRIT-TOKEN-BLUEPRINT P0): per-session token COST from a CC transcript.

    Denominator only -- silent on trajectory/efficacy; judge those from real-session evidence.
    Fails loud (exit 2) if the transcript usage schema is unrecognized, rather than emit a wrong
    number."""
    import os
    from pathlib import Path

    from writ.analysis.token_audit import (
        TokenAuditSchemaError, load_usage_summaries, render_json, render_text, scorecard,
    )
    summaries = None
    summaries_warning = None
    try:
        from writ.shared.logging import resolve_project
        summaries = load_usage_summaries(Path(transcript).stem,
                                         project or resolve_project(os.getcwd()))
    except Exception as e:  # summaries are a fallback; losing them must not fail the audit
        summaries_warning = {"kind": "usage_summaries_unavailable", "error": type(e).__name__}
    try:
        card = scorecard(transcript, friction, model, usage_summaries=summaries)
    except TokenAuditSchemaError as e:
        typer.echo(f"[token-audit] SCHEMA CANARY FAILED: {e}", err=True)
        raise typer.Exit(2)
    except OSError as e:
        typer.echo(f"[token-audit] cannot read transcript: {e}", err=True)
        raise typer.Exit(1)
    if summaries_warning is not None:
        card["warnings"].append(summaries_warning)
    typer.echo(render_json(card) if as_json else render_text(card))


@app.command(name="corpus-footprint")
def corpus_footprint(
    bible_dir: str = typer.Argument(None, help="Bible dir (default: the skill's bible/)."),
    top: int = typer.Option(20, help="Top-N bloat cut-candidates to rank."),
    domain: str = typer.Option(None, help="Restrict to one domain."),
    include_methodology: bool = typer.Option(False, "--include-methodology", help="Also scan methodology/."),
    as_json: bool = typer.Option(False, "--json", help="Emit the scorecard as JSON."),
) -> None:
    """No-API corpus footprint: rank per-rule bloat (WASTE) cut-candidates. Proposes, never applies."""
    import os
    from writ.analysis import corpus_footprint as cf
    from writ.analysis.token_audit import render_json
    if not bible_dir:
        bible_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), "bible")
    try:
        card = cf.scorecard(bible_dir, top=top, domain=domain, include_methodology=include_methodology)
        typer.echo(render_json(card) if as_json else cf.render_text(card))
    except cf.CorpusFootprintError as e:
        typer.echo(f"CORPUS CANARY FAILED: {e}", err=True)
        raise typer.Exit(2)
    except OSError as e:
        typer.echo(f"corpus-footprint: {e}", err=True)
        raise typer.Exit(1)


@app.command(name="injection-footprint")
def injection_footprint(
    mode: str = typer.Option("work", "--mode", help="Session mode to measure (work, debug, review, ...)."),
    prompt: str = typer.Option(..., "--prompt", help="The probe prompt to retrieve against."),
    base_url: str = typer.Option(f"http://{DEFAULT_HOST}:{DEFAULT_PORT}", "--base-url",
                                 help="Writ daemon base URL."),
    budget: int = typer.Option(None, "--budget", help="Budget tokens (default: the fresh-session budget)."),
    at: str = typer.Option("prompt", "--at", help="Always-on injection point to filter by."),
    as_json: bool = typer.Option(False, "--json", help="Emit the report as JSON."),
) -> None:
    """Measure ONE probe turn's rendered injection: bytes per channel, per rule, per field.

    Read-only diagnostic. /always-on is a GET and /query is posted without a session_id, so
    a measurement run mutates no session cache and leaves no retrieval telemetry row. Fails
    loud (exit 2) when the daemon is unreachable rather than reporting zero bytes, because a
    zero-byte report from a stopped daemon reads as a win."""
    from writ.analysis import injection_footprint as ifp
    kwargs = {"base_url": base_url, "mode": mode, "probe_prompt": prompt, "at": at}
    if budget is not None:
        kwargs["budget_tokens"] = budget
    try:
        report = ifp.build_report(**kwargs)
    except ifp.InjectionFootprintError as e:
        typer.echo(f"INJECTION FOOTPRINT CANARY FAILED: {e}", err=True)
        raise typer.Exit(2)
    typer.echo(ifp.render_json(report) if as_json else ifp.render_text(report))


@app.command(name="blackbox-census")
def blackbox_census(
    log: str = typer.Option(None, "--log", help="Capture log to read (default: ~/.claude/writ-blackbox.jsonl)."),
    out: str = typer.Option(None, "--out", help="Artifact to write (default: the installation's V1 reference census)."),
    cc_version: str = typer.Option("unknown", "--cc-version", help="The Claude Code build this capture window came from."),
    as_json: bool = typer.Option(False, "--json", help="Print the census to stdout instead of writing the artifact."),
) -> None:
    """Regenerate the payload census from a blackbox capture log.

    Reads only; capture coverage is not changed here. The artifact substantiates the
    `delivery_provenance` tags in writ/shared/delivery.py: an entry backed by no captured
    record stays `unproven` rather than being asserted, which is what keeps the fire drill
    from asserting a documentation claim. An absent or empty log is NOT an error; it yields
    a well-formed artifact with zero records and every registered event listed under
    events_never_observed, which is the correct state right after capture is switched on."""
    from writ.analysis.blackbox import build_census, read_capture_records
    from writ.shared.delivery import CENSUS_PATH

    def _home_relative(path: Path) -> str:
        home = Path(os.path.expanduser("~"))
        try:
            return "~/" + str(path.relative_to(home))
        except ValueError:
            return str(path)

    log_path = Path(log) if log else Path(os.path.expanduser("~/.claude/writ-blackbox.jsonl"))
    records = read_capture_records(log_path)
    census = build_census(records, claude_code_version=cc_version)
    # HOME-RELATIVE, never absolute. This artifact is COMMITTED, and the public mirror
    # would otherwise carry the generating machine's home path (and so its username)
    # forever. The provenance that matters is WHICH log this came from, which `~/...`
    # states just as well while staying true on anyone else's machine.
    census["source_log"] = _home_relative(log_path)
    payload = json.dumps(census, indent=2, sort_keys=True) + "\n"
    if as_json:
        typer.echo(payload)
        return
    out_path = Path(out) if out else Path(CENSUS_PATH)
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")
    except OSError as e:
        typer.echo(f"blackbox-census: cannot write {out_path}: {e}", err=True)
        raise typer.Exit(1)
    # The origin split rides on the SUMMARY LINE, not only inside the artifact. Roughly a
    # third of the capture is hand-built probe payloads, so a bare record_count reads as a
    # count of real Claude Code traffic and overstates the evidence by the contaminated share.
    origins = census["origin_counts"]
    typer.echo(
        f"blackbox-census: {census['record_count']} records "
        f"(harness {origins['harness']}, "
        f"undetermined {origins['undetermined']}, "
        f"synthetic {origins['synthetic']}), "
        f"{len(census['records'])} record classes, "
        f"{len(census['events_never_observed'])} events never observed -> {out_path}"
    )


@app.command()
def serve(
    port: int = typer.Option(DEFAULT_PORT, help="Port to bind the service to."),
    host: str = typer.Option(DEFAULT_HOST, help="Host to bind the service to."),
) -> None:
    """Start Writ service on a private unix socket AND the TCP port. Pre-warms indexes.

    TWO LISTENERS, ONE PROCESS. `Server.serve(sockets=[...])` takes a socket list, so
    both transports are served by the same app and the same warmed index. The socket
    is the private door for hooks; TCP stays because `/dashboard` and `/explore` are
    HTML for a browser and a browser cannot open a unix socket.

    The socket's PARENT DIRECTORY is created 0700 before the bind, and that is the
    isolation: uvicorn chmods the socket itself to 0o666. An unusable path (over the
    AF_UNIX byte cap) or a failed bind logs the reason and serves TCP alone, because a
    transport upgrade must never stop the daemon from starting.
    """
    from writ.config import DEV_REFUSAL_EXIT_CODE, DevPasswordRefused, refuse_dev_password

    # Program item 3: refuse before binding anything. The lifespan would refuse too (it builds a
    # Neo4jConnection), but only after the port and socket were taken, and as a traceback.
    try:
        refuse_dev_password(get_neo4j_password())
    except DevPasswordRefused as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=DEV_REFUSAL_EXIT_CODE) from None

    import uvicorn

    from writ.config import (
        MAX_SOCKET_PATH,
        get_daemon_socket_path,
        prepare_socket_dir,
        socket_is_live,
        socket_path_usable,
    )
    from writ.server import app as fastapi_app

    # TCP IS BOUND FIRST, and the order is the fix, not a preference. Binding the
    # socket first meant a second `writ serve` unlinked the RUNNING daemon's socket,
    # bound its own, then died on the already-taken port, leaving a socket file with
    # nothing behind it. Measured here: the daemon logged "Listening on unix socket"
    # at 15:01, the file's mtime was 15:39, and a connect returned errno 111 while
    # that same daemon still answered on TCP. Binding the port first makes a
    # duplicate start fail before it can touch the socket.
    tcp_config = uvicorn.Config(fastapi_app, host=host, port=port, log_level="info")
    sockets = [tcp_config.bind_socket()]

    sock_path = get_daemon_socket_path()
    if not socket_path_usable(sock_path):
        typer.echo(
            f"Socket path unusable (over the {MAX_SOCKET_PATH}-byte AF_UNIX cap): "
            f"{sock_path}; serving TCP only.",
            err=True,
        )
        sock_path = ""
    if sock_path and socket_is_live(sock_path):
        # Belt and braces behind the bind order: another daemon on a different port
        # can hold this socket, and stealing it would disconnect its clients.
        typer.echo(
            f"{sock_path} is already being served by another process; serving TCP only.",
            err=True,
        )
        sock_path = ""
    if sock_path:
        try:
            prepare_socket_dir(sock_path)
            if os.path.exists(sock_path):
                os.unlink(sock_path)
            uds_config = uvicorn.Config(fastapi_app, uds=sock_path, log_level="info")
            sockets.append(uds_config.bind_socket())
            typer.echo(f"Listening on unix socket {sock_path}")
        except OSError as exc:
            typer.echo(f"Could not bind {sock_path} ({exc}); serving TCP only.", err=True)

    typer.echo(f"Starting Writ service on {host}:{port}")
    typer.echo("Pre-warming indexes...")
    server = uvicorn.Server(tcp_config)
    asyncio.run(server.serve(sockets=sockets))


@app.command(name="import-markdown")
def import_markdown(
    path: Path = typer.Argument(Path(DEFAULT_BIBLE_DIR), help="Path to Markdown source directory."),
    only: str | None = typer.Option(
        None,
        "--only",
        help="Comma-separated node_types to import (e.g. 'Rule', 'Skill,Playbook'). Default: import all.",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Parse and validate without writing to the database.",
    ),
    no_export: bool = typer.Option(
        False,
        "--no-export",
        help="Skip the auto-export round-trip (regenerating rules.md from the graph). "
        "For setup/fixture imports that only need the graph populated, not the source rewritten.",
    ),
    compress: bool = typer.Option(
        False,
        "--compress/--no-compress",
        help="After a successful ingest, regenerate the graph-only Abstraction layer "
        "(clusters non-mandatory rules). Maintainer-only: needs the [fallback] "
        "sentence-transformers dep; if absent, warns and continues (ingest still succeeds). "
        "Default OFF (the abstraction layer is a regenerable materialized view).",
    ),
) -> None:
    """Import bible content (Rules + methodology) into the graph. Validates schema. Triggers export."""
    from writ.graph.methodology_ingest import (
        KNOWN_NODE_TYPES,
        finish_import,
        ingest_path,
    )

    # Parse --only CSV.
    parsed_only: set[str] | None = None
    if only is not None:
        parsed_only = {tok.strip() for tok in only.split(",") if tok.strip()}
        if not parsed_only:
            parsed_only = None

    # Validate every --only token before any DB work; surface a clean error
    # with the unknown token AND the sorted list of valid types (API-ERROR-002).
    if parsed_only:
        unknown = sorted(parsed_only - KNOWN_NODE_TYPES)
        if unknown:
            valid = sorted(KNOWN_NODE_TYPES)
            typer.echo(
                f"Error: unknown --only type(s): {', '.join(unknown)}. "
                f"Valid types: {', '.join(valid)}.",
                err=True,
            )
            raise typer.Exit(code=2)

    wrote = {"graph": False}

    async def _run() -> int:
        async with _writ_db() as db:
            wrote["graph"] = not dry_run
            report = await ingest_path(
                path, db, only=parsed_only, dry_run=dry_run,
            )
            typer.echo(report.render())
            for err in report.errors:
                typer.echo(str(err), err=True)

            # is_default_root is computed here (from the CLI default constant)
            # and passed to finish_import so the ingest library stays free of
            # the CLI default. It gates the auto-export in finish_import: on a
            # subdirectory import the exporter would write the WHOLE graph back
            # through a file-location lookup scoped to that subdir and create
            # bogus duplicates.
            is_default_root = (
                path.resolve() == Path(DEFAULT_BIBLE_DIR).resolve()
            )
            result = await finish_import(
                report,
                db,
                path,
                dry_run=dry_run,
                no_export=no_export,
                compress=compress,
                parsed_only=parsed_only,
                is_default_root=is_default_root,
            )
            if result["exported"] is not None:
                typer.echo(
                    f"Exported {result['exported']['rules_exported']} rules to {path}"
                )
            if result["compress_import_error"] is not None:
                typer.echo(
                    _compress_dep_error_message(
                        "import-markdown --compress",
                        result["compress_import_error"],
                        prefix="WARNING",
                    ),
                    err=True,
                )
            elif result["compressed"] is not None:
                typer.echo(
                    f"Compressed: created {len(result['compressed']['abstractions'])} "
                    f"abstractions"
                )
            elif result["materialized"] is not None:
                typer.echo(
                    f"Materialized {result['materialized']} abstractions from artifact"
                )
            return 1 if report.errors else 0
    try:
        exit_code = asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()
    if exit_code:
        raise typer.Exit(code=exit_code)


@app.command()
def prune(
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="List parity-violation candidates (graph nodes absent from markdown) without deleting.",
    ),
    bible_dir: Path = typer.Option(
        Path(DEFAULT_BIBLE_DIR),
        "--bible-dir",
        help="Markdown corpus to compare the graph against.",
    ),
) -> None:
    """Detect graph nodes absent from the bible markdown (parity violations).

    With --dry-run, prints each flagged node id and issues no DELETE. The
    dry-run path never mutates the graph.
    """
    from writ.graph.integrity import IntegrityChecker

    wrote = {"graph": False}

    async def _run() -> None:
        async with _writ_db() as db:
            wrote["graph"] = not dry_run
            checker = IntegrityChecker(db._driver, db._database)
            checker._default_bible_dir = bible_dir
            violations = await checker.detect_parity_violations()

            if not violations:
                typer.echo("No parity violations found.")
                return

            typer.echo(f"Parity violations ({len(violations)}):")
            for v in violations:
                node_id = v["id"] if isinstance(v, dict) else v
                typer.echo(f"  {node_id}")

            if dry_run:
                typer.echo("\nDry run: no nodes removed.")
    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


@app.command(name="reconcile")
def reconcile(
    bible_dir: Path = typer.Option(
        Path(DEFAULT_BIBLE_DIR),
        "--bible-dir",
        help="Markdown corpus (source-of-truth) to reconcile the graph against.",
    ),
    project: str = typer.Option(
        "writ",
        "--project",
        help="Project scope to reconcile (M.1: never touches another project's nodes/edges).",
    ),
) -> None:
    """Make the graph match the source-of-truth: delete stale nodes/edges and clear stale props.

    Thin wrapper over the library `reconcile`. Imports the bible (upsert), then
    removes graph nodes/edges ABSENT from the source (exempting graph-first
    proposed/graduation_pending nodes) and clears stale managed props. This is the
    command `writ validate` points at when it reports edge-parity or graph-only drift.
    """
    from writ.graph.methodology_ingest import reconcile as _reconcile

    wrote = {"graph": False}

    async def _run() -> None:
        async with _writ_db() as db:
            wrote["graph"] = True
            try:
                result = await _reconcile(bible_dir, db, project=project)
            except ValueError as exc:
                # The library reconcile refuses to run against an empty oracle
                # (would wipe the corpus). Surface it as a clean exit, not a
                # traceback -- mirrors add/edit/propose error handling.
                wrote["graph"] = False
                typer.echo(f"ERROR: reconcile aborted: {exc}", err=True)
                raise typer.Exit(code=1) from exc
            deleted_nodes = result["deleted_nodes"]
            deleted_edges = result["deleted_edges"]
            cleared_props = result["cleared_props"]
            cleared_count = sum(len(v) for v in cleared_props.values())
            typer.echo(
                f"Reconciled {bible_dir} (project={project}): "
                f"deleted {len(deleted_nodes)} node(s), "
                f"deleted {len(deleted_edges)} edge(s), "
                f"cleared {cleared_count} prop(s) on {len(cleared_props)} node(s)."
            )
            for nid in deleted_nodes:
                typer.echo(f"  - node {nid}")
            for etype, src, tgt in deleted_edges:
                typer.echo(f"  - edge {etype} {src} -> {tgt}")
            for nid, props in cleared_props.items():
                typer.echo(f"  - props {nid}: {', '.join(props)}")
    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


def _hook_lint_summary(findings: list[dict]) -> str:
    """Header line for the #7C hook-delivery lint block in `writ validate`.

    Counts the three actionable severities `writ.hooks_lint.lint_hooks` emits,
    with "rejected" first so the header mirrors the sort order the linter
    already applies. "error" (the unreadable-hooks.json case) is deliberately
    excluded from every count: it is not a delivery finding, and it still
    prints in the body loop below the header.

    Returns "" for an empty findings list so the caller's `if findings:` guard
    and this helper can never disagree about when the block stays silent.
    """
    if not findings:
        return ""
    counted = ("rejected", "inert", "review")
    counts = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in counted}
    return (
        "\nHook delivery lint (#7C, WARNING) -- "
        + ", ".join(f"{counts[sev]} {sev}" for sev in counted)
        + ":"
    )


@app.command()
def validate(
    review_confidence: bool = typer.Option(
        False, "--review-confidence", help="List rules at migration default confidence."
    ),
    benchmark: bool = typer.Option(False, "--benchmark", help="Report integrity check duration."),
    bible_dir: Path = typer.Option(
        Path(DEFAULT_BIBLE_DIR),
        "--bible-dir",
        help="Markdown corpus to check graph/markdown parity against.",
    ),
) -> None:
    """Run integrity checks: conflicts, orphans, staleness, redundancy."""
    import time

    from writ.graph.integrity import IntegrityChecker

    async def _run() -> int:
        async with _writ_db() as db:
            checker = IntegrityChecker(db._driver, db._database)
            start = time.perf_counter()
            findings = await checker.run_all_checks(bible_dir=bible_dir)
            elapsed_ms = (time.perf_counter() - start) * 1000

            from writ.graph.validate_report import render_findings

            stdout_lines, stderr_lines = render_findings(findings)
            for line in stdout_lines:
                typer.echo(line)
            for line in stderr_lines:
                typer.echo(line, err=True)

            if review_confidence:
                defaults = await checker.detect_confidence_defaults()
                typer.echo(f"\nRules at default confidence ({len(defaults)}):")
                for d in defaults:
                    typer.echo(f"  {d}")

            if benchmark:
                typer.echo(f"\nIntegrity check completed in {elapsed_ms:.1f}ms")

            # #7C: static hook-delivery lint (not graph-based). WARNING-only --
            # surfaces injectors whose rules cannot reach the model; does not
            # affect the integrity exit code (the C1 lesson: prove clean first).
            from writ.hooks_lint import lint_hooks
            plugin_root = Path(__file__).resolve().parents[1]
            hooks_json = plugin_root / "hooks" / "hooks.json"
            if hooks_json.exists():
                hl = lint_hooks(hooks_json, plugin_root)
                if hl:
                    typer.echo(_hook_lint_summary(hl))
                    for f in hl:
                        typer.echo(
                            f"  [{f['severity']}] {f['event']}:{f['matcher'] or '*'} "
                            f"{f['script']}"
                        )
                        typer.echo(f"      {f['detail']}")

            if findings["exit_code"] == 0:
                typer.echo("\nAll checks passed.")
            else:
                typer.echo("\nFindings detected.")

            return findings["exit_code"]
    code = asyncio.run(_run())
    raise typer.Exit(code=code)


@app.command()
def add() -> None:
    """Add a new rule to the graph with relationship suggestion and validation."""
    from writ.authoring import (
        RuleIdCollisionError,
        build_rule_dict,
        check_id_collision,
        check_redundancy,
        finalize_conflict_and_export,
        suggest_relationships,
    )
    from writ.graph.schema import Rule
    from writ.retrieval.pipeline import build_pipeline
    from writ.retrieval.traversal import AdjacencyCache

    wrote = {"graph": False}

    async def _run() -> None:
        # Collect required fields.
        rule_id = typer.prompt("rule_id (e.g., ARCH-NEW-001)")
        domain = typer.prompt("domain")
        severity = typer.prompt("severity (critical/high/medium/low)")
        scope = typer.prompt("scope (file/module/slice/pr/session)")
        trigger = typer.prompt("trigger")
        statement = typer.prompt("statement")
        violation = typer.prompt("violation")
        pass_example = typer.prompt("pass_example")
        enforcement = typer.prompt("enforcement")
        rationale = typer.prompt("rationale")

        rule_data = build_rule_dict(
            rule_id=rule_id, domain=domain, severity=severity, scope=scope,
            trigger=trigger, statement=statement, violation=violation,
            pass_example=pass_example, enforcement=enforcement, rationale=rationale,
        )

        async with _writ_db() as db:
            # ID collision check runs before schema validation so an author
            # re-using an existing rule_id fails fast without spending time
            # on the rest of the gate. MERGE in create_rule would silently
            # update the existing node otherwise.
            try:
                await check_id_collision(rule_id, db)
            except RuleIdCollisionError as e:
                typer.echo(f"rule_id already exists: {e.rule_id}")
                typer.echo(f"  existing statement: {e.existing.get('statement', '')[:100]}")
                typer.echo("Use `writ edit` to modify, or choose a different rule_id.")
                raise typer.Exit(code=1)

            # INV-6: Validate against schema before any graph write.
            try:
                Rule(**rule_data)
            except Exception as e:
                typer.echo(f"Validation error: {e}")
                raise typer.Exit(code=1)

            typer.echo("Building pipeline for relationship analysis...")
            pipeline = await build_pipeline(db)
            cache = AdjacencyCache()
            await cache.build_from_db(db)

            # Redundancy check.
            redundant = check_redundancy(rule_data, pipeline)
            if redundant:
                typer.echo("\nRedundancy warning (>= 0.95 cosine similarity):")
                for r in redundant:
                    typer.echo(f"  {r['rule_id']} (similarity: {r['similarity']})")
                    typer.echo(f"    {r['statement'][:100]}")

            # Relationship suggestions.
            suggestions = suggest_relationships(rule_data, pipeline)
            if suggestions:
                typer.echo("\nSuggested relationships:")
                for i, s in enumerate(suggestions, 1):
                    typer.echo(f"  {i}. {s['rule_id']} (score: {s['score']})")
                    typer.echo(f"     {s['statement'][:100]}")

            # Write rule to graph. A cli-add rule is graph-first with no markdown home yet
            # (0.10), so reconcile must not delete it: source_origin='graph-authored'.
            wrote["graph"] = True
            await db.create_rule(rule_data, source_origin="graph-authored")
            typer.echo(f"\nCreated rule: {rule_id}")

            # Offer to create edges for accepted suggestions.
            if suggestions:
                from writ.graph.db import CORPUS_EDGE_TYPES
                edge_types = sorted(CORPUS_EDGE_TYPES)
                superseded_any = False
                for s in suggestions:
                    create = typer.confirm(f"Create edge to {s['rule_id']}?", default=False)
                    if create:
                        edge_type = typer.prompt(
                            f"Edge type ({'/'.join(edge_types)})",
                            default="RELATED_TO",
                        )
                        if edge_type in CORPUS_EDGE_TYPES:
                            await db.create_edge(edge_type, rule_id, s["rule_id"])
                            typer.echo(f"  Created {edge_type} -> {s['rule_id']}")
                            superseded_any = superseded_any or edge_type == "SUPERSEDES"
                        else:
                            typer.echo(f"  Unknown edge type: {edge_type}, skipped.")
                if superseded_any:
                    await db.refresh_superseded_flags(rule_data.get("project", "writ"))

            # Conflict check (after edges created) + auto-export (Phase 7).
            result = await finalize_conflict_and_export(
                db, cache, rule_id, bible_dir=DEFAULT_BIBLE_DIR
            )
            if result["conflicts"]:
                typer.echo("\nConflict warning:")
                for c in result["conflicts"]:
                    typer.echo(f"  CONFLICTS_WITH {c['rule_id']}")
            typer.echo(f"\nExported {result['rules_exported']} rules to {result['export_dir']}")
    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


@app.command()
def edit(
    rule_id: str = typer.Argument(..., help="ID of the rule to edit."),
) -> None:
    """Edit an existing rule in the graph."""
    from writ.authoring import (
        check_redundancy,
        finalize_conflict_and_export,
        suggest_relationships,
    )
    from writ.graph.schema import Rule
    from writ.retrieval.pipeline import build_pipeline
    from writ.retrieval.traversal import AdjacencyCache

    wrote = {"graph": False}

    async def _run() -> None:
        async with _writ_db() as db:
            existing = await db.get_rule(rule_id)
            if existing is None:
                typer.echo(f"Rule not found: {rule_id}")
                raise typer.Exit(code=1)

            typer.echo(f"Editing rule: {rule_id}")
            typer.echo("Press Enter to keep current value.\n")

            fields = ["domain", "severity", "scope", "trigger", "statement",
                       "violation", "pass_example", "enforcement", "rationale"]
            updated = dict(existing)
            for field in fields:
                current = existing.get(field, "")
                display = str(current)[:80] if current else "(empty)"
                new_val = typer.prompt(f"{field} [{display}]", default=str(current))
                updated[field] = new_val

            # INV-6: Validate before write.
            try:
                Rule(**updated)
            except Exception as e:
                typer.echo(f"Validation error: {e}")
                raise typer.Exit(code=1)

            typer.echo("Building pipeline for relationship analysis...")
            pipeline = await build_pipeline(db)
            cache = AdjacencyCache()
            await cache.build_from_db(db)

            # Redundancy check on updated text.
            redundant = check_redundancy(updated, pipeline)
            # Filter out self from redundancy results.
            redundant = [r for r in redundant if r["rule_id"] != rule_id]
            if redundant:
                typer.echo("\nRedundancy warning:")
                for r in redundant:
                    typer.echo(f"  {r['rule_id']} (similarity: {r['similarity']})")

            # Re-suggest relationships.
            suggestions = suggest_relationships(updated, pipeline)
            if suggestions:
                typer.echo("\nSuggested relationships:")
                for i, s in enumerate(suggestions, 1):
                    typer.echo(f"  {i}. {s['rule_id']} (score: {s['score']})")

            # INV-7: MERGE = idempotent update. PRESERVE the node's existing source_origin
            # (0.10): editing a node must NOT change how it entered the graph -- forcing
            # 'ingest' here would flip a graph-authored node and re-introduce the deletion
            # race. updated carries it from `existing`; default 'ingest' for pre-0.10 nodes.
            wrote["graph"] = True
            await db.create_rule(updated, source_origin=updated.get("source_origin", "ingest"))
            typer.echo(f"\nUpdated rule: {rule_id}")

            # Offer edges.
            if suggestions:
                superseded_any = False
                for s in suggestions:
                    create = typer.confirm(f"Create edge to {s['rule_id']}?", default=False)
                    if create:
                        edge_type = typer.prompt("Edge type", default="RELATED_TO")
                        await db.create_edge(edge_type, rule_id, s["rule_id"])
                        typer.echo(f"  Created {edge_type} -> {s['rule_id']}")
                        superseded_any = superseded_any or edge_type == "SUPERSEDES"
                        # 0.10-F: an edge created here lives only in the graph, not
                        # in the markdown source. For a source-backed node,
                        # `writ reconcile` will delete it (live-minus-oracle). Warn
                        # so the author declares it in the source to persist it.
                        if updated.get("source_origin", "ingest") != "graph-authored":
                            typer.echo(
                                f"  WARNING: {rule_id} is source-backed; this edge is "
                                f"graph-only and `writ reconcile` will remove it. Declare "
                                f"it in the bible source (front-matter `edges:`) to persist."
                            )
                if superseded_any:
                    await db.refresh_superseded_flags(updated.get("project", "writ"))

            # Conflict check + auto-export (Phase 7).
            result = await finalize_conflict_and_export(
                db, cache, rule_id, bible_dir=DEFAULT_BIBLE_DIR
            )
            if result["conflicts"]:
                typer.echo("\nConflict warning:")
                for c in result["conflicts"]:
                    typer.echo(f"  CONFLICTS_WITH {c['rule_id']}")
            typer.echo(f"\nExported {result['rules_exported']} rules to {result['export_dir']}")
    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


@app.command()
def export(
    output: Path = typer.Argument(Path(DEFAULT_BIBLE_DIR), help="Output directory for generated Markdown."),
) -> None:
    """Regenerate Markdown from graph. Overwrites output directory."""
    from writ.export import export_rules_to_markdown

    async def _run() -> None:
        async with _writ_db() as db:
            result = await export_rules_to_markdown(db, output)
            typer.echo(f"Exported {result['rules_exported']} rules to {output}")
    asyncio.run(_run())


def _compress_dep_error_message(context: str, exc: Exception, prefix: str = "ERROR") -> str:
    """Actionable message when sentence-transformers (the [fallback] dep the
    compression pipeline needs) is missing. Shared by `writ compress` (prefix
    ERROR, fatal) and the `import-markdown --compress` graceful-degradation
    path (prefix WARNING, non-fatal)."""
    return (
        f"{prefix}: {context} requires the sentence-transformers "
        f"library, which could not be imported ({type(exc).__name__}: "
        f"{exc}).\n"
        "\n"
        "Production installs deliberately exclude this library (see "
        "pyproject.toml: it lives in the [fallback] extras group, "
        "not core dependencies). Install it with:\n"
        "    pip install -e '.[fallback]'\n"
        "Then re-run with the abstraction step."
    )


@app.command(name="export-cypher")
def export_cypher(
    output: Path = typer.Argument(
        Path("writ-corpus.cypher"), help="Output file for the Cypher dump script."
    ),
) -> None:
    """Dump the whole graph as a portable Cypher replay script."""
    from writ.graph.dump import render_cypher_dump

    async def _run() -> None:
        async with _writ_db() as db:
            nodes = await db.get_all_nodes_for_dump()
            edges = await db.get_all_edges_cross_type()
            script = render_cypher_dump(nodes, edges)
            output.write_text(script)
            typer.echo(f"Exported {len(nodes)} nodes and {len(edges)} edges to {output}")

    asyncio.run(_run())


@app.command(name="import-cypher")
def import_cypher(
    input_file: Path = typer.Argument(
        Path("writ-corpus.cypher"), help="Cypher dump script to replay."
    ),
) -> None:
    """Rebuild the graph from a Cypher dump script produced by export-cypher."""
    from writ.graph.dump import import_cypher_dump

    async def _run() -> None:
        async with _writ_db() as db:
            result = await import_cypher_dump(db, input_file.read_text())
            typer.echo(f"Ran {result['statements_run']} statements from {input_file}")

    asyncio.run(_run())


@app.command()
def compress() -> None:
    """Cluster rules into abstraction nodes for compressed retrieval."""
    try:
        import sentence_transformers  # noqa: F401
    except ImportError as exc:
        # Approach C (Finding D): sentence-transformers moved out of
        # core deps because the production daemon does not import it.
        # `writ compress` is a maintainer-only command that regenerates
        # abstraction nodes via clustering, and that pipeline uses the
        # SentenceTransformer model. Surface the missing dep as an
        # actionable typer-style error rather than a bare ImportError
        # traceback; mirrors the shape of the ONNX-unavailable error
        # in writ/retrieval/pipeline.py (commit dae679a).
        typer.echo(_compress_dep_error_message("writ compress", exc), err=True)
        raise typer.Exit(code=1) from exc

    from writ.compression.abstractions import run_compression

    wrote = {"graph": False}

    async def _run() -> None:
        async with _writ_db() as db:
            wrote["graph"] = True
            result = await run_compression(db)
            if result["chosen"] is None:
                typer.echo("No domain rules to cluster.")
                raise typer.Exit(code=0)

            typer.echo(f"\nCreated {len(result['abstractions'])} abstractions")
            typer.echo(f"Ungrouped rules: {len(result['ungrouped'])}")
            typer.echo(f"Average compression ratio: {result['avg_ratio']:.1f}x")
    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


@app.command()
def handoff(
    session: str = typer.Option(..., "--session", help="Session id to hand off."),
    out: str = typer.Option(None, "--out", help="Write here instead of .claude/handoffs/."),
) -> None:
    """Write a session handoff: where the session stands, what it wrote, what is open.

    Every line is derived from the session cache and the approved plan. Nothing is
    summarized, so the document cannot drift from the state it describes. Fires
    automatically at the compaction boundary (hooks/scripts/writ-precompact.sh).
    """
    import os

    from writ.session.handoff import build_handoff, write_handoff

    root = os.environ.get("WRIT_ROOT") or os.getcwd()
    if out:
        path = Path(out)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(build_handoff(session, root))
    else:
        path = write_handoff(session, root)
    typer.echo(str(path))


@app.command(name="trust-ledger")
def trust_ledger(
    accept: bool = typer.Option(
        False, "--accept", help="Record the current state as the trusted baseline."
    ),
) -> None:
    """List the skills, agents and MCP servers Writ can see, and what changed.

    Deliberately NOT reachable from `writ doctor --fix`: accepting drift means
    blessing whatever appeared since the last run, so it stays a separate action a
    human takes. MCP coverage is local config only; connector-attached servers are
    invisible from disk and the output says so.
    """
    import os

    from writ.session.trust_ledger import (
        BASELINE_REL_PATH,
        collect_inventory,
        default_roots,
        load_baseline,
        render_ledger,
        save_baseline,
    )

    root = Path(os.environ.get("WRIT_ROOT") or os.getcwd())
    skills, agents, claude_json = default_roots(root)
    inv = collect_inventory(skills, agents, claude_json)
    baseline_path = root / BASELINE_REL_PATH

    if accept:
        save_baseline(baseline_path, inv)
        typer.echo(f"Baseline recorded: {baseline_path}")
        return
    typer.echo(render_ledger(inv, load_baseline(baseline_path)))


@app.command(name="role-prompt")
def role_prompt(
    role: str = typer.Argument(..., help="Subagent role name (writ-explorer, writ-planner, etc.) or ROL-* id."),
) -> None:
    """Print the graph-canonical prompt template for a SubagentRole.

    Phase 3 Section 8.2 release blocker: `writ review prompt <role>` returns
    graph-canonical text. Implemented as `writ role-prompt <role>` to avoid
    collision with the existing `writ review <rule_id>` command. The graph
    is the canonical source (plan Section 8.1 deliverable 2); .claude/agents
    files are exported from the graph.
    """
    import asyncio

    async def _fetch() -> None:
        async with _writ_db() as db:
            rec = await db.get_subagent_role(role)
        if rec is None:
            typer.echo(f"SubagentRole '{role}' not found in graph.", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"# {rec['role_id']}  (name={rec['name']}, model={rec['model_preference']}, "
                   f"effort={rec.get('effort_preference')})")
        typer.echo("")
        typer.echo(rec["prompt_template"])
    asyncio.run(_fetch())


@app.command()
def migrate() -> None:
    """One-time migration of existing rules into graph.

    Backward-compat shim: delegates to `writ import-markdown` with default args.
    """
    from writ.graph.methodology_ingest import ingest_path

    path = Path(DEFAULT_BIBLE_DIR)

    wrote = {"graph": False}

    async def _run() -> int:
        async with _writ_db() as db:
            wrote["graph"] = True
            report = await ingest_path(path, db, only=None, dry_run=False)
            typer.echo(report.render())
            for err in report.errors:
                typer.echo(str(err), err=True)
            return 1 if report.errors else 0
    try:
        code = asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()
    if code:
        raise typer.Exit(code=code)


@app.command()
def query(
    query_text: str = typer.Argument(..., help="Natural language query for rule retrieval."),
    domain: str | None = typer.Option(None, help="Filter by domain."),
    budget: int | None = typer.Option(None, help="Context budget in tokens."),
    local: bool = typer.Option(False, "--local", help="Bypass the server and build the pipeline in-process."),
) -> None:
    """CLI rule query for testing retrieval quality.

    Routes through the running `writ serve` instance when available, so repeat
    queries hit the warm encoder cache. Falls back to in-process pipeline build
    if the server is unreachable, or when --local is passed.
    """
    import httpx

    def _render(result: dict) -> None:
        typer.echo(f"Mode: {result['mode']} | Candidates: {result['total_candidates']} | Latency: {result['latency_ms']}ms\n")
        for i, rule in enumerate(result["rules"], 1):
            typer.echo(f"  {i}. [{rule['score']}] {rule['rule_id']}")
            if "statement" in rule:
                typer.echo(f"     {rule['statement'][:100]}")
            typer.echo()

    if not local:
        payload: dict[str, object] = {"query": query_text}
        if domain is not None:
            payload["domain"] = domain
        if budget is not None:
            payload["budget_tokens"] = budget
        try:
            resp = httpx.post(
                f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/query",
                json=payload,
                timeout=30.0,
            )
            resp.raise_for_status()
            typer.echo(f"Querying via server: {query_text}\n")
            _render(resp.json())
            return
        except httpx.HTTPError as exc:
            # Any server-path failure (unreachable, timeout, or an error status
            # from raise_for_status) falls back to the in-process pipeline.
            typer.echo(
                f"Server query failed ({type(exc).__name__}); falling back to "
                "in-process pipeline. Start the server with: writ serve\n"
            )

    from writ.retrieval.pipeline import (
        RULE_INJECTION_ABSTENTION_THRESHOLD,
        build_pipeline,
    )

    async def _run() -> None:
        async with _writ_db() as db:
            typer.echo("Building pipeline (loading indexes)...")
            # Mirror the daemon rule-injection path: enable the S4 abstention gate.
            pipeline = await build_pipeline(
                db, abstention_threshold=RULE_INJECTION_ABSTENTION_THRESHOLD,
            )
            typer.echo(f"Querying: {query_text}\n")
            result = pipeline.query(
                query_text=query_text,
                domain=domain,
                budget_tokens=budget,
            )
            _render(result)
    asyncio.run(_run())


@app.command()
def feedback(
    rule_id: str = typer.Argument(..., help="Rule ID to record feedback for."),
    signal: str = typer.Argument(..., help="Signal: 'positive' or 'negative'."),
) -> None:
    """Record positive or negative feedback for a rule (hook integration)."""

    if signal not in ("positive", "negative"):
        typer.echo(f"Invalid signal: {signal}. Must be 'positive' or 'negative'.")
        raise typer.Exit(code=1)

    wrote = {"graph": False}

    async def _run() -> None:
        async with _writ_db() as db:
            if signal == "positive":
                found = await db.increment_positive(rule_id)
            else:
                found = await db.increment_negative(rule_id)

            if not found:
                typer.echo(f"Rule not found: {rule_id}")
                raise typer.Exit(code=1)
            wrote["graph"] = True
            typer.echo(f"Recorded {signal} feedback for {rule_id}")
    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


@app.command()
def propose(
    rule_id: str = typer.Option(..., help="Rule ID for the proposed rule."),
    domain: str = typer.Option(..., help="Domain of the rule."),
    severity: str = typer.Option(..., help="Severity (critical/high/medium/low)."),
    scope: str = typer.Option(..., help="Scope of the rule."),
    trigger: str = typer.Option(..., help="When this rule applies."),
    statement: str = typer.Option(..., help="What the rule requires."),
    violation: str = typer.Option(..., help="Example violation."),
    pass_example: str = typer.Option(..., help="Example of passing."),
    enforcement: str = typer.Option(..., help="How the rule is enforced."),
    rationale: str = typer.Option(..., help="Why this rule exists."),
    task_description: str = typer.Option("", help="What the AI was doing when it proposed this rule."),
) -> None:
    """Propose an AI-generated rule. Runs structural gate before ingestion."""
    from writ.authoring import build_rule_dict
    from writ.gate import propose_rule
    from writ.origin_context import DEFAULT_DB_PATH
    from writ.retrieval.pipeline import build_pipeline

    candidate = build_rule_dict(
        rule_id=rule_id, domain=domain, severity=severity, scope=scope,
        trigger=trigger, statement=statement, violation=violation,
        pass_example=pass_example, enforcement=enforcement, rationale=rationale,
    )

    async def _run() -> None:
        async with _writ_db() as db:
            typer.echo("Building pipeline...")
            pipeline = await build_pipeline(db)

            result = await propose_rule(
                candidate,
                pipeline,
                db,
                origin_db_path=DEFAULT_DB_PATH,
                task_description=task_description,
            )

            if result["accepted"]:
                typer.echo(f"Accepted: {result['rule_id']} (authority: ai-provisional)")
            else:
                typer.echo(f"Rejected: {result['rule_id']}")
                for reason in result.get("reasons", []):
                    typer.echo(f"  - {reason}")
    asyncio.run(_run())


def _resolve_review_session() -> str | None:
    """The session this process belongs to, or None. Never guesses.

    resolve_current_session_id answers from $CLAUDE_SESSION_ID or
    basename($CLAUDE_JOB_DIR) and returns None otherwise: it no longer reads the shared
    /tmp pointer or the newest cache by mtime, both of which answered "which session am
    I" with "whichever one moved last".
    """
    from writ.session.cache import resolve_current_session_id

    return resolve_current_session_id()


def _record_pending_review_rule(
    session_id: str | None, rule_id: str, existing: dict, action: str = "promote",
    kind: str = "rule",
) -> None:
    """Record `rule_id` as the rule surfaced in this session, and clear any candidate.

    ONE SURFACED OBJECT AT A TIME, and that exclusivity is forced by the new field
    rather than merely tidy. If the cache could hold a pending candidate AND a pending
    rule at once, a single "approved" would mint a token carrying two promotion
    credentials; the claim would still spend it once, so "one approval, one action"
    holds, but the human's approval could be spent on whichever of the two objects the
    agent chose to act on first. So each surfacing clears the other: this clears
    pending_candidate_id, and /session/{id}/promotion-review clears
    pending_review_rule_id.

    For promotion only an ai-provisional rule is recorded. A rule that could not legally be
    promoted must leave no binding behind for a later approval to pick up, which mirrors the
    promotion-review route refusing to record a candidate that is not graduation_pending.
    Dispute and verify are legal at any authority, so they always record. A question
    (kind "question", program item 7a) records only while it is open.

    What is recorded is rule_action_binding(action, rule_id): the bare id for promote,
    `dispute:X` / `verify:X` otherwise, so an approval for one action on a rule is never
    spendable on another.
    """
    if not session_id:
        return
    if action == "promote" and existing.get("authority") != "ai-provisional":
        return
    if kind == "question" and existing.get("status") != "open":
        return
    from writ.session.cache import mutate_cache
    from writ.session.gate_token import rule_action_binding

    with mutate_cache(session_id) as cache:
        cache["pending_review_rule_id"] = rule_action_binding(action, rule_id)
        cache["pending_candidate_id"] = ""


def _refuse_promotion(
    session_id: str, rule_id: str, event: str, message: str, *, kind: str = "rule", **fields
) -> typer.Exit:
    """Write one audit row naming the refusal CLASS, print the way out, exit non-zero.

    Returns the Exit for the caller to `raise`, rather than raising here, so every
    refusal is visible AS a refusal at its own call site instead of hiding the control
    flow one frame down.

    A refusal with no audit row is invisible, and a fail-closed gate that shares one
    event name with an absent one is indistinguishable from it in the log, so each class
    is named separately at the point of refusal. Nothing is consumed on any of these
    paths: the token file is left exactly as found, because it may legitimately authorize
    a DIFFERENT action and spending it here would destroy that authorization.
    """
    from writ.analysis.friction import log_friction_event

    log_friction_event(
        session_id=session_id, mode=None, event=event,
        **{_ACTION_TARGETS[kind]["id_field"]: rule_id}, **fields
    )
    typer.echo(message, err=True)
    return typer.Exit(code=1)


# The words each token-gated `writ review` action puts into the shared refusal templates.
# Promote's are the strings its messages always carried, so they stay byte-identical.
_RULE_ACTION_TEXT = {
    "promote": {
        "doing": "promoting a rule to ai-promoted", "past": "promoted",
        "change": "change a rule's authority", "state": "authority", "noun": "promotion",
    },
    "dispute": {
        "doing": "disputing a rule", "past": "disputed",
        "change": "dispute a rule", "state": "the rule", "noun": "dispute",
    },
    "verify": {
        "doing": "verifying a rule", "past": "verified",
        "change": "verify a rule", "state": "the rule", "noun": "verification",
    },
    "answer": {
        "doing": "answering an open question", "past": "answered",
        "change": "answer a question", "state": "the question", "noun": "answer",
    },
    "close": {
        "doing": "closing an open question", "past": "closed",
        "change": "close a question", "state": "the question", "noun": "closing",
    },
}

# What the shared guard varies by the kind of target an approval acts on (program item 7a):
# the word in its messages, the audit field naming the target, the event_target prefix,
# and the commands that surface the target and re-run the action.
_ACTION_TARGETS = {
    "rule": {
        "noun": "rule", "id_field": "rule_id", "event_prefix": "review_",
        "surface": "writ review {id}{flag} --session-id",
        "rerun": "writ review {id} --{action} --session-id",
    },
    "question": {
        "noun": "question", "id_field": "question_id", "event_prefix": "question_",
        "surface": "writ question {action} {id} --session-id",
        "rerun": "writ question {action} {id} --session-id",
    },
}


def _action_command(kind: str, form: str, action: str, target_id: str) -> str:
    """The `surface` or `rerun` command for `action` on `target_id`."""
    flag = "" if action == "promote" else f" --{action}"
    return _ACTION_TARGETS[kind][form].format(id=target_id, action=action, flag=flag)


def _review_session_or_exit(
    rule_id: str, session_id: str | None, action: str, kind: str = "rule"
) -> str:
    """The session whose approval authorizes `action`, or exit 2 naming the flag.

    The existing CLI convention: nothing is guessed and no cache is scanned by mtime. NO
    audit row here on purpose: a row keyed to no session lands in the "unknown" bucket,
    which was measured on 2026-08-11 as a defect worth 372 misfiled rows, and this refusal
    is already visible to the operator on stderr with a non-zero exit.
    """
    sid = session_id or _resolve_review_session()
    if not sid:
        typer.echo(
            f"Cannot {action} {rule_id}: which session's approval authorizes this is "
            "unknown, and Writ does not guess one.\n"
            f"  Supply it explicitly:  {_action_command(kind, 'rerun', action, rule_id)} "
            "<session_id> --token <token>\n"
            "  or export an identity:  CLAUDE_SESSION_ID=<session_id>\n"
            "                          CLAUDE_JOB_DIR=<dir whose basename is the "
            "session_id>\n"
            f"Nothing was {_RULE_ACTION_TEXT[action]['past']} and nothing was consumed.",
            err=True,
        )
        raise typer.Exit(code=2)
    return sid


def _assert_action_legal(rule_id: str, existing: dict, action: str, kind: str) -> None:
    """Exit 1 when `action` is not legal for the target as it stands: a promoted rule must
    be ai-provisional, a question must be open. Reads nothing from the token."""
    from writ import authoring

    if kind == "question":
        if existing.get("status") != "open":
            typer.echo(f"Cannot {action}: {rule_id} is {existing.get('status')}")
            raise typer.Exit(code=1)
        return
    if action == "promote":
        try:
            authoring.assert_ai_provisional(existing, rule_id, "promote")
        except authoring.IllegalAuthorityTransitionError:
            typer.echo(
                f"Cannot promote: {rule_id} has authority "
                f"'{existing.get('authority', 'human')}'"
            )
            raise typer.Exit(code=1)


def _authorize_rule_action(
    rule_id: str, existing: dict, session_id: str | None, token: str | None, *, action: str,
    kind: str = "rule",
) -> tuple[str, GateIdentity]:
    """Decide whether this caller may take `action` (promote, dispute or verify on a rule;
    answer or close on a question, kind "question") on `rule_id`; return (session id, the
    approver identity the token holds).

    ACCESS BOUNDARY. WHO CAN CALL IT: any local process, since this is a CLI command on
    the operator's machine. WHO CAN SUCCEED is narrower: only a caller holding the gate
    token minted for this session, for NO phase gate, and for THIS exact action on THIS
    exact rule id (rule_action_binding). That is the human who typed "approved" after the
    rule was surfaced to them, or an agent acting immediately on that approval. HOW THE
    CALLER IS AUTHENTICATED: by possession of the single-use secret on line 1 of
    /tmp/writ-gate-token-<session_id>, a file only the approval hook writes and only on a
    genuine user approval prompt, whose writes both write gates refuse; plus the binding
    on lines 2 to 5, which is what makes possession authorize one action rather than any
    action. WHAT OWNERSHIP APPLIES: the session id scopes the credential, a promoted rule
    must be ai-provisional, and the action must be the one recorded as surfaced. WHAT
    HAPPENS WHEN UNAUTHORIZED: no graph write, a non-zero exit, one audit row naming the
    refusal class, and a message naming the next action and who may take it.

    THE CHECK LIVES HERE, IN THE CLI, RATHER THAN BEHIND A DAEMON ROUTE. The credential is
    a FILE, not a daemon object; `writ review` opens its own Neo4j connection and never
    speaks to the daemon, so surfacing, approving and acting stay authorizable end to end
    with the daemon stopped, which is exactly the state a maintainer is most likely to be
    repairing things in; and a route would gain nothing in security, because the refusal
    decision reads a file and a cache that are equally readable from either process. A
    route-layer-only check would also leave this command as an unguarded internal path to
    the same write.

    typer.confirm is GONE from this path rather than kept alongside the token. Keeping it
    would require an interactive TTY on the very flow being built (the agent runs this
    command after the human types "approved"), so it would deadlock the fix; and a confirm
    that `echo y` satisfies adds no safety, which is measured rather than assumed.

    GUARD ORDER, which is not arbitrary and mirrors cmd_reopen_planning. Steps 3 to 5 and
    the identity (lines 6 and 7, never a binding) all come from ONE read of the token file,
    so the claim at step 6 is the only other touch of it: a loser of a race on one token is
    refused either at that read (the file is already gone) or at the claim, never as a
    binding refusal it does not deserve, and the identity recorded is the one in the bytes
    that were checked.
    """
    from writ.session.gate_token import (
        BINDING_RULE_MISMATCH,
        claim_gate_token,
        gate_token_valid,
        read_gate_snapshot,
        rule_action_binding,
    )

    text = _RULE_ACTION_TEXT[action]
    noun = _ACTION_TARGETS[kind]["noun"]
    event_target = f"{_ACTION_TARGETS[kind]['event_prefix']}{action}"
    target = rule_action_binding(action, rule_id)
    surface = _action_command(kind, "surface", action, rule_id)

    # 1. WHO IS ASKING.
    sid = _review_session_or_exit(rule_id, session_id, action, kind)

    # 2. LEGALITY BEFORE CREDENTIALS, so an illegal transition never reaches a token
    #    check and never consumes anything. assert_ai_provisional is the single-source
    #    legality check (DRY-DUP-002); the exact 'human'-fallback message is preserved.
    #    Promote's alone among rule actions: dispute and verify are legal at any
    #    authority. A question must be open.
    _assert_action_legal(rule_id, existing, action, kind)

    # 3. THE SECRET. Failing here means the caller is not holding an approval at all, so
    #    nothing is consumed and nothing is written.
    snap = read_gate_snapshot(sid)
    expected = snap.secret if snap else ""
    if not gate_token_valid(token or "", expected):
        raise _refuse_promotion(
            sid, rule_id, "agent_self_approval_blocked",
            f"Refusing to {action} {rule_id}: {text['doing']} requires "
            "the approval token the hook writes on a genuine user approval, and the "
            f"agent cannot approve its own proposal. {text['state'].capitalize()} is "
            "unchanged.\n"
            f"  1. Surface the {noun}:  {surface} {sid}\n"
            "  2. THE USER replies exactly \"approved\" on their own turn.\n"
            f"  3. Re-run:  {_action_command(kind, 'rerun', action, rule_id)} {sid} --token "
            "<token from /tmp/writ-gate-token-" + sid + ">",
            kind=kind, event_target=event_target, had_token=bool(token),
            had_expected=bool(expected),
        )

    # 4. THE BINDING, read NON-DESTRUCTIVELY, so naming the reason never spends an
    #    approval that legitimately authorizes something else.
    if not snap.bound:
        raise _refuse_promotion(
            sid, rule_id, "gate_token_unbound",
            f"Refusing to {action} {rule_id}: this session's gate token records nothing "
            "about what it authorizes (it is the pre-binding format), so it cannot be "
            f"checked against a {noun} {text['noun']}. The token was left on disk and "
            f"{text['state']} is unchanged. Surface the {noun} with `{surface} "
            f"{sid}`, have THE USER reply \"approved\" to mint a bound token, then re-run "
            "with --token.",
            kind=kind, event_target=event_target,
        )
    if snap.gate:
        raise _refuse_promotion(
            sid, rule_id, "rule_promotion_gate_bound",
            f"Refusing to {action} {rule_id}: that approval is bound to the {snap.gate} "
            f"gate, so it cannot {text['change']}. The token was left on disk, "
            "because it is the user's genuine phase approval and spending it here would "
            f"destroy it. Advance the {snap.gate} gate first, then surface the {noun} with "
            f"`{surface} {sid}` and have THE USER approve the "
            f"{text['noun']} on its own turn, with no phase gate pending.",
            kind=kind, event_target=event_target, bound_gate=snap.gate,
        )

    # 5. THE RULE AND THE ACTION. "" and a different value are both refused, but they are
    #    NOT the same thing: an unbound line 5 means this approval authorizes no rule
    #    action at all (a phase approval, or a token minted before line 5 existed), while
    #    a different value means it authorizes some OTHER rule, or another action on this
    #    one. The message names which.
    bound_rule = snap.rule
    if bound_rule != target:
        if action == "promote":
            from writ.session.approval_workflow import _BINDING_REFUSAL_REASONS

            reason = _BINDING_REFUSAL_REASONS[BINDING_RULE_MISMATCH].format(
                bound=bound_rule or "no rule", target=rule_id,
            )
        else:
            reason = (
                f"That approval authorizes {bound_rule or f'no {noun} action'}, not {target}. "
                f"Surface it with `{surface} <session_id>`, have the user reply "
                "\"approved\", then re-run with --token."
            )
        raise _refuse_promotion(
            sid, rule_id, BINDING_RULE_MISMATCH,
            f"Refusing to {action} {rule_id}: " + reason
            + f" The token was left on disk and {text['state']} is unchanged.",
            kind=kind, event_target=event_target, bound_rule=bound_rule,
        )

    identity = snap.identity

    # 6. THE ATOMIC CLAIM. Claiming IS consuming, so two concurrent actions holding one
    #    token produce exactly ONE write. plan_hash is passed as the token's OWN line-3
    #    value, exactly as the promote-candidate route does, so _binding_refusal compares
    #    that field against itself and plan drift cannot refuse an action that has nothing
    #    to do with plan.md.
    if not claim_gate_token(
        sid, token or "", gate="", plan_hash=snap.plan_hash, candidate_id="",
        rule_id=target,
    ):
        raise _refuse_promotion(
            sid, rule_id, "rule_promotion_claim_lost",
            f"Refusing to {action} {rule_id}: that approval was already spent (a "
            "concurrent request claimed it). One approval authorizes exactly one action, "
            f"so {text['state']} is unchanged here. If the {text['noun']} did not happen, "
            f"have THE USER approve again after `{surface} {sid}`.",
            kind=kind,
        )
    return sid, identity


def _record_rule_action(
    session_id: str, rule_id: str, event: str, *, kind: str = "rule", **fields
) -> None:
    """One audit row for a committed rule or question action, then clear the surfacing it
    was bound to. The row never carries the approver's identity, which lives only on the
    TrustEvent or the OpenQuestion."""
    from writ.analysis.friction import log_friction_event
    from writ.session.cache import mutate_cache

    log_friction_event(
        session_id=session_id, mode=None, event=event,
        **{_ACTION_TARGETS[kind]["id_field"]: rule_id},
        confirmation_source="gate_token", **fields,
    )
    with mutate_cache(session_id) as cache:
        cache["pending_review_rule_id"] = ""


async def _record_rule_promoted(
    db, session_id: str, rule_id: str, existing: dict, identity: GateIdentity
) -> None:
    """Record the authority change, clear the surfacing it was bound to, and write the
    approval TrustEvent.

    Runs only after authoring.promote succeeded. A Neo4j failure after the claim above
    spends the approval and the user must approve again: that matches the advance route's
    stated contract ("the rejection spent the prior approval") and is preferred to holding
    a live canon-adjacent credential open across a failed write.

    The approval record is history about a promotion that already committed, so a failure
    writing it prints one stderr line and emits one exception row, and the promotion and
    the exit code stand.
    """
    from writ import authoring
    from writ.shared.logging import emit_exception

    _record_rule_action(
        session_id, rule_id, "rule_promoted",
        from_authority=existing.get("authority", ""), to_authority="ai-promoted",
    )
    try:
        await authoring.record_approval(
            db, rule_id, via="review_promote", session_id=session_id, identity=identity,
        )
    except Exception as exc:
        emit_exception("trust.record_approval", exc, session_id, None, rule_id=rule_id)
        typer.echo(
            f"Promoted {rule_id}, but its approval record was not written (see the errors "
            "log).",
            err=True,
        )


def _echo_rule_summary(rule_id: str, existing: dict) -> None:
    """The rule as the human reviews it: core fields, then each trust prop it carries."""
    typer.echo(f"Rule: {rule_id}")
    typer.echo(f"  authority: {existing.get('authority', 'human')}")
    typer.echo(f"  domain: {existing.get('domain', '')}")
    typer.echo(f"  severity: {existing.get('severity', '')}")
    typer.echo(f"  confidence: {existing.get('confidence', '')}")
    typer.echo(f"  trigger: {existing.get('trigger', '')}")
    typer.echo(f"  statement: {existing.get('statement', '')}")
    for key in (
        "layer", "basis", "deliberate", "verify_interval_days", "last_verified",
        "disputed", "superseded", "approved_at", "approval_via",
    ):
        if existing.get(key) is not None:
            typer.echo(f"  {key}: {existing[key]}")


@app.command()
def review(
    rule_id: str = typer.Argument(None, help="Rule ID to inspect. Omit to list all unreviewed."),
    promote: bool = typer.Option(False, "--promote", help="Promote AI-provisional to ai-promoted."),
    reject: bool = typer.Option(False, "--reject", help="Delete AI-provisional rule from graph."),
    dispute: bool = typer.Option(
        False, "--dispute",
        help=(
            "Mark the rule disputed (any authority). Without --token this surfaces the "
            "rule for approval; with the token the approval hook wrote, it records the "
            "dispute."
        ),
    ),
    verify: bool = typer.Option(
        False, "--verify",
        help=(
            "Record that the rule was checked and still holds, restarting its verify "
            "clock (any authority). Surfaces without --token, records with it."
        ),
    ),
    note: str = typer.Option("", "--note", help="A note recorded with --dispute or --verify."),
    downweight: bool = typer.Option(False, "--downweight", help="Set confidence floor (speculative)."),
    stats: bool = typer.Option(False, "--stats", help="Show review queue statistics."),
    session_id: str | None = typer.Option(
        None,
        "--session-id",
        help=(
            "The session whose approval authorizes this command. Inspecting a rule with "
            "it RECORDS the rule as surfaced, so the next approval binds to that one "
            "rule; --promote requires it. Without it the current session is resolved "
            "from $CLAUDE_SESSION_ID, then basename($CLAUDE_JOB_DIR); nothing is guessed."
        ),
    ),
    token: str | None = typer.Option(
        None,
        "--token",
        help=(
            "The single-use gate token the approval hook wrote when the user replied "
            "\"approved\" after this rule was surfaced. Required by --promote: an "
            "authority change that feeds retrieval ranking may not rest on a "
            "confirmation prompt that `echo y` satisfies."
        ),
    ),
) -> None:
    """Review AI-proposed rules. List, inspect, promote, reject, downweight, dispute or verify."""
    from writ import authoring

    wrote = {"graph": False}

    async def _run() -> None:
        async with _writ_db() as db:
            if stats:
                counts = await db.count_by_authority()
                total = sum(counts.values())
                typer.echo("Review queue statistics:")
                for authority, count in sorted(counts.items()):
                    typer.echo(f"  {authority}: {count}")
                typer.echo(f"  total: {total}")
                return

            if rule_id is None:
                # List all ai-provisional rules.
                rules = await db.get_rules_by_authority("ai-provisional")
                if not rules:
                    typer.echo("No AI-provisional rules in queue.")
                    return
                typer.echo(f"Unreviewed AI-provisional rules ({len(rules)}):\n")
                for r in rules:
                    typer.echo(f"  {r.get('rule_id', '?')}")
                    typer.echo(f"    trigger: {str(r.get('trigger', ''))[:80]}")
                    typer.echo(f"    statement: {str(r.get('statement', ''))[:80]}")
                    typer.echo()
                return

            # Inspect or act on a specific rule.
            existing = await db.get_rule(rule_id)
            if existing is None:
                typer.echo(f"Rule not found: {rule_id}")
                raise typer.Exit(code=1)

            if promote:
                # EVERY GUARD, AND THE ATOMIC CLAIM, BEFORE THE GRAPH WRITE. The claim IS
                # the consumption, so reaching the line below means this process holds the
                # user's approval and no concurrent one does.
                sid, identity = _authorize_rule_action(
                    rule_id, existing, session_id, token, action="promote",
                )
                wrote["graph"] = True
                await authoring.promote(db, rule_id, existing)
                await _record_rule_promoted(db, sid, rule_id, existing, identity)
                typer.echo(f"Promoted: {rule_id} (authority: ai-promoted, confidence: peer-reviewed)")
                return

            if dispute or verify:
                action = "dispute" if dispute else "verify"
                if token is None:
                    # THE SURFACING for this action: record `action:rule_id` so the next
                    # approval binds to exactly this action on exactly this rule. Writes
                    # nothing to the graph.
                    sid = _review_session_or_exit(rule_id, session_id, action)
                    _echo_rule_summary(rule_id, existing)
                    _record_pending_review_rule(sid, rule_id, existing, action=action)
                    typer.echo(
                        f"\nSurfaced {rule_id} for {_RULE_ACTION_TEXT[action]['noun']}.\n"
                        "  1. THE USER replies exactly \"approved\" on their own turn.\n"
                        f"  2. Re-run:  writ review {rule_id} --{action} --session-id {sid} "
                        "--token <token from /tmp/writ-gate-token-" + sid + "> [--note TEXT]"
                    )
                    return
                sid, identity = _authorize_rule_action(
                    rule_id, existing, session_id, token, action=action,
                )
                wrote["graph"] = True
                act = authoring.dispute if dispute else authoring.verify
                await act(db, rule_id, session_id=sid, identity=identity, note=note)
                _record_rule_action(sid, rule_id, f"rule_{_RULE_ACTION_TEXT[action]['past']}")
                typer.echo(f"{_RULE_ACTION_TEXT[action]['past'].capitalize()}: {rule_id}")
                return

            if reject:
                try:
                    authoring.assert_ai_provisional(existing, rule_id, "reject")
                except authoring.IllegalAuthorityTransitionError:
                    typer.echo(f"Cannot reject: {rule_id} has authority '{existing.get('authority', 'human')}'")
                    raise typer.Exit(code=1)
                confirm = typer.confirm(f"Delete {rule_id} from graph?")
                if not confirm:
                    typer.echo("Cancelled.")
                    return
                wrote["graph"] = True
                await authoring.reject(db, rule_id, existing)
                typer.echo(f"Rejected and deleted: {rule_id}")
                return

            if downweight:
                confirm = typer.confirm(f"Downweight {rule_id} to speculative confidence?")
                if not confirm:
                    typer.echo("Cancelled.")
                    return
                wrote["graph"] = True
                await authoring.downweight(db, rule_id)
                typer.echo(f"Downweighted: {rule_id} (confidence: speculative)")
                return

            # Default: inspect the rule.
            _echo_rule_summary(rule_id, existing)

            # THIS IS THE SURFACING, and it is what makes the next approval bindable: a
            # rule that was never shown to the human must never become one an approval can
            # authorize. Recorded ONLY when the rule is ai-provisional, so a surfacing
            # that could not legally be promoted leaves no binding behind.
            _record_pending_review_rule(
                session_id or _resolve_review_session(), rule_id, existing,
            )

            # Show origin context if available.
            try:
                from writ.origin_context import OriginContextStore

                store = OriginContextStore()
                ctx = store.get(rule_id)
                store.close()
                if ctx:
                    typer.echo("\n  Origin context:")
                    typer.echo(f"    task: {ctx['task_description']}")
                    typer.echo(f"    query: {ctx.get('query_that_triggered', 'N/A')}")
                    typer.echo(f"    consulted: {', '.join(ctx.get('existing_rules_consulted', []))}")
                    typer.echo(f"    created: {ctx['created_at']}")
                else:
                    typer.echo("\n  Origin context: not recorded")
            except Exception:
                typer.echo("\n  Origin context: not available")

    try:
        asyncio.run(_run())
    finally:
        if wrote["graph"]:
            _notify_daemon_reload()


@app.command()
def status() -> None:
    """Health check: rule count, index status, last ingestion, stale rules."""
    import httpx

    try:
        resp = httpx.get(f"http://{DEFAULT_HOST}:{DEFAULT_PORT}/health", timeout=5.0)
        data = resp.json()
        typer.echo(json.dumps(data, indent=2))
    except httpx.ConnectError:
        typer.echo("Service not running. Start with: writ serve")
        raise typer.Exit(code=1)


# --- Decision-memory Phase 1d: git-hooks sub-app -------------------------------
# Explicit control + opt-out + repair for the git hooks (auto-install is the
# default via the CwdChanged seam). `install` / `uninstall` drive the installer
# against a repo; `bootstrap` registers the writ project bound to its remote_url
# so the first live auto-register REUSEs the name 'writ'.

git_hooks_app = typer.Typer(
    name="git-hooks",
    help="Install, uninstall, or bootstrap the Writ git hooks for a repo.",
)
app.add_typer(git_hooks_app, name="git-hooks")


@git_hooks_app.command(name="install")
def git_hooks_install(
    repo: str = typer.Option(".", "--repo", help="Repo to install the hooks into."),
) -> None:
    """Install the Writ post-commit git hook into a repo (removes the retired prepare-commit-msg block)."""
    from writ.session.git_hooks import install_git_hooks
    install_git_hooks(repo)
    typer.echo(f"Installed Writ git hooks in {repo}")


@git_hooks_app.command(name="uninstall")
def git_hooks_uninstall(
    repo: str = typer.Option(".", "--repo", help="Repo to remove the hooks from."),
) -> None:
    """Remove the Writ git-hook block from a repo (preserving other content)."""
    from writ.session.git_hooks import uninstall_git_hooks
    uninstall_git_hooks(repo)
    typer.echo(f"Removed Writ git hooks from {repo}")


@git_hooks_app.command(name="bootstrap")
def git_hooks_bootstrap(
    repo: str = typer.Option(".", "--repo", help="The writ repo to bootstrap."),
) -> None:
    """Register the writ project bound to its remote_url before first auto-register.

    Binds the name 'writ' to the repo's origin remote_url so the
    ensure_project_registered REUSE lookup keeps the writ project named 'writ'
    rather than minting a normalized-remote name on first auto-register.
    """
    from writ.session.git_identity import derive_project_identity

    repo_root, remote_url, _ = derive_project_identity(repo)

    async def _run() -> None:
        async with _writ_db() as db:
            await db.create_project("writ", repo_root, DEFAULT_BIBLE_DIR, remote_url)
            typer.echo(
                f"Bootstrapped writ project at {repo_root} "
                f"(remote_url={remote_url})"
            )
    asyncio.run(_run())


# --- Decision-memory Phase 1e: pr sub-app --------------------------------------
# `writ pr sync` is the single trigger that surfaces the captured per-file reasons
# as one file-level comment inside the Bitbucket PR review. It runs synchronously
# (asyncio.run), reads neither local git diffs nor commit hashes for its file set
# (the PR diffstat is the source), and posts exactly one sync per command.

from writ.config import get_bitbucket_email, get_bitbucket_token
from writ.session.bitbucket_client import BitbucketClient
from writ.session.git_identity import derive_project_identity
from writ.session.pr_comments import (
    sync_pr_comments,
    render_commit_notes as _render_commit_notes,
    write_commit_notes as _write_commit_notes,
)
from writ.session.registration import ensure_project_registered
from writ.session.remote_parse import parse_bitbucket_remote

pr_app = typer.Typer(
    name="pr",
    help="Surface captured per-file reasons as comments in the PR review.",
)
app.add_typer(pr_app, name="pr")


@app.command(name="harvest")
def harvest_cmd(
    repo: str = typer.Option(".", "--repo", help="Repo to harvest."),
    since: str | None = typer.Option(
        None, "--since",
        help="Harvest commits in <since>..HEAD (default: all reachable from HEAD).",
    ),
) -> None:
    """Harvest git commits + transcript plans into decision-memory records."""
    from writ.session.harvester import _resolve_rev, harvest as run_harvest

    # Validate --since up front (tight scope): only the rev-check's ValueError maps to
    # a --since parameter error, so an internal ValueError from harvest is never
    # mislabeled as a bad --since. Fails fast before the db is opened.
    if since:
        try:
            _resolve_rev(repo, since)
        except ValueError as exc:
            raise typer.BadParameter(str(exc), param_hint="--since") from exc

    async def _run() -> None:
        async with _writ_db() as db:
            stats = await run_harvest(db, repo, since=since)
            if stats["project"] is None:
                typer.echo("Not a git repo; nothing harvested.")
                raise typer.Exit(code=1)
            typer.echo(
                f"Harvested project={stats['project']}: "
                f"commits={stats['commits']} filechanges={stats['filechanges']} "
                f"decisions={stats['decisions']} "
                f"(plan_reason={stats['with_plan_reason']} "
                f"fallback={stats['fallback_reason']})"
            )

    asyncio.run(_run())


@app.command(name="recall")
def recall_cmd(
    branch: str = typer.Argument("", help="Branch (accepted for symmetry; recall is project-scoped)."),
    repo: str = typer.Option(".", "--repo", help="Repo whose project to recall."),
    full: bool = typer.Option(False, "--full/--no-full", help="Print full decisions, not just the briefing."),
    limit: int = typer.Option(20, "--limit", help="Max decisions to display under --full."),
) -> None:
    """Read back the project's recent rule-grounded decisions from memory."""
    import os
    from writ.session.recall import RECALL_FULL_BUDGET, compile_recall

    async def _run() -> None:
        async with _writ_db() as db:
            project = await db.resolve_project_for_cwd(os.path.abspath(repo))
            if not project:
                # No project, not "writ": the resolver stopped defaulting an
                # unregistered repo to this one. Say so plainly instead of printing
                # "no decisions captured", which is a different fact and would send
                # someone hunting for missing decisions in a repo Writ has never
                # been told about. Exit 0: nothing failed, there is just nothing
                # registered to recall.
                typer.echo(
                    f"[Writ recall: {os.path.abspath(repo)} is not registered as a "
                    f"project, so there are no decisions to recall. Register it by "
                    f"running a Writ session in it (or `writ git-hooks install`) and "
                    f"capturing a commit.]"
                )
                return
            payload = await compile_recall(
                db, project, full=full, project_root=os.path.abspath(repo),
                **({"budget": RECALL_FULL_BUDGET} if full else {}),
            )
            briefing = payload.get("briefing") or ""
            if briefing:
                typer.echo(briefing)
            else:
                typer.echo("[Writ recall: no decisions captured for this project yet.]")
            if full:
                for d in payload.get("decisions", [])[:limit]:
                    typer.echo("")
                    typer.echo(f"# {d.get('title', '(untitled)')} ({d.get('decision_id')})")
                    if d.get("rationale"):
                        typer.echo(f"  rationale: {d['rationale']}")
                    for rid, stmt in (d.get("rule_statements") or {}).items():
                        typer.echo(f"  {rid}: {stmt}")

    asyncio.run(_run())


def _current_branch(repo: str) -> str:
    """Return the current branch via `git rev-parse --abbrev-ref HEAD` for `repo`.

    Returns "" when git cannot resolve a branch (no repo, detached HEAD). The
    caller surfaces a clean "no open PR" message rather than a traceback.
    """
    import subprocess
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            cwd=repo,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return ""
    if result.returncode != 0:
        return ""
    return result.stdout.strip()


@pr_app.command(name="sync")
def pr_sync(
    repo: str = typer.Option(".", "--repo", help="Repo whose PR to sync."),
    branch: str | None = typer.Option(
        None, "--branch", help="Branch to find the open PR for (default: current)."
    ),
    pr_id: int | None = typer.Option(
        None, "--pr-id", help="Target a specific PR id and skip find_open_pr."
    ),
) -> None:
    """Post the captured per-file reasons as file-level comments on the PR review."""
    email = get_bitbucket_email()
    token = get_bitbucket_token()
    if not email or not token:
        typer.echo(
            "Bitbucket email/token not set in writ.toml [bitbucket]; "
            "cannot post PR comments."
        )
        raise typer.Exit(code=1)

    repo_root, remote_url, _ = derive_project_identity(repo)
    parsed = parse_bitbucket_remote(remote_url)
    if parsed is None:
        typer.echo(
            "No Bitbucket remote found for this repo; cannot post PR comments."
        )
        raise typer.Exit(code=1)
    workspace, repo_slug = parsed

    resolved_branch = branch or _current_branch(repo_root)

    async def _run() -> None:
        async with _writ_db() as db:
            project = await ensure_project_registered(db, cwd=repo_root)
            host = BitbucketClient(email, token)
            try:
                target_pr = pr_id
                if target_pr is None:
                    target_pr = await host.find_open_pr(
                        workspace, repo_slug, resolved_branch
                    )
                if target_pr is None:
                    typer.echo(f"No open PR found for branch {resolved_branch}.")
                    raise typer.Exit(code=1)
                counts = await sync_pr_comments(
                    host, db, workspace, repo_slug, project, target_pr
                )
                typer.echo(
                    f"PR sync complete: created={counts.get('created', 0)} "
                    f"updated={counts.get('updated', 0)} "
                    f"unchanged={counts.get('unchanged', 0)} "
                    f"skipped_no_reason={counts.get('skipped_no_reason', 0)}"
                )
                notes_by_commit = await _render_commit_notes(
                    db, host, workspace, repo_slug, project, target_pr
                )
                notes_written = _write_commit_notes(repo_root, notes_by_commit)
                if notes_written:
                    typer.echo(
                        f"Notes: wrote {notes_written} commit notes (ref writ-decisions), "
                        f"pushed to origin"
                    )
                    typer.echo(
                        "Read them: git log --notes=writ-decisions  |  "
                        "Fetch on another clone: "
                        "git fetch origin "
                        "\"refs/notes/writ-decisions:refs/notes/writ-decisions\""
                    )
            finally:
                await host.close()

    asyncio.run(_run())


@app.command(name="doctor")
def doctor(
    fix: bool = typer.Option(
        False, "--fix/--no-fix", help="Apply the safe auto-repairs for fixable, non-ok checks."
    ),
    net: bool = typer.Option(
        False, "--net/--no-net", help="Allow the single outbound call (Bitbucket live auth)."
    ),
    json_output: bool = typer.Option(
        False, "--json/--no-json", help="Emit a machine-readable JSON list of results."
    ),
    session_id: str | None = typer.Option(
        None,
        "--session-id",
        help=(
            "Read this session's cache in the mode/gate check instead of the current "
            "session's ($CLAUDE_SESSION_ID, then basename($CLAUDE_JOB_DIR)). Without it, "
            "an unresolvable session reports 'no session'; nothing is scanned or guessed."
        ),
    ),
    repo: str = typer.Option(
        ".", "--repo", help="Repo whose post-commit hook is checked."
    ),
) -> None:
    """Run the operability self-diagnostic; exit non-zero if any check fails.

    A battery of 10 read-only checks against the live Writ install. `--fix`
    applies only the safe auto-repairs (restart daemon, kill stale orphan,
    install git hook, recreate PATH symlink, reconcile corpus drift). `--net`
    gates the single outbound Bitbucket auth ping.
    """
    from writ.session import doctor as doctor_mod

    opts = doctor_mod.DoctorOptions(net=net, session_id=session_id, repo=repo)
    results = doctor_mod.run_all_checks(opts)

    if fix:
        for r in results:
            if r.status != "ok" and r.fixable and r.fix is not None:
                try:
                    r.fix()
                except Exception as exc:
                    typer.echo(f"fix failed: {r.name}: {exc}", err=True)
                    continue
                if not json_output:
                    typer.echo(f"repaired: {r.name}")
        results = doctor_mod.run_all_checks(opts)

    if json_output:
        typer.echo(
            json.dumps(
                [
                    {
                        "name": r.name,
                        "status": r.status,
                        "detail": r.detail,
                        "fixable": r.fixable,
                    }
                    for r in results
                ]
            )
        )
    else:
        name_width = max(len("NAME"), max((len(r.name) for r in results), default=0))
        status_width = max(len("STATUS"), max((len(r.status) for r in results), default=0))
        header = f"{'STATUS':<{status_width}}  {'NAME':<{name_width}}  DETAIL"
        typer.echo(header)
        for r in results:
            typer.echo(f"{r.status:<{status_width}}  {r.name:<{name_width}}  {r.detail}")

    if any(r.status == "fail" for r in results):
        raise typer.Exit(code=1)


# --- Program item 3: the Neo4j password -----------------------------------------------
# set-password moves an install off the published development password (writ/neo4j_password.py
# is the one connection path allowed to use it); password prints the stored value only when
# asked, for the compose environment; check is the exit-status probe the shell libraries use.

neo4j_app = typer.Typer(
    name="neo4j",
    help="Set, print or check the Neo4j password Writ connects with.",
)
app.add_typer(neo4j_app, name="neo4j")

_CONFIG_OPTION_HELP = "The writ.toml to use. Default: the one at the install root."


@neo4j_app.command(name="set-password")
def neo4j_set_password(
    config: Path | None = typer.Option(None, "--config", help=_CONFIG_OPTION_HELP),
    wait: float = typer.Option(
        0.0, "--wait", help="Seconds to wait for Neo4j to accept connections first."
    ),
    if_default: bool = typer.Option(
        False, "--if-default",
        help="Change nothing and exit 0 unless the development default is still configured.",
    ),
    lock_timeout: float = typer.Option(
        60.0, "--lock-timeout",
        help="Seconds to wait for another set-password run on this install to finish.",
    ),
) -> None:
    """Generate a private Neo4j password, set it in the running database and save it to writ.toml.

    Never prints the password (`writ neo4j password` does, when asked). Safe to re-run: each run
    authenticates with the stored password and replaces it. Concurrent runs on one install take
    turns on a lock beside writ.toml. A failure before the database changes leaves writ.toml
    untouched; a failed save afterwards changes the database back.
    """
    from writ.config import get_config_path
    from writ.neo4j_password import (
        PasswordChangeError,
        PasswordStoreFailed,
        next_steps_text,
        set_password,
    )

    try:
        change = asyncio.run(set_password(
            str(config) if config else None, wait_seconds=wait, if_default=if_default,
            lock_timeout=lock_timeout,
        ))
    except PasswordStoreFailed as exc:
        typer.echo(exc.report(), err=True)
        raise typer.Exit(code=1) from None
    except PasswordChangeError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    if not change.changed:
        typer.echo(f"Neo4j password already set in {change.config_path}; nothing changed.")
        return
    typer.echo(next_steps_text(change, os.path.dirname(get_config_path())))


@neo4j_app.command(name="password")
def neo4j_password(
    config: Path | None = typer.Option(None, "--config", help=_CONFIG_OPTION_HELP),
) -> None:
    """Print the Neo4j password stored in writ.toml, for docker compose and recovery.

    Reads the file, not WRIT_NEO4J_PASSWORD, so a stale export cannot echo itself back. Prints
    nothing and exits 78 when only the refused development default is configured.
    """
    from writ.config import (
        DEFAULT_NEO4J_PASSWORD,
        DEV_REFUSAL_EXIT_CODE,
        dev_password_allowed,
        dev_password_refusal_message,
        get_stored_neo4j_password,
    )

    stored = get_stored_neo4j_password(str(config) if config else None)
    if stored == DEFAULT_NEO4J_PASSWORD and not dev_password_allowed():
        typer.echo(dev_password_refusal_message(), err=True)
        raise typer.Exit(code=DEV_REFUSAL_EXIT_CODE)
    typer.echo(stored)


@neo4j_app.command(name="check")
def neo4j_check(
    config: Path | None = typer.Option(None, "--config", help=_CONFIG_OPTION_HELP),
) -> None:
    """Exit 0 when Writ may connect with the configured Neo4j password, 78 when it would refuse it."""
    from writ.config import DEV_REFUSAL_EXIT_CODE, dev_password_in_use, dev_password_refusal_message

    if dev_password_in_use(str(config) if config else None):
        typer.echo(dev_password_refusal_message(), err=True)
        raise typer.Exit(code=DEV_REFUSAL_EXIT_CODE)
    typer.echo("ok: the configured Neo4j password is not the published development default")


# --- P2 logging lifecycle: logs sub-app ----------------------------------------
# `writ logs rotate` is the manual/timer entrypoint for the scheduled sweep that
# bounds the typed audit/friction/metrics streams (rotate -> gzip -> prune ->
# scratch cleanup). Registered like the git-hooks / pr sub-apps.

# Single source of truth for the journald hint, reused by the `logs` sub-app help
# text and `writ logs list` (DRY-DUP-001).
_JOURNALD_HINT = "journalctl --user -u writ-server"

# The `\b` marker keeps the journald hint on one line in `writ logs --help`
# (Click no-rewrap paragraph): the daemon's own stdout already rotates under
# systemd, so P3 only surfaces where to read it rather than re-plumbing it.
logs_app = typer.Typer(
    name="logs",
    help=(
        "Manage the Writ log lifecycle (rotate, retention, compression, backup, "
        f"inspect).\n\n\b\nDaemon stdout: {_JOURNALD_HINT}"
    ),
)
app.add_typer(logs_app, name="logs")


@logs_app.command("rotate")
def logs_rotate() -> None:
    """Rotate, compress, prune, and sweep the Writ log streams (the P2 backstop).

    Runs the sweep once and prints a one-line summary. Idempotent: a run with
    nothing to do reports all-zero counts and exits 0.
    """
    from writ.session.log_rotation import rotate_logs

    summary = rotate_logs()
    typer.echo(
        f"rotated={summary['rotated']} gzipped={summary['gzipped']} "
        f"pruned={summary['pruned']} scratch_cleaned={summary['scratch_cleaned']}"
    )


@logs_app.command("backup")
def logs_backup(
    dest: str = typer.Option(
        None, "--dest", help="Destination directory for the archive backup."
    ),
) -> None:
    r"""Copy the compressed archive generations to an off-root destination.

    Dest resolution: `--dest` -> `writ.toml \[logs] backup_dest`. Copies only
    `*.jsonl.gz` archive generations (never live streams, never moves), is
    idempotent, and is fail-soft: a partial-failure run still exits 0 and prints
    a `copied / skipped / bytes / errors` summary. With no destination at all it
    exits non-zero with a clear error.
    """
    from writ import config
    from writ.session.log_backup import backup_archives

    target = dest if dest is not None else config.get_logs_backup_dest()
    if not target:
        typer.echo(
            "error: no --dest given and no [logs] backup_dest configured in writ.toml",
            err=True,
        )
        raise typer.Exit(code=1)

    summary = backup_archives(target)
    typer.echo(
        f"copied={summary['copied']} skipped={summary['skipped']} "
        f"bytes={summary['bytes']} errors={summary['errors']}"
    )


@logs_app.command("tail")
def logs_tail(
    stream: str = typer.Option("audit", "--stream", help="Stream name to tail."),
    project: str = typer.Option(
        None, "--project", help="Project scope (defaults to the resolved project)."
    ),
    lines: int = typer.Option(20, "-n", "--lines", help="Number of lines to show."),
) -> None:
    """Print the last N events of a stream (newest last), fail-open on missing."""
    from writ.session.log_read import tail_stream
    from writ.shared.logging import resolve_project

    proj = project if project is not None else resolve_project()
    for line in tail_stream(project=proj, stream=stream, n=lines):
        typer.echo(line)


@logs_app.command("stats")
def logs_stats(
    project: str = typer.Option(
        None, "--project", help="Project scope (defaults to the resolved project)."
    ),
) -> None:
    """Print per-stream live line/byte counts, archive count, and ts range."""
    from writ.session.log_read import stream_stats
    from writ.shared.logging import resolve_project

    proj = project if project is not None else resolve_project()
    stats = stream_stats(project=proj)
    if not stats:
        typer.echo("(no streams)")
        return
    header = (
        f"{'STREAM':<10}  {'LINES':>8}  {'BYTES':>12}  {'ARCHIVES':>8}  "
        f"OLDEST -> NEWEST"
    )
    typer.echo(header)
    for name in sorted(stats):
        s = stats[name]
        typer.echo(
            f"{name:<10}  {s['live_lines']:>8}  {s['live_bytes']:>12}  "
            f"{s['archive_count']:>8}  {s['oldest_ts']} -> {s['newest_ts']}"
        )


@logs_app.command("list")
def logs_list(
    project: str = typer.Option(
        None, "--project", help="Filter to a single project scope."
    ),
) -> None:
    """List projects under the log root with their streams and archive counts."""
    from writ.session.log_read import list_projects

    for entry in list_projects(project=project):
        stream_summary = ", ".join(
            f"{s['stream']}={s['bytes']}" for s in entry["streams"]
        )
        typer.echo(
            f"{entry['project']}  streams=[{stream_summary}]  "
            f"archives={entry['archive_count']}"
        )
    typer.echo(f"hint: daemon stdout -> {_JOURNALD_HINT}")


# --- Auto-memory graph mirror: memory sub-app ----------------------------------
# The mirror hook covers memories written from now on; `backfill` covers the ones
# already on disk and doubles as the DELETION reconciler (a memory file the user
# deleted must stop reading as live in the graph). Registered like the git-hooks /
# pr / logs sub-apps.

DEFAULT_PROJECTS_ROOT = "~/.claude/projects"

memory_app = typer.Typer(
    name="memory",
    help="Mirror Claude Code's auto-memory files into the Writ graph, and read them back.",
)
app.add_typer(memory_app, name="memory")


def _memory_capture():
    """Load bin/lib/memory_capture.py -- the parser the mirror hook also binds to.

    It is a flat stdlib-only script (it has to run from a hook with no virtualenv),
    not an importable package, so it is loaded by path -- the same idiom
    writ/server/__init__.py uses for bin/lib/writ-session.py. Binding here rather
    than re-implementing the parse is what keeps the two writers from drifting.
    """
    import importlib.util

    module_path = Path(__file__).resolve().parents[1] / "bin" / "lib" / "memory_capture.py"
    spec = importlib.util.spec_from_file_location("writ_memory_capture", str(module_path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _contained(candidate: Path, root: Path) -> bool:
    """True when `candidate` resolves to `root` or somewhere beneath it.

    SEC-INJ-PATH-001: the walk resolves symlinks and verifies containment BEFORE
    reading, so a project directory (or a note) symlinked outside --projects-root
    cannot make the backfill read arbitrary files.
    """
    try:
        resolved = candidate.resolve()
    except OSError:
        return False
    return resolved == root or root in resolved.parents


@memory_app.command("backfill")
def memory_backfill(
    projects_root: str = typer.Option(
        DEFAULT_PROJECTS_ROOT,
        "--projects-root",
        help="Root holding one directory per project, each with a memory/ subdir.",
    ),
) -> None:
    """Upsert every existing memory file, then tombstone the ones whose file is gone.

    Walks `<projects-root>/*/memory/*.md`, upserts each memory (idempotent MERGE, so
    re-running is safe), and per project tombstones the Memory records whose file no
    longer exists -- status='deleted', never a hard delete, so the audit trail
    survives. MEMORY.md (the index) is skipped. Prints the counts.
    """
    root_path = Path(projects_root).expanduser()
    try:
        root = root_path.resolve()
    except OSError as exc:
        typer.echo(f"Cannot resolve --projects-root {projects_root!r}: {exc}", err=True)
        raise typer.Exit(code=1)
    if not root.is_dir():
        typer.echo(f"No projects root at {root} (nothing to backfill).", err=True)
        raise typer.Exit(code=1)

    mc = _memory_capture()

    async def _run() -> None:
        projects = upserted = tombstoned = skipped = unreadable = outside = 0

        async with _writ_db() as db:
            for project_dir in sorted(root.iterdir()):
                if not project_dir.is_dir():
                    continue
                if not _contained(project_dir, root):
                    outside += 1
                    continue
                memory_dir = project_dir / "memory"
                if not memory_dir.is_dir() or not _contained(memory_dir, root):
                    continue

                projects += 1
                present_names: list[str] = []
                for note in sorted(memory_dir.glob("*.md")):
                    if mc.is_memory_index_file(str(note)):
                        continue
                    if not _contained(note, root):
                        outside += 1
                        continue
                    try:
                        content = note.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        # The file EXISTS; a transient read failure must not become a
                        # tombstone. Protect its record via the naming convention
                        # (name == filename stem); the next run re-covers the content.
                        present_names.append(note.stem)
                        unreadable += 1
                        continue
                    payload = mc.build_memory_payload(str(note), content)
                    if payload is None:
                        present_names.append(note.stem)
                        skipped += 1
                        continue
                    await db.create_memory(**payload)
                    present_names.append(payload["name"])
                    upserted += 1

                # Only ever reached with a directory we actually listed, so an empty
                # present_names means "every memory file here is gone", not "the read
                # failed" -- the difference between a correct sweep and a mass tombstone.
                tombstoned += await db.tombstone_missing_memories(
                    project=project_dir.name, existing_names=present_names
                )

        typer.echo(
            f"Memory backfill: projects={projects} upserted={upserted} "
            f"tombstoned={tombstoned} skipped={skipped} unreadable={unreadable} "
            f"outside_root={outside}"
        )

    asyncio.run(_run())


@memory_app.command("list")
def memory_list(
    project: str = typer.Option(
        ..., "--project", help="Project scope (the encoded project directory name)."
    ),
    include_deleted: bool = typer.Option(
        False, "--include-deleted/--no-include-deleted",
        help="Also show tombstoned memories (status=deleted).",
    ),
) -> None:
    """List a project's mirrored memories, most-recently-updated first."""

    async def _run() -> None:
        async with _writ_db() as db:
            memories = await db.list_memories(project, include_deleted=include_deleted)
            if not memories:
                typer.echo(f"(no memories mirrored for project {project})")
                return
            for memory in memories:
                mem_type = memory.get("type") or "-"
                status = memory.get("status") or "live"
                typer.echo(
                    f"{memory.get('name', '(unnamed)')}  [{mem_type}/{status}]  "
                    f"{memory.get('description', '')}"
                )
            typer.echo(f"({len(memories)} memories)")

    asyncio.run(_run())


# --- `writ memory audit`: bucket computation + text rendering -----------------
# classify_memory_rows / render_memory_audit_text are module level for the same
# reason writ/analysis/friction.py hoisted aggregate_session / render_audit_text
# out of audit_session: the bucket logic is the part worth unit-testing, and
# nesting it in the command made CliRunner + asyncio + a monkeypatched database
# the only way to reach it. The compute/render split also keeps the JSON and the
# text report reading the SAME structure, so they cannot drift.

# Depth cap for the collision walk, counted in path components below
# --projects-root. The real layout is <root>/<project>/memory/<file>, so a project
# directory sits at depth 1 and its memory/ at depth 2; 4 leaves slack for a
# relocated or backed-up tree while refusing to crawl an entire filesystem when
# --projects-root is mistakenly pointed at $HOME or /. The cap is NOT silent: what
# it trimmed is counted and reported, because a truncated scan that says nothing
# reads as "I checked everything" when it did not.
MEMORY_COLLISION_SCAN_MAX_DEPTH = 4


def classify_memory_rows(rows: list[dict], derive) -> dict:
    """Bucket Memory rows into mismatch / empty / disk_drift. Read-only.

    `rows` is what Neo4jConnection.list_all_memories() returns. `derive` is the
    path -> project callable, injected so production binds to the same parser the
    mirror hook and the backfill use (bin/lib/memory_capture.py) while a test can
    hand in a stub. Touches the filesystem only to stat/resolve the stored paths
    for the disk-drift bucket, so a test can hand it real temp paths.

    BUCKETS ARE NOT DISJOINT: mismatch is a stored-vs-stored claim and
    disk_drift's live_project_changed is a stored-vs-live claim, so one node can
    appear in both and the counts are per FINDING, not per node.
    """
    mismatch: list[dict] = []
    empty: list[dict] = []
    drift: list[dict] = []

    for memory in rows:
        name = memory.get("name") or ""
        project = memory.get("project") or ""
        path = memory.get("path") or ""

        if not project or not path:
            empty.append({
                "name": name, "project": project, "path": path,
                "missing": [
                    field for field, value in
                    (("project", project), ("path", path)) if not value
                ],
            })
            continue

        # INVARIANT GUARD. Satisfied by every node in the graph today, and it
        # cannot fire from any current writer: the hook, the route and the
        # backfill all write `project` and `path` in ONE create_memory call from
        # the SAME derivation, so the two properties agree by construction.
        # Nothing in create_memory enforces the pair, though -- it takes both as
        # independent kwargs -- so a future caller that computes the project some
        # other way can break it, and this is where that shows up.
        derived = derive(path)
        if derived != project:
            mismatch.append({
                "name": name, "project": project, "path": path,
                "derived_project": derived,
            })

        # DISK DRIFT is the bucket that can catch a real regression, because it
        # compares the stored project against the world as it is NOW instead of
        # against a property written in the same instant. A node can land here
        # AND in MISMATCH: they are different assertions (stored-vs-stored,
        # stored-vs-live), so the counts are per finding, not per node.
        note = Path(path)
        if not note.exists():
            drift.append({
                "name": name, "project": project, "path": path,
                "kind": "path_missing",
            })
            continue
        try:
            live = str(note.resolve())
        except OSError as exc:
            drift.append({
                "name": name, "project": project, "path": path,
                "kind": "path_unresolvable", "detail": str(exc),
            })
            continue
        live_project = derive(live)
        if live_project != project:
            drift.append({
                "name": name, "project": project, "path": path,
                "kind": "live_project_changed", "live_path": live,
                "live_project": live_project,
            })

    return {
        "counts": {
            "mismatch": len(mismatch),
            "empty": len(empty),
            "disk_drift": len(drift),
        },
        "mismatch": mismatch,
        "empty": empty,
        "disk_drift": drift,
    }


def render_memory_audit_text(report: dict) -> str:
    """Render the human-readable audit report from the report structure.

    Reads only what the --json payload carries, so the two views cannot disagree.
    The two skip counts stay separate, because they mean different things: subtrees
    skipped BELOW an identified project directory are routine (nothing deeper there
    can be a project directory), while directories pruned at the DEPTH CAP are a
    real truncation and get their own loud line. Collapsing them into one number
    would fire a warning on every healthy run, which is a warning operators learn
    to skip.
    """
    counts = report["counts"]
    pruned = report.get("project_dirs_pruned", 0)
    skipped = report.get("project_subtrees_skipped", 0)
    cap = report.get("collision_scan_depth_limit", MEMORY_COLLISION_SCAN_MAX_DEPTH)
    lines = [
        f"Memory project audit: examined={report['examined']} memories "
        f"mismatch={counts['mismatch']} empty={counts['empty']} "
        f"disk_drift={counts['disk_drift']} collision={counts['collision']}",
        f"  projects root: {report['projects_root']} "
        f"({'present' if report['projects_root_present'] else 'MISSING -- collision scan skipped'}, "
        f"{report['project_dirs_scanned']} project dirs scanned, "
        f"depth cap {cap})",
    ]
    if report["projects_root_present"]:
        lines.append(
            f"  scan bounds: {skipped} "
            f"{'subtree' if skipped == 1 else 'subtrees'} skipped below a found "
            f"project dir (by design), {pruned} "
            f"{'directory' if pruned == 1 else 'directories'} pruned at the depth cap"
        )
    if pruned:
        lines.append(
            f"  COLLISION SCAN INCOMPLETE: {pruned} "
            f"{'directory was' if pruned == 1 else 'directories were'} never scanned "
            f"(pruned at depth cap {cap}), so collision={counts['collision']} covers "
            f"only the part of the tree that was walked and is a floor, not a proof. "
            f"Point --projects-root closer to the project directories to scan them."
        )
    for entry in report["mismatch"]:
        lines.append(
            f"  MISMATCH   {entry['name']}: stored project={entry['project']!r} "
            f"but path derives {entry['derived_project']!r}  ({entry['path']})"
        )
    for entry in report["empty"]:
        lines.append(
            f"  EMPTY      {entry['name'] or '(unnamed)'}: missing "
            f"{','.join(entry['missing'])}  project={entry['project']!r} "
            f"path={entry['path']!r}"
        )
    for entry in report["disk_drift"]:
        lines.append(
            f"  DISK DRIFT {entry['name']} [{entry['kind']}]: "
            f"project={entry['project']!r} path={entry['path']}"
            + (
                f" -> live project={entry['live_project']!r}"
                if entry.get("live_project") is not None else ""
            )
        )
    for entry in report["collision"]:
        lines.append(
            f"  COLLISION  {entry['project']}: derived by "
            f"{len(entry['directories'])} directories -> "
            f"{', '.join(entry['directories'])}"
        )
    lines.append("Audit is READ-ONLY: nothing was modified (repaired=0).")
    return "\n".join(lines)


@memory_app.command("audit")
def memory_audit(
    projects_root: str = typer.Option(
        DEFAULT_PROJECTS_ROOT,
        "--projects-root",
        help="Root holding one directory per project, each with a memory/ subdir.",
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the buckets as JSON."),
) -> None:
    """Report Memory records whose project scope is wrong or unprovable. Repairs nothing.

    Why this exists: `create_memory` MERGEs on (name, project) and then does a bare
    `SET m += $props` with no ON CREATE / ON MATCH split, so a second call that
    matches an existing node overwrites its body, description and path outright.
    There is no versioning and no history. A memory filed under the wrong project
    therefore is not merely mis-scoped -- it is a way to silently destroy another
    project's memory content, so the scope is worth auditing on its own.

    Four buckets, each read-only:

    MISMATCH    stored `project` disagrees with the project derived from the stored
                `path`.
    EMPTY       an empty or missing `project`, or an empty or missing `path`.
    DISK DRIFT  the stored `path` is gone, or it still exists but the project
                derived from the LIVE path no longer equals the stored `project`.
    COLLISION   two on-disk project directories under --projects-root that derive
                the SAME project segment. The walk is bounded twice and reports both
                bounds separately: it stops descending below a project directory it
                has already found (routine -- no project directory lives inside
                another), and it stops at MEMORY_COLLISION_SCAN_MAX_DEPTH components
                below the root so a --projects-root pointed at a huge tree cannot
                crawl all of it. Only the depth cap is a real truncation, and when it
                trims anything the report says so loudly, because a collision count
                from a truncated walk is a floor, not a proof.

    Nothing is written: the graph read is a plain MATCH/RETURN and the disk walk
    only stats. Repair is deliberately a separate cycle, because every repair here
    is a destructive re-key of a node whose old content cannot be recovered.
    """
    root_path = Path(projects_root).expanduser()
    try:
        root = root_path.resolve()
    except OSError as exc:
        typer.echo(f"Cannot resolve --projects-root {projects_root!r}: {exc}", err=True)
        raise typer.Exit(code=1)

    mc = _memory_capture()

    def _derive(path: str) -> str:
        """The project a memory path implies, or '' when the path cannot resolve one.

        Bound to bin/lib/memory_capture.py -- the same parser the mirror hook and the
        backfill use -- so the audit cannot disagree with the writers about what a
        path implies. `mc.derive_project_from_memory_path` returns None for an
        unresolvable path and this wrapper turns that into '', so _derive itself
        ALWAYS returns a string and is directly comparable to a stored property
        that may itself be missing.
        """
        return mc.derive_project_from_memory_path(path) or ""

    def _scan_collisions() -> tuple[list[dict], int, int]:
        """Project directories under `root` grouped by the segment they derive.

        Claude Code encodes a cwd into a project directory name by replacing `/`
        with `-` and does NOT escape hyphens already in the path, so `/home/u/foo/bar`
        and a real directory named `/home/u/foo-bar` both encode to `-home-u-foo-bar`
        -- two different working directories, one project segment, one shared set of
        Memory nodes that MERGE over each other. The derivation compounds it: it keys
        on the segment directly above `memory/` and discards everything before it, so
        a nested `<root>/a/proj/memory` and a flat `<root>/proj/memory` also derive
        the same `proj`. Nothing collides in a real ~/.claude/projects today; this is
        a structural risk being watched, not an observed failure.

        followlinks=False: a symlinked project directory is not descended into, the
        same containment stance `writ memory backfill` takes (SEC-INJ-PATH-001), so
        the walk cannot be steered outside --projects-root.

        BOUNDED, two ways, and the two are reported separately because they mean
        different things.

        1. BY DESIGN. The shape being searched for is `<root>/<project>/memory/`, and
           a project directory does not contain other project directories, so once a
           directory is identified as one there is nothing deeper in its subtree to
           find. Descent stops there and the skipped child directories are counted as
           routine. This is what keeps a real ~/.claude/projects reporting a COMPLETE
           scan: the per-session scratch trees (`<project>/<session>/subagents/...`)
           that used to trip the depth cap live under project directories and are now
           excluded deliberately rather than by accident. The one thing this gives up
           is a project directory nested INSIDE another project directory, which the
           layout does not produce (all 10 live project dirs sit at depth 1) and which
           the skipped-subtree count would still point an operator at.
        2. AT THE DEPTH CAP. An unbounded walk of a --projects-root mistakenly set to
           $HOME or / would crawl the whole subtree with no feedback, while every
           other memory command walks one level. Descent into a NON-project directory
           therefore stops at MEMORY_COLLISION_SCAN_MAX_DEPTH components below the
           root, which still reaches a project directory nested under a relocated or
           backed-up tree. Hitting this cap is the genuine truncation: it means part
           of the tree was never searched, so it is counted separately and reported
           loudly. With the by-design stop above it should only fire on an
           unexpectedly deep tree, which is exactly the case worth warning about.

        os.walk only honours either bound if `dirnames` is trimmed IN PLACE. The
        project-directory test runs BEFORE the cap test, so a project directory
        sitting exactly at the cap is still recorded.

        Returns (collisions, project_dirs_scanned, subtrees_skipped, dirs_pruned).
        """
        import os

        by_segment: dict[str, list[str]] = {}
        scanned = 0
        skipped = 0
        pruned = 0
        for dirpath, dirnames, _filenames in os.walk(root, followlinks=False):
            if "memory" in dirnames:
                scanned += 1
                segment = _derive(str(Path(dirpath) / "memory" / "_.md"))
                if segment:
                    by_segment.setdefault(segment, []).append(dirpath)
                # Stop here by design. `memory` itself is not counted as a skipped
                # subtree: it holds the notes, never a candidate project directory.
                skipped += sum(1 for name in dirnames if name != "memory")
                dirnames[:] = []
                continue
            if len(Path(dirpath).relative_to(root).parts) >= MEMORY_COLLISION_SCAN_MAX_DEPTH:
                pruned += len(dirnames)
                dirnames[:] = []
        collisions = [
            {"project": segment, "directories": sorted(dirs)}
            for segment, dirs in sorted(by_segment.items())
            if len(dirs) > 1
        ]
        return collisions, scanned, skipped, pruned

    async def _run() -> None:
        async with _writ_db() as db:
            memories = await db.list_all_memories()

        buckets = classify_memory_rows(memories, _derive)

        root_present = root.is_dir()
        collisions, dirs_scanned, subtrees_skipped, dirs_pruned = (
            _scan_collisions() if root_present else ([], 0, 0, 0)
        )

        report = {
            "read_only": True,
            "repaired": 0,
            "examined": len(memories),
            "projects_root": str(root),
            "projects_root_present": root_present,
            "project_dirs_scanned": dirs_scanned,
            # Two skip counts, deliberately NOT summed. Routine: subtrees below a
            # project directory already found, where no project directory can be.
            "project_subtrees_skipped": subtrees_skipped,
            # Real truncation: what the depth cap cost. pruned > 0 means the
            # collision count is a floor, not a proof. In JSON and text alike.
            "project_dirs_pruned": dirs_pruned,
            "collision_scan_depth_limit": MEMORY_COLLISION_SCAN_MAX_DEPTH,
            "collision_scan_complete": root_present and dirs_pruned == 0,
            "counts": {**buckets["counts"], "collision": len(collisions)},
            "mismatch": buckets["mismatch"],
            "empty": buckets["empty"],
            "disk_drift": buckets["disk_drift"],
            "collision": collisions,
        }

        if as_json:
            typer.echo(json.dumps(report, indent=2))
            return
        typer.echo(render_memory_audit_text(report))

    asyncio.run(_run())


# --- Long documents: docs sub-app (program item 5) -----------------------------
# `writ docs ingest` turns a repo's markdown into Document and Chunk records the daemon's
# documents section retrieves from (docs/adr/ADR-document-retrieval.md).

docs_app = typer.Typer(
    name="docs",
    help="Ingest a repo's markdown documents for the per-prompt documents section.",
)
app.add_typer(docs_app, name="docs")


@docs_app.command("ingest")
def docs_ingest(
    repo: str = typer.Option(".", "--repo", help="Repo whose documents to ingest."),
    include_claude_md: bool = typer.Option(
        False, "--include-claude-md", help="Also ingest CLAUDE.md files.",
    ),
    memory_dir: str = typer.Option(
        "", "--memory-dir", help="Also ingest the memory files in this directory (MEMORY.md skipped).",
    ),
) -> None:
    """Ingest docs/, ADRs and READMEs; replace changed documents, delete vanished ones."""
    from writ.documents.ingest import DEFAULT_KINDS, ingest_documents

    repo_root = os.path.abspath(repo)
    kinds = set(DEFAULT_KINDS)
    memory_files: list[Path] = []
    if include_claude_md:
        kinds.add("claude_md")
    if memory_dir:
        mem_root = Path(memory_dir).expanduser().resolve()
        if not mem_root.is_dir():
            typer.echo(f"No memory directory at {mem_root}.", err=True)
            raise typer.Exit(code=1)
        mc = _memory_capture()
        kinds.add("memory")
        memory_files = [note for note in sorted(mem_root.glob("*.md"))
                        if not mc.is_memory_index_file(str(note)) and _contained(note, mem_root)]

    async def _run() -> int:
        async with _writ_db() as db:
            project = await db.resolve_project_for_cwd(repo_root)
            if not project:
                typer.echo(f"[Writ docs: {repo_root} is not registered as a project, so there "
                           f"is nowhere to ingest its documents. Register it by running a Writ "
                           f"session in it (or `writ git-hooks install` and a commit).]")
                return 1
            # Doc ids are relative to --repo and deletion is scoped by project and kind, so
            # only the registered root may be ingested: a subdirectory would collide ids and
            # delete the project's documents outside it.
            registered = next((p.get("repo_root") or "" for p in await db.get_projects()
                               if p.get("name") == project), "")
            if registered.rstrip("/") != repo_root.rstrip("/"):
                typer.echo(f"[Writ docs: {repo_root} is inside project {project}, whose registered "
                           f"root is {registered}. Run `writ docs ingest --repo {registered}`.]")
                return 1
            await db.apply_constraints()
            report = await ingest_documents(db, project, Path(repo_root), frozenset(kinds), memory_files)
        typer.echo(
            f"Docs ingest: project={project} scanned={report.scanned} unchanged={report.unchanged} "
            f"written={report.written} chunks={report.chunks} deleted={report.deleted} "
            f"skipped={report.skipped_large + report.skipped_outside}"
        )
        if report.written + report.deleted > 0:
            _notify_daemon_reload()
        return 0

    code = asyncio.run(_run())
    if code:
        raise typer.Exit(code=code)


# --- Open questions: question sub-app (program item 7a) -------------------------
# An agent opens a question without a token; only the user's approval answers or closes
# it, through the same guard `writ review` uses (docs/adr/ADR-open-questions-and-co-change.md).

question_app = typer.Typer(
    name="question",
    help="Record open questions about rules and decisions; the user's approval settles them.",
)
app.add_typer(question_app, name="question")

_QUESTION_MAX_TARGETS = 10


def _echo_question(q: dict) -> None:
    """One question as the human reviews it."""
    typer.echo(f"Question: {q.get('question_id')}  [{q.get('status')}]  opened {q.get('opened_at', '')}")
    typer.echo(f"  question: {q.get('question', '')}")
    if q.get("who_can_answer"):
        typer.echo(f"  who can answer: {q['who_can_answer']}")
    if q.get("settled_by"):
        typer.echo(f"  settled by: {q['settled_by']}")
    typer.echo(f"  about: {', '.join(q.get('about') or [])}")
    if q.get("answer"):
        typer.echo(f"  answer: {q['answer']}")


@question_app.command("open")
def question_open(
    text: str = typer.Option("", "--text", help="The question."),
    who: str = typer.Option("", "--who", help="Who can answer it."),
    settled_by: str = typer.Option("", "--settled-by", help="What would settle it."),
    rule: list[str] = typer.Option([], "--rule", help="A rule id the question bears on (repeatable)."),
    decision: list[str] = typer.Option(
        [], "--decision", help="A decision id of this project the question bears on (repeatable).",
    ),
    repo: str = typer.Option(".", "--repo", help="The repo whose project the question belongs to."),
) -> None:
    """Open a question about one or more rules or decisions. Needs no approval."""
    from writ import authoring
    from writ.analysis.friction import log_friction_event

    if not text.strip() or len(text) > 1000:
        typer.echo("Cannot open a question: --text must be 1 to 1000 characters.", err=True)
        raise typer.Exit(code=1)
    targets = len(rule) + len(decision)
    if not 1 <= targets <= _QUESTION_MAX_TARGETS:
        typer.echo(
            f"Cannot open a question: name 1 to {_QUESTION_MAX_TARGETS} targets with --rule or "
            f"--decision (got {targets}).", err=True,
        )
        raise typer.Exit(code=1)
    rule_ids, decision_ids = list(dict.fromkeys(rule)), list(dict.fromkeys(decision))
    repo_root = os.path.abspath(repo)

    async def _run() -> int:
        async with _writ_db() as db:
            project = await db.resolve_project_for_cwd(repo_root)
            if not project:
                typer.echo(f"[Writ question: {repo_root} is not registered as a project, so the "
                           f"question has no project. Register it by running a Writ session in "
                           f"it (or `writ git-hooks install` and a commit).]", err=True)
                return 1
            found = await db.get_question_targets(project, rule_ids, decision_ids)
            missing = [r for r in rule_ids if r not in found["Rule"]] + [
                d for d in decision_ids if d not in found["Decision"]]
            if missing:
                typer.echo(f"Cannot open a question: not found in project {project}: "
                           f"{', '.join(missing)}", err=True)
                return 1
            await db.apply_constraints()
            sid = _resolve_review_session() or ""
            question_id = await authoring.open_question(
                db, project=project, question=text, who_can_answer=who, settled_by=settled_by,
                session_id=sid, rule_ids=rule_ids, decision_ids=decision_ids,
            )
        log_friction_event(
            session_id=sid, mode=None, event="question_opened", question_id=question_id,
            rule_ids=rule_ids, decision_ids=decision_ids,
        )
        typer.echo(f"Opened: {question_id}")
        return 0

    code = asyncio.run(_run())
    if code:
        raise typer.Exit(code=code)


@question_app.command("list")
def question_list(
    repo: str = typer.Option(".", "--repo", help="The repo whose project's questions to list."),
    include_resolved: bool = typer.Option(False, "--all", help="Include answered and closed questions."),
) -> None:
    """List the project's open questions, newest first."""
    repo_root = os.path.abspath(repo)

    async def _run() -> int:
        async with _writ_db() as db:
            project = await db.resolve_project_for_cwd(repo_root)
            if not project:
                typer.echo(f"[Writ question: {repo_root} is not registered as a project.]", err=True)
                return 1
            questions = await db.list_open_questions(project, include_resolved=include_resolved)
        if not questions:
            typer.echo(f"No questions in project {project}.")
        for q in questions:
            _echo_question(q)
        return 0

    code = asyncio.run(_run())
    if code:
        raise typer.Exit(code=code)


def _settle_question(
    action: str, question_id: str, text: str, session_id: str | None, token: str | None,
) -> None:
    """Answer or close: surface without --token, act with the user's approval token."""
    from writ import authoring
    from writ.graph.schema import QUESTION_ID_PATTERN

    if not QUESTION_ID_PATTERN.match(question_id):
        typer.echo(f"Not a question id: {question_id!r} (expected OQ- and 10 lowercase hex).", err=True)
        raise typer.Exit(code=2)
    past = _RULE_ACTION_TEXT[action]["past"]

    async def _run() -> None:
        async with _writ_db() as db:
            existing = await db.get_open_question(question_id)
            if existing is None:
                typer.echo(f"Question not found: {question_id}")
                raise typer.Exit(code=1)
            if token is None:
                sid = _review_session_or_exit(question_id, session_id, action, "question")
                _assert_action_legal(question_id, existing, action, "question")
                _echo_question(existing)
                _record_pending_review_rule(sid, question_id, existing, action=action, kind="question")
                typer.echo(
                    f"\nSurfaced {question_id} for {_RULE_ACTION_TEXT[action]['noun']}.\n"
                    "  1. THE USER replies exactly \"approved\" on their own turn.\n"
                    f"  2. Re-run:  writ question {action} {question_id} --session-id {sid} "
                    "--token <token from /tmp/writ-gate-token-" + sid + "> "
                    + ("--text TEXT" if action == "answer" else "[--note TEXT]")
                )
                return
            if action == "answer" and not text.strip():
                typer.echo(f"Refusing to answer {question_id}: --text is required. Nothing was "
                           "consumed.", err=True)
                raise typer.Exit(code=1)
            sid, identity = _authorize_rule_action(
                question_id, existing, session_id, token, action=action, kind="question",
            )
            if not await authoring.resolve_question(
                db, question_id, action=action, text=text, session_id=sid, identity=identity,
            ):
                typer.echo(f"{question_id} was settled concurrently, so nothing was written; the "
                           "approval was spent.", err=True)
                raise typer.Exit(code=1)
            _record_rule_action(sid, question_id, f"question_{past}", kind="question")
            typer.echo(f"{past.capitalize()}: {question_id}")

    asyncio.run(_run())


_QUESTION_SESSION_HELP = (
    "The session whose approval authorizes this. Without it the current session is resolved "
    "from $CLAUDE_SESSION_ID, then basename($CLAUDE_JOB_DIR); nothing is guessed."
)
_QUESTION_TOKEN_HELP = (
    "The single-use gate token the approval hook wrote when the user replied \"approved\" "
    "after this question was surfaced. Without it the question is surfaced for approval."
)


@question_app.command("answer")
def question_answer(
    question_id: str = typer.Argument(..., help="The question id (OQ-...)."),
    text: str = typer.Option("", "--text", help="The answer. Required with --token."),
    session_id: str | None = typer.Option(None, "--session-id", help=_QUESTION_SESSION_HELP),
    token: str | None = typer.Option(None, "--token", help=_QUESTION_TOKEN_HELP),
) -> None:
    """Answer an open question with the user's approval."""
    _settle_question("answer", question_id, text, session_id, token)


@question_app.command("close")
def question_close(
    question_id: str = typer.Argument(..., help="The question id (OQ-...)."),
    note: str = typer.Option("", "--note", help="Why it is closed without an answer."),
    session_id: str | None = typer.Option(None, "--session-id", help=_QUESTION_SESSION_HELP),
    token: str | None = typer.Option(None, "--token", help=_QUESTION_TOKEN_HELP),
) -> None:
    """Close an open question without an answer, with the user's approval."""
    _settle_question("close", question_id, note, session_id, token)


# --- Sub-agent turn tripwire: transcript sub-app -------------------------------
# The tripwire itself runs from the SubagentStop hook; this sub-app is the operator's
# way to re-run the same predicate by hand over a file or a whole session directory.
# Registered like the git-hooks / pr / logs / memory sub-apps.

transcript_app = typer.Typer(
    name="transcript",
    help="Audit Claude Code transcripts for the spliced-keystroke turn shape Writ cannot fix.",
)
app.add_typer(transcript_app, name="transcript")


@transcript_app.command("audit")
def transcript_audit(
    path: str = typer.Argument(..., help="A transcript jsonl, or a directory scanned recursively."),
    show_text: bool = typer.Option(
        False, "--show-text", help="Also print the offending text (the ONLY path that surfaces it)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the privacy-safe records as JSON."),
) -> None:
    """Report user turns that mix a bare text element with a tool_result element.

    That shape is the structural signature of a queued keystroke spliced into a
    sub-agent's turn -- a harness delivery bug Writ can detect but not fix. Default
    output is the privacy-safe record only (path, line, timestamp, digest, length,
    counts); `--show-text` is the single place the foreign text may surface, on an
    operator's own terminal, for a file already on their disk.

    Sub-agent transcripts are NOT durable -- Claude Code deletes them once a session
    ends -- so auditing an old session legitimately finds nothing.
    """
    from writ.session.transcript_tripwire import scan_transcript

    target = Path(path).expanduser()
    if not target.exists():
        typer.echo(f"[transcript audit] no such path: {target}", err=True)
        raise typer.Exit(1)

    files = sorted(target.rglob("*.jsonl")) if target.is_dir() else [target]

    # ONE UNREADABLE FILE MUST NOT DISCARD THE OTHER 129. A single list comprehension
    # here meant the first OSError (a permission-denied transcript in a scanned tree)
    # aborted the audit and threw away every result already computed. Skip it and keep
    # scanning -- but never silently: a scan that quietly dropped files would report a
    # clean tree it never finished reading, so the skipped count and paths are reported
    # in both the text and the --json output, AND the command exits 1 (see below).
    results: list[tuple[Path, list]] = []
    skipped: list[tuple[Path, str]] = []
    for scan_target in files:
        try:
            results.append((scan_target, scan_transcript(scan_target)))
        except OSError as e:
            skipped.append((scan_target, str(e)))

    findings = [finding for _, file_findings in results for finding in file_findings]

    # AN INCOMPLETE AUDIT EXITS NON-ZERO, in every channel a caller might check. Keeping
    # the scan going and failing loud are not in tension: everything readable is scanned
    # and every skip is reported, and only then does the command exit 1, because an audit
    # that could not read part of the tree answered PARTIALLY and a caller reading only
    # the exit code would take that for a clean tree. Silent degradation is the failure
    # class this command exists to remove, so it must not ship one of its own. 1 is the
    # house meaning of a read failure (`token-audit` uses it the same way).
    #
    # FINDINGS DO NOT AFFECT THE EXIT CODE -- this is the part to get right. Finding two
    # malformed turns is a SUCCESSFUL audit: it read everything it was asked to read and
    # reported what was there, so it exits 0. Only an unreadable file makes the answer
    # partial. Conflating the two would make "the tripwire fired" indistinguishable from
    # "the tripwire could not look".
    incomplete = bool(skipped)

    if as_json:
        typer.echo(json.dumps({
            "path": str(target),
            "files_scanned": len(results),
            "files_skipped": len(skipped),
            "findings": len(findings),
            "records": [finding.to_record() for finding in findings],
            "skipped": [{"path": str(p), "error": reason} for p, reason in skipped],
        }, indent=2))
        if incomplete:
            raise typer.Exit(1)
        return

    for scanned, file_findings in results:
        if not file_findings and target.is_dir():
            continue
        typer.echo(f"{scanned}: {len(file_findings)} finding(s)")
        for finding in file_findings:
            record = finding.to_record()
            typer.echo(
                f"  line {record['line_number']}  {record['timestamp']}  "
                f"sha1={record['digest']}  len={record['text_length']}  "
                f"texts={record['text_count']}  tool_results={record['tool_result_count']}"
            )
            if show_text:
                typer.echo(f"    text: {finding.text}")
    for skipped_path, reason in skipped:
        typer.echo(f"{skipped_path}: SKIPPED (unreadable): {reason}")
    summary = f"({len(findings)} finding(s) across {len(results)} file(s)"
    if incomplete:
        # The text says INCOMPLETE in the same breath as the exit code says 1, so the two
        # channels cannot disagree about whether this audit finished.
        summary += f", {len(skipped)} file(s) unreadable -- AUDIT INCOMPLETE"
    typer.echo(summary + ")")
    if incomplete:
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
