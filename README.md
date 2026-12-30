# World Compute

Write an ordinary Python trajectory, lease a simulated YAM, and watch its session
in the playground. Your Python program runs on your Mac; physics and controls run
on the GPU host.

```python
from worldcompute import Cell, Mode, YAM

cell = Cell(robots=(YAM(name="arm"),), mode=Mode.SIM, playground=True)

with cell.lease() as session:
    (arm,) = session.robots
    arm.move_joints([0, 34, 45, -23, 11, 6], degrees=True, duration_s=3)
    arm.move_gripper(0.8)
```

This guide targets SDK `0.1.0a4`. Check its [GitHub release](https://github.com/World-Compute/worldcompute-python/releases/tag/v0.1.0a4)
and [PyPI version](https://pypi.org/project/worldcompute/0.1.0a4/) for distribution
availability. The release workflow and package upload have separate status.

## 1. Install

Use Python 3.11 or newer in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade 'worldcompute==0.1.0a4'
```

On Windows, activate with `.venv\Scripts\Activate.ps1` in PowerShell.
For a source checkout, use `python -m pip install -e '.[test]'` from this repository.

## 2. Write your trajectory

Save this as `trajectory.py`:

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
    for joints in (
        [0, 34, 45, -23, 11, 6],
        [20, 34, 45, -23, 11, 6],
        [0, 34, 45, -23, 11, 6],
    ):
        arm.move_joints(joints, degrees=True, duration_s=3)
```

Run it with ordinary Python:

```bash
python trajectory.py
```

`Cell(...)` is a local declaration. Entering the `with` block restores your saved
SDK login or starts normal sign-in, requests a renewable lease, starts the
supported simulation, and prints its session playground link. With
`playground=True`, the SDK opens that page and waits for its authenticated camera
viewer before your first trajectory command runs. Your account needs control
access to the enrolled simulation, and the GPU host must be online and configured.

If the page opens in a different browser profile, open the printed link in the
profile you want to use. The browser and SDK must be signed into the same World
Compute account. To replace the saved SDK account through normal sign-in, run
`worldcompute login --reauth`, then rerun the program. Never copy tokens between
the browser and Python.

Each command waits for confirmed arrival before the next starts. These waypoint
segments do not blend into a continuous path. Press **Ctrl-C** to interrupt; the
SDK attempts cancellation of the original pending move and releases the lease.
Uncertain commands are not automatically replayed.

Each lease starts a fresh simulation runtime. The next run does not resume the
previous final pose. Named saved poses belong to their session.

The complete example is [examples/leased_trajectory.py](examples/leased_trajectory.py).

## Cell parameters

| Parameter | Supported value |
| --- | --- |
| `robots` | An immutable tuple containing exactly one `YAM(name="arm")`; choose your own role name |
| `mode` | `Mode.SIM`; `Mode.REAL` is reserved and rejected locally |
| `playground` | `True` to open and wait for the session viewer; `False` for headless programs |
| `broker_url` | Optional HTTPS origin; defaults to `WC_BROKER_URL` or `https://api.worldcompute.org` |

The current mode maps to `gpu-pc` / `yam-sim` / `yam-simulation`. Pydantic validates
these declarations. Unsupported robots, multiple arms, arbitrary scene parameters,
configuration subclasses, and physical leases are not part of this API.

`cell.lease(timeout=120, ttl_s=60)` bounds each simulation/viewer readiness stage
and sets the renewable lease duration. Renewals continue while ordinary Python
sleeps or waits for commands. For manual viewer control, use `playground=False`
and call `session.open_playground(wait=True, timeout=120)` inside the context.

## Commands you can use

| Command | What it does |
| --- | --- |
| `arm.move_joints([j1, j2, j3, j4, j5, j6], degrees=True)` | Move six joints and wait for confirmed arrival |
| `arm.move_gripper(0.8)` | Set opening: `0` closed, `1` open |
| `arm.save_pose("home")` | Save the current measured pose within this session |
| `arm.move_to_pose("home")` | Return to saved joint coordinates and gripper opening |
| `arm.poses()` | List this session's saved pose names |
| `arm.get_pose("home")` | Read a saved pose without moving |
| `arm.status()` | Read measured state and freshness |
| `arm.info()` | Read the connected device's information |

Angles use radians unless you pass `degrees=True`. Joint and saved-pose moves
default to two seconds; gripper moves default to one second. Use `duration_s=3`
to change the duration and `timeout=30` to bound completion waiting. Saved names
must be unique within the session and at most 40 characters.

## Existing CLI and asynchronous programs

The managed simulation requires the leased `Cell` flow above. The existing
`worldcompute run demo.py --cell ...`, manual playground, and direct-connect
asynchronous APIs remain available for compatible **unmanaged** targets; they do
not acquire the managed simulation's required lease. Keep existing commands-only
scripts separate from the ordinary Python `Cell` example.

`worldcompute login` and `worldcompute cells` still provide sign-in and read-only
discovery. Existing `worldcompute-quickstart` users can retain that command for
its compatible targets. Earlier SDK workflows are documented in
[development history](docs/development-history.md).

## Going further

- [Session lifecycle, validation, and broker contract](docs/leased-sessions.md).
- [Async example for compatible unmanaged simulations](examples/simple_simulation.py).
- [Camera viewer for compatible unmanaged simulations](examples/watch_simulation.py).
- [Implementation and measured results](docs/implementation-plan.md).
- [Release process and qualification evidence](docs/releasing.md).

For development, run `python -m pytest -q` and `python -m build`. Automated tests
use isolated services; live GPU simulation qualification is recorded separately
and does not establish physical robot behavior.
