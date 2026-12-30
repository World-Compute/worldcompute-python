# Standalone Python SDK

Owner and primary author: worldcompute001. Package contact: team@worldcompute.org.
Commits use the GitHub account's numeric-ID noreply address, not the personal account.

## Delivery steps

1. Package foundation and asynchronous session client, with injectable HTTP/LiveKit
   transports and deterministic tests. Repository: worldcompute001/worldcompute-python.
2. External developer authentication and admission in the World Compute backend,
   plus Python login and LiveKit connection. Keep browser controls compatible.
3. Runnable local simulation quickstart, documented physical opt-in, CI and build
   artifacts. Open a separate PR for each step; do not publish to PyPI yet.

## Existing implementation to reuse

world-compute-v0/apps/cloud-mcp/controls-client.ts defines the unified command
contract. controls-api.ts signs robot, mode, participant, boot and lease-bound
admission tickets. controls_sessions.py owns execution and measured results.
Do not implement a second executor or expose the station's private HTTP port.

Current public HTTP admission requires same-origin cookies, CSRF and a signed
browser LiveKit binding. Existing OAuth is registered for the ChatGPT confidential
client, not a public Python application. A Python package alone cannot provide a
working external quickstart: backend authentication/admission must be extended.
Do not document invented API keys, copy browser cookies, distribute client secrets,
or bypass the existing per-person queue and ownership checks.

Evaluate a public OAuth authorization-code client with PKCE and loopback callback,
reusing the existing identity provider and scoped principal checks. Bind SDK-issued
LiveKit credentials to the authenticated principal, just as browser credentials
are bound to their session. Explicit scope checks for read, simulation and motion.

## SDK behavior

Async context managers connect and release sessions. Simulation is the default.
Expose target, sequence, follow, jog, reset, state, hold and stop. Renewal runs
only for an active session. Transport loss cancels input production; it never
replays movement. Stable request IDs identify uncertain outcomes. Arrival-waiting
methods inspect measured completion and report cancellation/timeout distinctly.
Cleanup attempts stop before disconnect; unconfirmed stop is reported honestly.

## Acceptance evidence

Build/install wheel into a clean environment; test denied authentication,
wrong-owner admission, expired leases, RPC failures, renewal failure, cleanup,
stream deadlines and measured completion. Run the documented command from outside
the website against simulation, confirming physical ownership remains untouched.
A physical reset requires fresh readiness and attended clearance. Mock tests and
simulation do not establish physical qualification.

## Broker cell path

The existing `WorldCompute` OAuth client now supports `cells()` and
`cell(cell_id, access=...)` against the separate broker origin. The cell context
joins the broker-assigned LiveKit room, claims control when requested, and calls
the cell's `wc.cell.v1` gateway. The SDK keeps the existing `robot()` API for
the older SO100 station. It never opens a device or executes robot motion
locally. A move returns an ID after acceptance; `wait()` returns the reported
terminal state and endpoint error, even when confirmation is false.

Implemented evidence: fake HTTP/LiveKit tests cover discovery, claimed control,
observer restrictions, move lifecycle, denial, uncertain submission, cleanup,
and the existing SDK path. A wheel builds with the cell module. Still needed:
deploy the broker and cell gateway, verify a real room and cross-process
ownership policy, then test the path on an attended robot before publishing
a new SDK version.

## Host configuration discovery

Implemented `WorldCompute.discover()` against the broker's versioned
`GET /v1/discovery` endpoint. It returns granted cells and per-host catalogs,
including configuration revisions, components, execution targets, and declared
readiness. It preserves partial host failures and distinguishes missing host
bindings from empty successful catalogs. The existing `cells()` presence API
and cell connection flow remain available.

The one-shot `examples/discover_cells.py` uses cached login and HTTPS discovery
only. It lists each target's readiness separately from host reachability and
supports a full JSON snapshot. An unknown target is never inferred to be ready.
Malformed responses and broker failures produce concise errors without raw
response contents or automatic retries.

Measured on 2026-12-25: all 80 SDK tests passed, the wheel built and was installed
in the local virtual environment, and the new example listed `yam-lab` →
`gpu-pc` → `yam-simulation` through the production broker using the saved login.
The target reported `unknown/runtime_not_checked`. No runtime or LiveKit session
was started. This SDK change has not been published to PyPI.

## DISC-1 measured discovery

Implemented `wc.discover(version=2)` against `GET /v2/discovery`, while
no-argument `discover()` and explicit `version=1` retain the v1 inventory route.
There is no silent fallback. The `discover_cells.py` example defaults to v2 and
accepts `--version 1` for the old inventory output.

The SDK validates the complete readiness shape, reason/state and check
precedence, configuration revision binding, runtime UUID, timestamps, freshness
and fixed ten-second lifetime. The response is copied before conservatively
increasing age by request duration and UTC observation age. Evidence at or beyond
its lifetime becomes `unavailable/observation_stale`; stale checks become `null`
and the last observation/runtime identities are retained. Missing/unchecked
evidence stays unknown; a freshly observed failure stays unavailable. A timestamp
more than one second in the future and malformed evidence are rejected through
a stable diagnostic that omits response contents.

The example displays runtime identity, configuration revision, time/age,
individual checks and `admission: not_reserved`. Neither discovery version joins
LiveKit, claims control, activates a runtime or changes existing admission rules.
The checks describe a snapshot, not a reservation or a runtime-bound command
permission. Requesting a new catalog is necessary to refresh old evidence.

All **164 SDK tests passed in 0.87 seconds**, including 64 new DISC-1 cases.
The existing localhost OAuth callback test required loopback socket permission;
it still used only test credentials and local HTTP doubles. CLI help, syntax and
whitespace checks pass. No live broker, robot or simulation runtime was used.

### Live production acceptance, 2026-12-28

Using the saved login, the source SDK queried the production broker's v2 endpoint
and discovered `yam-sim` → `gpu-pc` → `yam-simulation` → `simulation`. The
end-to-end checks observed:

| Condition | Reported readiness |
| --- | --- |
| Healthy simulator and free remote control slot | `ready/ready`; all checks true |
| Remote control slot claimed, without motion | `unavailable/control_busy`; `control_available: false` |
| Control released | `ready/ready` |
| Gateway stopped | `unavailable/gateway_disconnected` |
| Last observation reached 10.443 seconds | `unavailable/observation_stale`; fresh false and all checks null |
| Observation file missing | `unknown/observation_missing`; no runtime/time/age |
| Gateway restarted | `ready/ready` |
| Simulation worker lost | `unavailable/runtime_unavailable` |
| Full simulated-cell restart | `ready/ready` on a new runtime |

The runtime changed from `fe8af12801184e46b51c7b06116fe371` to
`cc6c7539a2884266b2cc60ea4726c761`. Catalog and configuration revisions stayed
unchanged through every transition. The final ready observation had all four
checks true and a conservatively computed age of 1.779 seconds. The legacy
`yam-lab` target remained unobserved, and v1 retained static unknown readiness.

Both broker discovery versions returned HTTP 401 for missing or invalid OAuth
bearer credentials; the host v2 route also rejected unauthorized access. The
saved login was reused. Discovery used HTTPS only; the separate busy-state probe
temporarily claimed and released the existing control slot without sending any
motion commands. Admission remains `not_reserved`; configuration/runtime-bound
permissions and automatic activation are still separate work.

## CELL-1 simulation acceptance example

Implemented `examples/simulation_roundtrip.py` over the existing broker cell
session API. It targets the dedicated `yam-sim` cell/device by default, reports
catalog readiness without deriving availability, and preflights an observe-only
session for `backend="simulation"`, active identity, runtime UUID and complete
fresh feedback. Control is claimed only after that preflight. Runtime identity
and freshness are rechecked before every mode, move and save request.

The default path moves to A, sets opening to 0.65, saves measured joints/opening,
moves to B, sets opening to 0.25 and returns to the measured saved pose. It
requires confirmed terminal results and checks actual telemetry within one degree
and 0.02 normalized opening. A unique default pose name prevents accidental
overwrites. `--return NAME --previous-runtime UUID` supports the separate GPU-cell
restart acceptance: it requires a new worker UUID before restoring the persisted
pose. The SDK context retains its existing cancellation and release behavior;
the example does not replay requests after transport loss.

The subsequent hold follow-up requests the existing `cell.hold()` only after a
successful measured return. It confirms position-control feedback and saved-pose
tolerances, releases ownership and disconnects, then verifies the hold through a
new observe-only exact-runtime session. YAM reports native hold as `follow` with
`gravity=false`. This changes the simulation example's successful completion
workflow; the general SDK release behavior and physical controls are unchanged.

The original CELL-1 version admitted an enrolled cell ID using the v1 API and
kept discovery informational. Its acceptance below is evidence for that version.
The source example now uses the BROKER-1 exact selection and connection described
below, preserving its additional backend, device, runtime and feedback checks.

Automated coverage uses the real SDK with isolated HTTP/LiveKit doubles. It
checks physical/wrong/inactive/stale endpoints before control claims, runtime
changes, measured pose persistence, duplicate names, unconfirmed completion and
lost-submission cancellation without replay. Separate live GPU results are
recorded below; those exercise the deployed cell through the production broker.

Automated result: all **100 SDK tests passed in 0.69 s** against this checkout
(`PYTHONPATH=src`), including the 20 new round-trip cases. CLI help and whitespace
checks passed. The existing localhost
OAuth callback test required loopback socket permission; it still used test
credentials and local doubles. No live broker session, physics or physical
hardware was exercised by those tests.


### Live GPU acceptance, 2026-12-26

The Mac operator completed the source example through the live broker and LiveKit
against the dedicated `yam-sim` cell. Its observe-only simulation/runtime
preflight passed, followed by five successful confirmed moves, including gripper
openings 0.65 and 0.25. It saved measured state as `broker-cell1-20261226-01`, moved
elsewhere and returned to that pose.

After `gpu-sim.py restart`, `--return broker-cell1-20261226-01 --previous-runtime
59257806eb0c4a7c821afe22574c848a` reconnected to new runtime
`144f81c42c2744e1afab2c15606d7299`, loaded the retained pose and confirmed return.

| Fresh telemetry after return | Largest joint error (rad) | Normalized opening error |
| --- | --- | --- |
| Original session | 0.003922 | 0.002243 |
| After GPU-cell restart | 0.001409 | 0.000747 |

Both met the example's one-degree joint and 0.02 normalized-opening bounds.
Remote cancellation reached `canceled` with fresh feedback and the same runtime;
joint 1 changed by 0.003863 rad during that check. Each session restored cached
sign-in without another authentication prompt, released control and disconnected.
Final verification found the new runtime fresh, active and fault-free.

This was single-GPU simulation qualification. Catalog discovery reported no host
binding; it did not claim measured host readiness. Generic configuration/runtime
admission, published source pins and clean-host installation remain deferred.
Physical services remained untouched. One nonblocking H.264 decoder warning was
emitted; no camera rendering or video streaming was exercised.

## BROKER-1 exact simulation connection

Implemented public frozen `RuntimeSelection` and `wc.connect(selection,
access="observe")`. The six fields are host, cell, configuration, configuration
revision, target and runtime. `RuntimeSelection.from_discovery(...)` requires
explicit IDs and unique matches in a v2 snapshot. It re-ages readiness, rejects
physical/mixed targets and missing/stale/unhealthy evidence, and permits a busy
control slot for observation. Selection does not reserve or activate anything.

Connection sends exactly that selection to `POST /v2/cells/{cell_id}/access`.
Before opening LiveKit the SDK checks the complete v2 grant shape, selected
identity, simulation backend, access, expiry, and runtime-specific room/station.
It sends `session.open` using `wc.cell.v2`, checks the returned simulation backend
and selection, and only then claims control or yields the session. The signed
permission is opaque to the SDK; broker, gateway, and worker enforcement are
defined by the shared
[runtime admission contract](../../world-compute-cell/docs/runtime-admission-contract.md).
All subsequent operations retain the existing API and use v2 RPC. Context exit
keeps tracked-move cancellation, ownership release, and disconnection behavior.
There is no implicit rediscovery, runtime replacement, admission retry, command
replay, or v1 fallback. `wc.cell(...)` and the legacy robot route remain unchanged.

Added `examples/connect_simulation.py`, which explicitly selects
`gpu-pc` / `yam-sim` / `yam-simulation` / `simulation`, prints the selected
revision/runtime, and reads state and saved poses. It observes by default;
`--control` claims/releases ownership while still sending no motion. Migrated
`examples/simulation_roundtrip.py` to the same selection for both its observer
preflight and control connection. Both examples use default cached `login()`
with `simulator:control`, without the historical physical-scope flag.

All **243 SDK tests passed in 0.79 seconds**, including the migrated motion
example's isolated tests and 79 additional selection/connection/example cases.
Coverage includes substituted selection fields, grant/room/station/backend/access
mismatches, stale/expired permissions, incorrect gateway handshakes, selection
expiry, uncertain move cancellation without replay, cleanup after runtime
replacement, and existing v1 compatibility. The pre-existing local OAuth callback
test required permission to bind a temporary loopback port; all network and
LiveKit services in these tests are local doubles using test credentials.
Both example help commands and whitespace checks pass. The wheel builds, and
its contents include the selection type and runtime-bound connection API.

### Live production acceptance

BROKER-1 passed through the production broker and the GPU's configured `yam-sim`
gateway. The SDK connected to the exact discovered revision and runtime, with
these measured results:

| Check | Result |
| --- | --- |
| Exact observation | Advancing telemetry and saved-pose reads passed |
| Two observers | Both observed the same runtime concurrently |
| Controller plus observer | Control owner and observer coexisted; a second controller was rejected as busy |
| Control release | Discovery returned to ready |
| Substituted selection | Incorrect configuration, runtime, target and host were rejected |
| Simulation restart | An already connected old session could not reach the replacement runtime |
| Reusing old selection | Admission rejected it with `runtime_changed`; no automatic fallback |
| Explicit rediscovery | New runtime `a3364bc1ccb749dca7b2e8a82fecd8ca` connected successfully |
| Pose persistence | Two saved poses remained available after restart |
| Compatibility and authentication | V1 discovery remained available; missing/wrong credentials returned HTTP 401 |

No motion was requested during these admission checks. Full cross-component
evidence is in the
[BROKER-1 production acceptance record](../../world-compute-cell/docs/broker1-acceptance.md).
The separate motion follow-up below qualifies the migrated example through the
new exact configuration/runtime connection.

### Live exact-runtime motion follow-up, 2026-12-28

The Mac ran `examples/simulation_roundtrip.py` through the production broker and
the GPU simulation using its saved sign-in. Both observer preflight and control
connection retained the exact selection:

- Host/cell/configuration/target: `gpu-pc` / `yam-sim` / `yam-simulation` / `simulation`.
- Configuration revision: `sha256:a38d27e2cb6763c1d311934e59c00279fc9319fdf687a90cba030db069f7d957`.
- Runtime: `a3364bc1ccb749dca7b2e8a82fecd8ca`.

All five moves returned `succeeded` with `confirmed: true`: arm target A, gripper
opening 0.65, arm target B, opening 0.25, and return to the saved pose. The new pose
`broker1-roundtrip-20261228-01` captured measured joints and gripper opening.
Fresh telemetry confirmed movement away before the final return, and the saved
measurement stayed unchanged.

| Return measurement | Largest joint error | Normalized gripper opening error |
| --- | --- | --- |
| Original round-trip session | 0.003436 rad (0.197°) | 0.002246 |
| Separate `--return` session, same runtime | 0.000719 rad (0.0412°) | 0.000187 |

Both met the one-degree joint and 0.02 normalized-opening bounds. The separate
operator session reloaded the saved pose through the exact configuration/runtime
connection and confirmed return without changing the saved measurement. Both
sessions reused saved sign-in, released control and disconnected. This follow-up
did not restart the worker or exercise physical hardware. See the
[motion acceptance record](../../world-compute-cell/docs/broker1-motion-acceptance.md)
for the cross-component evidence. Earlier CELL-1 restart and cancellation results
remain historical qualifications of that earlier path.

## CAM-1 camera reception and minimal CAM-2 transport

Added `CellSession.camera(camera_id)` for exact v2 sessions. It reads the signed,
worker-fenced `camera.info` descriptor, pins camera/world/model revisions and the
actual track SID, and subscribes only to that publication from the admitted
runtime station. V2 room connections use `auto_subscribe=False`; legacy control
connections retain their prior behavior.

`CameraFrame` contains decoded top-left RGB24 bytes and metadata from the same
encoded video frame. LiveKit's native `frame_id` and `user_timestamp` are matched
to full JSON sidecars on `wc.camera.frame.v1`, including exact selection and SID.
The matcher retains at most four unmatched decoded frames, 32 sidecars and one
latest delivered frame. Unmatched records expire after two seconds; obsolete
IDs, substitutions and malformed records are dropped. Capture and simulation
clocks remain distinct; reception order is not used to establish correspondence.

The stream closes on selected station/track loss, session closure or permission
expiry, without automatic runtime selection or reconnect. Native stream cleanup
still runs if unsubscribe fails after a disconnected publication is disposed.
Camera access is observe-only and does not acquire the remote control slot.

`examples/watch_simulation.py` serves received frames through a bounded local
HTTP viewer on `127.0.0.1` with no credentials, CORS or control operations. It
rejects foreign Host/Origin/cross-site requests and clears stale images. Image
requests include the exact displayed frame ID; if it has been replaced, the
server returns 409 and the browser retries before updating its caption. Optional
`--frames`, `--save-frame` and `--metadata` produce bounded acceptance samples.
PNG encoding uses the standard library; no viewer image dependency is added.

The complete SDK suite passes 277 tests, including 34 new camera/viewer cases.
Tests exercise unordered frame matching, identity/timestamp substitution, bounded
buffers and drops, runtime/track/session/expiry closure, resource cleanup,
read-only example behavior and the real loopback HTTP boundary. The SDK wheel
builds with the camera module and the LiveKit 1.4 minimum dependency.

### Live camera acceptance, 2026-12-29 UTC

The saved-login Mac operator received the GPU-rendered `overview` camera through
the production broker and LiveKit, using the exact discovered `yam-sim`
configuration/runtime. A bounded 30-frame sample saved a decoded image and its
matched metadata. A separate observe-only acceptance run measured:

| Check | Result |
| --- | --- |
| Matched video | 60 advancing 640×480 RGB24 frames in 4.02 seconds; native frame IDs and capture timestamps matched their sidecars |
| Render device | `D3D12 (NVIDIA GeForce RTX 3060)`; camera configured at 15 fps |
| Concurrent telemetry | 19 fresh status reads; maximum reported feedback age 0.188 seconds |
| Slow consumer | After a 1.5-second pause, 21 older delivered frames were discarded and the next read returned the latest frame; internal buffers remained bounded |
| Pose persistence | All three saved poses remained unchanged, including `broker1-roundtrip-20261228-01` |
| Readiness | Physics, controls, gateway and control availability remained ready |

A separate externally controlled simulation upgrade ended the original camera
with `Selected camera publication ended; reconnect explicitly`. The old observer
closed without following the replacement runtime. Fresh discovery and an explicit
connection then received ten matched, advancing frames from the new runtime
`2e521f8cac054937a0532aad2b2d298c` and a new track SID; all three saved poses
survived. These observer scripts requested no motion or control claim.

The live runs qualify bounded frame delivery, metadata correspondence and runtime
replacement on this GPU. Browser visual acceptance is recorded separately by the
deployment run; long-running soak and load qualification remain future work. See
the [cross-component camera acceptance record](../../world-compute-cell/docs/cam1-acceptance.md).

## Simple completion-oriented API demo — 2026-12-29

`examples/simple_simulation.py` puts the editable program in `commands(robot)`:
move joints, move gripper, save measured pose, move away, and return. It logs in
once, discovers the exact `gpu-pc/yam-sim/yam-simulation/simulation` runtime via
`https://api.worldcompute.org`, and uses one control connection for the sequence.

Added `CellSession.move_joints`, `move_gripper`, and `move_to_pose`. Each waits
for the original request to report successful, confirmed arrival and raises on
failure or uncertainty. Joint commands use native `hold_on_success=True`.
Saved-pose return reads and validates the full saved target before moving, then
restores arm and optional gripper sequentially while retaining the native arm
target. The existing request-ID methods and their defaults remain available.
Submission cancellation now retains the original request ID for context cleanup.

Validation: 118 focused command/session/demo tests passed. The full SDK run
passed 322 tests; two loopback tests could not bind sockets in the sandbox and
both passed when rerun with local socket access, for 324 passing cases overall.
The new tests include invalid input, malformed saved targets, unconfirmed moves,
unknown submissions, task cancellation, and a whole demo over one connection.

The actual script completed on GPU simulation runtime
`29147189313348efbefc2009cea0dc24`, saving
`demo-7e8fa94b18be4856aec44b5d25c4629f`. After it released control and disconnected,
an independent observer verified three fresh held samples over at least one
second: maximum joint error `0.0027°`, gripper error `0.0000%` (rounded), and
maximum feedback age `0.193 s`. The simulator remained in active `follow` mode,
gravity disabled, with no reported control fault. Existing saved poses remained
present. No GPU deployment or restart was needed; no physical hardware was used.
The native LiveKit client emitted an H.264 decoder diagnostic during connection;
camera decoding was not exercised by this control-only demo.

## Commands-only script runner — 0.1.0a3

`worldcompute run FILE.py --cell yam-sim` supplies a synchronous `robot` to a
normal local Python file. The CLI restores login, selects the exact discovered
simulation, opens one control context, and keeps its network event loop running
while script commands execute in order on a worker thread. Scripts can import
sibling modules and receive arguments after `--`; the invocation directory stays
unchanged. Compilation and file checks happen before login or control admission.

Shutdown revokes the script's robot facade, cancels and drains pending SDK calls,
and then closes the existing cell context. A script that catches an interruption
or continues sleeping cannot submit later robot commands. The worker is a daemon
so arbitrary sleeping user code does not keep the CLI process alive. This runs
trusted local Python, not sandboxed uploaded code.

The release adds `worldcompute login`, `worldcompute cells`, offline help/version,
an `examples/hello_robot.py` containing only robot commands, and the new README
getting-started guide. Existing async API behavior remains available. CLI defaults
use `https://api.worldcompute.org`; the older async client default is preserved.

Validation: 340 SDK cases passed (338 in the full sandbox run, plus two loopback
tests rerun with socket access). Independent review found no lifecycle blockers.
Wheel and source distributions passed strict Twine checks; installation and CLI
help/version passed outside the source checkout on Python 3.11. A live CLI run
used the current exact GPU simulation; a separate SIGINT qualification returned
exit 130 during a move, performed cleanup, and did not execute the script's next
gripper command. The first fresh-interpreter live probe encountered a macOS
credential-access limitation; that probe is not counted as live qualification.

The installed wheel subsequently ran `examples/hello_robot.py` successfully from
outside the source tree on the existing authorized Python 3.14 interpreter. The
script connected to `yam-sim`, completed its command sequence, and released
control. The editable development environment now also exposes `worldcompute`.

GitHub release `v0.1.0a3` points to merged commit
`596dbd69dcc6aa936728275cdd2a6e5ffbc23f26`. Push, PR, and release-build CI passed.
Release workflow `52614614084` built and installed both console entry points,
but its first PyPI upload failed with `invalid-publisher` after the repository
moved to `World-Compute`. The existing PyPI project now has a trusted publisher
for `World-Compute/worldcompute-python`, workflow `publish.yml`, environment
`pypi`. [Attempt 2](https://github.com/World-Compute/worldcompute-python/actions/runs/52614614084/attempts/2)
successfully published `0.1.0a3` using the original validated distribution
artifact on 2026-12-30 UTC. The README now installs the published PyPI version.

A fresh Python 3.11.14 virtual environment on macOS arm64, outside the source
checkout, installed `worldcompute==0.1.0a3` from public PyPI with an isolated pip
configuration and no cache. Dependency checks, version/help, both console entry
points, and isolated `WorldCompute`/`RobotSession` imports passed. The downloaded
wheel hash matched PyPI metadata. Both the wheel and source archive have trusted-publishing
provenance for `World-Compute/worldcompute-python`, `publish.yml`, environment
`pypi`, tag `v0.1.0a3`, and the original release commit above. This distribution
verification performed no live sign-in, simulation, or physical robot operations.
