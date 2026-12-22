# Control Center UI technology

Hybrid HTML with progressively enhanced, same-origin audit navigation is
selected for Control Center engineering under [D-063](../docs/implementation/DECISION-LOG.md#d-063-autonomous-ordinary-engineering-for-the-full-writ-v2-architecture-owner-2026-12-03).
Serve complete views and preserve native navigation on enhancement failure.
Use the browser's HTML, Fetch and History APIs with local assets and no
framework dependency. The common management projections remain the authority
for view data.

The three-way comparison repeatedly found faster audit navigation with hybrid
rendering. In the latest comparison, the hybrid audit median was 20.70 ms,
compared with 51.08 ms for server rendering and 67.30 ms for client rendering.
The hybrid package was 651 bytes larger than server and 198 bytes larger
than client, with slower initial render in that three-sample run. Complete
server-delivered views preserve offline and script-failure behavior. Axe,
supported screen readers, production packaging and authenticated operations
remain M9 verification and integration requirements.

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

The running prototypes use the same loopback fixture routes and CLI status
projection for install, audit and restore. Server rendering delivers complete
HTML and adds focus management. Client rendering delivers a common page
shell and builds the workflow from local JSON in a single script. Hybrid
rendering delivers complete HTML and enhances audit paging by fetching and
replacing the status region. Each can browse installation status, page an
unchanged audit or restart a stale audit, and review a current, stale, or
unavailable restore preview. [Offline operations fixtures](README.md)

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
comparison and rationale in this ADR. The moderated
usability study, live operational drills and protected management integration
remain M9 gates.

- [Control Center product requirements and management boundary](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/control-center/README.md)
- [Control Center acceptance tests](https://github.com/infinri/Writ/blob/f3e17050858ceab69ac50559e536abec00b3c5d1/docs/control-center/acceptance-tests.md)

## First Chromium comparison

Five fresh fixture host and Chromium profiles per mode ran on the Debian 13
x86-64 sandbox with Python 3.14.10 and Chromium 156.0.8078.79. Use the same
signed Debian package version of ChromeDriver. The harness uses Chromium's
default process sandbox as an ordinary user, with headless mode, fresh profiles,
background updates disabled and name resolution limited to loopback for these
fixture routes. The Chromium flags are in [the runner](benchmark_ui.py).

From the repository root, run the following commands.

```sh
python3 -B -m unittest discover -s m9
python3 -B m9/benchmark_ui.py --samples 5
```

| Median or installed fixture source size | Server | Client | Hybrid |
| --- | ---: | ---: | ---: |
| Fixture host startup | 155.17 ms | 146.51 ms | 144.50 ms |
| Browser startup and initial install view | 748.13 ms | 582.00 ms | 577.33 ms |
| Next audit page | 65.13 ms | 60.42 ms | 32.24 ms |
| Fixture host RSS | 25.68 MiB | 25.68 MiB | 25.77 MiB |
| Browser process tree RSS | 835.42 MiB | 834.37 MiB | 823.72 MiB |
| Shared fixture source and per-mode assets | 34,130 B | 35,247 B | 35,027 B |

Timing includes automation and local HTTP overhead. Startup includes
creating the browser session and observing the first rendered status.
Navigation measures click-to-observed continuation. RSS samples are
snapshots after audit continuation. Browser RSS sums the process tree and
counts shared pages in each process that maps them. Source bytes exclude
Python, Chromium, the test harness, and system packages. Installation
footprint for a packaged product remains to be measured. Each prototype has
zero third-party application packages and uses the shared Python standard
library host, same-origin assets, and a browser. Prototype sources use the
repository's MIT license. Debian Chromium and ChromeDriver are benchmark
tools and are not redistributed by the prototypes. The Debian package
copyright files inventory Chromium's bundled licenses.

Browser checks passed CLI/DOM parity, same-origin asset checks under a
loopback-only resolver, keyboard activation and focus after stale-audit
restart, expected accessibility tree roles, and width checks at 360, 768
and 1280 px under light and dark themes. The client displayed a redacted
message when the JSON route was blocked. Server and hybrid still displayed
the server-projected view under that client-side API block. All three
displayed the shared unavailable restore state when the fixture returned
it. Tests verified the pre-update release and absent staged release in
the rollback fixture, and verified no-store asset headers. That exercises
the rollback view and cache policy. Package replacement and actual
rollback under a supported deployment remain to be exercised.

Hybrid navigation was faster for this fixture's audit continuation. The
startup and memory samples were noisy, and the prototypes use minimal
dependencies and one browser and host profile. The five-sample comparison
does not establish differences that generalize across reference hardware
or a production build. Remaining accessibility work includes axe (the
sandbox denied the registry metadata request), zoom and screen-reader
verification on supported environments. Moderated usability, authenticated
management and operational rollout are pending. [Raw Chromium samples](UI-COMPARISON-CHROMIUM.json)

## Disposable package install, update and rollback

The same benchmark now builds a deterministic ZIP per mode and release from
the complete fixture runtime, including the shared stylesheet and selected
script. It extracts a prior package into a fresh directory, launches the
installed host, stages a second package and atomically switches the active
link, then switches back to the prior package. It restarts the installed
process on the same loopback origin after each switch. The same Chromium
session and profile observe a release-specific stylesheet value on all three
launches. The final active directory and every file digest match the prior
installation. The package changes only a synthetic release marker and the
workflow data stays identical across releases. Python and Chromium are
preinstalled and excluded from package size. This fixture exercises
replacement and rollback on the prototype packaging path. Production
packaging, data migration and recovery remain open.

| Measure | Server | Client | Hybrid |
| --- | ---: | ---: | ---: |
| ZIP bytes | 12,410 | 12,865 | 12,817 |
| Installed fixture file bytes | 34,203 | 35,320 | 35,100 |
| Fixture startup median / p95 | 178.01 / 208.29 ms | 188.54 / 220.55 ms | 177.54 / 210.70 ms |
| Browser startup and initial render median / p95 | 764.09 / 935.95 ms | 845.80 / 861.25 ms | 680.86 / 846.13 ms |
| Next audit page median / p95 | 70.78 / 79.31 ms | 86.98 / 104.79 ms | 36.78 / 55.65 ms |
| Fixture host median observed RSS | 25.89 MiB | 25.78 MiB | 25.83 MiB |
| Chromium tree median observed RSS | 830.85 MiB | 834.11 MiB | 832.05 MiB |
| Rollback to visible prior release, one run | 265.14 ms | 188.43 ms | 276.21 ms |

Startup and navigation have five fresh runs per mode on Debian 13 x86-64,
Python 3.14.10 and Chromium 156.0.8078.79. The nearest-rank p95 is the
maximum of five observations. RSS is sampled after audit continuation.
Browser RSS counts shared pages in each process that maps them.
Package lifecycle timings cover activation through observed rendering in
one sample per mode. [Raw measurements and package digests](UI-COMPARISON-PACKAGE.json)

Chromium checked install, stale audit and unavailable restore at
320, 360, 768 and 1280 CSS px in both themes. At 320 px it also checked text
resized to 200%. The original stylesheet overflowed on stale audit. Allowing
long words to wrap resolved it and all three modes passed the rerun.
Chromium accessibility-tree roles, keyboard restart and focus checks passed.
All modes also passed 200% Chromium browser zoom in a 720-pixel window,
with the viewport width and device pixel ratio confirming reflow at the
actual browser zoom level.

## Sampled peak memory

Five new Chromium and ChromeDriver 156.0.8078.79 sessions per mode ran the
same install-to-audit workflow. The runner recorded resident memory from
before browser launch through the observed next audit page. It polled Linux
`/proc` every 20 ms plus one endpoint sample. The fixture host was already
listening when memory collection started. Chromium RSS sums the processes
under ChromeDriver and excludes the driver itself. Shared pages can be
counted in more than one process, and short peaks can fall between samples.
The measured interval excludes the later accessibility and package checks.

| Measure | Server | Client | Hybrid |
| --- | ---: | ---: | ---: |
| Maximum sampled fixture RSS | 26.31 MiB | 26.20 MiB | 26.27 MiB |
| Maximum sampled Chromium tree RSS | 932.63 MiB | 931.27 MiB | 937.51 MiB |
| Browser startup and initial render median / p95 | 1074.03 / 1192.07 ms | 898.37 / 1067.08 ms | 1082.18 / 1236.66 ms |
| Next audit page median / p95 | 108.86 / 126.55 ms | 93.75 / 112.49 ms | 52.49 / 62.81 ms |

Other workspace checks ran on the same sandbox during the comparison. Hybrid
again led audit navigation. Client led median browser startup in this run,
while hybrid led that measure in both earlier runs. [Raw samples, runner digest and installed package inventory](UI-COMPARISON-PEAK-RSS.json)

The Chromium checks cover roles, keyboard focus, zoom and prototype package
replacement. Axe, supported screen-reader runs and the production package
profile remained open at that checkpoint.

## Live status updates

All three prototypes render one status region. The client shell provides the
region before the asynchronous projection arrives. Hybrid audit navigation
retains that same element across the in-page transition and updates its text
after replacing the details. This keeps the live region available while the
status changes, including when a stale snapshot is restarted.

The Chromium harness checks the projected text and the polite, atomic live
region in the accessibility tree across all three workflows, four viewport
widths and both themes. It also checks status element identity through the
hybrid keyboard restart. Verify actual announcements in the supported
screen-reader runs.

## Keyboard navigation to main content

The three prototypes share a skip link before the top navigation. Its focus
indicator appears on the first Tab. Enter moves focus to the main landmark
using a native fragment link, and the next Tab reaches the current
workflow's first control. The hybrid prototype preserves the live region
and page during fragment-only navigation and reloads on Back when the
selected audit state changes.

A single-sample run of the Chromium harness verified the keyboard sequence
in all three prototypes, including the hybrid audit Back path. Supported
screen-reader announcement checks remain pending.

## Hybrid audit navigation recovery

Hybrid audit paging now allows one pending update. The details region
exposes its busy state while the original live status remains available.
Back aborts the request and a late response cannot replace the current
view. Completed updates record one history entry and move focus to the
heading. The Chromium harness verified repeated activation and Back against
a deliberately held response. It also repeated the shared accessibility,
redaction, zoom and installed package lifecycle checks.

| Three fresh samples per mode | Server | Client | Hybrid |
| --- | ---: | ---: | ---: |
| Audit navigation median / p95 | 51.08 / 53.08 ms | 67.30 / 67.51 ms | 20.70 / 44.72 ms |
| Browser startup and initial render median / p95 | 583.28 / 653.97 ms | 580.10 / 610.76 ms | 633.94 / 795.18 ms |
| Fixture ZIP bytes | 13,966 | 14,419 | 14,617 |

These results used Chromium and ChromeDriver 156.0.8078.79 during concurrent
sandbox development. The p95 is the maximum of three samples. The browser
check examines semantics and focus, with actual announcements still due on
the supported screen-reader matrix. [Raw navigation recovery evidence](UI-COMPARISON-NAVIGATION-RECOVERY.json)

## Selected navigation regression

The selected enhancement applies only to same-origin links on the current
page. It preserves native browser link options and uses full navigation when
a partial response is unsuitable. Chromium verified that an authentication
failure cannot replace the status region or add a partial history entry.

Three fresh samples per mode measured median audit navigation at 47.84 ms
server, 50.19 ms client and 31.79 ms hybrid. Each hybrid sample verified
that the original document stayed active. Hybrid fixture host peak RSS was
28.61 MiB. The Chromium process tree reached 934.91 MiB of summed RSS,
which can count shared pages more than once. The hybrid fixture ZIP was
14,793 bytes. These are loopback fixture measurements. Axe and supported
screen-reader trials remain open.
