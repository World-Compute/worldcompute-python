"""Move, save, return and hold on an identified GPU simulation via the broker.

The simulation cell must already be running. This operator client does not start
physics, choose a physical backend, or activate a configuration through discovery.
"""

from __future__ import annotations

import argparse
import asyncio
import collections.abc
import dataclasses
import math
import re
import time
import uuid

import httpx
import worldcompute
from worldcompute import _console

_JOINTS = tuple(f"joint{index}" for index in range(1, 7))
_A = (0.28, 0.6, 0.84, -0.4, 0.2, 0.1)
_B = (0.12, 0.6, 0.76, -0.4, 0.2, 0.1)
_ANGLE_TOLERANCE = math.radians(1)
_OPENING_TOLERANCE = 0.02
_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")


@dataclasses.dataclass(frozen=True)
class Measurement:
    """Measured joint coordinates and normalized gripper opening."""

    joints: tuple[float, ...]
    opening: float


def record(value: object, label: str) -> collections.abc.Mapping[str, object]:
    if not isinstance(value, dict):
        raise worldcompute.ControlsError(f"Missing or invalid {label}")
    return value


def number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise worldcompute.ControlsError(f"Missing or invalid {label}")
    return float(value)


def positions(value: object) -> tuple[float, ...]:
    if not isinstance(value, list) or len(value) != 6:
        raise worldcompute.ControlsError("Expected six measured joint positions")
    return tuple(number(item, "joint position") for item in value)


async def ready(cell: worldcompute.CellSession, device_id: str,
                runtime_id: str | None = None) -> tuple[str, Measurement]:
    """Require the same live simulation and complete, fresh feedback before acting."""
    info = await cell.info()
    if (info.get("backend") != "simulation" or info.get("device_id") != device_id
            or info.get("model") != "yam" or info.get("active") is not True):
        raise worldcompute.ControlsError("Expected an active YAM simulation with the requested device ID")
    current = info.get("runtime_id")
    try:
        if not isinstance(current, str):
            raise ValueError
        uuid.UUID(current)
    except (ValueError, AttributeError):
        raise worldcompute.ControlsError("Simulation did not report a valid runtime ID") from None
    if runtime_id is not None and current != runtime_id:
        raise worldcompute.ControlsError("Simulation runtime changed; no further command was sent")
    state = await cell.status()
    if state.get("fresh") is not True:
        raise worldcompute.ControlsError("Simulation feedback is stale; no further command was sent")
    ages = record(state.get("age_s"), "feedback ages")
    if any(not 0 <= number(ages.get(name), "feedback age") <= 2 for name in ("joints", "gripper", "control")):
        raise worldcompute.ControlsError("Simulation feedback ages exceed the freshness bound")
    control = record(state.get("control"), "control feedback")
    if (control.get("active") is not True or control.get("fault") != ""
            or control.get("device_id") != device_id):
        raise worldcompute.ControlsError("Simulation control is inactive, faulted, or has the wrong identity")
    joints = record(state.get("joints"), "joint feedback")
    if joints.get("name") != list(_JOINTS):
        raise worldcompute.ControlsError("Simulation joint names do not match the six-axis YAM")
    gripper = record(state.get("gripper"), "gripper feedback")
    if gripper.get("enabled") is not True:
        raise worldcompute.ControlsError("Simulation gripper feedback is not enabled")
    return current, Measurement(positions(joints.get("position_rad")),
                                number(gripper.get("opening"), "gripper opening"))


def saved_measurement(value: object) -> Measurement:
    """Read measured saved coordinates; never substitute requested targets."""
    pose = record(value, "saved pose")
    if pose.get("has_gripper") is not True:
        raise worldcompute.ControlsError("Saved pose does not include measured gripper opening")
    return Measurement(positions(pose.get("joints_rad")),
                       number(pose.get("gripper_opening"), "saved gripper opening"))


async def confirm_feedback(cell: worldcompute.CellSession, device_id: str, runtime_id: str,
                           target: Measurement, timeout: float, *,
                           require_hold: bool = False) -> Measurement:
    """Allow bounded ROS delivery lag, while still requiring fresh measured arrival."""
    deadline = time.monotonic() + min(timeout, 5)
    while True:
        _, observed = await ready(cell, device_id, runtime_id)
        joint_error = max(abs(actual - goal) for actual, goal in zip(observed.joints, target.joints, strict=True))
        opening_error = abs(observed.opening - target.opening)
        held = not require_hold
        if require_hold:
            state = await cell.status()
            control = record(state.get("control"), "control feedback")
            # The native YAM controller reports its position hold as "follow".
            held = (state.get("fresh") is True and control.get("gravity") is False
                    and control.get("mode") in ("hold", "follow")
                    and control.get("active") is True and control.get("fault") == ""
                    and control.get("device_id") == device_id)
        if held and joint_error <= _ANGLE_TOLERANCE and opening_error <= _OPENING_TOLERANCE:
            print(f"Feedback: joint_error_rad={joint_error:.6f}; gripper_error={opening_error:.6f}")
            return observed
        if time.monotonic() >= deadline:
            detail = "held endpoint" if require_hold else "requested endpoint"
            raise worldcompute.ControlsError(f"Fresh telemetry did not confirm the {detail}")
        await asyncio.sleep(0.1)


async def perform(cell: worldcompute.CellSession, device_id: str, runtime_id: str,
                  label: str, submit: collections.abc.Callable[[], collections.abc.Awaitable[str]],
                  timeout: float) -> None:
    """Submit once, then reject failed, canceled or unconfirmed terminal results."""
    await ready(cell, device_id, runtime_id)
    request_id = await submit()
    result = await cell.wait(request_id, timeout=timeout)
    if result.get("state") != "succeeded" or result.get("confirmed") is not True:
        raise worldcompute.ControlsError(f"{label} was not confirmed; no next command was sent")
    print(f"PASS: {label}; request={request_id}")


def duration(value: str) -> float:
    result = float(value)
    if not math.isfinite(result) or not 0.5 <= result <= 10:
        raise argparse.ArgumentTypeError("duration must be between 0.5 and 10 seconds")
    return result


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    command.add_argument("--cell", default="yam-sim", help="Dedicated simulation cell ID (default: yam-sim)")
    command.add_argument("--host", default="gpu-pc", help="Explicit host ID (default: gpu-pc)")
    command.add_argument("--configuration", default="yam-simulation", help="Explicit configuration ID")
    command.add_argument("--target", default="simulation", help="Explicit execution target ID")
    command.add_argument("--device-id", default="yam-sim", help="Expected simulated YAM device ID")
    mode = command.add_mutually_exclusive_group()
    mode.add_argument("--save-and-return", action="store_true", help="Run the full round trip (default)")
    mode.add_argument("--return", dest="return_name", metavar="NAME", help="Return to and hold an already saved pose")
    command.add_argument("--name", help="New saved pose name; defaults to a unique simulation-demo name")
    command.add_argument("--previous-runtime", help="With --return, require a different runtime after cell restart")
    command.add_argument("--duration", type=duration, default=1.0, help="Native move duration in seconds (default: 1)")
    command.add_argument("--broker-url", help="Broker HTTPS origin")
    command.add_argument("--no-browser", action="store_true", help="Print the device login URL if sign-in is needed")
    command.add_argument("--reauth", action="store_true", help="Sign in again instead of restoring the saved grant")
    command.add_argument("--verbose", action="store_true", help="Show LiveKit warnings")
    return command


async def main(argv: list[str] | None = None) -> None:
    command = parser()
    args = command.parse_args(argv)
    if args.return_name and args.name:
        command.error("--name cannot be combined with --return")
    if args.previous_runtime and not args.return_name:
        command.error("--previous-runtime requires --return")
    name = args.return_name or args.name or "simulation-demo-" + uuid.uuid4().hex
    if not _NAME.fullmatch(name):
        command.error("pose names must contain 1–80 letters, digits, underscores or hyphens")
    if args.previous_runtime:
        try:
            uuid.UUID(args.previous_runtime)
        except ValueError:
            command.error("--previous-runtime must be a UUID")
    timeout = args.duration + 15
    with _console.livekit_console_logs(verbose=args.verbose):
        async with worldcompute.WorldCompute(broker_url=args.broker_url) as wc:
            if args.reauth or not wc.access_token:
                await wc.login(open_browser=not args.no_browser, force=args.reauth)
            snapshot = await wc.discover(version=2)
            selection = worldcompute.RuntimeSelection.from_discovery(
                snapshot, cell_id=args.cell, host_id=args.host,
                configuration_id=args.configuration, target_id=args.target)
            selected = next(cell for cell in snapshot["cells"] if cell["id"] == args.cell)
            if selected["access"] != "control":
                raise worldcompute.ControlsError("The selected simulation cell must be granted for control")
            print(f"Selected: {selection.host_id}/{selection.cell_id}/"
                  f"{selection.configuration_id}/{selection.target_id}")
            print(f"Configuration revision: {selection.configuration_revision}")
            # Observe first: a wrong/physical endpoint never receives a control claim.
            async with wc.connect(selection, access="observe") as observer:
                runtime_id, _ = await ready(observer, args.device_id, selection.runtime_id)
                if args.previous_runtime and uuid.UUID(runtime_id) == uuid.UUID(args.previous_runtime):
                    raise worldcompute.ControlsError("The simulation runtime did not change after restart")
                names = await observer.poses()
                if args.return_name:
                    saved = saved_measurement(await observer.get_pose(name))
                elif name in names:
                    raise worldcompute.ControlsError("Pose name already exists; choose a new --name")
                else:
                    saved = None
            print(f"Cell: {args.cell}; backend: simulation; runtime: {runtime_id}")
            print(f"Pose: {name}")
            async with wc.connect(selection, access="control") as cell:
                await ready(cell, args.device_id, runtime_id)
                if saved is None:
                    await perform(cell, args.device_id, runtime_id, "move to A",
                                  lambda: cell.joints(list(_A), duration_s=args.duration), timeout)
                    await ready(cell, args.device_id, runtime_id)
                    await cell.hold()
                    await perform(cell, args.device_id, runtime_id, "open gripper to 0.65",
                                  lambda: cell.gripper(0.65, duration_s=args.duration), timeout)
                    await confirm_feedback(cell, args.device_id, runtime_id, Measurement(_A, 0.65), timeout)
                    await ready(cell, args.device_id, runtime_id)
                    if name in await cell.poses():
                        raise worldcompute.ControlsError("Pose name already exists; no capture was overwritten")
                    await cell.save_pose(name)
                    saved = saved_measurement(await cell.get_pose(name))
                    await confirm_feedback(cell, args.device_id, runtime_id, saved, timeout)
                    print(f"Saved measured pose: joints_rad={list(saved.joints)}; opening={saved.opening:.6f}")
                    await perform(cell, args.device_id, runtime_id, "move to B",
                                  lambda: cell.joints(list(_B), duration_s=args.duration), timeout)
                    await ready(cell, args.device_id, runtime_id)
                    await cell.hold()
                    await perform(cell, args.device_id, runtime_id, "close gripper to 0.25",
                                  lambda: cell.gripper(0.25, duration_s=args.duration), timeout)
                    away = await confirm_feedback(cell, args.device_id, runtime_id, Measurement(_B, 0.25), timeout)
                    if abs(away.joints[0] - saved.joints[0]) < 0.1 or abs(away.opening - saved.opening) < 0.2:
                        raise worldcompute.ControlsError("The simulated arm did not move away from the saved pose")
                if saved_measurement(await cell.get_pose(name)) != saved:
                    raise worldcompute.ControlsError("Saved pose changed before return; no return was sent")
                await perform(cell, args.device_id, runtime_id, "return to saved pose",
                              lambda: cell.goto(name, duration_s=args.duration), timeout)
                await confirm_feedback(cell, args.device_id, runtime_id, saved, timeout)
                if saved_measurement(await cell.get_pose(name)) != saved:
                    raise worldcompute.ControlsError("Saved pose changed during return")
                await ready(cell, args.device_id, runtime_id)
                await cell.hold()
                await confirm_feedback(cell, args.device_id, runtime_id, saved, timeout, require_hold=True)
            # Hold belongs to the running simulation, not this operator's lease.
            # Reconnect without control to verify it survived release/disconnect.
            async with wc.connect(selection, access="observe") as observer:
                await confirm_feedback(observer, args.device_id, runtime_id, saved, timeout, require_hold=True)
                if saved_measurement(await observer.get_pose(name)) != saved:
                    raise worldcompute.ControlsError("Saved pose changed after control release")
            print("PASS: measured return; saved pose held after control release and disconnect")
            if args.previous_runtime:
                print("PASS: saved pose restored on a different simulation runtime")


def run() -> None:
    try:
        asyncio.run(main())
    except worldcompute.ControlsError as error:
        raise SystemExit(str(error)) from None
    except httpx.RequestError:
        raise SystemExit("Could not reach World Compute; no automatic motion retry was attempted.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except KeyboardInterrupt:
        raise SystemExit("Stopped; inspect the cell if cancellation was not confirmed.") from None


if __name__ == "__main__":
    run()
