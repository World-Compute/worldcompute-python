"""Source preview: python examples/leased_trajectory.py (requires session backend)."""

from worldcompute import Cell, Mode, YAM


def main() -> None:
    cell = Cell(robots=(YAM(name="arm"),), mode=Mode.SIM, playground=True)
    # The link is printed while preparing. Enter only after simulation readiness
    # and the authenticated playground observer's camera are confirmed.
    with cell.lease() as session:
        (arm,) = session.robots
        waypoints = [
            [0, 34, 45, -23, 11, 6],
            [20, 34, 45, -23, 11, 6],
            [0, 34, 45, -23, 11, 6],
        ]
        for joints in waypoints:
            arm.move_joints(joints, degrees=True, duration_s=3)


if __name__ == "__main__":
    main()
