"""Friendly command-line sign-in, discovery, and ordinary Python scripts."""

from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import json
import os
import sys

import httpx

from . import RuntimeSelection, WorldCompute
from ._console import livekit_console_logs
from .scripting import Script, ScriptStopped, run_script
from .session import ControlsError


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(prog="worldcompute", allow_abbrev=False,
                                     description="Run simple Python robot programs on World Compute.")
    try:
        version = importlib.metadata.version("worldcompute")
    except importlib.metadata.PackageNotFoundError:
        version = "source checkout"
    command.add_argument("--version", action="version", version=f"worldcompute {version}")
    commands = command.add_subparsers(dest="command", required=True)
    login = commands.add_parser("login", help="Sign in once; later commands reuse the saved login", allow_abbrev=False)
    cells = commands.add_parser("cells", help="List cells, configurations, and readiness", allow_abbrev=False)
    run = commands.add_parser("run", help="Run a Python file with an already-connected robot", allow_abbrev=False,
                              description="Run a Python file with a connected robot. Pass script arguments after --.")
    for subcommand in (login, cells, run):
        subcommand.add_argument("--broker-url", help="Broker HTTPS origin (or WC_BROKER_URL)")
        subcommand.add_argument("--no-browser", action="store_true", help="Print the sign-in URL without opening a browser")
        subcommand.add_argument("--reauth", action="store_true", help="Replace the saved sign-in")
        subcommand.add_argument("--verbose", action="store_true", help="Show LiveKit diagnostic logs")
    cells.add_argument("--json", action="store_true", help="Print the complete discovery response")
    run.add_argument("file", metavar="FILE.py", help="Python script containing robot commands")
    run.add_argument("--cell", default="yam-sim", help="Cell ID (default: yam-sim)")
    run.add_argument("--host", default="gpu-pc", help="Host ID (default: gpu-pc)")
    run.add_argument("--configuration", default="yam-simulation", help="Configuration ID (default: yam-simulation)")
    run.add_argument("--target", default="simulation", help="Simulation target ID (default: simulation)")
    return command


def _print_cells(snapshot: dict) -> None:
    if not snapshot["cells"]:
        print("No cells are available to this account.")
    for cell in snapshot["cells"]:
        print(f"{cell['id']} ({cell['name']}) · {cell['access']}")
        for source in cell["sources"]:
            if source["status"] != "ok":
                print(f"  {source['host_id']}: catalog unavailable")
                continue
            for configuration in source["configurations"]:
                for target in configuration["execution_targets"]:
                    readiness = target["readiness"]
                    print(f"  {source['host_id']} / {configuration['id']} / {target['id']}: "
                          f"{readiness['state']} ({readiness['reason']})")


async def execute(argv: list[str] | None = None) -> None:
    """Parse and execute one CLI operation; help and file checks need no network."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    script_arguments = []
    if "--" in arguments:
        boundary = arguments.index("--")
        script_arguments, arguments = arguments[boundary + 1:], arguments[:boundary]
    command = parser()
    args = command.parse_args(arguments)
    if script_arguments and args.command != "run":
        command.error("Arguments after -- are only supported by worldcompute run")
    script = None
    if args.command == "run":
        try:
            script = Script.load(args.file, script_arguments)
        except (OSError, ValueError) as error:
            command.error(str(error))
        except SyntaxError as error:
            command.error(f"{error.filename}:{error.lineno}: {error.msg}")
    broker_url = args.broker_url or os.environ.get("WC_BROKER_URL") or "https://api.worldcompute.org"
    with livekit_console_logs(verbose=args.verbose):
        async with WorldCompute(broker_url=broker_url) as wc:
            await wc.login(open_browser=not args.no_browser, force=args.reauth)
            if args.command == "login":
                print("Signed in to World Compute. Future commands reuse this login.")
                return
            snapshot = await wc.discover(version=2)
            if args.command == "cells":
                if args.json:
                    print(json.dumps(snapshot, indent=2))
                else:
                    _print_cells(snapshot)
                return
            assert script is not None
            selection = RuntimeSelection.from_discovery(
                snapshot, cell_id=args.cell, host_id=args.host,
                configuration_id=args.configuration, target_id=args.target)
            async with wc.connect(selection, access="control") as robot:
                if (await robot.status()).get("fresh") is not True:
                    raise ControlsError("Simulation feedback is stale; the script was not started")
                print(f"Connected to {selection.cell_id}. Running {script.path.name}.", flush=True)
                await run_script(script, robot)
            print("Finished. Control released.")


def main(argv: list[str] | None = None) -> int:
    """Console entry point; script exceptions retain their Python traceback."""
    try:
        asyncio.run(execute(argv))
    except (KeyboardInterrupt, ScriptStopped):
        print("Stopped.", file=sys.stderr)
        return 130
    except ControlsError as error:
        print(f"worldcompute: {error}", file=sys.stderr)
        return 1
    except httpx.RequestError:
        print("worldcompute: Could not reach World Compute. Check your connection and broker URL.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
