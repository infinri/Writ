"""Framework-independent projection and static HTML restore preview fixture."""

from html import escape

from restore_workflow import RestorePhase, RestoreProgress

CONTRACT = "writ-m9-restore-preview-fixture/1"
STATES = {
    RestorePhase.PREVIEW: ("Preview ready", "Verified", "Pending", "Pending"),
    RestorePhase.STAGED: ("Backup staged", "Verified", "Pending", "Pending"),
    RestorePhase.REVIEW_READY: ("Ready for operator review", "Verified", "Verified", "Verified"),
}


def project_restore_preview(progress=None, *, current_state=None):
    """Project only public status values from the active restore workflow."""
    if progress is None:
        return {"contract": CONTRACT, "status": "Restore status unavailable", "checks": {}}
    if type(progress) is not RestoreProgress:
        raise ValueError("expected restore progress")
    if current_state != (progress.binding, progress.phase):
        return {"contract": CONTRACT, "status": "Restore preview is stale", "checks": {}}
    status, manifest, store, audit = STATES[progress.phase]
    return {
        "contract": CONTRACT,
        "status": status,
        "checks": {
            "Backup manifest integrity": manifest,
            "Store consistency": store,
            "Audit continuity": audit,
        },
    }


def render_restore_preview(progress=None, *, current_state=None):
    """Render the static HTML candidate with no service or asset dependency."""
    view = project_restore_preview(progress, current_state=current_state)
    checks = "".join(
        f"<dt>{escape(label)}</dt><dd>{escape(value)}</dd>\n"
        for label, value in view["checks"].items()
    )
    details = f"<h2>Verification</h2>\n<dl>\n{checks}</dl>\n" if checks else ""
    return (
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>Restore preview</title>\n</head>\n<body>\n<main>\n"
        f"<h1>Restore preview</h1>\n<p role=\"status\">{escape(view['status'])}</p>\n"
        f"{details}</main>\n</body>\n</html>\n"
    )
