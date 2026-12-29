"""Edit commands() and run: one connection, simple commands, GPU simulation."""

import asyncio
import uuid

from worldcompute import CellSession, ControlsError, RuntimeSelection, WorldCompute
from worldcompute._console import livekit_console_logs


async def commands(robot: CellSession) -> None:
    """Your program: each move waits for confirmed completion and keeps holding."""
    saved = "demo-" + uuid.uuid4().hex  # A new pose each run; existing poses stay intact.

    await robot.move_joints([0, 34.31, 45, -22.79, 11.43, 6], degrees=True)
    await robot.move_gripper(0.8)  # 0 = closed, 1 = open.
    await robot.save_pose(saved)
    print(f"Saved: {saved}")

    await robot.move_joints([20, 34.31, 45, -22.79, 11.43, 6], degrees=True)
    await robot.move_to_pose(saved)
    print("Returned to the saved pose. Holding.")


async def main() -> None:
    async with WorldCompute(broker_url="https://api.worldcompute.org") as wc:
        await wc.login()  # Reuses your saved sign-in.
        selection = RuntimeSelection.from_discovery(
            await wc.discover(version=2),
            host_id="gpu-pc", cell_id="yam-sim",
            configuration_id="yam-simulation", target_id="simulation",
        )
        async with wc.connect(selection, access="control") as robot:
            if (await robot.status()).get("fresh") is not True:
                raise ControlsError("Simulation feedback is stale.")
            print("Connected to yam-sim.")
            await commands(robot)
        print("Control released.")


if __name__ == "__main__":
    try:
        with livekit_console_logs(verbose=False):
            asyncio.run(main())
    except (ControlsError, ValueError) as error:
        raise SystemExit(str(error)) from None
    except KeyboardInterrupt:
        raise SystemExit("Stopped.") from None
