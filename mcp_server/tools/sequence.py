"""Tools for composing the robot's sequence from what it has been taught.

The agent proposes; the person runs. None of these tools moves the robot.
"""

import dataclasses
import json
from collections.abc import Callable
from typing import Any, Literal

import pydantic
from mcp.server.fastmcp import Context

from r2_labs.mcp_server import server
from r2_labs.rpc import client as rpc_client
from r2_labs.sdk import client as sdk_client
from r2_labs.sdk import rpc_api, sequence_steps

StepKind = Literal[
    "trajectory", "visual_trajectory", "visual_pose", "wait_for_object", "hold"
]
Motion = sequence_steps.Motion

_BEHAVIOUR_TYPE: dict[str, str] = {
    "trajectory": "trajectory_motion",
    "visual_trajectory": "visual_trajectory_motion",
    "visual_pose": "visual_pose_motion",
    "wait_for_object": "wait_for_object",
    "hold": "hold_still",
}
_KIND = {behaviour: kind for kind, behaviour in _BEHAVIOUR_TYPE.items()}
_SPEC_FIELDS: dict[str, tuple[str, ...]] = {
    "trajectory": ("name", "motion"),
    "visual_trajectory": ("name", "motion"),
    "visual_pose": ("name",),
    "wait_for_object": ("object_names", "seconds"),
    "hold": ("seconds",),
}


class StepSpec(pydantic.BaseModel):
  """A step to add. Which fields apply depends on `kind`."""

  kind: StepKind
  name: str | None = pydantic.Field(
      default=None,
      description="Library name, for trajectory, visual_trajectory and"
      " visual_pose steps.",
  )
  object_names: list[str] | None = pydantic.Field(
      default=None,
      description="Objects to wait for, for wait_for_object; the step finishes"
      " when any one of them is in view.",
  )
  seconds: float | None = pydantic.Field(
      default=None,
      description="Give-up time for wait_for_object (default 10), or how long"
      " to hold still for hold (default 5).",
  )
  motion: Motion | None = pydantic.Field(
      default=None,
      description="How a trajectory or visual_trajectory runs:"
      " go_to_start_first (default) moves to the recording's start and plays"
      " it; full plays it from wherever the arm is; skip_to_end moves straight"
      " to its end pose.",
  )


@dataclasses.dataclass(frozen=True)
class _Skill:
  name: str
  description: str
  # Whether it can go to its start or end pose (absolute or camera-guided).
  has_fixed_endpoints: bool


@dataclasses.dataclass(frozen=True)
class _Library:
  """What the robot has been taught, by step kind."""

  skills: dict[str, dict[str, _Skill]]
  objects: dict[str, str]

  def to_json(self) -> dict[str, Any]:
    catalog: dict[str, Any] = {
        kind: [
            {
                "name": s.name,
                "description": s.description,
                **({} if s.has_fixed_endpoints else {"motion": "full only"}),
            }
            for s in skills.values()
        ]
        for kind, skills in self.skills.items()
    }
    catalog["objects"] = [
        {"name": name, "description": description}
        for name, description in self.objects.items()
    ]
    return catalog


def _load_library(robot: sdk_client.Robot) -> _Library:
  trajectories = robot.trajectory_library.list_entries().trajectories
  visual_trajectories = (
      robot.visual_trajectory_library.list_entries().visual_trajectories
  )
  visual_poses = robot.visual_pose_library.list_entries().poses
  objects = robot.object_library.list_entries().objects
  return _Library(
      skills={
          "trajectory": {
              t.name: _Skill(
                  t.name,
                  t.description,
                  t.trajectory_type == rpc_api.TrajectoryType.JOINT_ABSOLUTE,
              )
              for t in trajectories
          },
          "visual_trajectory": {
              t.name: _Skill(t.name, t.description, True)
              for t in visual_trajectories
          },
          "visual_pose": {
              p.name: _Skill(p.name, p.description, True) for p in visual_poses
          },
      },
      objects={o.name: o.description for o in objects},
  )


def _skill(library: _Library, kind: str, name: str | None) -> _Skill:
  if not name:
    raise ValueError(f"a {kind} step needs a name")
  skill = library.skills[kind].get(name)
  if skill is None:
    known = ", ".join(library.skills[kind]) or "none"
    raise ValueError(
        f"no {kind} named {name!r} in the library (known: {known}). If the"
        " robot has not been taught this yet, tell the person instead of"
        " substituting something else."
    )
  return skill


def _check_motion(skill: _Skill, kind: str, motion: Motion) -> None:
  if motion != "full" and not skill.has_fixed_endpoints:
    raise ValueError(
        f"{kind} {skill.name!r} is relative to where the arm is, so it can"
        " only run with motion 'full'"
    )


def _build_step(spec: StepSpec, library: _Library) -> rpc_api.SequenceStep:
  """Validate a spec against the library and build a step for this robot."""
  for field in spec.model_dump(exclude={"kind"}, exclude_none=True):
    if field not in _SPEC_FIELDS[spec.kind]:
      raise ValueError(f"{field} does not apply to a {spec.kind} step")
  if spec.kind in ("trajectory", "visual_trajectory"):
    skill = _skill(library, spec.kind, spec.name)
    motion: Motion = spec.motion or (
        "go_to_start_first" if skill.has_fixed_endpoints else "full"
    )
    _check_motion(skill, spec.kind, motion)
    if spec.kind == "trajectory":
      return sequence_steps.trajectory(skill.name, motion)
    return sequence_steps.visual_trajectory(skill.name, motion)
  if spec.kind == "visual_pose":
    return sequence_steps.visual_pose(
        _skill(library, spec.kind, spec.name).name
    )
  if spec.kind == "wait_for_object":
    unknown = [n for n in spec.object_names or [] if n not in library.objects]
    if unknown:
      known = ", ".join(library.objects) or "none"
      raise ValueError(f"unknown objects {unknown} (known: {known})")
    if spec.seconds is None:
      return sequence_steps.wait_for_object(spec.object_names or [])
    return sequence_steps.wait_for_object(spec.object_names or [], spec.seconds)
  if spec.seconds is None:
    return sequence_steps.hold()
  return sequence_steps.hold(spec.seconds)


def _describe_step(position: int, step: rpc_api.SequenceStep) -> dict:
  """The step as the agent reads it: position, id, and what it does."""
  kind = _KIND.get(step.behaviour_type, step.behaviour_type)
  data = step.request_data or {}
  view: dict[str, Any] = {
      "position": position,
      "step_id": step.id,
      "kind": kind,
  }
  if step.host is not None:
    view["robot"] = step.host
  name = sequence_steps.get_library_name(step)
  if name is not None:
    view["name"] = name
  motion = sequence_steps.get_motion(step)
  if motion is not None:
    view["motion"] = motion
  elif data.get("motion_type") == "GO_TO_START":
    view["motion"] = "go_to_start_only"
  if kind == "wait_for_object":
    view["object_names"] = data.get("object_names")
  if kind in ("wait_for_object", "hold"):
    view["seconds"] = data.get("timeout_seconds")
  return view


def _describe(sequence: rpc_api.Sequence) -> str:
  return json.dumps(
      {
          "steps": [
              _describe_step(i + 1, step)
              for i, step in enumerate(sequence.steps)
          ]
      }
  )


def _index_of(sequence: rpc_api.Sequence, step_id: str) -> int:
  for i, step in enumerate(sequence.steps):
    if step.id == step_id:
      return i
  raise ValueError(
      f"no step {step_id!r} in the sequence; the person may have removed it."
      " Call get_sequence and re-check before editing."
  )


def _check_position(position: int, upper: int) -> int:
  """Convert a 1-based position, allowing 1..upper, to a list index."""
  if not 1 <= position <= upper:
    raise ValueError(f"position must be between 1 and {upper}")
  return position - 1


async def _read(ctx: Context) -> rpc_api.Sequence:
  robot = server.get_robot(ctx)
  try:
    return await server.run_sdk(ctx, robot.sequence.get)
  except rpc_client.RpcRemoteError as e:
    raise ValueError(
        f"the robot could not read its sequence ({e}). If its software"
        " predates sequences kept on the robot, it needs updating."
    ) from None


Edit = Callable[[rpc_api.Sequence], list[rpc_api.SequenceStep]]


async def _edit(ctx: Context, edit: Edit) -> str:
  """Read the sequence, apply `edit`, and replace it at the revision read."""
  sequence = await _read(ctx)
  steps = edit(sequence)
  robot = server.get_robot(ctx)
  result = await server.run_sdk(
      ctx, robot.sequence.replace, sequence.revision, steps
  )
  if result.error_code == "conflict":
    raise ValueError(
        "not applied: the sequence changed since it was read. Call"
        " get_sequence to see the current steps."
    )
  if result.error_code is not None:
    raise ValueError(f"not applied: {result.error}")
  return _describe(result.sequence)


@server.mcp.tool()
async def list_sequence_building_blocks(ctx: Context) -> str:
  """List what the robot has been taught, for composing a sequence.

  Returns trajectories, visual trajectories and visual poses (each with its
  description: what it does, where it starts and ends, what it needs first),
  and the objects a wait_for_object step can wait for. Read the descriptions,
  not just the names, before choosing steps.
  """
  robot = server.get_robot(ctx)
  library = await server.run_sdk(ctx, _load_library, robot)
  return json.dumps(library.to_json())


@server.mcp.tool()
async def get_sequence(ctx: Context) -> str:
  """Show the robot's sequence: its steps in order, with their ids."""
  return _describe(await _read(ctx))


@server.mcp.tool()
async def add_sequence_steps(
    steps: list[StepSpec], ctx: Context, position: int | None = None
) -> str:
  """Add steps to the robot's sequence. Does not run anything.

  Args:
    steps: the steps to add, in order.
    position: 1-based position the first new step takes; the rest follow it.
      Omit to append to the end.
  """
  robot = server.get_robot(ctx)
  library = await server.run_sdk(ctx, _load_library, robot)
  new_steps = [_build_step(spec, library) for spec in steps]

  def add(sequence: rpc_api.Sequence) -> list[rpc_api.SequenceStep]:
    current = list(sequence.steps)
    at = (
        len(current)
        if position is None
        else _check_position(position, len(current) + 1)
    )
    current[at:at] = new_steps
    return current

  return await _edit(ctx, add)


@server.mcp.tool()
async def remove_sequence_steps(step_ids: list[str], ctx: Context) -> str:
  """Remove steps from the robot's sequence by id.

  Args:
    step_ids: ids from get_sequence.
  """

  def remove(sequence: rpc_api.Sequence) -> list[rpc_api.SequenceStep]:
    for step_id in step_ids:
      _index_of(sequence, step_id)
    return [s for s in sequence.steps if s.id not in step_ids]

  return await _edit(ctx, remove)


@server.mcp.tool()
async def move_sequence_step(step_id: str, position: int, ctx: Context) -> str:
  """Move one step to a new 1-based position in the robot's sequence.

  Args:
    step_id: id from get_sequence.
    position: where the step ends up, counting from 1.
  """

  def move(sequence: rpc_api.Sequence) -> list[rpc_api.SequenceStep]:
    current = list(sequence.steps)
    step = current.pop(_index_of(sequence, step_id))
    current.insert(_check_position(position, len(sequence.steps)), step)
    return current

  return await _edit(ctx, move)


@server.mcp.tool()
async def update_sequence_step(
    step_id: str,
    ctx: Context,
    motion: Motion | None = None,
    seconds: float | None = None,
) -> str:
  """Change how a step runs, keeping what it runs.

  To swap which skill a step uses, remove it and add the new one instead.

  Args:
    step_id: id from get_sequence.
    motion: for trajectory and visual_trajectory steps: go_to_start_first,
      full, or skip_to_end.
    seconds: for wait_for_object (give-up time) and hold (duration) steps.
  """
  robot = server.get_robot(ctx)
  library = await server.run_sdk(ctx, _load_library, robot)

  def update(sequence: rpc_api.Sequence) -> list[rpc_api.SequenceStep]:
    index = _index_of(sequence, step_id)
    step = sequence.steps[index]
    kind = _KIND.get(step.behaviour_type, step.behaviour_type)
    if motion is not None:
      if kind not in ("trajectory", "visual_trajectory"):
        raise ValueError(f"motion does not apply to a {kind} step")
      # This robot can only check its own library for a fixed end pose.
      if step.host is not None:
        raise ValueError(
            f"this step runs on {step.host}; change its motion from a screen"
            " connected to that robot"
        )
      if kind == "trajectory":
        _check_motion(
            _skill(library, kind, sequence_steps.get_library_name(step)),
            kind,
            motion,
        )
      step = sequence_steps.with_motion(step, motion)
    if seconds is not None:
      if kind not in ("wait_for_object", "hold"):
        raise ValueError(f"seconds does not apply to a {kind} step")
      step = sequence_steps.with_timeout(step, seconds)
    current = list(sequence.steps)
    current[index] = step
    return current

  return await _edit(ctx, update)
