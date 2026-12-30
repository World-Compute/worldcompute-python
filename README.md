# World Compute

Write robot commands in Python. World Compute connects them to your running GPU
simulation through the broker and LiveKit.

```python
robot.move_joints([0, 34, 45, -23, 11, 6], degrees=True)
robot.move_gripper(0.8)
robot.move_joints([20, 34, 45, -23, 11, 6], degrees=True)
```

```bash
worldcompute run demo.py --cell yam-sim
```

The CLI handles sign-in, discovery, connection, waiting for moves, and cleanup.
Your script gets a connected `robot` and runs its commands in order over **one
connection**. Physics and controls run on the GPU PC; your script can run on your
laptop.

## 1. Install

Use Python 3.11 or newer in a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade 'worldcompute==0.1.0a3'
```

Release [`0.1.0a3`](https://pypi.org/project/worldcompute/0.1.0a3/) is published
on PyPI. Its matching source is the GitHub tag
[`v0.1.0a3`](https://github.com/World-Compute/worldcompute-python/releases/tag/v0.1.0a3).

On Windows, activate with `.venv\Scripts\Activate.ps1` in PowerShell.

For a source checkout, use `python -m pip install -e '.[test]'` from this repo.

## 2. Find your simulation

```bash
worldcompute cells
```

On the first run, follow the browser sign-in instructions. Later runs reuse the
saved login through your operating system's credential store. You can also sign
in explicitly with `worldcompute login`.

Your account needs access to an already running cell. The starter commands select
`yam-sim` on `gpu-pc`, with configuration `yam-simulation` and target `simulation`.
The cell must report fresh runtime readiness. This CLI release runs simulated
targets; it does not start a GPU host or connect to physical hardware.

## 3. Write your first script

Save this as `demo.py`:

```python
# World Compute supplies robot when it runs this file.
robot.move_joints([0, 34, 45, -23, 11, 6], degrees=True, duration_s=2)
robot.move_gripper(0.8)  # 80% open
robot.move_joints([20, 34, 45, -23, 11, 6], degrees=True, duration_s=2)
```

Run it:

```bash
worldcompute run demo.py --cell yam-sim
```

Each command waits for confirmed completion before the next line runs. The final
joint target stays held by the simulator after the script exits and releases
control. Press **Ctrl-C** to interrupt a running script; the runner attempts to
cancel the original pending move and release its connection. A canceled move
does not promise a final held pose.

To watch, open the [playground](https://api.worldcompute.org/playground) and click
**Connect** before running your script. Leave it connected as an observer while
Python controls the simulator.

The same ready-to-run script is in [examples/hello_robot.py](examples/hello_robot.py).

## Save and return

Add these commands inside your script:

```python
robot.save_pose("my-first-pose")
robot.move_joints([0, 34, 45, -23, 11, 6], degrees=True)
robot.move_to_pose("my-first-pose")
```

Saved poses contain measured joint coordinates and gripper opening. Return moves
the arm and then the gripper, keeping the arm held. Saved names must be unique and
at most 40 characters; choose a new name on another run, or return to an existing
one without saving it again.

## Commands you can use

| Command | What it does |
| --- | --- |
| `robot.move_joints([j1, j2, j3, j4, j5, j6], degrees=True)` | Move six joints and hold the endpoint |
| `robot.move_gripper(0.8)` | Set opening: `0` closed, `1` open |
| `robot.save_pose("home")` | Save the current measured pose under a new name |
| `robot.move_to_pose("home")` | Return to saved coordinates and keep holding |
| `robot.poses()` | List saved pose names |
| `robot.get_pose("home")` | Read a saved pose without moving |
| `robot.status()` | Read measured state and freshness |
| `robot.info()` | Read the connected device's information |

Angles use radians unless you pass `degrees=True`. Joint and saved-pose moves
default to two seconds per move; gripper moves default to one second. Set
`duration_s=3` to change that. `timeout=30` sets the completion-wait limit for each
move. Errors stop the sequence; uncertain commands are never automatically replayed.

## Another cell or configuration

```bash
worldcompute run demo.py \
  --cell yam-sim --host gpu-pc \
  --configuration yam-simulation --target simulation
```

The CLI selects the exact configuration revision and runtime returned by
discovery. It does not silently switch to another runtime if that one changes.
Use `--broker-url` or `WC_BROKER_URL` to choose a different broker; the CLI defaults
to `https://api.worldcompute.org`. Use `--verbose` for connection diagnostics.

Scripts are ordinary local Python: imports, loops, functions, and conditionals
work as usual. You can import sibling files, and the working directory remains
the directory where you invoked the CLI. Pass script arguments after `--`:

```bash
worldcompute run demo.py --cell yam-sim -- my-script-argument
```

## Going further

- [Code-created simulation sessions (0.1.0a4 release candidate)](docs/leased-sessions.md):
  declare a `Cell` with typed robot, mode, and playground parameters, then enter
  a renewable lease from ordinary Python. Publication and matching session-backend
  rollout are pending; this API is not included in the published `0.1.0a3` package.
- [Async Python example](examples/simple_simulation.py): manage your own
  `WorldCompute` client and connection; use `await robot.move_joints(...)`.
- [Live camera viewer](examples/watch_simulation.py): receive the GPU's MuJoCo
  camera through the SDK.
- [Implementation and measured results](docs/implementation-plan.md).
- [Advanced examples and earlier API routes](docs/development-history.md).
- [Release process](docs/releasing.md).

The existing async `joints()`, `gripper()`, and `goto()` methods still return
request IDs for explicit `wait()` and `cancel()` control. Existing
`worldcompute-quickstart` users can keep using that command.

For development, run `python -m pytest -q` and `python -m build`. Automated tests
use isolated services; measured GPU simulation results are documented separately.
