"""Emit bounded CI failure identifiers from a private Cargo log."""

from pathlib import Path
import re
import sys


def main(stage, status, log):
    if stage not in {"fmt", "fetch", "clippy", "test", "build"} or not re.fullmatch(r"[0-9]{1,3}", status):
        raise ValueError("invalid build stage")
    details = []
    # Only code identifiers, compiler codes and static classifications are public.
    # Fixture data, diagnostic lines, arguments and environment stay on the runner.
    text = Path(log).read_text(errors="replace")
    patterns = (
        r"^test ([a-zA-Z0-9_:]{1,180}) \.\.\. FAILED$",
        r"panicked at ((?:runtime/)?[a-z_]+\.rs:[0-9]+:[0-9]+)",
        r"^(error\[E[0-9]{4}\])",
        r"(hosted fixture transfer exit code: (?:Some\([0-9]{1,3}\)|None))",
        r"\b(Malformed|Correlation|Duplicate|Budget|Incomplete|AfterTerminal|Cancelled|ProviderError|Transport"
        r"|StreamAlreadyStarted|InvalidAttempt|InsufficientAllowance|AccountingUnavailable|MeasurementMismatch"
        r"|MeasurementExceedsReservation|ReportMismatch|NoEligibleProvider)\b",
        r"\b(clippy::[a-z_]{1,64})\b",
    )
    for pattern in patterns:
        details.extend(re.findall(pattern, text, re.MULTILINE))
    for marker in (
        "curl runtime verification failed", "changed during verification", "mutable curl bundle path",
        "unrecognized dynamic input", "unrecognized dependency declaration", "mutable distribution runtime input",
        "unresolved or unrecognized dynamic input", "glibc trace differs", "outside the distribution library directory",
        "installed curl startup failed", "duplicate loader AT_SYSINFO_EHDR",
        "invalid loader AT_SYSINFO_EHDR syntax", "zero loader AT_SYSINFO_EHDR",
        "unnamed vDSO row has no loader AT_SYSINFO_EHDR", "named vDSO row has no loader AT_SYSINFO_EHDR",
        "unnamed vDSO row differs from loader AT_SYSINFO_EHDR", "named vDSO row differs from loader AT_SYSINFO_EHDR",
        "missing vDSO mapping for loader AT_SYSINFO_EHDR", "duplicate loader vDSO row", "loader mapping address",
        "staged files did not match", "DeadlineExceeded", "MeasurementUnavailable", "MeterBinding",
        "InvalidRequest", "InputReferences", "ConnectionRefused", "TimedOut", "No space left on device",
        "Permission denied", "No such file or directory", "failed to download", "lock file needs to be updated",
    ):
        if re.search(r"(?<![A-Za-z])" + re.escape(marker), text):
            details.append(marker)
    message = f"{stage} exited {status}"
    if details:
        message += " (" + ", ".join(dict.fromkeys(details))[:1000] + ")"
    print(f"::error title=Model adapter {stage}::{message}")


if __name__ == "__main__":
    main(*sys.argv[1:])
