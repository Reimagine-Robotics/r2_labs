"""Tests that sequence steps are built in the shape each behaviour takes."""

import math

import pytest

from r2_labs.sdk import rpc_api, sequence_steps

Step = rpc_api.SequenceStep


@pytest.mark.parametrize(
    "step, behaviour_type, request_data",
    [
        (
            sequence_steps.trajectory("wave"),
            "trajectory_motion",
            {
                "trajectory_name": "wave",
                "motion_type": "FULL",
                "go_to_start_first": True,
            },
        ),
        (
            sequence_steps.visual_trajectory("open_latch", "skip_to_end"),
            "visual_trajectory_motion",
            {
                "visual_trajectory_name": "open_latch",
                "motion_type": "GO_TO_END",
            },
        ),
        (
            sequence_steps.visual_pose("look_at_bed"),
            "visual_pose_motion",
            {"visual_pose_name": "look_at_bed"},
        ),
        (
            sequence_steps.wait_for_object(["cup"]),
            "wait_for_object",
            {"object_names": ["cup"], "timeout_seconds": 10.0},
        ),
        (sequence_steps.hold(), "hold_still", {"timeout_seconds": 5.0}),
    ],
)
def test_steps_take_each_behaviours_request_shape(
    step, behaviour_type, request_data
):
  assert step.behaviour_type == behaviour_type
  assert step.request_data == request_data
  assert step.behaviour_type in rpc_api.SEQUENCE_BEHAVIOUR_TYPES
  assert step.id
  assert step.host is None


@pytest.mark.parametrize("motion", ["go_to_start_first", "full", "skip_to_end"])
def test_a_motion_reads_back_as_set(motion):
  assert (
      sequence_steps.get_motion(sequence_steps.trajectory("wave", motion))
      == motion
  )
  changed = sequence_steps.with_motion(
      sequence_steps.trajectory("wave"), motion
  )
  assert sequence_steps.get_motion(changed) == motion


def test_a_step_with_nothing_to_play_has_no_motion_or_library_entry():
  assert sequence_steps.get_motion(sequence_steps.hold()) is None
  assert sequence_steps.get_library_name(sequence_steps.hold()) is None


def test_changing_the_motion_keeps_the_other_request_fields():
  step = Step(
      "trajectory_motion",
      {
          "trajectory_name": "wave",
          "motion_type": "FULL",
          "go_to_start_first": True,
          "static_gripper": True,
      },
      id="a",
  )

  changed = sequence_steps.with_motion(step, "skip_to_end")

  assert changed.id == "a"
  assert sequence_steps.get_library_name(changed) == "wave"
  assert changed.request_data == {
      "trajectory_name": "wave",
      "motion_type": "GO_TO_END",
      "static_gripper": True,
  }


def test_changing_the_timeout_keeps_the_other_request_fields():
  step = sequence_steps.wait_for_object(["cup"])

  changed = sequence_steps.with_timeout(step, 3)

  assert changed.id == step.id
  assert changed.request_data == {"object_names": ["cup"], "timeout_seconds": 3}


@pytest.mark.parametrize(
    "build",
    [
        lambda: sequence_steps.hold(0),
        lambda: sequence_steps.hold(math.nan),
        lambda: sequence_steps.wait_for_object([]),
        lambda: sequence_steps.wait_for_object("cup"),  # type: ignore[arg-type]
        lambda: sequence_steps.with_motion(sequence_steps.hold(), "full"),
        lambda: sequence_steps.with_timeout(sequence_steps.hold(), math.inf),
        lambda: sequence_steps.with_timeout(
            sequence_steps.trajectory("wave"), 3
        ),
        lambda: sequence_steps.trajectory(
            "wave", "GO_TO_END"  # type: ignore[arg-type]
        ),
        lambda: sequence_steps.visual_trajectory(
            "open_latch", "GO_TO_END"  # type: ignore[arg-type]
        ),
        lambda: sequence_steps.with_motion(
            sequence_steps.trajectory("wave"),
            "GO_TO_END",  # type: ignore[arg-type]
        ),
    ],
)
def test_invalid_steps_are_refused(build):
  with pytest.raises(ValueError):
    build()


def test_a_step_copied_from_history_passes_with_all_its_fields():
  step = Step(
      "visual_trajectory_motion",
      {
          "visual_trajectory_name": "open_latch",
          "motion_type": "GO_TO_START",
          "speed": 1.5,
          "static_gripper": True,
          "rgb_mask_type": next(
              iter(rpc_api.VisualTrajectoryRgbMaskType.__members__)
          ),
          "max_applied_force": None,
          "a_field_from_an_older_release": 1,
      },
      id="a",
  )

  sequence_steps.check(step)


@pytest.mark.parametrize(
    "behaviour_type, request_data, message",
    [
        ("teleport", {}, "cannot run in a sequence"),
        ("trajectory_motion", {}, "trajectory_name must be a non-empty"),
        (
            "trajectory_motion",
            {"trajectory_name": "wave", "motion_type": "SIDEWAYS"},
            "motion_type must be one of",
        ),
        (
            "trajectory_motion",
            {"trajectory_name": "wave", "speed": "fast"},
            "speed must be a number",
        ),
        (
            "trajectory_motion",
            {"trajectory_name": "wave", "speed": 0},
            "speed must be positive",
        ),
        (
            "trajectory_motion",
            {"trajectory_name": "wave", "go_to_start_first": "yes"},
            "go_to_start_first must be true or false",
        ),
        ("wait_for_object", {"object_names": [""]}, "object_names"),
        ("hold_still", {"timeout_seconds": -1}, "timeout_seconds"),
    ],
)
def test_check_names_the_field_a_behaviour_refuses(
    behaviour_type, request_data, message
):
  with pytest.raises(ValueError, match=message):
    sequence_steps.check(Step(behaviour_type, request_data, id="a"))
