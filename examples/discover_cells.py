"""List granted cells, declared configurations, and target readiness over HTTPS.

Run from this checkout after installing it in the active environment::

    python examples/discover_cells.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from typing import Any

import httpx

from worldcompute import ControlsError, WorldCompute


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(
        description="List World Compute cell configurations and target readiness")
    command.add_argument("--broker-url", help="Broker HTTPS origin")
    command.add_argument("--no-browser", action="store_true", help="Print the device login URL")
    command.add_argument("--reauth", action="store_true",
                         help="Sign in again, even if a saved login or WC_ACCESS_TOKEN exists")
    command.add_argument("--json", action="store_true", help="Print the full discovery snapshot as JSON")
    command.add_argument("--version", type=int, choices=(1, 2), default=2,
                         help="Discovery contract: 2 includes runtime readiness; 1 is static inventory (default: 2)")
    return command


def print_discovery(snapshot: dict[str, Any]) -> None:
    """Show catalog reachability separately from each execution target's readiness."""
    cells = snapshot["cells"]
    if not cells:
        print("No cells are granted to this account.")
        return

    for cell in cells:
        print(f"Cell: {cell['id']} ({cell['name']}); access: {cell['access']}")
        if not cell["sources"]:
            print("  No host bindings configured.")
        for source in cell["sources"]:
            if source["status"] == "unavailable":
                print(f"  Host: {source['host_id']}; catalog: unavailable ({source['reason']})")
                continue
            print(f"  Host: {source['host_id']}; catalog: ok")
            if not source["configurations"]:
                print("    No configurations advertised.")
            for configuration in source["configurations"]:
                print(f"    Configuration: {configuration['id']} ({configuration['name']})")
                for target in configuration["execution_targets"]:
                    readiness = target["readiness"]
                    print(f"      Target: {target['id']}; readiness: {readiness['state']} "
                          f"({readiness['reason']})")
                    if snapshot['schema_version'] == 2:
                        print(f"        Configuration revision: {readiness['configuration_revision']}")
                        age = 'unobserved' if readiness['age_s'] is None else f"{readiness['age_s']:.3f}s"
                        print(f"        Observation: {readiness['observed_at'] or 'none'}; age: {age}; "
                              f"fresh: {str(readiness['fresh']).lower()}; max age: {readiness['max_age_s']}s")
                        print(f"        Runtime: {readiness['runtime_id'] or 'unobserved'}; admission: not_reserved")
                        checks = readiness['checks']
                        descriptions = (f"{name}={'unobserved' if value is None else str(value).lower()}"
                                        for name, value in checks.items())
                        print('        Checks: ' + '; '.join(descriptions))


async def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    async with WorldCompute(broker_url=args.broker_url) as wc:
        if args.reauth or not wc.access_token:
            # Keep JSON stdout usable even when a first sign-in needs instructions.
            output = contextlib.redirect_stdout(sys.stderr) if args.json else contextlib.nullcontext()
            with output:
                await wc.login(physical=False, open_browser=not args.no_browser, force=args.reauth)
        snapshot = await wc.discover(version=args.version)
        if args.json:
            print(json.dumps(snapshot, indent=2))
        else:
            print_discovery(snapshot)


def run() -> None:
    try:
        asyncio.run(main())
    except ControlsError as error:
        raise SystemExit(str(error)) from None
    except httpx.RequestError:
        raise SystemExit("Could not reach World Compute; check the connection and broker URL.") from None
    except ValueError as error:
        raise SystemExit(str(error)) from None
    except KeyboardInterrupt:
        raise SystemExit("Stopped.") from None


if __name__ == "__main__":
    run()
