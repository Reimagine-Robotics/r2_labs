"""Behaviour execution, perception queries, and apriltag detection."""

import json
from typing import Sequence

from mcp.server.fastmcp import Context

from r2_labs.mcp_server import serialization, server
from r2_labs.sdk import rpc_api


async def _execute_behaviour(
    ctx: Context,
    future: object,
) -> str:
  """Await a behaviour future and serialize the result."""
  result = await server.run_sdk(ctx, future.result)  # type: ignore[union-attr]
  return json.dumps(serialization.serialize(result))


@server.mcp.tool()
async def execute_trajectory(
    trajectory_name: str,
    ctx: Context,
    timeout_seconds: float | None = 30.0,
    speed: float = 1.0,
    motion_type: str = "FULL",
    static_gripper: bool = False,
    go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
    go_to_start_first: bool = True,
) -> str:
  """Execute a named trajectory from the trajectory library.

  Args:
    trajectory_name: name of the trajectory to execute.
    timeout_seconds: max seconds to wait for completion.
    speed: multiple of the standard rate; 1.0 replays a FULL motion as
      recorded. For a go-to it multiplies the arm's standard pace.
    motion_type: FULL, GO_TO_START, or GO_TO_END.
    static_gripper: whether to keep the gripper static during motion.
    go_to_timeout_seconds: the longest a GO_TO_START / GO_TO_END move, or the
      move to the start before a FULL replay, may take before it fails.
    go_to_start_first: whether a FULL replay first moves to the trajectory's
      start pose. Ignored for a relative trajectory.
  """
  robot = server.get_robot(ctx)
  mt = server.parse_enum(rpc_api.TrajectoryMotionType, motion_type)
  future = await server.run_sdk(
      ctx,
      robot.arm.trajectory_motion,
      trajectory_name=trajectory_name,
      timeout=timeout_seconds,
      speed=speed,
      motion_type=mt,
      static_gripper=static_gripper,
      go_to_timeout_seconds=go_to_timeout_seconds,
      go_to_start_first=go_to_start_first,
  )
  return await _execute_behaviour(ctx, future)


@server.mcp.tool()
async def execute_visual_trajectory(
    visual_trajectory_name: str,
    ctx: Context,
    timeout_seconds: float | None = 30.0,
    static_gripper: bool = False,
    motion_type: str = "FULL",
    go_to_start_first: bool = True,
) -> str:
  """Execute a named visual trajectory.

  The result's `visual_motion_report` says what each visual match saw.

  Args:
    visual_trajectory_name: name of the visual trajectory to execute.
    timeout_seconds: max seconds to wait for completion.
    static_gripper: whether to keep the gripper static during motion.
    motion_type: FULL, GO_TO_START, or GO_TO_END.
    go_to_start_first: whether a FULL replay first servos to the first frame.
      Ignored when the object isn't in view in the first frame.
  """
  robot = server.get_robot(ctx)
  mt = server.parse_enum(rpc_api.TrajectoryMotionType, motion_type)
  future = await server.run_sdk(
      ctx,
      robot.arm.visual_trajectory_motion,
      visual_trajectory_name=visual_trajectory_name,
      timeout=timeout_seconds,
      static_gripper=static_gripper,
      motion_type=mt,
      go_to_start_first=go_to_start_first,
  )
  return await _execute_behaviour(ctx, future)


@server.mcp.tool()
async def execute_visual_pose_motion(
    visual_pose_name: str,
    ctx: Context,
    timeout_seconds: float | None = 30.0,
    speed: float = 1.0,
    go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
) -> str:
  """Execute a named visual pose motion.

  Args:
    visual_pose_name: name of the visual pose to execute.
    timeout_seconds: max seconds to wait for completion.
    speed: multiplies the arm's standard pace.
    go_to_timeout_seconds: the longest the move may take before it fails.
  """
  robot = server.get_robot(ctx)
  future = await server.run_sdk(
      ctx,
      robot.arm.visual_pose_motion,
      visual_pose_name=visual_pose_name,
      timeout=timeout_seconds,
      speed=speed,
      go_to_timeout_seconds=go_to_timeout_seconds,
  )
  return await _execute_behaviour(ctx, future)


@server.mcp.tool()
async def execute_learned_behavior(
    model_id: str,
    ctx: Context,
    timeout_seconds: float | None = None,
    task: str = "",
) -> str:
  """Execute a learned behaviour model.

  Args:
    model_id: ID of the trained model to execute on the robot's multi-model
      server, which loads it first if needed while the robot holds still.
    timeout_seconds: max seconds to wait for completion.
    task: per-step language instruction for lerobot VLA policies. Empty
      falls back to the server's --cfg.default_task and is ignored when the
      server reports wire_format='bc'.
  """
  robot = server.get_robot(ctx)
  arm = server.get_arm(ctx)
  query = rpc_api.ExecuteLearnedBehaviorQuery(
      model_id=model_id,
      timeout_seconds=timeout_seconds,
      task=task,
  )
  future = await server.run_sdk(
      ctx,
      robot.behaviour.execute_learned_behavior,
      query=query,
      timeout=timeout_seconds,
      arm=arm,
  )
  return await _execute_behaviour(ctx, future)


@server.mcp.tool()
async def can_see_object(
    object_names: Sequence[str],
    ctx: Context,
    timeout_seconds: float = 30.0,
) -> str:
  """Check if any of the specified objects are visible to the robot.

  Args:
    object_names: names of objects to look for.
    timeout_seconds: max seconds to wait for detection.
  """
  robot = server.get_robot(ctx)
  result = await server.run_sdk(
      ctx,
      robot.query.can_see_object,
      object_names=object_names,
      timeout_seconds=timeout_seconds,
  )
  return json.dumps(serialization.serialize(result))


@server.mcp.tool()
async def detect_apriltags(
    ctx: Context,
    camera: str = "WRIST",
    tag_size: float | None = None,
) -> str:
  """Detect AprilTags in a camera image.

  Args:
    camera: camera to use — WRIST, SCENE_LEFT, or SCENE_RIGHT.
    tag_size: physical tag size in meters, or None for default.
  """
  robot = server.get_robot(ctx)
  camera_type = server.parse_enum(rpc_api.CameraType, camera)
  result = await server.run_sdk(
      ctx,
      robot.detect_apriltags_from_camera,
      camera=camera_type,
      tag_size=tag_size,
  )
  return json.dumps(serialization.serialize(result))
