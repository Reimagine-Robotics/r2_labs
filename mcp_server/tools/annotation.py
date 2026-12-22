"""Annotation tools: mask objects in a visual trajectory and check the result.

The robot has one annotation buffer, shared with the workspace. Masking reads
frames from it, so a visual trajectory must be opened before it is masked, and
the robot refuses to mask once someone else opens a different one.
"""

import json
import uuid
from collections.abc import Sequence
from typing import Protocol

import numpy as np
import pydantic
from mcp import types as mcp_types
from mcp.server import fastmcp
from mcp.server.fastmcp import exceptions
from PIL import Image, ImageDraw

from r2_labs.mcp_server import serialization, server
from r2_labs.sdk import rpc_api

_CLICK_SCALE = 1000
_IMAGE_WIDTH = 480
_MASK_COLOUR = (255, 60, 60)
_MASK_OPACITY = 0.45
_CLICK_COLOUR = (30, 200, 60)
_RIGHT_CLICK_COLOUR = (255, 30, 30)
_MARKER_RADIUS = 6
_CROSS_WIDTH = 3


class Click(pydantic.BaseModel):
  """A click on one frame, as in the annotation workspace."""

  frame: int = pydantic.Field(description="Frame number, as in the workspace.")
  x: float = pydantic.Field(
      ge=0, le=_CLICK_SCALE, description="0 is the left edge, 1000 the right."
  )
  y: float = pydantic.Field(
      ge=0, le=_CLICK_SCALE, description="0 is the top edge, 1000 the bottom."
  )
  on_object: bool = pydantic.Field(
      default=True,
      description=(
          "False for a right-click, which marks something to keep out of the"
          " mask."
      ),
  )


class _Outcome(Protocol):
  success: bool
  error: str | None


class _Refused(Exception):
  """The robot refused. Reported to the agent as data, like the server's other
  tools; invalid input raises a ToolError instead."""


def _refusal(action: str, error: object) -> str:
  return json.dumps({"success": False, "error": f"{action} failed: {error}"})


def _refusal_if_failed(response: _Outcome, action: str) -> str | None:
  return None if response.success else _refusal(action, response.error)


def _segment_points(
    clicks: list[Click], height: int, width: int
) -> tuple[list[np.ndarray], list[np.ndarray]]:
  """Positive and negative points as the robot takes them: [[frame, y, x]]."""
  positive, negative = [], []
  for click in clicks:
    x = min(int(click.x / _CLICK_SCALE * width), width - 1)
    y = min(int(click.y / _CLICK_SCALE * height), height - 1)
    point = np.array([[click.frame, y, x]], dtype=np.int32)
    (positive if click.on_object else negative).append(point)
  return positive, negative


async def _segment(
    ctx: fastmcp.Context,
    visual_trajectory_name: str,
    clicks: list[Click],
    start_frame: int,
    end_frame: int,
) -> tuple[np.ndarray, np.ndarray]:
  """Masks for frames start_frame..end_frame from clicks inside that range,
  and the image of the first click's frame."""
  if not any(click.on_object for click in clicks):
    raise exceptions.ToolError("at least one click must be on the object")
  outside = [c.frame for c in clicks if not start_frame <= c.frame <= end_frame]
  if outside:
    raise exceptions.ToolError(
        f"clicks on frames {outside} are outside frames"
        f" {start_frame}-{end_frame}"
    )
  rgb = await _buffer_frame(ctx, clicks[0].frame)
  positive, negative = _segment_points(clicks, *rgb.shape[:2])
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_recording.segment_recording,
      positive_points=positive,
      negative_points=negative,
      start_frame=start_frame,
      end_frame=end_frame,
      name=visual_trajectory_name,
  )
  if response.error:
    raise _Refused(_refusal("masking", response.error))
  return response.segmentation_mask, rgb


async def _buffer_frame(ctx: fastmcp.Context, frame: int) -> np.ndarray:
  """The RGB image of a frame in the annotation buffer."""
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx, robot.visual_trajectory_recording.get_frame, frame
  )
  if response.rgb is None:
    raise _Refused(
        _refusal(
            f"reading frame {frame}",
            "it is not in the visual trajectory open for annotation",
        )
    )
  return response.rgb


def _draw(
    rgb: np.ndarray, mask: np.ndarray, clicks: Sequence[Click] = ()
) -> mcp_types.ImageContent:
  """A downscaled JPEG of a frame with the mask shaded and clicks marked."""
  shaded = rgb.astype(float)
  shaded[mask] = (
      shaded[mask] * (1 - _MASK_OPACITY)
      + np.array(_MASK_COLOUR) * _MASK_OPACITY
  )
  picture = Image.fromarray(shaded.astype(np.uint8))
  height = round(picture.height * _IMAGE_WIDTH / picture.width)
  picture = picture.resize((_IMAGE_WIDTH, height))
  canvas = ImageDraw.Draw(picture)
  for click in clicks:
    x = click.x / _CLICK_SCALE * picture.width
    y = click.y / _CLICK_SCALE * picture.height
    left, right = x - _MARKER_RADIUS, x + _MARKER_RADIUS
    top, bottom = y - _MARKER_RADIUS, y + _MARKER_RADIUS
    if click.on_object:
      canvas.ellipse((left, top, right, bottom), fill=_CLICK_COLOUR)
    else:
      for line in ((left, top, right, bottom), (left, bottom, right, top)):
        canvas.line(line, fill=_RIGHT_CLICK_COLOUR, width=_CROSS_WIDTH)
  return mcp_types.ImageContent(
      type="image",
      data=serialization.encode_image(np.asarray(picture)),
      mimeType="image/jpeg",
  )


def _frame_ranges(frames: list[int]) -> str:
  """Frame numbers as compact ranges, e.g. "3-7, 9"."""
  ranges: list[list[int]] = []
  for frame in frames:
    if ranges and frame == ranges[-1][1] + 1:
      ranges[-1][1] = frame
    else:
      ranges.append([frame, frame])
  return ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges)


@server.mcp.tool()
async def open_visual_trajectory_for_annotation(
    visual_trajectory_name: str, ctx: fastmcp.Context
) -> str:
  """Open a visual trajectory for masking, as the annotation workspace does.

  Call this before preview_mask, mask_object and reset_annotation. There is
  one annotation buffer on the robot, shared with the person's workspace:
  opening replaces whatever is open there, and discards a new recording
  that was not saved. If the person may have another visual trajectory
  open, ask them first. If someone opens another one later, masking fails
  until this one is reopened.

  Opening sets the point that reset_annotation returns to.

  Args:
    visual_trajectory_name: name of the visual trajectory.

  Returns:
    JSON: the kept frames, whether reset is available, each object's id,
    name, frames and masked frames, and the held tool's frames. Frame numbers
    in every annotation tool are the whole recording's, even for a trimmed
    copy, as in the workspace.
  """
  robot = server.get_robot(ctx)
  loaded = await server.run_sdk(
      ctx,
      robot.visual_trajectory_recording.load_from_saved,
      visual_trajectory_name,
  )
  if not loaded.success:
    return _refusal(
        f"opening '{visual_trajectory_name}'", "it could not be loaded"
    )
  return json.dumps(
      {
          "success": True,
          "frames": [loaded.active_start, loaded.active_end],
          "reset_available": loaded.snapshot_available,
          "objects": [
              {
                  "id": object_id,
                  "name": obj.disp_name,
                  "frames": [obj.start_idx, obj.end_idx],
                  "masked_frames": _frame_ranges(
                      (
                          np.flatnonzero(obj.masks.any(axis=(1, 2)))
                          + obj.start_idx
                      ).tolist()
                  ),
              }
              for object_id, obj in loaded.object_mapping.items()
          ],
          "held_tool": [
              {
                  "id": object_id,
                  "frames": _frame_ranges(
                      [
                          frame
                          for frame, held in enumerate(loaded.current_tool)
                          if held == object_id
                      ]
                  ),
              }
              for object_id in sorted(set(loaded.current_tool) - {""})
          ],
      }
  )


@server.mcp.tool()
async def add_annotation_object(
    visual_trajectory_name: str,
    object_name: str,
    start_frame: int,
    end_frame: int,
    ctx: fastmcp.Context,
) -> str:
  """Add an object to mask, with no masks yet.

  An object outside a trimmed copy's frames is kept, but not used until the
  trim covers it, as in the workspace.

  Args:
    visual_trajectory_name: name of the visual trajectory.
    object_name: what the person calls it, e.g. "nut".
    start_frame: first frame the object is used on.
    end_frame: last frame the object is used on, inclusive.

  Returns:
    JSON with the new object's id, which the other tools take.
  """
  object_id = str(uuid.uuid4())
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_library.add_object_entry,
      visual_trajectory_name=visual_trajectory_name,
      visual_trajectory_object_id=object_id,
      start_idx=start_frame,
      end_idx=end_frame,
      reference_type=rpc_api.VisualReference.OBJECT,
      disp_name=object_name,
  )
  if refusal := _refusal_if_failed(response, f"adding '{object_name}'"):
    return refusal
  return json.dumps(
      {
          "success": True,
          "object_id": object_id,
          "name": object_name,
          "frames": [start_frame, end_frame],
      }
  )


@server.mcp.tool()
async def delete_annotation_object(
    visual_trajectory_name: str, object_id: str, ctx: fastmcp.Context
) -> str:
  """Delete an object, its masks and any held-tool span it has.

  Args:
    visual_trajectory_name: name of the visual trajectory.
    object_id: the object's id.
  """
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_library.delete_object_entry,
      visual_trajectory_name=visual_trajectory_name,
      visual_trajectory_object_id=object_id,
  )
  if refusal := _refusal_if_failed(response, f"deleting {object_id}"):
    return refusal
  return json.dumps({"success": True, "deleted_object_id": object_id})


@server.mcp.tool()
async def preview_mask(
    visual_trajectory_name: str, clicks: list[Click], ctx: fastmcp.Context
) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
  """Show the mask some clicks make on one frame, without saving anything.

  Use it to check clicks before mask_object, e.g. that the mask covers the
  whole object and has not crept onto a shadow or a neighbour.

  Args:
    visual_trajectory_name: a visual trajectory that is open for
      annotation.
    clicks: clicks on the object, and right-clicks on what to keep out, all
      on the one frame to mask.

  Returns:
    The frame with the mask shaded red, clicks as green dots and right-clicks
    as red crosses, then JSON with the share of the frame the mask covers.
  """
  frames = {click.frame for click in clicks}
  if len(frames) != 1:
    raise exceptions.ToolError(
        f"clicks must all be on one frame, not {sorted(frames)}"
    )
  (frame,) = frames
  try:
    masks, rgb = await _segment(
        ctx, visual_trajectory_name, clicks, frame, frame
    )
  except _Refused as refused:
    return [mcp_types.TextContent(type="text", text=str(refused))]
  mask = masks[0]
  return [
      _draw(rgb, mask, clicks),
      mcp_types.TextContent(
          type="text",
          text=json.dumps(
              {
                  "success": True,
                  "frame": frame,
                  "mask_share": round(float(mask.mean()), 4),
              }
          ),
      ),
  ]


@server.mcp.tool()
async def mask_object(
    visual_trajectory_name: str,
    object_id: str,
    start_frame: int,
    end_frame: int,
    clicks: list[Click],
    ctx: fastmcp.Context,
) -> list[mcp_types.TextContent | mcp_types.ImageContent]:
  """Mask an object over a stretch of frames from clicks, and save it.

  Like the workspace's Segment range: the clicks are tracked through every
  frame of the stretch, the object's frames become the stretch, and its
  previous masks are replaced.

  Args:
    visual_trajectory_name: a visual trajectory that is open for
      annotation.
    object_id: the object's id.
    start_frame: first frame to mask.
    end_frame: last frame to mask, inclusive.
    clicks: clicks on frames inside the stretch; one or two marked frames
      are usually enough.

  Returns:
    Pictures of the first, middle and last frames of the stretch with the
    saved mask shaded red, to check it followed the object, then JSON with
    the frames that got a mask.
  """
  shown = sorted({start_frame, (start_frame + end_frame) // 2, end_frame})
  try:
    # Read before masking, which checks the buffer still holds this visual
    # trajectory, so the pictures are of it and nothing is saved on failure.
    pictures = [await _buffer_frame(ctx, frame) for frame in shown]
    masks, _ = await _segment(
        ctx, visual_trajectory_name, clicks, start_frame, end_frame
    )
  except _Refused as refused:
    return [mcp_types.TextContent(type="text", text=str(refused))]
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_library.update_object,
      visual_trajectory_name,
      object_id,
      masks=masks,
      start_idx=start_frame,
      end_idx=end_frame,
  )
  if refusal := _refusal_if_failed(response, f"saving masks of {object_id}"):
    return [mcp_types.TextContent(type="text", text=refusal)]
  pictures_with_mask = [
      _draw(rgb, masks[frame - start_frame])
      for frame, rgb in zip(shown, pictures)
  ]
  return pictures_with_mask + [
      mcp_types.TextContent(
          type="text",
          text=json.dumps(
              {
                  "success": True,
                  "object_id": object_id,
                  "frames": [start_frame, end_frame],
                  "masked_frames": _frame_ranges(
                      (
                          np.flatnonzero(masks.any(axis=(1, 2))) + start_frame
                      ).tolist()
                  ),
                  "pictures_of_frames": shown,
              }
          ),
      )
  ]


@server.mcp.tool()
async def set_held_tool_span(
    visual_trajectory_name: str,
    object_id: str,
    start_frame: int,
    end_frame: int,
    ctx: fastmcp.Context,
) -> str:
  """Mark an object as the tool held in the gripper over a stretch of frames.

  Args:
    visual_trajectory_name: name of the visual trajectory.
    object_id: the held object's id.
    start_frame: first frame it is held.
    end_frame: last frame it is held, inclusive.
  """
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_library.add_tool,
      visual_trajectory_name,
      object_id,
      start_frame,
      end_frame,
  )
  if refusal := _refusal_if_failed(response, "setting the tool span"):
    return refusal
  return json.dumps(
      {
          "success": True,
          "held_tool": object_id,
          "frames": [start_frame, end_frame],
      }
  )


@server.mcp.tool()
async def clear_held_tool_span(
    visual_trajectory_name: str,
    start_frame: int,
    end_frame: int,
    ctx: fastmcp.Context,
) -> str:
  """Clear the held tool over a stretch of frames.

  Args:
    visual_trajectory_name: name of the visual trajectory.
    start_frame: first frame to clear.
    end_frame: last frame to clear, inclusive.
  """
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_library.delete_tool,
      visual_trajectory_name,
      start_frame,
      end_frame,
  )
  if refusal := _refusal_if_failed(response, "clearing the tool span"):
    return refusal
  return json.dumps(
      {"success": True, "cleared_frames": [start_frame, end_frame]}
  )


@server.mcp.tool()
async def reset_annotation(
    visual_trajectory_name: str, ctx: fastmcp.Context
) -> str:
  """Undo every annotation change since the visual trajectory was opened.

  This includes changes the person made in the workspace. It fails if
  another visual trajectory was opened since.

  Args:
    visual_trajectory_name: a visual trajectory that is open for
      annotation.
  """
  robot = server.get_robot(ctx)
  response = await server.run_sdk(
      ctx,
      robot.visual_trajectory_library.restore_snapshot,
      visual_trajectory_name,
  )
  if refusal := _refusal_if_failed(
      response, f"resetting '{visual_trajectory_name}'"
  ):
    return refusal
  return json.dumps({"success": True, "reset": visual_trajectory_name})
