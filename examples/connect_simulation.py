"""Discover and connect to one GPU simulation; read state and saved poses."""

from __future__ import annotations

import argparse
import asyncio

import httpx

from worldcompute import ControlsError, RuntimeSelection, WorldCompute
from worldcompute._console import livekit_console_logs
from worldcompute.quickstart import _print_status


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    command.add_argument("--cell", default="yam-sim", help="Explicit cell ID (default: yam-sim)")
    command.add_argument("--host", default="gpu-pc", help="Explicit host ID (default: gpu-pc)")
    command.add_argument("--configuration", default="yam-simulation",
                         help="Explicit configuration ID (default: yam-simulation)")
    command.add_argument("--target", default="simulation", help="Explicit target ID (default: simulation)")
    command.add_argument("--control", action="store_true",
                         help="Claim and release the control slot; still send no motion")
    command.add_argument("--broker-url", help="Broker HTTPS origin")
    command.add_argument("--no-browser", action="store_true", help="Print the device login URL")
    command.add_argument("--reauth", action="store_true", help="Replace the saved login")
    command.add_argument("--verbose", action="store_true", help="Show full state and LiveKit warnings")
    return command


async def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    with livekit_console_logs(verbose=args.verbose):
        async with WorldCompute(broker_url=args.broker_url) as wc:
            if args.reauth or not wc.access_token:
                await wc.login(open_browser=not args.no_browser, force=args.reauth)
            selection = RuntimeSelection.from_discovery(
                await wc.discover(version=2), cell_id=args.cell, host_id=args.host,
                configuration_id=args.configuration, target_id=args.target)
            print(f"Selected: {selection.host_id}/{selection.cell_id}/"
                  f"{selection.configuration_id}/{selection.target_id}")
            print(f"Configuration revision: {selection.configuration_revision}")
            print(f"Runtime: {selection.runtime_id}")
            access = "control" if args.control else "observe"
            async with wc.connect(selection, access=access) as cell:
                print(f"Connected: simulation; access: {cell.access}")
                status = await cell.status()
                _print_status(status, verbose=args.verbose)
                if status.get("fresh") is not True:
                    raise ControlsError("Simulation feedback is stale")
                names = await cell.poses()
                print("Saved poses:", ", ".join(names) if names else "(none)")
            print("Disconnected. No motion requested.")


def run() -> None:
    try:
        asyncio.run(main())
    except (ControlsError, ValueError) as error:
        raise SystemExit(str(error)) from None
    except httpx.RequestError:
        raise SystemExit("Could not reach World Compute; check the connection and broker URL.") from None
    except KeyboardInterrupt:
        raise SystemExit("Stopped.") from None


if __name__ == "__main__":
    run()
