# Control Center UI technology

Status is proposed for review. The framework decision remains open.

## Context

The local beta needs an offline-capable UI over the separate versioned Control
Center management plane. The interface must support headless CLI parity and
show explicit operational status without exposing private audit, trace,
credential or configuration data. The management service retains the
authority for authenticated and authorized operations. The UI must work
without network asset fetches in the offline profile.

## Candidates to evaluate

- Server-rendered HTML with progressive enhancement. Prototype an offline
  installation report, paged audit view and guided restore preview. Measure
  navigation latency, failure visibility and the complexity of accessible
  focus management for updates.
- A bundled client-rendered web UI over the same API. Prototype the same
  three workflows. Measure startup time and asset size, cache invalidation
  after rollback, and how the UI handles API unavailability and redacted
  error messages.
- A hybrid or progressively hydrated web UI. Compare the benefit for complex
  interactive workflows with the number of runtime dependencies, the
  offline packaging work and the accessibility verification burden.

## Evidence for a decision

Use identical synthetic operations fixtures for each prototype. Record
installed size, startup and navigation latency, browser and local host
versions, dependency and licensing inventory, supported offline update and
rollback path, and error parity with CLI commands. Verify meaningful labels,
status conveyed by text and available to assistive technology, predictable
focus, keyboard-only completion, no inaccessible modal state, zoom and
responsive widths of 360, 768 and 1280 px, and light and dark themes. Exercise
both API unavailability and stale state. Document remediation for issues in
the axe scan, keyboard and screen-reader runs. Check that data marked private
or projection-only never enters fixture HTML, client logs or diagnostic
exports.

The selected stack must fit the independent management-service boundary and
meet the documented Control Center beta requirements. Final selection depends
on the recorded comparison and ADR review. The full accessibility study,
live operational drills and protected management integration remain M9 gates.

- [Control Center product requirements and management boundary](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/control-center/README.md)
- [Control Center acceptance tests](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/control-center/acceptance-tests.md)
