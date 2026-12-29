"""Builds and checks the steps of a robot's sequence.

A step is an `rpc_api.SequenceStep`: which behaviour to run, and its settings.
Build one here rather than by hand, then save the sequence with
`robot.sequence.replace()`, which checks each step again.
"""

import dataclasses
import enum
import math
import typing
import uuid
import warnings
from typing import Any, Literal

from r2_labs.sdk import rpc_api

# How a trajectory or visual trajectory step runs: go_to_start_first moves to
# the recording's start and plays it; full plays it from wherever the arm is;
# skip_to_end moves straight to its end pose.
Motion = Literal["go_to_start_first", "full", "skip_to_end"]

# The kinds of step that play a recording, which is all a motion applies to.
_MOTION_TYPES = ("trajectory_motion", "visual_trajectory_motion")

# The kinds of step that wait or hold for a time.
_TIMEOUT_TYPES = ("wait_for_object", "hold_still")

# The library entry each kind of step runs, by the setting naming it.
_NAME_FIELD = {
    "trajectory_motion": "trajectory_name",
    "visual_trajectory_motion": "visual_trajectory_name",
    "visual_pose_motion": "visual_pose_name",
}

# The query each kind of step's settings are built into when it runs.
_QUERY_TYPE: dict[str, type] = {
    "trajectory_motion": rpc_api.TrajectoryMotionQuery,
    "visual_trajectory_motion": rpc_api.VisualTrajectoryMotionQuery,
    "visual_pose_motion": rpc_api.VisualPoseMotionQuery,
    "wait_for_object": rpc_api.WaitForObjectQuery,
    "hold_still": rpc_api.HoldStillQuery,
}


def trajectory(
    trajectory_name: str,
    motion: Motion = "go_to_start_first",
    host: str | None = None,
) -> rpc_api.SequenceStep:
  """A step that plays a recorded trajectory."""
  return _new(
      "trajectory_motion",
      {"trajectory_name": trajectory_name, **_motion_settings(motion)},
      host,
  )


def visual_trajectory(
    visual_trajectory_name: str,
    motion: Motion = "go_to_start_first",
    host: str | None = None,
) -> rpc_api.SequenceStep:
  """A step that plays a visual trajectory, guided by the wrist camera."""
  return _new(
      "visual_trajectory_motion",
      {
          "visual_trajectory_name": visual_trajectory_name,
          **_motion_settings(motion),
      },
      host,
  )


def visual_pose(
    visual_pose_name: str, host: str | None = None
) -> rpc_api.SequenceStep:
  """A step that moves to a visual pose, guided by the wrist camera."""
  return _new(
      "visual_pose_motion", {"visual_pose_name": visual_pose_name}, host
  )


def wait_for_object(
    object_names: list[str],
    timeout_seconds: float = 10.0,
    host: str | None = None,
) -> rpc_api.SequenceStep:
  """A step that waits until any of the objects is in view, or gives up."""
  return _new(
      "wait_for_object",
      {"object_names": object_names, "timeout_seconds": timeout_seconds},
      host,
  )


def hold(
    timeout_seconds: float = 5.0, host: str | None = None
) -> rpc_api.SequenceStep:
  """A step that holds the arm still."""
  return _new("hold_still", {"timeout_seconds": timeout_seconds}, host)


def check(step: rpc_api.SequenceStep) -> None:
  """Raises ValueError naming the first setting the step's behaviour refuses.

  The behaviour's own query is the schema, so a step copied from a ticket
  passes with all its settings. The libraries are not checked, since a step
  may name an entry that lives on another robot.
  """
  if step.behaviour_type not in rpc_api.SEQUENCE_BEHAVIOUR_TYPES:
    raise ValueError(f"{step.behaviour_type!r} cannot run in a sequence")
  data = step.request_data
  if not isinstance(data, dict):
    raise ValueError("request_data must be a dict")
  name_field = _NAME_FIELD.get(step.behaviour_type)
  if name_field and not _is_name(data.get(name_field)):
    raise ValueError(f"{name_field} must be a non-empty string")
  if step.behaviour_type == "wait_for_object":
    names = data.get("object_names")
    if (
        not isinstance(names, list)
        or not names
        or not all(map(_is_name, names))
    ):
      raise ValueError("object_names must be a non-empty list of names")
    seconds = data.get("timeout_seconds")
    if seconds is not None and not _is_positive_seconds(seconds):
      raise ValueError("timeout_seconds must be positive and finite")
  if step.behaviour_type == "hold_still" and not _is_positive_seconds(
      data.get("timeout_seconds")
  ):
    raise ValueError("timeout_seconds must be positive and finite")
  _check_behaviour_query(step.behaviour_type, data)


def get_library_name(step: rpc_api.SequenceStep) -> str | None:
  """The library entry the step runs, for the kinds that run one."""
  field = _NAME_FIELD.get(step.behaviour_type)
  return (step.request_data or {}).get(field) if field else None


def get_motion(step: rpc_api.SequenceStep) -> Motion | None:
  """How a trajectory or visual trajectory step runs.

  None for other kinds, and for a step that only goes to the start pose.
  """
  if step.behaviour_type not in _MOTION_TYPES:
    return None
  data = step.request_data or {}
  if data.get("motion_type") == "GO_TO_END":
    return "skip_to_end"
  if data.get("motion_type", "FULL") != "FULL":
    return None
  if data.get("go_to_start_first") is False:
    return "full"
  return "go_to_start_first"


def with_motion(
    step: rpc_api.SequenceStep, motion: Motion
) -> rpc_api.SequenceStep:
  """The step, run with `motion`; its other settings are kept."""
  if step.behaviour_type not in _MOTION_TYPES:
    raise ValueError(f"motion does not apply to a {step.behaviour_type} step")
  data = dict(step.request_data or {})
  data.pop("go_to_start_first", None)
  changed = dataclasses.replace(
      step, request_data={**data, **_motion_settings(motion)}
  )
  check(changed)
  return changed


def with_timeout(
    step: rpc_api.SequenceStep, timeout_seconds: float
) -> rpc_api.SequenceStep:
  """The step, with `timeout_seconds`; its other settings are kept."""
  if step.behaviour_type not in _TIMEOUT_TYPES:
    raise ValueError(
        f"timeout_seconds does not apply to a {step.behaviour_type} step"
    )
  changed = dataclasses.replace(
      step,
      request_data={
          **(step.request_data or {}),
          "timeout_seconds": timeout_seconds,
      },
  )
  check(changed)
  return changed


def _new(
    behaviour_type: str, request_data: dict[str, Any], host: str | None
) -> rpc_api.SequenceStep:
  step = rpc_api.SequenceStep(
      behaviour_type, request_data, host, str(uuid.uuid4())
  )
  check(step)
  return step


def _motion_settings(motion: Motion) -> dict[str, Any]:
  motions = typing.get_args(Motion)
  if motion not in motions:
    raise ValueError(f"motion must be one of {list(motions)}")
  if motion == "skip_to_end":
    return {"motion_type": "GO_TO_END"}
  return {"motion_type": "FULL", "go_to_start_first": motion != "full"}


def _is_positive_seconds(seconds: Any) -> bool:
  return (
      isinstance(seconds, (int, float))
      and not isinstance(seconds, bool)
      and math.isfinite(seconds)
      and seconds > 0
  )


def _is_name(name: Any) -> bool:
  return isinstance(name, str) and bool(name)


def _check_behaviour_query(
    behaviour_type: str, request_data: dict[str, Any]
) -> None:
  """Builds the behaviour's query from the settings it has, so it checks them.

  Settings the query doesn't have, such as those of an older release, are
  ignored. Enum settings are read by name, as a ticket records them, and number
  and true/false settings are checked by type, which a dataclass doesn't do.
  """
  query_type = _QUERY_TYPE[behaviour_type]
  hints = typing.get_type_hints(query_type)
  fields: dict[str, Any] = {}
  for field in dataclasses.fields(query_type):
    if field.name not in request_data:
      continue
    value = request_data[field.name]
    hint = hints[field.name]
    allowed = typing.get_args(hint) or (hint,)
    if value is None and type(None) in allowed:
      pass
    elif bool in allowed:
      if not isinstance(value, bool):
        raise ValueError(f"{field.name} must be true or false")
    elif float in allowed or int in allowed:
      if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field.name} must be a number")
    elif isinstance(hint, type) and issubclass(hint, enum.Enum):
      if not isinstance(value, str) or value not in hint.__members__:
        names = ", ".join(hint.__members__)
        raise ValueError(f"{field.name} must be one of {names}")
      value = hint[value]
    fields[field.name] = value
  try:
    with warnings.catch_warnings():
      warnings.simplefilter("ignore", DeprecationWarning)
      query_type(**fields)
  except TypeError as e:
    raise ValueError(str(e)) from None
