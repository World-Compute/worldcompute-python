# Code-created simulation sessions

This API targets SDK `0.1.0a4` and requires the matching broker, playground, host
allocation, controls, and gateway. The canonical GPU simulation completed live
qualification on 2026-12-30; see [release evidence](releasing.md#qualification-evidence).
Package publication is tracked separately by the release workflow. SDK `0.1.0a3`
does not contain this API. Existing unleased clients require compatible unmanaged
targets; the managed GPU simulation requires a leased session.

## An ordinary Python trajectory

```python
from worldcompute import Cell, Mode, YAM

cell = Cell(
    robots=(YAM(name="arm"),),
    mode=Mode.SIM,
    playground=True,
)

with cell.lease() as session:
    (arm,) = session.robots
    print(session.playground_url)
    arm.move_joints([0, 34, 45, -23, 11, 6], degrees=True, duration_s=3)
    arm.move_gripper(0.8)
```

Run the file with `python trajectory.py`. This API supplies the robot through
the explicit session, so it does not need the `worldcompute run` script runner.
An executable example is [leased_trajectory.py](../examples/leased_trajectory.py).

`Cell` and `YAM` are local declarations. Entering the `with` block restores the
saved World Compute login or prompts for sign-in, requests a reservation, prints
its playground URL, waits for the selected simulation to become ready, and
connects one controller. With `playground=True`, it also opens the exact session
page and waits for the authenticated observer's camera. Python enters the block
only after fresh feedback and the requested viewer are confirmed. The host owns
simulation activation; the SDK cannot launch arbitrary host commands or physical
hardware.

Each lease starts a fresh simulation runtime. Running the trajectory again starts
a new simulation; it does not resume the previous session. Saved named poses
belong to that session and are not carried into the next lease. Existing unleased
workflows keep their current behavior.

## Typed constructor and supported schemas

`Cell` accepts explicit keyword parameters:

- `robots`: an immutable tuple of supported robot declarations. This version
  requires exactly one `YAM(name="arm")`; the role name can be changed.
- `mode`: `Mode.SIM`, the default. `Mode.REAL` is reserved for future support
  and rejected before sign-in or allocation.
- `playground`: a strict boolean, default `False` for headless programs.
- `broker_url`: an optional HTTPS origin; otherwise `WC_BROKER_URL` or the
  standard World Compute origin is used.

Pydantic validates the declaration internally. Unknown parameters, unsupported
robot types or counts, malformed role names, and invalid mode/boolean values
fail locally. `Cell` retains an immutable validated snapshot of its roles.
World Compute owns the accepted schemas and runtime mappings. There is no
`config=` parameter, user configuration subclass, or registration API.

The current implementation has one simulation schema. A discriminated union can
be introduced when another supported mode needs a distinct schema. The typed
constructor and internal validation must evolve together.

This simulation maps internally to `gpu-pc` / `yam-sim` / `yam-simulation`.
Those identifiers are not constructor overrides. The broker verifies that the
configuration exists and pins its current host revision for the session. The
public mode and playground preference do not add fields to the broker request.

## Robot handles and the viewer

`session.robots` is an ordered sequence. The same handle is also available by
its declared role: `session.robots["arm"]`. Roles and their component mapping are
fixed for the entire session. Each call uses the same controller connection and
waits for confirmed completion; sequential waypoint calls do not blend paths or
provide simultaneous multi-arm motion.

`session.playground_url` identifies the session without carrying a credential.
The browser signs in independently and joins that exact runtime as an observer.
Opening the page does not take Python's control claim. `playground=True` opens
the page automatically after the simulation is ready and waits for the broker's
fresh viewer-presence signal before entering your trajectory block. If the
browser cannot open automatically, use the printed link within the waiting
period. Timeout, browser error, interruption, or renewal failure prevents entry
into the block and triggers lease cleanup.

For manual viewer control, use `playground=False` and call
`session.open_playground(wait=True, timeout=120)` inside the block. Use
`wait=False` to open without waiting. Opening is never performed by `Cell(...)`
construction or by creating the lease context manager.

The link is printed as soon as creation returns, including while queued or
preparing. The URL remains useful for the final session status. The browser does
not keep a finished control lease alive.

## Lifetime and failures

`cell.lease(timeout=120, ttl_s=60)` bounds each readiness stage and sets the
renewable lease duration. With automatic playground enabled, `timeout` applies
separately to simulation readiness and viewer readiness. Mode is selected on
`Cell`; `lease` has no `target` parameter. The broker accepts `ttl_s` between 30
and 120 seconds. A separate
network thread renews the lease at the server's requested interval, including
while the script sleeps or waits for a robot command. Renewed permissions must
retain the same session, allocation generation, runtime, and controller identity.

On normal exit, Python exceptions, or Ctrl-C, the SDK revokes local robot handles,
attempts cancellation of the original pending move, disconnects, and requests
lease release. If cleanup cannot be confirmed, it reports that uncertainty; the
server's bounded lease expiry still applies. Process termination or lost network
cannot depend on Python cleanup, so expiry enforcement belongs to the host and
gateway. The SDK does not retry uncertain motion, switch runtimes, or request a
replacement reservation silently.

If renewal fails, subsequent commands are rejected and the connection closes.
Commands belong to the thread that entered the context. A session context cannot
be entered twice, and handles cannot be used after it exits.

## Broker contract

- `POST /v2/sessions` uses a client-generated canonical UUID as `Idempotency-Key`
  and session ID. The request includes host, cell, configuration, simulation
  target, named YAM role, and `ttl_s`.
- `GET /v2/sessions/{id}` reports queued/preparing/ready or terminal state, the
  exact selection, generation, component roles, expiry, viewer presence, and URL.
- `POST /v2/sessions/{id}/renew` extends the same allocation. A subsequent
  `POST /v2/sessions/{id}/access` refreshes the permission on the existing LiveKit
  participant without reconnecting or claiming control again.
- `DELETE /v2/sessions/{id}` releases the reservation. A known session ID permits
  cleanup even if the creation response was lost; a release tombstone prevents a
  delayed creation from allocating after that cleanup.

The SDK validates the complete grant and gateway lease echo before claiming
control. It accepts playground URLs only on the configured broker's HTTPS origin
at `/playground/sessions/{id}`. Browser credentials never enter that URL.

## Validation scope

Hardware-free tests exercise real SDK HTTP admission, synchronous command
dispatch, and LiveKit cleanup against isolated doubles. Coverage includes queued
readiness, lost creation replies, renewal and permission refresh, generation and
identity substitutions, viewer readiness and timeout, lease handshake mismatch,
unsupported declarations, direct parameters and exact binding through renewal,
automatic viewer admission before trajectory entry, and exception/interrupt
cleanup. These isolated tests do not establish deployed or physical behavior.

Live candidate-wheel qualification on 2026-12-30 additionally covered normal SDK
sign-in aligned with the browser account, two session camera viewers, three
confirmed simulated moves, a 76.96-second renewable lease, confirmed releases,
and a fresh second runtime without the prior session's saved pose. The printed
URL was opened in the connected Chrome profile; automatic selection of a specific
browser profile is not supported. No physical operation was performed.
