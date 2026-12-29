> Historical development notes and qualification results through the first
> simple API demo. For current installation and scripting, use the
> [getting-started guide](../README.md). Publication-status statements below
> describe the development stages in which they were written.

# SDK development history and advanced examples

Control a registered World Compute robot from a Python program on your computer.
Use the same API for its simulated twin and physical arm. Source and primary
maintainer: [World Compute](https://github.com/worldcompute001), team@worldcompute.org.

**Published alpha:** [worldcompute 0.1.0a2](https://pypi.org/project/worldcompute/0.1.0a2/) uses device login and the older SO100 station route. Its default quickstart cannot connect to the YAM cell. The cell-first quickstart below is on this review branch and has not yet been published to PyPI. The SO100 simulation and attended reset were validated with the published route; the YAM operator quickstart has returned fresh joint, gripper, and control feedback through the broker. The original CELL-1 route completed simulated move/save/return, cancellation and saved-pose return after a GPU-cell restart through the live broker. Qualification of the new BROKER-1 runtime-bound route is tracked separately below. Physical YAM motion is not qualified by these tests.

## Install and run

After the cell branch is released, install the new version and run the cell-first quickstart:

```bash
python -m pip install worldcompute==0.1.0a3
worldcompute-quickstart
```

For this review branch, install it in a virtual environment with `python -m pip install -e .` and run `worldcompute-quickstart`. On the first run it signs in to the World Compute website. Later runs reuse the saved login and refresh it silently while the grant remains valid. The command selects the first online cell granted to your account, then prints a compact status summary and saved poses. It does not submit a move unless `--goto` is supplied. Use `--cell yam-lab` to select a specific enrolled cell. Add `--verbose` to see the full status JSON and LiveKit warnings when troubleshooting; connection errors and robot faults remain visible by default. The canonical broker origin is `https://api.worldcompute.org`; use `--broker-url` or `WC_BROKER_URL` to select it. The existing SDK default `https://world-compute-orchestrator.vercel.app` remains supported.

If the cell is connected but its ROS feedback is stale, quickstart stops before querying poses or requesting a move. Check the YAM driver and CAN connection, then verify ROS messages reach the broker gateway container before reconnecting.

The connected quickstart requires Python 3.11+, an online station, and outbound
HTTPS/WebRTC connectivity. Catalog discovery below needs only HTTPS.
Anyone can create a World Compute account and sign in. The default OAuth device
login prints a short code and opens the World Compute verification page. Sign in
and confirm the code in a browser on this computer or another device, including
a phone. The Python process polls the website over outbound HTTPS; it does not
open a local port. The code expires after ten minutes. The SDK saves the refresh
grant in your operating system's credential store and keeps the access token in
memory. The grant lasts up to seven days; expiry or revocation requires another
sign-in. There is no plaintext credential-file fallback, so a machine without
an available credential store will ask you to sign in on each run. There is no
API key to create or copy. If needed, the previous
desktop callback remains available with `await wc.login(method="loopback")` or
`worldcompute-quickstart --login-method loopback`; that method needs port 8765 free.

Use `worldcompute-quickstart --reauth` to sign in again, including when
`WC_ACCESS_TOKEN` is set. Use `worldcompute-quickstart --logout` to remove the
saved login without connecting to a cell. If you set `WC_ACCESS_TOKEN`, remove
it from your environment separately to stop using that explicit token.

```bash
git clone https://github.com/worldcompute001/worldcompute-python.git
cd worldcompute-python
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python examples/quickstart.py
```

To watch the YAM cell without claiming control:

```bash
python examples/watch_cell.py --cell yam-lab --count 10 --interval 1
```

This read-only example lists saved pose names and polls live joint, gripper,
and control state once per second. It checks feedback freshness and does not
claim control or send a move. An empty saved-pose list means no poses have been
saved on the cell yet. Add `--pose NAME` to inspect one saved pose without
moving the arm.
The example also accepts `--verbose` for full status JSON and LiveKit warnings.
Add `--reauth` to sign in again before watching the cell.

To list cells, their declared configurations, and execution-target readiness
without starting a session:

```bash
PYTHONPATH=src .venv/bin/python examples/discover_cells.py
PYTHONPATH=src .venv/bin/python examples/discover_cells.py --json
PYTHONPATH=src .venv/bin/python examples/discover_cells.py --version 1  # legacy static inventory
```

Run these commands from the SDK repository. They select this source checkout
even if the virtual environment has an older SDK installed, and reuse the same
saved login. The example makes one broker discovery request over HTTPS and does not join
LiveKit or activate a robot or simulator. It also accepts `--broker-url`,
`--no-browser`, and `--reauth`. By default it requests version 2 and lists each
host's catalog status separately from measured target readiness, observation
time/age, runtime ID, configuration revision and individual checks. `--json`
returns the complete versioned snapshot. There is no automatic fallback to v1.

Version 2 can report `ready`, `unavailable`, or `unknown`. A ready target has a
fresh runtime observation with advancing physics, healthy controls feedback,
a connected gateway and available remote control. Readiness is an observation,
not a reservation: the response always says `admission: not_reserved`, and
another caller can claim control after the observation. Discovery never claims
control or changes the existing admission rules. A failed host is shown as
`unavailable` with its reason while other hosts remain visible; a healthy host
with an empty catalog is shown as having no advertised configurations.

Evidence expires at ten seconds. The SDK conservatively increases the received
age using request duration and UTC observation time; expired evidence becomes
`unavailable/observation_stale`, with all checks cleared to `null`. A missing or
unchecked observation remains unknown. `fresh: true` can also describe a newly
observed failure or busy runtime. Request a new snapshot to refresh an old result.
The default Python method `wc.discover()` still uses static v1 inventory; use
`wc.discover(version=2)` for this measured contract.

Production DISC-1 acceptance passed on 2026-12-28: the SDK discovered `yam-sim`
on `gpu-pc` and observed ready, busy, disconnected, stale, missing and failed
runtime states, followed by ready recovery with a new runtime UUID after restart.
Catalog/configuration revisions stayed stable, v1 remained compatible, and the
saved login was reused. No motion was sent. See the
[measured discovery results](implementation-plan.md#disc-1-measured-discovery).

Verified on 2026-12-25 with the locally built SDK: the example reused the saved
login and listed `yam-lab` → `gpu-pc` → `yam-simulation` through the production
broker, with readiness `unknown (runtime_not_checked)`. No runtime was started.

## Simple Python control demo

Run the editable [simple simulation example](../examples/simple_simulation.py) from
this source checkout:

```bash
cd ~/world-compute/worldcompute-python
PYTHONPATH=src .venv/bin/python examples/simple_simulation.py
```

It connects to the running `yam-sim` on the GPU PC through
`https://api.worldcompute.org`, reuses your saved login, and keeps **one control
connection** for the entire program. Edit `commands()` to write your sequence:

```python
await robot.move_joints([0, 34.31, 45, -22.79, 11.43, 6], degrees=True)
await robot.move_gripper(0.8)  # 80% open
await robot.save_pose("my-pose")
await robot.move_joints([20, 34.31, 45, -22.79, 11.43, 6], degrees=True)
await robot.move_to_pose("my-pose")
```

Each `move_*` command waits for confirmed completion; failure stops the script.
Joint moves keep the requested endpoint held in the native controller. Returning
to a saved pose reads its measured coordinates, moves the joints while holding,
then restores its gripper opening when present. It uses the same connection and
does not capture a new hold pose between commands. The demo creates a new named
pose each run and leaves the simulator holding it after releasing control.

Joint angles are radians unless `degrees=True`; gripper opening is `0` to `1`.
Joint/pose moves default to two seconds and gripper moves to one second; pass
`duration_s=3` to change a move's duration. `timeout=30` is the default completion
wait limit per move, separate from movement duration. A saved-pose return performs
arm and gripper motion sequentially. Use names of at most 40 characters; existing
names are rejected instead of overwritten.

These convenience methods are additive. Existing `joints()`, `gripper()` and
`goto()` still return request IDs immediately for callers that want explicit
`wait()`/`cancel()` control. The demo pins an exact discovered simulation runtime;
it does not start a runtime or select physical hardware. These additions require
this source checkout and the updated cell gateway; they are not yet in the
published PyPI alpha.

## Connect to a discovered simulation (BROKER-1 source example)

To read state and saved poses from the exact running GPU simulation:

```bash
cd ~/world-compute/worldcompute-python
PYTHONPATH=src .venv/bin/python examples/connect_simulation.py
```

The example explicitly selects `gpu-pc` / `yam-sim` / `yam-simulation` /
`simulation` from v2 discovery. It prints the configuration revision and runtime
UUID, obtains a permission bound to that selection, and checks the gateway's
handshake before reading state. Default login includes `simulator:control`; it
reuses the saved login. The default session observes only. Add `--control` to
claim and release the remote control slot while reading the same state; this
example never requests motion. `--host`, `--cell`, `--configuration`, and
`--target` select another explicit simulation deployment.

To check control ownership without moving the simulator:

```bash
PYTHONPATH=src .venv/bin/python examples/connect_simulation.py --control
```

In your own program:

```python
from worldcompute import RuntimeSelection, WorldCompute

async def inspect_simulation():
    async with WorldCompute() as wc:
        await wc.login()
        selection = RuntimeSelection.from_discovery(
            await wc.discover(version=2),
            host_id="gpu-pc", cell_id="yam-sim",
            configuration_id="yam-simulation", target_id="simulation",
        )
        async with wc.connect(selection) as cell:
            print(await cell.status())
            print(await cell.poses())
```

`RuntimeSelection` is an immutable six-field value containing those four IDs,
the configuration revision, and runtime UUID. Its discovery helper requires an
unambiguous simulated target with fresh physics, controls, and gateway evidence.
An occupied control slot still permits observation. The broker checks current
evidence again; discovery does not reserve the target. `wc.connect(...,
access="control")` claims control only after the gateway confirms the same
selection. Context exit cancels tracked moves, releases ownership, and
disconnects the operator.

Changed configurations or replaced runtimes require a new discovery and explicit
connection. Once the restarted simulation reports fresh evidence, rerun
`connect_simulation.py`: each invocation discovers again and prints the new
runtime UUID before connecting. In your program, call `wc.discover(version=2)`
again and create a new `RuntimeSelection`; the old selection and permission
remain tied to the old runtime. There is no automatic reselection, admission retry, command replay,
or fallback to the old `wc.cell(...)` route. That legacy method remains available
for v1 gateways; runtime-bound simulation gateways use `wc.connect(...)`.
Live BROKER-1 acceptance passed: advancing telemetry, concurrent observers,
exclusive control, rejection of substituted selections, and reconnection to a
new runtime after explicit rediscovery. Old selections and connected sessions
could not reach the replacement runtime. Two saved poses survived the restart.
These checks sent no motion. See the
[production acceptance record](../../world-compute-cell/docs/broker1-acceptance.md)
and [SDK implementation details](implementation-plan.md#broker-1-exact-simulation-connection).

## Watch the GPU simulation camera (CAM-1 source example)

With the GPU camera component running, open the viewer from this checkout:

```bash
cd ~/world-compute/worldcompute-python
PYTHONPATH=src .venv/bin/python examples/watch_simulation.py
```

The example restores the saved login, discovers the exact current `yam-sim`
configuration/runtime and observes camera `overview`. MuJoCo rendering runs on
the GPU PC. The Mac receives the LiveKit video, matches its frame metadata, and
opens a loopback-only browser page. No credentials are placed in the page; it
requests no control claim or motion. Press Ctrl-C in the terminal to close it.
The page clears an image when fresh matched frames stop arriving.

To receive a bounded sample without opening a browser:

```bash
PYTHONPATH=src .venv/bin/python examples/watch_simulation.py \
  --no-viewer --frames 30 --save-frame /tmp/yam-sim.png \
  --metadata /tmp/yam-sim-frame.json
```

The saved JSON identifies the exact selection, camera/track, simulation step/time,
capture clocks, resolved camera pose and projection for the saved decoded frame.
Frame IDs and capture timestamps are carried in native LiveKit frame metadata;
the complete sidecar is joined by those values and track SID, never arrival order.
An unmatched or substituted frame is discarded. Slow viewers retain bounded
latest-frame buffers; viewing does not slow or advance the physics loop.

For custom code inside an existing exact `wc.connect(selection)` session:

```python
async with cell.camera("overview") as camera:
    frame = await camera.next_frame(timeout=5)
    # frame.data: tightly packed top-left RGB24; frame.metadata: same-frame facts
```

Camera subscription is limited to the admitted station and the SID returned by
its signed `camera.info` request. V2 connections no longer automatically subscribe
to unrelated tracks. Runtime/track replacement, disconnection or permission expiry
ends the old camera stream; rediscover and reconnect explicitly. This source
feature uses LiveKit Python 1.4 or newer.

Live GPU acceptance passed on 2026-12-29: a 30-frame sample and a separate
60-frame run received matched 640×480 video from the RTX 3060 through LiveKit.
Telemetry stayed fresh, slow consumption discarded older frames, and saved poses
remained intact. A simulation restart ended the old camera stream; explicit
rediscovery connected the replacement runtime and received ten new matched frames.
These checks requested no motion. See the
[camera acceptance record](../../world-compute-cell/docs/cam1-acceptance.md).

## GPU simulation round trip (BROKER-1 source example)

Once the dedicated `yam-sim` cell is running on the GPU and granted to your
account, run this checkout's operator example from your Mac:

```bash
PYTHONPATH=src .venv/bin/python examples/simulation_roundtrip.py
```

It uses explicit v2 discovery and the runtime-bound LiveKit cell API to move the simulated arm,
set gripper opening, save measured joints/opening, move elsewhere and return to
the saved pose. Every move requires a successful, confirmed terminal result and
the return is checked against fresh telemetry. The default pose name is unique;
use `--name demo-pick` to choose a new name. Existing names are never overwritten.
The pose is stored by the GPU cell, not on the operator Mac. After a confirmed
return, the example calls `cell.hold()` to retain the measured arm and gripper
position. It releases control, disconnects, then verifies the held pose through
a separate observe-only session. The native controller reports this hold as
`mode="follow"`, `gravity=false`. The healthy GPU simulator maintains it until
another command, mode change or runtime shutdown; watching does not own the hold.
Failed or uncertain moves do not trigger this final hold.
The [live hold check](../../world-compute-cell/docs/cam1-hold-acceptance.md) verified
30 seconds of stable arm/gripper feedback after control release.

The example selects `gpu-pc` / `yam-sim` / `yam-simulation` / `simulation`, then
opens a bound observe-only session and requires an active
`backend="simulation"`, device ID `yam-sim`, a valid runtime ID and complete fresh
feedback before claiming control. It rechecks that identity and feedback before
each mode, move and save request. It never selects the first online cell or falls
back to the physical `yam-lab` cell. Use `--host`, `--cell`, `--configuration`,
`--target`, and `--device-id` for another explicitly enrolled simulation deployment.
The observer and control session retain the same discovered revision and runtime;
a restart between them rejects connection before a control claim or move.

To verify saved-pose persistence after restarting the GPU simulation, keep the
printed pose name and runtime UUID, restart that simulation cell, then run:

```bash
PYTHONPATH=src .venv/bin/python examples/simulation_roundtrip.py \
  --return demo-pick --previous-runtime PREVIOUS_RUNTIME_UUID
```

This refuses to move if the worker's runtime ID did not change, reloads the named
pose through the broker and verifies measured return and hold. Without `--previous-runtime`,
`--return NAME` tests a new operator session against an existing saved pose without
claiming that the GPU worker restarted.

The example uses default `login()` for the `simulator:control` scope and reuses
the saved OS-keyring grant. It also accepts `--broker-url`, `--no-browser`,
`--reauth`, `--duration` and `--verbose`. It never retries an uncertain command.

The original CELL-1 version qualified on the GPU through the live broker: five confirmed moves, measured
save/return, cancellation and return to the persisted pose after a cell restart.
Fresh post-restart errors were 0.001409 rad for the largest joint error and
0.000747 for normalized gripper opening. Cached sign-in was reused, and each
operator session released control and disconnected. See
[measured acceptance](implementation-plan.md#cell-1-simulation-acceptance-example).
The current BROKER-1 source example also passed a live motion follow-up on
2026-12-28 using the exact discovered configuration and runtime. Five confirmed
moves completed: arm target A, gripper opening 0.65, target B, opening 0.25, then
return to the measured pose `broker1-roundtrip-20261228-01`. Fresh return errors
were 0.003436 rad (0.197°) at the largest joint and 0.002246 normalized gripper
opening, within the example's bounds. A separate `--return` operator session
loaded that saved pose on the same runtime and confirmed return with errors of
0.000719 rad and 0.000187 opening. Saved sign-in was reused and both sessions
released control. No simulator restart was part of this motion follow-up. See
the [motion acceptance record](../../world-compute-cell/docs/broker1-motion-acceptance.md).
The separate [admission checks](../../world-compute-cell/docs/broker1-acceptance.md)
qualified runtime replacement without motion. This example remains unpublished;
physical motion is outside this simulation qualification.

The general `examples/quickstart.py` and the installed command use the cell
route by default. To request a named YAM pose explicitly, run
`worldcompute-quickstart --cell yam-lab --goto home --duration 5`. This requests
the robot-control OAuth scope and reports the measured result. The cell gateway
must be online, and the broker must grant your account control access.

After the simulation succeeds, have an operator watch the arm and clear its path.
The older SO100 route remains available explicitly:

```bash
worldcompute-quickstart --robot so100 --physical
```

Sign in and confirm the terminal code in the browser. Physical sessions share
the playground queue. If another session owns the arm, wait for your turn.
A physical reset requires fresh motor readings and valid calibrated limits. Reset is not
an out-of-range recovery routine; missing motor limits must be resolved by the
operator. Stop holds position; it does not remove motor power.

## Your own program

```python
import asyncio
from worldcompute import WorldCompute

async def main():
    async with WorldCompute() as wc:
        await wc.login()  # use physical=True only when you need real motion
        robots = await wc.robots()
        if not robots:
            raise RuntimeError("No registered robot available")
        async with wc.robot(robots[0]['id'], mode="simulation") as robot:
            request_id = await robot.reset()
            print("Accepted request:", request_id)
            print("Measured completion:", await robot.wait(request_id))

asyncio.run(main())
```

## Broker cells (development)

The cell API uses the same OAuth login, then asks the World Compute broker for
the cells granted to your account. The broker returns short-lived LiveKit room
access; the cell gateway verifies each RPC against your actual LiveKit identity.
The SDK, broker, and cell gateway code is on review branches. The broker is
deployed at its Vercel URL, and the `yam-lab` demo cell has been enrolled.
An observe-only YAM session returned fresh state end to end. The separately
enrolled `yam-sim` cell now passes remote simulation move/save/return, cancellation
and persistence after restart. Physical YAM motion remains unqualified.
`api.worldcompute.org` is awaiting DNS. The earlier
`wc.robot(...)` API remains available explicitly for its SO100 station.

```python
import asyncio
from worldcompute import WorldCompute

async def main():
    async with WorldCompute() as wc:
        await wc.login(physical=True)
        print(await wc.cells())
        async with wc.cell("YOUR_CELL_ID", access="control") as cell:
            print(await cell.status())
            print(await cell.poses())
            request_id = await cell.goto("home", duration_s=5)
            result = await cell.wait(request_id)
            print(result["state"], result["confirmed"], result.get("endpoint_error"))

asyncio.run(main())
```

Use `access="observe"` for read-only status, device info, and saved pose
inspection. Control access calls `control.claim` when entering the context and
releases it on exit. The API also exposes `save_pose`, `gravity`, `hold`,
`zero_torque`, `joints`, `pose`, `gripper`, `move_status`, and `cancel`. Joint
targets are six absolute radians; Cartesian targets use XYZ meters and an XYZW
quaternion; gripper opening is normalized from 0 to 1. Motion calls return a
request ID after acceptance. `wait` returns the terminal report, which may
have `confirmed=False` and an endpoint error. It never treats acceptance as
measured completion. The context attempts to cancel tracked moves before
releasing control; an uncertain cancellation is reported as `OutcomeUnknown`.
Broker permissions expire after ten minutes. Open a new cell context after
expiry; the SDK does not silently reconnect or replay motion.

The refresh grant is stored in the operating system's credential store. Access
tokens stay in memory and refresh while making HTTP requests. For automation an
already authorized access token may be supplied via `WC_ACCESS_TOKEN`; it expires
and is not refreshed automatically. Remove that environment variable to use the
saved login instead.
Never share tokens, use browser cookies or embed the confidential ChatGPT secret.

For measured configuration discovery in your own program, use
`await wc.discover(version=2)`. No-argument `discover()` retains version 1.
It returns the versioned broker snapshot with `schema_version` and `cells`;
each cell contains `sources`, and successful sources contain `configurations`:

```python
async with WorldCompute() as wc:
    await wc.login()
    snapshot = await wc.discover(version=2)
    for cell in snapshot["cells"]:
        for source in cell["sources"]:
            if source["status"] != "ok":
                print(cell["id"], source["host_id"], source["reason"])
                continue
            for configuration in source["configurations"]:
                for target in configuration["execution_targets"]:
                    print(cell["id"], source["host_id"], configuration["id"],
                          target["id"], target["readiness"])
```

Readiness belongs to each execution target. Keep the host and cell IDs with a
configuration ID to identify it across hosts. `wc.cells()` continues to return
the existing cell list with LiveKit presence; `wc.discover(version=2)` reads host catalogs
and works even while cell gateways are offline. An empty `cells` list means no
cell grants; an empty `sources` list means no configured host binding.

## Commands

| Method | Input / behavior |
|---|---|
| `target(positions)` | Named joint targets, radians |
| `sequence_targets(waypoints)` | List of waypoints with a `positions` dictionary and optional `pause_ms` and `timeout_ms` |
| `follow(positions)` | Reliable updates of named target positions |
| `jog(velocities)` | Initialize a velocity stream, radians/second |
| `publish_jog(velocities)` | Latest-input data packets after jog initialization |
| `reset()` | This registered arm's saved reset pose |
| `wait(request_id)` | Require measured completion, not just acceptance |
| `state()` | Read state and execution history |
| `hold()` | End the current action, retain the session |
| `stop()` | Close and release the session |

Target/sequence/reset accept `request_id=` for stable correlation. Command methods
return that ID after acceptance. Context managers renew sessions every two seconds
and attempt stop before disconnect. Hold before changing action types. If renewal
or transport fails, new inputs are blocked; there is no automatic replay.

`OutcomeUnknown.request_id` identifies an uncertain command. Inspect the original
execution in `(await robot.state())["executions"]` when state is reachable. Avoid automatic retries. A transport failure may also leave
Stop unconfirmed; the SDK raises instead of claiming the arm stopped. A powered
robot requires an attended hardware stop procedure if communications are lost.

## Development and release

```bash
python -m pip install -e '.[test]'
pytest -q
python -m build
```

Tests use isolated HTTP/LiveKit doubles and do not qualify physical movement.
Backend tests separately exercise OAuth and admission. Live end-to-end simulation
and attended physical testing must be reported separately. See [release instructions](releasing.md) for GitHub-to-PyPI trusted publishing.
Publishing requires the World Compute PyPI owner to register the publisher first.
