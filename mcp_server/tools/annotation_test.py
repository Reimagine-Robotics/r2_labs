"""Tests for the annotation tools, against a signature-enforcing SDK client."""

import asyncio
import json
from collections.abc import Iterator
from unittest import mock

import numpy as np
import pytest
from mcp import types as mcp_types
from mcp.server.fastmcp import exceptions

from r2_labs.mcp_server import server
from r2_labs.mcp_server.tools import annotation
from r2_labs.sdk import client, rpc_api

_HEIGHT, _WIDTH = 40, 60


async def _passthrough_run_sdk(ctx, fn, *args, **kwargs):
  del ctx
  return fn(*args, **kwargs)


@pytest.fixture(name="robot")
def _robot() -> Iterator[mock.MagicMock]:
  robot = mock.MagicMock()
  robot.visual_trajectory_recording = mock.create_autospec(
      client.VisualRecordingClient, instance=True
  )
  robot.visual_trajectory_library = mock.create_autospec(
      client.VisualTrajectoryLibraryClient, instance=True
  )
  robot.visual_trajectory_recording.get_frame.return_value = (
      rpc_api.GetVisualRecordingFrameResponse(
          rgb=np.zeros((_HEIGHT, _WIDTH, 3), dtype=np.uint8)
      )
  )
  with (
      mock.patch.object(server, "get_robot", return_value=robot),
      mock.patch.object(server, "run_sdk", _passthrough_run_sdk),
  ):
    yield robot


def _call(tool, **kwargs):
  return asyncio.run(tool(ctx=mock.MagicMock(), **kwargs))


def _segments(robot: mock.MagicMock, masks: np.ndarray) -> None:
  robot.visual_trajectory_recording.segment_recording.return_value = (
      rpc_api.SegmentVisualRecordingResponse(segmentation_mask=masks)
  )


def test_preview_converts_clicks_to_pixels_and_names_the_visual_trajectory(
    robot,
):
  mask = np.zeros((1, _HEIGHT, _WIDTH), dtype=bool)
  mask[0, :10, :15] = True
  _segments(robot, mask)

  content = _call(
      annotation.preview_mask,
      visual_trajectory_name="pick",
      clicks=[
          annotation.Click(frame=12, x=500, y=1000),
          annotation.Click(frame=12, x=0, y=250, on_object=False),
      ],
  )

  call = robot.visual_trajectory_recording.segment_recording.call_args.kwargs
  # [frame, y, x] in pixels; the far edge clamps to the last pixel.
  assert call["positive_points"][0].tolist() == [[12, _HEIGHT - 1, 30]]
  assert call["negative_points"][0].tolist() == [[12, 10, 0]]
  assert (call["start_frame"], call["end_frame"]) == (12, 12)
  # The robot refuses if someone opened another visual trajectory since.
  assert call["name"] == "pick"
  assert isinstance(content[0], mcp_types.ImageContent)
  assert json.loads(content[1].text) == {
      "success": True,
      "frame": 12,
      "mask_share": 0.0625,
  }
  robot.visual_trajectory_library.update_object.assert_not_called()


def test_mask_object_saves_the_masks_over_the_stretch(robot):
  masks = np.zeros((3, _HEIGHT, _WIDTH), dtype=bool)
  masks[:2, 5, 5] = True
  _segments(robot, masks)

  result = _call(
      annotation.mask_object,
      visual_trajectory_name="pick",
      object_id="nut",
      start_frame=12,
      end_frame=14,
      clicks=[annotation.Click(frame=13, x=100, y=100)],
  )

  robot.visual_trajectory_library.update_object.assert_called_once_with(
      "pick", "nut", masks=masks, start_idx=12, end_idx=14
  )
  assert json.loads(result[-1].text) == {
      "success": True,
      "object_id": "nut",
      "frames": [12, 14],
      "masked_frames": "12-13",
      "pictures_of_frames": [12, 13, 14],
  }
  # A picture of each of the first, middle and last frames.
  assert [item.type for item in result[:-1]] == ["image"] * 3
  # Every frame is read before masking, which checks the buffer is "pick".
  calls = [call[0] for call in robot.visual_trajectory_recording.mock_calls]
  assert calls[-1] == "segment_recording"


def test_mask_object_refuses_clicks_outside_the_stretch(robot):
  with pytest.raises(exceptions.ToolError, match=r"clicks on frames \[15\]"):
    _call(
        annotation.mask_object,
        visual_trajectory_name="pick",
        object_id="nut",
        start_frame=12,
        end_frame=14,
        clicks=[annotation.Click(frame=15, x=100, y=100)],
    )
  robot.visual_trajectory_recording.segment_recording.assert_not_called()


def test_a_robot_refusal_is_reported_as_data(robot):
  robot.visual_trajectory_recording.segment_recording.return_value = (
      rpc_api.SegmentVisualRecordingResponse(
          segmentation_mask=np.zeros((0, 0, 0), dtype=bool),
          error="'pick' was replaced by another trajectory opened elsewhere.",
      )
  )
  content = _call(
      annotation.preview_mask,
      visual_trajectory_name="pick",
      clicks=[annotation.Click(frame=12, x=100, y=100)],
  )

  # Reported as data, like the server's other tools.
  result = json.loads(content[0].text)
  assert result["success"] is False
  assert "replaced by another trajectory" in result["error"]


def test_open_lists_objects_and_held_tool_in_whole_recording_frames(robot):
  # A trimmed copy keeping frames 10-19 of a 20-frame recording.
  nut_masks = np.zeros((3, _HEIGHT, _WIDTH), dtype=bool)
  nut_masks[1:] = True
  current_tool = [""] * 20
  current_tool[13:15] = ["id-nut"] * 2
  robot.visual_trajectory_recording.load_from_saved.return_value = (
      rpc_api.LoadVisualTrajectoryIntoBufferResponse(
          success=True,
          current_tool=current_tool,
          object_mapping={
              "id-nut": rpc_api.VisualTrajectoryObjectEntry(
                  disp_name="nut",
                  start_idx=12,
                  end_idx=14,
                  reference_type=rpc_api.VisualReference.OBJECT,
                  masks=nut_masks,
              )
          },
          num_frames=20,
          active_start=10,
          active_end=19,
          snapshot_available=True,
      )
  )

  result = json.loads(
      _call(
          annotation.open_visual_trajectory_for_annotation,
          visual_trajectory_name="pick",
      )
  )

  assert result == {
      "success": True,
      "frames": [10, 19],
      "reset_available": True,
      "objects": [
          {
              "id": "id-nut",
              "name": "nut",
              "frames": [12, 14],
              "masked_frames": "13-14",
          }
      ],
      "held_tool": [{"id": "id-nut", "frames": "13-14"}],
  }
