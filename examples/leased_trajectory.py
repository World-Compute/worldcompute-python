"""Source preview: python examples/leased_trajectory.py (requires session backend)."""

from dataclasses import dataclass

from worldcompute import Cell, YAM, YAMSimulationConfig, register_config


@dataclass(frozen=True)
class TrajectoryConfig(YAMSimulationConfig):
    """A reusable local preset for the host's existing YAM simulation."""

    robots: tuple[YAM, ...] = (YAM(name="trajectory-arm"),)


def main() -> None:
    config = register_config("trajectory-demo", TrajectoryConfig())
    cell = Cell(config=config)
    with cell.lease(target="simulation") as session:
        (arm,) = session.robots
        # The terminal prints the session link even while the cell is preparing.
        # Continue after its authenticated playground observer receives video.
        session.open_playground(wait=True, timeout=120)

        waypoints = [
            [0, 34, 45, -23, 11, 6],
            [20, 34, 45, -23, 11, 6],
            [0, 34, 45, -23, 11, 6],
        ]
        for joints in waypoints:
            arm.move_joints(joints, degrees=True, duration_s=3)


if __name__ == "__main__":
    main()
