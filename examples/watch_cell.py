"""Watch a broker cell's live state and saved poses without claiming control.

Run from this checkout after installing it in the active environment::

    python examples/watch_cell.py --cell yam-lab --count 10 --interval 1
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys

from worldcompute import ControlsError, WorldCompute
from worldcompute._console import livekit_console_logs


def positive_count(value: str) -> int:
    try:
        count = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("count must be a positive integer") from error
    if count < 1:
        raise argparse.ArgumentTypeError("count must be a positive integer")
    return count


def positive_interval(value: str) -> float:
    try:
        interval = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("interval must be a finite positive number") from error
    if not math.isfinite(interval) or interval < 0.2:
        raise argparse.ArgumentTypeError("interval must be finite and at least 0.2 seconds")
    return interval


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description="Watch a World Compute cell without moving it")
    command.add_argument("--cell", help="Cell ID; otherwise use the first online cell")
    command.add_argument("--count", type=positive_count, default=10, help="Status samples (default: 10)")
    command.add_argument("--interval", type=positive_interval, default=1.0,
                         help="Seconds between samples (default: 1)")
    command.add_argument("--pose", metavar="NAME", help="Also inspect one saved named pose")
    command.add_argument("--broker-url", help="Broker HTTPS origin")
    command.add_argument("--no-browser", action="store_true", help="Print the device login URL")
    command.add_argument("--reauth", action="store_true",
                         help="Sign in again, even if a saved login or WC_ACCESS_TOKEN exists")
    command.add_argument("--verbose", action="store_true",
                         help="Show LiveKit warnings and the full status JSON")
    return command


def print_status(number: int, count: int, status: dict) -> None:
    ages = status.get("age_s") or {}
    age_text = ", ".join(f"{name}={age:.2f}s" for name, age in ages.items()) or "no messages"
    if not status.get("fresh"):
        print(f"[{number}/{count}] ROS feedback stale ({age_text})")
        return

    joints = status["joints"]
    gripper = status["gripper"]
    control = status["control"]
    positions = ", ".join(f"{position:.3f}" for position in joints["position_rad"])
    print(f"[{number}/{count}] fresh ({age_text})")
    print(f"  joints rad: [{positions}]")
    print(f"  gripper opening: {gripper['opening']:.3f}; enabled: {gripper['enabled']}")
    print(f"  mode: {control['mode']}; active: {control['active']}; fault: {control['fault'] or 'none'}")


async def main(argv: list[str] | None = None) -> None:
    command = parser()
    args = command.parse_args(argv)
    # Broker grants expire after ten minutes; let a new run obtain a new grant.
    if (args.count - 1) * args.interval >= 540:
        command.error("sampling duration must be under nine minutes; run the example again")

    async with WorldCompute(broker_url=args.broker_url) as wc:
        if args.reauth or not wc.access_token:
            await wc.login(open_browser=not args.no_browser, force=args.reauth)
        cells = await wc.cells()
        selected = (next((cell for cell in cells if cell["id"] == args.cell), None)
                    if args.cell else next((cell for cell in cells if cell.get("online")), None))
        if selected is None:
            raise ControlsError(f"Cell {args.cell!r} is not granted to this account" if args.cell
                                else "No online cells are granted to this account")
        if not selected.get("online"):
            raise ControlsError(f"Cell {selected['id']!r} is offline")

        print(f"Cell: {selected['id']} ({selected['name']})")
        async with wc.cell(selected["id"], access="observe") as cell:
            info = await cell.info()
            print(f"Device: {info['device_id']} ({info['model']}); calibrated: {info['calibrated']}")
            names = await cell.poses()
            print("Saved poses:", ", ".join(names) if names else "(none)")
            if args.pose:
                print("Saved pose:", json.dumps(await cell.get_pose(args.pose), indent=2))

            for number in range(1, args.count + 1):
                status = await cell.status()
                if args.verbose:
                    print(f"[{number}/{args.count}] Status:", json.dumps(status, indent=2))
                else:
                    print_status(number, args.count, status)
                if number < args.count:
                    await asyncio.sleep(args.interval)


if __name__ == "__main__":
    with livekit_console_logs(verbose="--verbose" in sys.argv[1:]):
        try:
            asyncio.run(main())
        except ControlsError as error:
            raise SystemExit(str(error)) from error
        except KeyboardInterrupt:
            print("\nStopped.")
