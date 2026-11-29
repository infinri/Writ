# Control Center UI technology

Status is proposed for owner review. The framework decision remains open.

The owner review covers the beta workflows, comparison criteria and prototype
scope below. Record that disposition before choosing a framework. Capture any
changes to beta scope or offline assumptions in this ADR before running the
comparison.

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

## Common prototype inputs

| Workflow | Shared input | Observable result |
| --- | --- | --- |
| Install and update review | Exact release and staged-update fixtures | Active, staged and reconciliation-required states agree with CLI output. |
| Browse operations audit | Bounded projected audit pages with a stable snapshot, then a changed snapshot | Continue in sequence, and restart with an explicit stale-state message when the projection changes. |
| Review a restore | Current, stale and unavailable restore preview fixtures | The same manifest, store and audit statuses appear in the UI and CLI without private data. |

The static HTML restore preview and the offline install, audit and restore
fixtures are available for this comparison. Browser, asset and alternative
prototype measurements are pending. [Offline operations fixtures](README.md)

## Owner review

Approve the three prototype workflows and the common offline package profile.
Identify any additional candidate the comparison should include and pin the
reference host, browser and assistive technology matrix. If the owner requires
a latency, installed-size or recovery budget, record it here before comparing
the prototypes. The existing acceptance target for a fresh local installation
remains on the reference hardware.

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

Use the same reviewed fixture revision and input digests for each arm. Record
sample counts and individual timings for fresh starts and repeat navigation.
Measure from launch or user action to a usable view with its status present.
Report median and p95 latency with the raw observations, installed bytes and
peak memory. Run each update and rollback from the same pre-update state and
preserve the outcomes, failures and accessibility findings alongside the timing
data. Record deviations that affect comparability before making the choice.

Require the offline profile, management authority boundary, no private data
in projections, and CLI/API status parity in every prototype. Compare measured
startup, navigation, update and rollback effort, accessibility findings and
reviewed dependencies among candidates that meet those conditions. Record the
comparison and rationale in this ADR for the owner selection. The moderated
usability study, live operational drills and protected management integration
remain M9 gates.

- [Control Center product requirements and management boundary](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/control-center/README.md)
- [Control Center acceptance tests](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/control-center/acceptance-tests.md)
