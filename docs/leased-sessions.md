# Code-created simulation sessions

Status: implemented in the source checkout with isolated contract tests. This
API is not part of PyPI `0.1.0a3` and requires the matching broker, playground,
host allocation, and gateway changes. No live deployment or hardware acceptance
is implied by these tests. The existing published CLI remains available.

## An ordinary Python trajectory

```python
from worldcompute import Cell, YAM

cell = Cell(config="yam-simulation", robots=[YAM(name="arm")])

with cell.lease(target="simulation") as session:
    (arm,) = session.robots
    print(session.playground_url)
    session.open_playground(wait=True)
    arm.move_joints([0, 34, 45, -23, 11, 6], degrees=True, duration_s=3)
    arm.move_gripper(0.8)
```

Run the file with `python trajectory.py`. This API supplies the robot through
the explicit session, so it does not need the `worldcompute run` script runner.
An executable example is [leased_trajectory.py](../examples/leased_trajectory.py).

`Cell` and `YAM` are local declarations. Entering the `with` block restores the
saved World Compute login or prompts for sign-in, requests a reservation, prints
its playground URL, waits for the selected simulation to become ready, and
connects one controller. Python enters the block only after fresh feedback is
confirmed. The host owns simulation activation; the SDK cannot launch arbitrary
host commands or physical hardware.

Each lease starts a fresh simulation runtime. Running the trajectory again starts
a new simulation; it does not resume the previous session. Saved named poses
belong to that session and are not carried into the next lease. Existing unleased
workflows keep their current behavior.

The first version supports exactly one simulated YAM. Two-arm requests are
rejected locally before sign-in or allocation. `config` names a configuration
already published by the host; it does not upload an arbitrary scene. The default
cell and host are `yam-sim` and `gpu-pc`. You can supply explicit `cell_id`,
`host_id`, and an HTTPS `broker_url` to `Cell`.

## Robot handles and the viewer

`session.robots` is an ordered sequence. The same handle is also available by
its declared role: `session.robots["arm"]`. Roles and their component mapping are
fixed for the entire session. Each call uses the same controller connection and
waits for confirmed completion; sequential waypoint calls do not blend paths or
provide simultaneous multi-arm motion.

`session.playground_url` identifies the session without carrying a credential.
The browser signs in independently and joins that exact runtime as an observer.
Opening the page does not take Python's control claim. `open_playground(wait=True,
timeout=120)` opens the page and waits for the broker's fresh viewer-presence
signal. Waiting times out before the next Python statement can run. Use
`wait=False` to open without waiting, or omit the call for headless execution.

The link is printed as soon as creation returns, including while queued or
preparing. The URL remains useful for the final session status. The browser does
not keep a finished control lease alive.

## Lifetime and failures

`cell.lease(timeout=120, ttl_s=60)` controls readiness waiting and the renewable
lease duration. The broker accepts `ttl_s` between 30 and 120 seconds. A separate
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
unsupported multi-arm declarations, and exception/interrupt cleanup. These tests
do not establish GPU activation, browser SSO, or physical robot behavior.
