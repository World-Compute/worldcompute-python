"""Connect to a broker cell and inspect it, with optional explicit commands."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

import worldcompute
from ._console import livekit_console_logs


def _parser() -> argparse.ArgumentParser:
    """Build the command line for the cell demo and legacy robot example."""
    parser = argparse.ArgumentParser(description="Connect to a World Compute cell")
    parser.add_argument("--cell", help="Cell ID; otherwise use the first online cell")
    parser.add_argument("--control", action="store_true", help="Claim control of the selected cell")
    parser.add_argument("--goto", metavar="POSE", help="Move to a saved pose (implies --control)")
    parser.add_argument("--duration", type=float, help="Duration in seconds for --goto")
    parser.add_argument("--broker-url",
                        help="Broker HTTPS origin")
    parser.add_argument("--robot", help="Use the older SO100 route for this robot ID")
    parser.add_argument("--physical", action="store_true", help="Use physical mode with --robot")
    parser.add_argument("--base-url", default="https://worldcompute.org")
    parser.add_argument("--no-browser", action="store_true", help="Print the login URL")
    parser.add_argument("--login-method", choices=("device", "loopback"), default="device")
    parser.add_argument("--reauth", action="store_true",
                        help="Sign in again, even if a saved login or WC_ACCESS_TOKEN exists")
    parser.add_argument("--logout", action="store_true",
                        help="Delete the saved login and exit without connecting to a cell")
    parser.add_argument("--verbose", action="store_true",
                        help="Show LiveKit warnings and the full status JSON")
    return parser


def _print_status(status: dict, *, verbose: bool) -> None:
    if verbose:
        print("Status:", json.dumps(status, indent=2))
        return

    ages = status.get("age_s") or {}
    age_text = ", ".join(f"{name}={age:.2f}s" for name, age in ages.items())
    freshness = "fresh" if status.get("fresh") else "stale"
    print(f"Status: {freshness}" + (f" ({age_text})" if age_text else ""))
    if not status.get("fresh"):
        return

    joints = status.get("joints") or {}
    if "position_rad" in joints:
        positions = ", ".join(f"{position:.3f}" for position in joints["position_rad"])
        print(f"  joints rad: [{positions}]")
    gripper = status.get("gripper") or {}
    if "opening" in gripper:
        print(f"  gripper opening: {gripper['opening']:.3f}")
    control = status.get("control") or {}
    if control:
        print(f"  mode: {control.get('mode', 'unknown')}; active: {control.get('active', False)}; "
              f"fault: {control.get('fault') or 'none'}")


async def main(argv: list[str] | None = None) -> None:
    """Sign in and run one bounded cell example.

    Args:
        argv: Optional command line arguments for tests.

    Raises:
        SystemExit: If the selected cell is unavailable or arguments conflict.
    """
    parser = _parser()
    args = parser.parse_args(argv)
    if args.robot and (args.cell or args.control or args.goto or args.duration is not None):
        parser.error("--robot cannot be combined with cell options")
    if args.physical and not args.robot:
        parser.error("--physical is for --robot; use --control for a cell")
    if args.duration is not None and not args.goto:
        parser.error("--duration requires --goto")
    if args.duration is not None and not 0.02 <= args.duration <= 3600:
        parser.error("--duration must be between 0.02 and 3600 seconds")

    control = args.control or bool(args.goto)
    async with worldcompute.WorldCompute(base_url=args.base_url, broker_url=args.broker_url) as wc:
        if args.logout:
            await wc.logout()
            print("Saved World Compute login removed.")
            return
        if args.reauth or not wc.access_token:
            await wc.login(physical=control or args.physical,
                           open_browser=not args.no_browser, method=args.login_method,
                           force=args.reauth)
        if args.robot:
            mode = "physical" if args.physical else "simulation"
            async with wc.robot(args.robot, mode=mode) as robot:
                request_id = await robot.reset()
                print("Measured completion:", await robot.wait(request_id))
            return

        cells = await wc.cells()
        selected = next((cell for cell in cells if cell["id"] == args.cell), None) if args.cell else \
            next((cell for cell in cells if cell.get("online")), None)
        if selected is None:
            if args.cell:
                raise worldcompute.ControlsError(f"Cell {args.cell!r} is not granted to this account")
            raise worldcompute.ControlsError("No online cells are granted to this account")
        if not selected.get("online"):
            raise worldcompute.ControlsError(f"Cell {selected['id']!r} is offline; start its cell gateway")
        print(f"Cell: {selected['id']} ({selected['name']})")
        async with wc.cell(selected["id"], access="control" if control else "observe") as cell:
            status = await cell.status()
            _print_status(status, verbose=args.verbose)
            if status.get("fresh") is not True:
                raise worldcompute.ControlsError(
                    "Cell connected, but ROS feedback is stale. Check the YAM driver, CAN, and gateway ROS delivery"
                )
            poses = await cell.poses()
            print("Saved poses:", ", ".join(poses) if poses else "(none)")
            if args.goto:
                request_id = await cell.goto(args.goto, duration_s=args.duration)
                print("Move result:", json.dumps(await cell.wait(request_id), indent=2))


def run() -> None:
    """Invoke the async quickstart from the console entry point."""
    with livekit_console_logs(verbose="--verbose" in sys.argv[1:]):
        try:
            asyncio.run(main())
        except worldcompute.ControlsError as error:
            raise SystemExit(str(error)) from error


if __name__ == "__main__":
    run()
