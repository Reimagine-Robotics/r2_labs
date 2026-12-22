"""Walkthrough of TCP payload estimation and gravity compensation.

uv run python r2_labs/examples/scripts/payload_compensation.py --hostname <robot>
"""

import time

from absl import app, flags

from r2_labs import client as r2client
from r2_labs import rpc_api

FLAGS = flags.FLAGS

flags.DEFINE_string(
    "hostname",
    "localhost",
    "Hostname of the robot running the RPC API service.",
)


def main(_) -> None:
  robot = r2client.Robot(
      f"tcp://{FLAGS.hostname}:{rpc_api.DEFAULT_PORT}",
      query_server_address=f"tcp://{FLAGS.hostname}:{rpc_api.DEFAULT_QUERY_PORT}",
      training_server_address=(
          f"tcp://{FLAGS.hostname}:{rpc_api.DEFAULT_MODEL_TRAINER_PORT}"
      ),
  )

  # 1. Clear payload, open gripper, and position arm around the object in TEACH.
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.READY)
  robot.set_payload(0.0)
  robot.behaviour.open_gripper().result()
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.TEACH)
  input(
      "Position the arm around the object in TEACH, then press Enter to grasp..."
  )

  # 2. Close the gripper in READY mode.
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.READY)
  robot.behaviour.close_gripper().result()

  # 3. Lift in TEACH mode (uncompensated).
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.TEACH)
  input(
      "Lift the object in TEACH (uncompensated), then press Enter to weigh..."
  )

  # 4. Hold in READY, estimate payload mass with a gentle wiggle, and apply it.
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.READY)
  time.sleep(0.3)
  lifted_joints = robot.raw_robot.get_proprio_data().joint_positions
  resp = robot.estimate_payload(apply=True)
  print(
      f"Estimated payload: {resp.mass_kg:.3f} kg (applied={resp.applied}, error={resp.error})"
  )

  # 5. Move in TEACH mode (compensated).
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.TEACH)
  input("Move the arm in TEACH (compensated), then press Enter to move back...")

  # 6. Move back to the lifted pose in READY (joint mode) with payload active.
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.READY)
  assert lifted_joints is not None
  robot.behaviour.go_to_joints(configuration=lifted_joints).result()

  # 7. Set the object down in TEACH, then open gripper and clear payload.
  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.TEACH)
  input(
      "Set the object down in TEACH, then press Enter to release and clear..."
  )

  robot.exec_mode.set_execution_mode(rpc_api.ExecutionMode.READY)
  robot.behaviour.open_gripper().result()
  robot.set_payload(0.0)
  print(f"Active payload: {robot.get_payload().mass_kg:.3f} kg")


if __name__ == "__main__":
  app.run(main)
