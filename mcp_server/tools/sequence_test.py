"""Tests that the sequence tools compose valid steps and refuse bad ones."""

import asyncio
import json
from unittest import mock

import pytest

from r2_labs.mcp_server import server
from r2_labs.mcp_server.tools import sequence
from r2_labs.sdk import rpc_api, sequence_steps

_LIBRARY = sequence._Library(
    skills={
        "trajectory": {
            "open_latch": sequence._Skill("open_latch", "Opens it.", True),
            "press_flat": sequence._Skill("press_flat", "Relative.", False),
        },
        "visual_trajectory": {},
        "visual_pose": {},
    },
    objects={"build_plate": "A plate."},
)


class _FakeSequenceClient:
  """The robot's sequence, kept in memory with a revision counter."""

  def __init__(self) -> None:
    self.sequence = rpc_api.Sequence()
    # Another screen saves between a tool's read and its replace.
    self.edited_elsewhere_after_read = False

  def get(self) -> rpc_api.Sequence:
    read = self.sequence
    if self.edited_elsewhere_after_read:
      self.sequence = rpc_api.Sequence(revision=read.revision + 1)
    return read

  def replace(
      self, revision: int, steps: list[rpc_api.SequenceStep]
  ) -> rpc_api.SequenceResponse:
    if revision != self.sequence.revision:
      return rpc_api.SequenceResponse(
          sequence=self.sequence, error="changed", error_code="conflict"
      )
    self.sequence = rpc_api.Sequence(revision=revision + 1, steps=steps)
    return rpc_api.SequenceResponse(sequence=self.sequence)


async def _passthrough_run_sdk(ctx, fn, *args, **kwargs):
  del ctx
  return fn(*args, **kwargs)


@pytest.fixture
def robot_sequence() -> _FakeSequenceClient:
  return _FakeSequenceClient()


def _run(robot_sequence: _FakeSequenceClient, tool, **kwargs) -> dict:
  robot = mock.MagicMock()
  robot.sequence = robot_sequence
  with (
      mock.patch.object(server, "get_robot", return_value=robot),
      mock.patch.object(server, "run_sdk", _passthrough_run_sdk),
      mock.patch.object(sequence, "_load_library", return_value=_LIBRARY),
  ):
    return json.loads(asyncio.run(tool(ctx=mock.MagicMock(), **kwargs)))


def _add(robot_sequence: _FakeSequenceClient, *specs, **kwargs) -> dict:
  return _run(
      robot_sequence,
      sequence.add_sequence_steps,
      steps=[sequence.StepSpec(**spec) for spec in specs],
      **kwargs,
  )


def test_step_kinds_cover_every_sequence_behaviour():
  assert (
      set(sequence._BEHAVIOUR_TYPE.values()) == rpc_api.SEQUENCE_BEHAVIOUR_TYPES
  )


def test_added_steps_run_on_this_robot_at_the_requested_position(
    robot_sequence,
):
  _add(robot_sequence, {"kind": "trajectory", "name": "open_latch"})
  result = _add(
      robot_sequence,
      {"kind": "wait_for_object", "object_names": ["build_plate"]},
      position=1,
  )

  assert [s["kind"] for s in result["steps"]] == [
      "wait_for_object",
      "trajectory",
  ]
  assert robot_sequence.sequence.steps[1].host is None


@pytest.mark.parametrize(
    "spec",
    [
        {"kind": "trajectory", "name": "wipe_bed"},
        {"kind": "trajectory", "name": "press_flat", "motion": "skip_to_end"},
        {"kind": "wait_for_object", "object_names": ["spool"]},
        {"kind": "trajectory", "name": "open_latch", "seconds": 10},
        {"kind": "hold", "object_names": ["build_plate"]},
        {"kind": "hold", "motion": "full"},
    ],
)
def test_invalid_steps_are_refused_without_saving(robot_sequence, spec):
  with pytest.raises(ValueError):
    _add(robot_sequence, spec)
  assert robot_sequence.sequence.revision == 0


def test_an_edit_based_on_a_stale_read_is_refused(robot_sequence):
  robot_sequence.edited_elsewhere_after_read = True
  with pytest.raises(ValueError, match="Call get_sequence"):
    _add(robot_sequence, {"kind": "hold"})
  assert robot_sequence.sequence.steps == []


def test_motion_on_another_robots_step_is_refused(robot_sequence):
  step = sequence_steps.trajectory("recorded_there", host="other-robot")
  robot_sequence.sequence = rpc_api.Sequence(steps=[step])

  with pytest.raises(ValueError, match="other-robot"):
    _run(
        robot_sequence,
        sequence.update_sequence_step,
        step_id=step.id,
        motion="full",
    )


def test_steps_are_moved_updated_and_removed_by_id(robot_sequence):
  _add(
      robot_sequence,
      {"kind": "trajectory", "name": "open_latch"},
      {"kind": "hold"},
  )
  latch_id, hold_id = (s.id for s in robot_sequence.sequence.steps)

  _run(robot_sequence, sequence.move_sequence_step, step_id=hold_id, position=1)
  _run(
      robot_sequence,
      sequence.update_sequence_step,
      step_id=latch_id,
      motion="skip_to_end",
  )
  result = _run(
      robot_sequence, sequence.remove_sequence_steps, step_ids=[hold_id]
  )

  assert result["steps"] == [
      {
          "position": 1,
          "step_id": latch_id,
          "kind": "trajectory",
          "name": "open_latch",
          "motion": "skip_to_end",
      }
  ]


def test_a_step_that_only_goes_to_its_start_says_so(robot_sequence):
  step = rpc_api.SequenceStep(
      "trajectory_motion",
      {"trajectory_name": "open_latch", "motion_type": "GO_TO_START"},
      id="a",
  )
  robot_sequence.sequence = rpc_api.Sequence(steps=[step])

  result = _run(robot_sequence, sequence.get_sequence)

  assert result["steps"][0]["motion"] == "go_to_start_only"
