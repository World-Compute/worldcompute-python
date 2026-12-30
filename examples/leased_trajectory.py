"""Source preview: python examples/leased_trajectory.py (requires session backend)."""

from worldcompute import Cell, YAM


def main() -> None:
    cell = Cell(config="yam-simulation", robots=[YAM(name="arm")])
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
