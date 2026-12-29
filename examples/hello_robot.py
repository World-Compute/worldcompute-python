"""Run with: worldcompute run examples/hello_robot.py --cell yam-sim"""

# The CLI supplies robot and keeps one connection for this whole script.
robot.move_joints([0, 34, 45, -23, 11, 6], degrees=True, duration_s=2)
robot.move_gripper(0.8)
robot.move_joints([20, 34, 45, -23, 11, 6], degrees=True, duration_s=2)
