"""High-level clients for robot control and behaviour execution."""

import contextlib
import dataclasses
import functools
import pickle
import threading
import time
from typing import Any, Callable, Collection, Iterator, Sequence

import numpy as np
from loguru import logger as log

from r2_labs import version
from r2_labs.rpc import client
from r2_labs.sdk import cancellation
from r2_labs.sdk import futures as sdk_futures
from r2_labs.sdk import rpc_api


def _rpc_call(
    rpc_client: client.BaseClient,
    fn_name: str,
    data: Any | None = None,
    timeout: int | None = None,
) -> Any:
  """Make an RPC call with automatic serialization.

  Args:
    rpc_client: The RPC client to use.
    fn_name: Name of the remote function.
    data: Data to serialize and send, or None for no-arg calls.
    timeout: Optional timeout override in milliseconds.

  Returns:
    The deserialized response from the server.
  """
  if data is None:
    serialized_result = rpc_client(fn_name=fn_name, timeout=timeout)
  else:
    serialized_result = rpc_client(
        fn_name=fn_name, data=pickle.dumps(data), timeout=timeout
    )

  assert isinstance(serialized_result, bytes)
  return pickle.loads(serialized_result)


def _with_buffer(timeout_seconds: float) -> float:
  """Add a small buffer to absorb RPC/polling latency."""
  return timeout_seconds + 1.0


# Seconds to keep polling for a terminal status after cancellation is requested
# before giving up and raising BehaviourCancelledError.
_CANCEL_GRACE_SECONDS: float = 2.0


class BehaviourFailedError(RuntimeError):
  """Raised when a robot behaviour ends in a FAILED terminal state.

  Carries the server-provided context so callers can distinguish an invalid
  request (e.g. a typoed trajectory name) from a runtime fault. A failed
  visual motion also carries what its matcher saw as `visual_motion_report`.
  """

  def __init__(
      self,
      ticket_id: str,
      termination_reason: str | None,
      error_message: str | None,
      result_data: dict[str, Any] | None = None,
  ) -> None:
    self.ticket_id: str = ticket_id
    self.termination_reason: str | None = termination_reason
    self.error_message: str | None = error_message
    self.result_data: dict[str, Any] | None = result_data
    detail = error_message or termination_reason or "unknown reason"
    suffix = (
        f" (termination_reason={termination_reason})"
        if termination_reason and termination_reason != detail
        else ""
    )
    super().__init__(f"behaviour ticket {ticket_id} failed: {detail}{suffix}")

  @property
  def visual_motion_report(self) -> rpc_api.VisualMotionReport | None:
    """What a failed visual motion's matcher saw, None for other failures."""
    return rpc_api.VisualMotionReport.from_result_data(self.result_data)


class AppliedForceLimitError(BehaviourFailedError):
  """Raised when sustained applied force exceeds a behaviour's limit."""

  def __init__(
      self,
      ticket_id: str,
      termination_reason: str | None,
      error_message: str | None,
      peak_applied_force: float,
      max_applied_force: float,
      result_data: dict[str, Any] | None = None,
  ) -> None:
    super().__init__(ticket_id, termination_reason, error_message, result_data)
    self.peak_applied_force = peak_applied_force
    self.max_applied_force = max_applied_force


class BehaviourCancelledError(RuntimeError):
  """Raised when a behaviour is cancelled before reaching a terminal state.

  Surfaces when the server does not confirm a requested cancellation within the
  grace window, so the caller unwinds rather than blocking indefinitely.
  """

  def __init__(self, ticket_id: str) -> None:
    self.ticket_id: str = ticket_id
    super().__init__(f"behaviour cancelled: {ticket_id}")


@dataclasses.dataclass(frozen=True)
class ObjectAnnotationPoint:
  """#public Point annotation for object segmentation over a frame sequence.

  Attributes:
    x: Column index of the annotated pixel.
    y: Row index of the annotated pixel.
    frame_index: Frame index in the input sequence.
    label: 1 for positive points, 0 for negative points.
  """

  x: int
  y: int
  frame_index: int
  label: int


@dataclasses.dataclass(frozen=True)
class AprilTagCameraDetection:
  """AprilTag detection results alongside the captured camera data.

  Attributes:
    camera_data: Raw camera data used for detection.
    detections: AprilTag detection response for the captured frame.
  """

  camera_data: rpc_api.CameraQueryResponse
  detections: rpc_api.AprilTagDetectResponse


class ExecModeClient:
  """#public Client for managing robot execution mode (STOP, READY, TEACH, TELEOP)."""

  def __init__(self, rpc_client: client.BaseClient):
    """#public Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def get_execution_mode(self) -> rpc_api.ExecutionModeQueryResponse:
    """#public Get the current execution mode."""
    result = _rpc_call(
        self._rpc_client, "exec_mode", rpc_api.ExecutionModeQuery(new_mode=None)
    )
    assert isinstance(result, rpc_api.ExecutionModeQueryResponse)
    return result

  def set_execution_mode(
      self, new_mode: rpc_api.ExecutionMode, *, align_leader: bool = True
  ) -> rpc_api.ExecutionModeQueryResponse:
    """#public Set the execution mode.

    Args:
      new_mode: Target execution mode.
      align_leader: For a gello TELEOP transition, whether to align the leader
        to the follower first. Leave True to let the mode align for you; set
        False only if you have already aligned the leader yourself. Ignored for
        non-teleop modes and spacenav.

    Returns:
      Response containing the new current mode.
    """
    query = rpc_api.ExecutionModeQuery(
        new_mode=new_mode, align_leader=align_leader
    )
    result = _rpc_call(self._rpc_client, "exec_mode", query)
    assert isinstance(result, rpc_api.ExecutionModeQueryResponse)
    return result


class RawRobotClient:
  """#public Client for accessing robot sensor data (cameras, proprioception)."""

  def __init__(self, rpc_client: client.BaseClient):
    """#public Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def get_camera_data(
      self,
      camera: rpc_api.CameraType,
  ) -> rpc_api.CameraQueryResponse:
    """#public Get RGB and depth data from a camera.

    Args:
      camera: Camera to read from.

    Returns:
      Response containing camera availability, RGB/depth frames, and intrinsics.
    """
    query = rpc_api.CameraQuery(camera=camera)
    result = _rpc_call(self._rpc_client, "raw_robot.get_camera_data", query)
    assert isinstance(result, rpc_api.CameraQueryResponse)
    return result

  def get_proprio_data(self) -> rpc_api.ArmStateQueryResponse:
    """#public Get proprioceptive data (joint positions, velocities, efforts)."""
    result = _rpc_call(self._rpc_client, "raw_robot.get_proprio_data")
    assert isinstance(result, rpc_api.ArmStateQueryResponse)
    return result

  def get_button_peripherals(
      self,
  ) -> rpc_api.ButtonPeripheralQueryResponse:
    """#public Get raw button states for cuff and pedal input sources."""
    result = _rpc_call(self._rpc_client, "raw_robot.get_button_peripherals")
    assert isinstance(result, rpc_api.ButtonPeripheralQueryResponse)
    return result

  def get_joint_torque_coefficients(
      self,
  ) -> rpc_api.JointTorqueCoefficientQueryResponse:
    query = rpc_api.JointTorqueCoefficientQuery()

    result = _rpc_call(
        self._rpc_client, "raw_robot.get_joint_torque_coefficients", query
    )
    assert isinstance(result, rpc_api.JointTorqueCoefficientQueryResponse)
    return result


class ColumnClient:
  """#public Client for the actuated column.

  Motion is ticketed, like a behaviour. `go_to` and `calibrate` return futures
  that resolve when the column stops; `initiate_go_to` and
  `initiate_calibrate` return the ticket instead, for callers that want to
  track it themselves. A populated `error` on the initiate response means the
  column refused and never moved.

  `stop` and `clear_fault` are finished by the time they return, so they are
  not ticketed backwards. `stop` cuts motor drive whatever is running;
  `cancel_ticket` abandons a specific motion command and stops the column only
  if that motion is the one driving it.

  Cancelling a motion's future works too, but reports nothing: Future.cancel
  answers whether the future was cancelled, not whether the column stopped. Any
  failure to stop is only surfaced later, out of result(). Call cancel_ticket
  when the result of stopping matters.
  """

  def __init__(
      self,
      rpc_client: client.BaseClient,
      behaviour_client: "BehaviourClient",
  ):
    self._rpc_client = rpc_client
    # Column tickets live in the same cache as behaviour tickets, so waiting
    # and cancelling are the behaviour client's, reused rather than rebuilt.
    self._behaviour_client = behaviour_client
    # A separate executor from the behaviour client's: that one serialises on
    # arm slots, and a column motion needs no arm. Sharing it would make every
    # column move queue behind whatever the left arm is doing. Column motions
    # still serialise against each other, which is right for one actuator.
    self._executor: sdk_futures.SingleThreadExecutor = (
        sdk_futures.SingleThreadExecutor()
    )

  def get_state(self) -> rpc_api.ColumnStateResponse:
    """#public Get the current column state snapshot."""
    result = _rpc_call(self._rpc_client, "column.get_state")
    assert isinstance(result, rpc_api.ColumnStateResponse)
    return result

  def initiate_go_to(
      self, height_mm: float
  ) -> rpc_api.ColumnMotionInitiatedResponse:
    """#public Start a move to an absolute height. Returns a ticket.

    Args:
      height_mm: Target height above the calibrated bottom.
    """
    query = rpc_api.ColumnGoToQuery(height_mm=height_mm)
    result = _rpc_call(self._rpc_client, "column.go_to", query)
    assert isinstance(result, rpc_api.ColumnMotionInitiatedResponse)
    return result

  def go_to(
      self, height_mm: float, timeout: float | None = None
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Move to an absolute height and return a future.

    Args:
      height_mm: Target height above the calibrated bottom.
      timeout: Maximum seconds to wait, or None for no limit.

    Returns:
      A future whose result() raises if the column refused the move (an
      uncalibrated column, a fault lockout) or failed to reach the target.
    """
    return self._submit_motion(
        lambda: self.initiate_go_to(height_mm), timeout, "column.go_to"
    )

  def initiate_calibrate(self) -> rpc_api.ColumnMotionInitiatedResponse:
    """#public Start homing the column. Returns a ticket."""
    result = _rpc_call(self._rpc_client, "column.calibrate")
    assert isinstance(result, rpc_api.ColumnMotionInitiatedResponse)
    return result

  def calibrate(
      self, timeout: float | None = None
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Home the column and return a future.

    Homing retracts to the hard stop and sets zero, so it moves the column
    through its full travel and takes around a minute.

    Args:
      timeout: Maximum seconds to wait, or None for no limit.
    """
    return self._submit_motion(
        self.initiate_calibrate, timeout, "column.calibrate"
    )

  def stop(self) -> rpc_api.ColumnCommandResponse:
    """#public Cut motor drive, abandoning any move or homing run."""
    result = _rpc_call(self._rpc_client, "column.stop")
    assert isinstance(result, rpc_api.ColumnCommandResponse)
    return result

  def clear_fault(self, force: bool = False) -> rpc_api.ColumnCommandResponse:
    """#public Clear the fault lockout. force also clears a thermal one."""
    query = rpc_api.ColumnClearFaultQuery(force=force)
    result = _rpc_call(self._rpc_client, "column.clear_fault", query)
    assert isinstance(result, rpc_api.ColumnCommandResponse)
    return result

  def wait_for_ticket(
      self,
      ticket_id: str,
      poll_interval: float = 0.1,
      timeout: float | None = None,
  ) -> rpc_api.TicketStatusResponse:
    """#public Poll a column ticket until it completes, fails, or times out."""
    return self._behaviour_client.wait_for_ticket(
        ticket_id, poll_interval=poll_interval, timeout=timeout
    )

  def cancel_ticket(self, ticket_id: str) -> rpc_api.CancelTicketResponse:
    """#public Abandon one column motion by ticket ID.

    Scoped to that motion: the column is stopped only if this ticket is the
    one currently driving it. A motion queued behind another, or one a newer
    command has already taken over, is abandoned without interrupting
    whatever is travelling.

    Preferred over cancelling the future when the result matters: this reports
    whether the column was actually stopped, where Future.cancel discards that
    and can only surface a failure later, through result().

    Not the same as behaviour.cancel_ticket, which terminates whichever arm
    option is running and never touches the column.
    """
    query = rpc_api.CancelTicketQuery(ticket_id=ticket_id)
    result = _rpc_call(self._rpc_client, "column.cancel_ticket", query)
    assert isinstance(result, rpc_api.CancelTicketResponse)
    return result

  def _submit_motion(
      self,
      initiate_fn: Callable[[], rpc_api.ColumnMotionInitiatedResponse],
      timeout: float | None,
      motion_type: str,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Run an initiate + wait pair on the behaviour client's executor."""

    cancelled = threading.Event()
    ticket_holder: dict[str, str | None] = {"ticket_id": None}

    def _abandon(ticket_id: str) -> None:
      # Nothing here can be reported to the caller, only logged server-side.
      try:
        reply = self.cancel_ticket(ticket_id)
        if not reply.success:
          log.warning(
              "column cancel refused for {}: {}", ticket_id, reply.error
          )
      except Exception as exc:  # pylint: disable=broad-except
        log.warning("column cancel could not be delivered: {}", exc)

    def _cancel_callback() -> None:
      # Only this motion is abandoned. A future still queued has no ticket
      # yet and nothing of its own to stop, so cancelling it must leave the
      # column -- which belongs to some other motion -- alone.
      cancelled.set()
      ticket_id = ticket_holder["ticket_id"]
      if ticket_id is not None:
        _abandon(ticket_id)

    def _run() -> rpc_api.TicketStatusResponse:
      if cancelled.is_set():
        raise RuntimeError(f"{motion_type} cancelled before it started")
      response = initiate_fn()
      if response.error:
        raise RuntimeError(f"{motion_type} refused: {response.error}")
      ticket_holder["ticket_id"] = response.ticket_id
      # A cancel that landed while the command was in flight saw no ticket to
      # abandon, so it fell through. Now that there is one, abandon it here.
      if cancelled.is_set():
        _abandon(response.ticket_id)
      return self.wait_for_ticket(response.ticket_id, timeout=timeout)

    return self._executor.submit_for_arm(
        sdk_futures.ArmSelection.LEFT, _run, cancel_callback=_cancel_callback
    )


class QueryClient:
  """#public Client for synchronous query operations (e.g., object visibility)."""

  def __init__(self, rpc_client: client.BaseClient):
    """#public Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def can_see_object(
      self,
      object_names: Sequence[str],
      timeout_seconds: float = 30.0,
      detection_thresholds: Sequence[float] | None = None,
  ) -> rpc_api.CanSeeObjectResponse:
    """#public Check if any of the specified objects are visible.

    Args:
      object_names: Names of objects to look for.
      timeout_seconds: Maximum time to wait for detection.
      detection_thresholds: Heatmap score each object must reach to count as
        seen, paired with object_names. Defaults to 0.9 for every object.

    Returns:
      Response indicating visibility and detected object position.
    """
    query = rpc_api.CanSeeObjectQuery(
        object_names=list(object_names),
        timeout_seconds=timeout_seconds,
        detection_thresholds=(
            list(detection_thresholds)
            if detection_thresholds is not None
            else None
        ),
    )
    timeout = int(_with_buffer(query.timeout_seconds) * 1000)
    result = _rpc_call(
        self._rpc_client,
        "query.can_see_object",
        query,
        timeout=timeout,
    )
    assert isinstance(result, rpc_api.CanSeeObjectResponse)
    return result

  def get_visual_pose_error(
      self,
      visual_pose_name: str,
      timeout_seconds: float = 30.0,
  ) -> rpc_api.VisualPoseErrorResponse:
    """#public Measure the current alignment error against a stored visual pose.

    Args:
      visual_pose_name: Name of the stored visual pose to measure against.
      timeout_seconds: Maximum time to wait for the measurement.

    Returns:
      Response containing the measured camera poses and quality metrics.
    """
    query = rpc_api.VisualPoseErrorQuery(visual_pose_name=visual_pose_name)
    timeout = int(_with_buffer(timeout_seconds) * 1000)
    result = _rpc_call(
        self._rpc_client,
        "query.visual_pose_error",
        query,
        timeout=timeout,
    )
    assert isinstance(result, rpc_api.VisualPoseErrorResponse)
    return result

  def get_recorded_applied_force(
      self, entry_id: str
  ) -> rpc_api.RecordedAppliedForceResponse:
    """#public Get the force a recorded visual trajectory run applied.

    The robot works it out from the joint torques the run recorded, so it
    answers for any run kept on that robot, whatever limit it ran with.

    Args:
      entry_id: Data warehouse entry id of the run, with or without its prefix.

    Returns:
      Response containing the applied force at each step of the run.
    """
    query = rpc_api.RecordedAppliedForceQuery(entry_id=entry_id)
    result = _rpc_call(self._rpc_client, "query.recorded_applied_force", query)
    assert isinstance(result, rpc_api.RecordedAppliedForceResponse)
    return result

  def predict_progress(
      self,
      model_id: str = "",
      service_address: str = "",
  ) -> rpc_api.PredictProgressResponse:
    """#public Predict task completion progress from current camera image.

    Args:
      model_id: Model ID for local progress prediction.
      service_address: Service address for remote inference
        (e.g. tcp://gpu-machine:4244).

    Returns:
      Response containing predicted progress value in [0, 1].

    Raises:
      ValueError: If both or neither of model_id and service_address are set.
    """
    query = rpc_api.PredictProgressQuery(
        model_id=model_id,
        service_address=service_address,
    )
    result = _rpc_call(
        self._rpc_client,
        "query.predict_progress",
        query,
    )
    assert isinstance(result, rpc_api.PredictProgressResponse)
    return result


class RecordingClient:
  """#public Client for trajectory recording operations.

  Usage:
    # 1. Prepare for recording (sets trajectory type and execution mode)
    robot.recording.prepare()

    # 2. Start recording (or press recording-toggle control)
    robot.recording.start()

    # 3. Stop recording and get trajectory (or press recording-toggle control,
    #    or wait
    #    for timeout). This works regardless of how recording was stopped.
    response = robot.recording.stop()
    trajectory = response.trajectory

    # 4. Optionally save the trajectory to the library
    robot.trajectory_library.add_entry(trajectory=trajectory)
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def prepare(
      self,
      trajectory_type: rpc_api.TrajectoryType = (
          rpc_api.TrajectoryType.JOINT_ABSOLUTE
      ),
      trajectory_source: rpc_api.TrajectorySource = (
          rpc_api.TrajectorySource.ROBOT
      ),
      timeout_seconds: float | None = 300.0,
      hold_until_start: bool = False,
  ) -> rpc_api.PrepareRecordingResponse:
    """#public Prepare for recording with specified trajectory type and execution mode.

    This clears any previously recorded trajectory. The robot will be switched
    to the specified execution mode (TEACH or TELEOP) unless hold_until_start
    is True, in which case the mode change is deferred until start() is called.

    Args:
      trajectory_type: Trajectory type to record.
      trajectory_source: Source of the trajectory data.
      timeout_seconds: Auto-stop after duration, or None to disable.
      hold_until_start: If True, keep robot in current mode during prepare and
        only switch to TEACH/TELEOP when start() is called. If False (default),
        switch mode immediately so user can move robot before recording starts.

    Returns:
      Response with error field set if preparation failed.
    """
    query = rpc_api.PrepareRecordingQuery(
        trajectory_type=trajectory_type,
        trajectory_source=trajectory_source,
        timeout_seconds=timeout_seconds,
        hold_until_start=hold_until_start,
    )
    result = _rpc_call(self._rpc_client, "recording.prepare", query)
    assert isinstance(result, rpc_api.PrepareRecordingResponse)
    return result

  def start(self) -> rpc_api.StartRecordingResponse:
    """#public Start recording samples.

    Must call prepare() first. Recording can also be started by pressing
    the recording-toggle control (for example cuff button D or pedal A).

    Returns:
      Response with error field set if start failed.
    """
    result = _rpc_call(self._rpc_client, "recording.start")
    assert isinstance(result, rpc_api.StartRecordingResponse)
    return result

  def stop(self) -> rpc_api.StopRecordingResponse:
    """#public Stop recording and return the recorded trajectory.

    This method is idempotent: if recording was already stopped (e.g., by cuff
    button or timeout), it still returns the trajectory. The trajectory remains
    available until the next prepare() call.

    Returns:
      Response containing the recorded trajectory, or error field if failed.
    """
    result = _rpc_call(self._rpc_client, "recording.stop")
    assert isinstance(result, rpc_api.StopRecordingResponse)
    return result

  def get_state(self) -> rpc_api.RecordingStateResponse:
    """#public Get the current recording state.

    Returns:
      Current state including is_recording, sample_count, elapsed time, etc.
    """
    result = _rpc_call(self._rpc_client, "recording.get_state")
    assert isinstance(result, rpc_api.RecordingStateResponse)
    return result


class VisualRecordingClient:
  """#public Client for visual trajectory recording operations.

  Usage:
    # 1. Prepare for recording (sets execution mode)
    robot.visual_trajectory_recording.prepare()

    # 2. Start recording (or press recording-toggle control)
    robot.visual_trajectory_recording.start()

    # 3. Stop recording (or press recording-toggle control, or wait for timeout)
    response = robot.visual_trajectory_recording.stop()

    # 4. Fetch individual frames for annotation
    frame = robot.visual_trajectory_recording.get_frame(frame_index=0)

    # 5. Save with per-object masks
    robot.visual_trajectory_recording.save(
        name="pick", object_mapping=object_mapping, current_tool=current_tool, ...
    )

  To record scripted motion instead of hand guiding, use record(). Recording
  stops when the block exits, so wait for each motion inside it:
    with robot.visual_trajectory_recording.record("place"):
      robot.arm.go_to_pose(...).result()
      robot.arm.open_gripper().result()
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def prepare(
      self,
      trajectory_source: rpc_api.TrajectorySource = (
          rpc_api.TrajectorySource.ROBOT
      ),
      timeout_seconds: float | None = 300.0,
      hold_until_start: bool = False,
      observe_only: bool = False,
  ) -> rpc_api.PrepareVisualRecordingResponse:
    """#public Prepare for visual recording.

    This clears any previously recorded trajectory. The robot will be switched
    to the specified execution mode based on trajectory source (TEACH or TELEOP).

    Args:
      trajectory_source: Source of the trajectory data (ROBOT or TELEOP).
      timeout_seconds: Auto-stop after duration, or None to disable.
      hold_until_start: If True, defer execution ∏mode change until start() is called.
      observe_only: If True, record while a script moves the arm: the execution
        mode and cuff button are left alone. Prefer record().

    Returns:
      Response with error field set if preparation failed.
    """
    query = rpc_api.PrepareVisualRecordingQuery(
        trajectory_source=trajectory_source,
        timeout_seconds=timeout_seconds,
        hold_until_start=hold_until_start,
        observe_only=observe_only,
    )
    result = _rpc_call(self._rpc_client, "visual_recording.prepare", query)
    assert isinstance(result, rpc_api.PrepareVisualRecordingResponse)
    return result

  def start(self) -> rpc_api.StartVisualRecordingResponse:
    """#public Start recording samples. Must call prepare() first."""
    result = _rpc_call(self._rpc_client, "visual_recording.start")
    assert isinstance(result, rpc_api.StartVisualRecordingResponse)
    return result

  def stop(self) -> rpc_api.StopVisualRecordingResponse:
    """#public Stop recording and return frame count + period.

    Idempotent: returns cached result if already stopped. Data stays on
    the server until the next prepare() call.
    """
    result = _rpc_call(self._rpc_client, "visual_recording.stop")
    assert isinstance(result, rpc_api.StopVisualRecordingResponse)
    return result

  def get_state(self) -> rpc_api.VisualRecordingStateResponse:
    """#public Get the current visual recording state."""
    result = _rpc_call(self._rpc_client, "visual_recording.get_state")
    assert isinstance(result, rpc_api.VisualRecordingStateResponse)
    return result

  def get_frame(
      self, frame_index: int
  ) -> rpc_api.GetVisualRecordingFrameResponse:
    """#public Get a single recorded frame by index.

    Args:
      frame_index: Zero-based index of the frame to fetch.

    Returns:
      Response with rgb and depth arrays, or None if index out of range.
    """
    query = rpc_api.GetVisualRecordingFrameQuery(frame_index=frame_index)
    result = _rpc_call(self._rpc_client, "visual_recording.get_frame", query)
    assert isinstance(result, rpc_api.GetVisualRecordingFrameResponse)
    return result

  def save(
      self,
      name: str,
      description: str = "",
      camera_type: rpc_api.CameraType = rpc_api.CameraType.WRIST,
      current_tool: list[str] | None = None,
      object_mapping: (
          dict[str, rpc_api.VisualTrajectoryObjectEntry] | None
      ) = None,
      allow_overwrite: bool = False,
  ) -> rpc_api.SaveVisualRecordingResponse:
    """#public Save the recorded visual trajectory with reference masks.

    Combines server-side recorded data with client-provided masks.

    Args:
      name: Name for the visual trajectory entry.
      description: Optional description.
      reference_type: OBJECT or APRILTAG.
      camera_type: Camera type used for recording.
      current_tool: String list of tools throughout the trajectory
      object_mapping: Dictionary of visual trajectory objects
      allow_overwrite: If True, overwrite existing entry with same name.

    Returns:
      Response with error field set if save failed.
    """
    query = rpc_api.SaveVisualRecordingQuery(
        name=name,
        description=description,
        camera_type=camera_type,
        current_tool=current_tool or [],
        object_mapping=object_mapping or {},
        allow_overwrite=allow_overwrite,
    )
    result = _rpc_call(self._rpc_client, "visual_recording.save", query)
    assert isinstance(result, rpc_api.SaveVisualRecordingResponse)
    return result

  @contextlib.contextmanager
  def record(
      self,
      name: str,
      description: str = "",
      allow_overwrite: bool = False,
      timeout_seconds: float | None = 300.0,
  ) -> Iterator[None]:
    """#public Record the motion commanded inside the block as a trajectory.

    Wrist frames and arm and gripper state are sampled by the server at a fixed
    rate while the block runs, without taking over the arm or switching to
    TEACH mode, so the block can use ordinary SDK motion. On a clean exit the
    samples are saved as `name` with no object annotations; segment and label
    it afterwards with load_from_saved(), segment_recording() and the library
    client. If the block raises, nothing is saved.

    The server samples at a fixed rate, not per distance travelled, so pauses
    inside the block are stored as repeated frames.

    Args:
      name: Name for the visual trajectory entry.
      description: Optional description.
      allow_overwrite: If True, overwrite an existing entry with the same name.
      timeout_seconds: Recording ends after this long, which fails the block;
        None disables the limit.

    Raises:
      RuntimeError: If recording or saving fails, or the recording timed out.
    """
    prepared = self.prepare(timeout_seconds=timeout_seconds, observe_only=True)
    if prepared.error:
      raise RuntimeError(f"visual recording refused: {prepared.error}")
    started = self.start()
    if started.error:
      raise RuntimeError(f"visual recording refused: {started.error}")

    try:
      yield
    except BaseException:
      with contextlib.suppress(Exception):
        self.stop()
      raise

    stopped = self.stop()
    if stopped.error:
      raise RuntimeError(f"visual recording failed: {stopped.error}")
    if self.get_state().timed_out:
      raise RuntimeError(
          f"visual recording '{name}' hit its {timeout_seconds}s timeout"
          " before the block finished"
      )
    saved = self.save(
        name=name,
        description=description,
        allow_overwrite=allow_overwrite,
    )
    if saved.error:
      raise RuntimeError(f"saving visual recording failed: {saved.error}")

  def load_from_saved(
      self, name: str
  ) -> rpc_api.LoadVisualTrajectoryIntoBufferResponse:
    """#public Load a saved trajectory's frames into the recording buffer.

    After loading, get_frame_thumbnails(), segment_recording(), etc. work
    as if the data was freshly recorded.

    Args:
      name: Name of the saved visual trajectory to load.
    """
    query = rpc_api.LoadVisualTrajectoryIntoBufferQuery(name=name)
    result = _rpc_call(
        self._rpc_client,
        "visual_recording.load_from_saved",
        query,
        timeout=30_000,
    )
    assert isinstance(result, rpc_api.LoadVisualTrajectoryIntoBufferResponse)
    return result

  def get_frame_thumbnails(
      self,
  ) -> rpc_api.GetVisualRecordingFrameThumbnailsResponse:
    """#public Get small thumbnail images for all recorded frames."""
    result = _rpc_call(
        self._rpc_client, "visual_recording.get_frame_thumbnails"
    )
    assert isinstance(result, rpc_api.GetVisualRecordingFrameThumbnailsResponse)
    return result

  def segment_recording(
      self,
      positive_points: list[np.ndarray],
      negative_points: list[np.ndarray],
      subsample: int = rpc_api.DEFAULT_ANNOTATION_SUBSAMPLE,
      start_frame: int | None = None,
      end_frame: int | None = None,
      mode: rpc_api.SegmentationMode = "sam2",
      timeout: int = 180000,
      name: str | None = None,
  ) -> rpc_api.SegmentVisualRecordingResponse:
    """#public Run segmentation on the recorded frames (server-side).

    Frames are read directly from the server's recording buffer.

    Args:
      positive_points: Points on the object as list of [N, 3] int32 (T, Y, X).
      negative_points: Points not on the object as list of [N, 3] int32 (T, Y, X).
      subsample: Keep every Nth frame for segmentation. 1 = all frames.
      start_frame: Optional first frame index to process (inclusive).
      end_frame: Optional last frame index to process (inclusive).
      mode: Segmentation mode — "sam2" or "depth".
      timeout: RPC timeout in milliseconds.
      name: Optional saved trajectory you loaded with load_from_saved(). When
        set, the call fails instead of segmenting if the buffer now holds a
        different trajectory or a new recording.

    Returns:
      Response with segmentation_mask [T, H, W] bool array.
    """
    query = rpc_api.SegmentVisualRecordingQuery(
        positive_points=positive_points,
        negative_points=negative_points,
        subsample=subsample,
        start_frame=start_frame,
        end_frame=end_frame,
        mode=mode,
        name=name,
    )
    result = _rpc_call(
        self._rpc_client,
        "visual_recording.segment_recording",
        query,
        timeout=timeout,
    )
    assert isinstance(result, rpc_api.SegmentVisualRecordingResponse)
    return result

  def generate_apriltag_masks(
      self,
      tag_family: rpc_api.AprilTagFamily,
      tag_id: int,
      tag_size: float,
      start_frame: int | None = None,
      end_frame: int | None = None,
      timeout: int = 60000,
  ) -> rpc_api.GenerateAprilTagMasksResponse:
    """Detect an AprilTag across all recorded frames and generate masks.

    Args:
      tag_family: The AprilTag family to detect.
      tag_id: The specific tag ID to track.
      tag_size: Physical tag size in meters.
      start_frame: Optional first frame index to process (inclusive).
      end_frame: Optional last frame index to process (inclusive).
      timeout: RPC timeout in milliseconds.

    Returns:
      Response with segmentation_mask [T, H, W] bool and apriltag_metadata.
    """
    query = rpc_api.GenerateAprilTagMasksQuery(
        tag_family=tag_family,
        tag_id=tag_id,
        tag_size=tag_size,
        start_frame=start_frame,
        end_frame=end_frame,
    )
    result = _rpc_call(
        self._rpc_client,
        "visual_recording.generate_apriltag_masks",
        query,
        timeout=timeout,
    )
    assert isinstance(result, rpc_api.GenerateAprilTagMasksResponse)
    return result


class OnlineEpisodeForwardingClient:
  """Client for the robot backend's online episode forwarding.

  Attach after `trainer.start_online_learning` returns, using the
  `online_learning_model_name` from its response, and detach before
  `trainer.cancel_online_learning`, so no episode is saved under a session
  that has ended. Both refuse to change while an episode is being recorded or
  awaiting its save decision; wait for the episode to finish and retry.
  """

  def __init__(
      self,
      rpc_client: client.BaseClient,
      training_client: Callable[[], client.BaseClient] | None = None,
      *,
      timeout: int = 5000,
  ) -> None:
    self._rpc_client = rpc_client
    self._training_client = training_client
    self._timeout = timeout

  def start(
      self,
      model_name: str,
      base_model_id: str = "",
      *,
      server_address: str | None = None,
  ) -> rpc_api.OnlineEpisodeForwardingStateResponse:
    """Forward saved episodes, defaulting to the backend's configured trainer."""
    if not base_model_id and (
        server_address is not None or self._training_client is not None
    ):
      if server_address is not None:
        training_client = client.BaseClient(
            server_address, timeout=self._timeout, ping_on_init=False
        )
      else:
        assert self._training_client is not None
        training_client = self._training_client()
      status = TrainerClient(training_client).get_online_learning_status()
      if status.model_name != model_name:
        raise ValueError("The online learning session changed; attach again.")
      base_model_id = status.base_model_id
    query = rpc_api.OnlineEpisodeForwardingStartQuery(
        model_name=model_name,
        base_model_id=base_model_id,
        server_address=server_address,
    )
    result = _rpc_call(
        self._rpc_client, "online_episode_forwarding.start", query
    )
    assert isinstance(result, rpc_api.OnlineEpisodeForwardingStateResponse)
    return result

  def stop(self) -> rpc_api.OnlineEpisodeForwardingStateResponse:
    """Stop forwarding new episodes; uploads already queued still complete."""
    result = _rpc_call(self._rpc_client, "online_episode_forwarding.stop")
    assert isinstance(result, rpc_api.OnlineEpisodeForwardingStateResponse)
    return result

  def get_state(self) -> rpc_api.OnlineEpisodeForwardingStateResponse:
    """The backend's current forwarding state."""
    result = _rpc_call(self._rpc_client, "online_episode_forwarding.get_state")
    assert isinstance(result, rpc_api.OnlineEpisodeForwardingStateResponse)
    return result


class EpisodeObserverClient:
  """Client for episode recording observer control (data gathering UI)."""

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def start(self) -> None:
    """Start episode recording."""
    _rpc_call(self._rpc_client, "episode_observer.start")

  def stop(self) -> None:
    """Stop episode recording."""
    _rpc_call(self._rpc_client, "episode_observer.stop")

  def save(self, entry_prefix: str) -> None:
    """Save the current episode.

    Args:
      entry_prefix: Optional entry prefix for saving the episode.
    """
    query = rpc_api.EpisodeObserverSaveQuery(entry_prefix=entry_prefix)
    _rpc_call(self._rpc_client, "episode_observer.save", query, timeout=30_000)

  def discard(self) -> None:
    """Discard the current episode."""
    _rpc_call(self._rpc_client, "episode_observer.discard")

  def get_state(self) -> rpc_api.EpisodeObserverStateResponse:
    """Get the current episode observer state."""
    result = _rpc_call(self._rpc_client, "episode_observer.get_state")
    assert isinstance(result, rpc_api.EpisodeObserverStateResponse)
    return result

  def set_task_description(self, description: str) -> None:
    """Set the task description for the current episode.

    Args:
      description: Task description text.
    """
    query = rpc_api.SetTaskDescriptionQuery(description=description)
    _rpc_call(self._rpc_client, "episode_observer.set_task_description", query)

  def set_is_human(self, is_human: bool) -> None:
    """Set the is_human flag for subsequent timesteps.

    When is_human=True, the episode observer will inject is_human=True into
    observations for all timesteps recorded until is_human is set to False.
    This is used for DAgger-style data collection where human interventions
    need to be tracked per-timestep.

    Args:
      is_human: Whether the current control is human (True) or policy (False).
    """
    query = rpc_api.SetIsHumanQuery(is_human=is_human)
    _rpc_call(self._rpc_client, "episode_observer.set_is_human", query)


class CollectDataClient:
  """Client for backend-owned collect-data workflow orchestration."""

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def prepare(
      self,
      *,
      continuous_teleop: bool | None = None,
      start_trajectory: str | None = None,
      align_timeout_seconds: float | None = None,
      align_threshold: float | None = None,
      behaviour_wait_timeout_seconds: float | None = None,
  ) -> rpc_api.CollectDataPrepareResponse:
    query = rpc_api.CollectDataPrepareQuery(
        continuous_teleop=continuous_teleop,
        start_trajectory=start_trajectory,
        align_timeout_seconds=align_timeout_seconds,
        align_threshold=align_threshold,
        behaviour_wait_timeout_seconds=behaviour_wait_timeout_seconds,
    )
    result = _rpc_call(self._rpc_client, "collect_data.prepare", query)
    assert isinstance(result, rpc_api.CollectDataPrepareResponse)
    return result

  def start(self) -> rpc_api.CollectDataStartResponse:
    result = _rpc_call(self._rpc_client, "collect_data.start")
    assert isinstance(result, rpc_api.CollectDataStartResponse)
    return result

  def stop(self) -> rpc_api.CollectDataStopResponse:
    result = _rpc_call(self._rpc_client, "collect_data.stop")
    assert isinstance(result, rpc_api.CollectDataStopResponse)
    return result

  def save(self, entry_prefix: str) -> rpc_api.CollectDataSaveResponse:
    query = rpc_api.CollectDataSaveQuery(entry_prefix=entry_prefix)
    result = _rpc_call(
        self._rpc_client, "collect_data.save", query, timeout=30_000
    )
    assert isinstance(result, rpc_api.CollectDataSaveResponse)
    return result

  def discard(self) -> rpc_api.CollectDataDiscardResponse:
    result = _rpc_call(self._rpc_client, "collect_data.discard")
    assert isinstance(result, rpc_api.CollectDataDiscardResponse)
    return result

  def get_state(self) -> rpc_api.CollectDataStateResponse:
    result = _rpc_call(self._rpc_client, "collect_data.get_state")
    assert isinstance(result, rpc_api.CollectDataStateResponse)
    return result

  def set_task_description(self, description: str) -> None:
    query = rpc_api.SetTaskDescriptionQuery(description=description)
    _rpc_call(self._rpc_client, "collect_data.set_task_description", query)

  def set_tags(self, tags: tuple[str, ...]) -> None:
    query = rpc_api.SetTagsQuery(tags=tags)
    _rpc_call(self._rpc_client, "collect_data.set_tags", query)

  def set_is_human(self, is_human: bool) -> None:
    query = rpc_api.SetIsHumanQuery(is_human=is_human)
    _rpc_call(self._rpc_client, "collect_data.set_is_human", query)


class PendingEpisodesClient:
  """Client for episodes staged awaiting confirmation to be saved."""

  # Listing loads each newly pending episode's staged file, and saving rewrites
  # it, both of which can take seconds for a long episode.
  _STAGED_FILE_TIMEOUT_MS = 60_000

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def list_episodes(self) -> rpc_api.ListPendingEpisodesResponse:
    result = _rpc_call(
        self._rpc_client,
        "pending_episodes.list",
        timeout=self._STAGED_FILE_TIMEOUT_MS,
    )
    assert isinstance(result, rpc_api.ListPendingEpisodesResponse)
    return result

  def save(
      self, entry_id: str, tags: Sequence[str]
  ) -> rpc_api.SavePendingEpisodeResponse:
    query = rpc_api.SavePendingEpisodeQuery(entry_id=entry_id, tags=list(tags))
    result = _rpc_call(
        self._rpc_client,
        "pending_episodes.save",
        query,
        timeout=self._STAGED_FILE_TIMEOUT_MS,
    )
    assert isinstance(result, rpc_api.SavePendingEpisodeResponse)
    return result

  def discard(self, entry_id: str) -> rpc_api.DiscardPendingEpisodeResponse:
    query = rpc_api.DiscardPendingEpisodeQuery(entry_id=entry_id)
    result = _rpc_call(self._rpc_client, "pending_episodes.discard", query)
    assert isinstance(result, rpc_api.DiscardPendingEpisodeResponse)
    return result


class DaggerClient:
  """Client for DAgger policy-assist orchestration."""

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def configure(
      self, query: rpc_api.DaggerConfigQuery
  ) -> rpc_api.DaggerConfigureResponse:
    result = _rpc_call(self._rpc_client, "dagger.configure", query)
    assert isinstance(result, rpc_api.DaggerConfigureResponse)
    return result

  def advance(self) -> rpc_api.DaggerAdvanceResponse:
    """Advance the operator-facing DAgger workflow."""
    result = _rpc_call(self._rpc_client, "dagger.advance")
    assert isinstance(result, rpc_api.DaggerAdvanceResponse)
    return result

  def finish_episode(
      self, query: rpc_api.DaggerFinishEpisodeQuery
  ) -> rpc_api.DaggerFinishEpisodeResponse:
    """Conclude an episode, apply its disposition, and begin the next handoff."""
    result = _rpc_call(
        self._rpc_client,
        "dagger.finish_episode",
        query,
        timeout=120_000,
    )
    assert isinstance(result, rpc_api.DaggerFinishEpisodeResponse)
    return result

  def abort(self) -> rpc_api.DaggerAbortResponse:
    """Abort DAgger and leave the robot safely held."""
    result = _rpc_call(self._rpc_client, "dagger.abort")
    assert isinstance(result, rpc_api.DaggerAbortResponse)
    return result

  def get_state(self) -> rpc_api.DaggerStateResponse:
    result = _rpc_call(self._rpc_client, "dagger.get_state")
    assert isinstance(result, rpc_api.DaggerStateResponse)
    return result


class EvalClient:
  """Client for blinded model evaluation orchestration."""

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def configure(
      self, query: rpc_api.EvalConfigQuery
  ) -> rpc_api.EvalConfigureResponse:
    result = _rpc_call(self._rpc_client, "eval.configure", query)
    assert isinstance(result, rpc_api.EvalConfigureResponse)
    return result

  def start(self, timeout: int = 10000) -> rpc_api.EvalStartResponse:
    result = _rpc_call(self._rpc_client, "eval.start", timeout=timeout)
    assert isinstance(result, rpc_api.EvalStartResponse)
    return result

  def advance_trial(self) -> rpc_api.EvalAdvanceResponse:
    result = _rpc_call(self._rpc_client, "eval.advance_trial")
    assert isinstance(result, rpc_api.EvalAdvanceResponse)
    return result

  def record_outcome(
      self,
      query: rpc_api.EvalRecordOutcomeQuery,
      timeout: int = 30000,
  ) -> rpc_api.EvalRecordOutcomeResponse:
    # Recording an outcome saves the trial's episode to local disk server-side,
    # which can run past the default RPC deadline; override so the call isn't
    # cut short.
    result = _rpc_call(
        self._rpc_client, "eval.record_outcome", query, timeout=timeout
    )
    assert isinstance(result, rpc_api.EvalRecordOutcomeResponse)
    return result

  def stop_trial_policy(self) -> rpc_api.EvalStopTrialPolicyResponse:
    result = _rpc_call(self._rpc_client, "eval.stop_trial_policy")
    assert isinstance(result, rpc_api.EvalStopTrialPolicyResponse)
    return result

  def enable_teleop(self) -> rpc_api.EvalEnableTeleopResponse:
    result = _rpc_call(self._rpc_client, "eval.enable_teleop")
    assert isinstance(result, rpc_api.EvalEnableTeleopResponse)
    return result

  def stop(self) -> rpc_api.EvalStopResponse:
    result = _rpc_call(self._rpc_client, "eval.stop")
    assert isinstance(result, rpc_api.EvalStopResponse)
    return result

  def discard(self) -> rpc_api.EvalStopResponse:
    result = _rpc_call(self._rpc_client, "eval.discard")
    assert isinstance(result, rpc_api.EvalStopResponse)
    return result

  def edit_trial(
      self, query: rpc_api.EvalEditTrialQuery
  ) -> rpc_api.EvalEditTrialResponse:
    result = _rpc_call(self._rpc_client, "eval.edit_trial", query)
    assert isinstance(result, rpc_api.EvalEditTrialResponse)
    return result

  def discard_trial(
      self, query: rpc_api.EvalDiscardTrialQuery
  ) -> rpc_api.EvalDiscardTrialResponse:
    result = _rpc_call(self._rpc_client, "eval.discard_trial", query)
    assert isinstance(result, rpc_api.EvalDiscardTrialResponse)
    return result

  def redo_trial(
      self, query: rpc_api.EvalRedoTrialQuery
  ) -> rpc_api.EvalRedoTrialResponse:
    result = _rpc_call(self._rpc_client, "eval.redo_trial", query)
    assert isinstance(result, rpc_api.EvalRedoTrialResponse)
    return result

  def upload(self) -> rpc_api.EvalUploadResponse:
    result = _rpc_call(self._rpc_client, "eval.upload")
    assert isinstance(result, rpc_api.EvalUploadResponse)
    return result

  def get_state(self) -> rpc_api.EvalStateResponse:
    result = _rpc_call(self._rpc_client, "eval.get_state")
    assert isinstance(result, rpc_api.EvalStateResponse)
    return result


class ZeroingClient:
  """#public Client for the arms' joint zeroing status."""

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def get_status(self) -> rpc_api.ZeroingStatusResponse:
    """#public Whether each arm is zeroed, and into which joint frame.

    Zeroing lasts until the arm's next enable, so a STOP or a power cycle
    returns the arm to its firmware frame until it is zeroed again.
    """
    result = _rpc_call(self._rpc_client, "zeroing.get_status")
    assert isinstance(result, rpc_api.ZeroingStatusResponse)
    return result


class CalibrationClient:
  """#public Client for camera calibrations: what is staged, applied and in use.

  Run a calibration with `robot.behaviour.camera_calibration`. Its result is
  staged until applied or discarded here; an applied calibration is used once
  the robot's software restarts.
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def get_state(
      self, camera: rpc_api.CameraType = rpc_api.CameraType.WRIST
  ) -> rpc_api.CameraCalibrationStateResponse:
    """#public The calibration in use, on disk and staged for `camera`."""
    return self._call("calibration.get_state", camera)

  def apply(
      self, camera: rpc_api.CameraType = rpc_api.CameraType.WRIST
  ) -> rpc_api.CameraCalibrationStateResponse:
    """#public Apply the staged calibration of `camera`.

    It is saved on the robot and used after the robot's software restarts.
    """
    return self._call("calibration.apply", camera)

  def discard(
      self, camera: rpc_api.CameraType = rpc_api.CameraType.WRIST
  ) -> rpc_api.CameraCalibrationStateResponse:
    """#public Discard the staged calibration of `camera`."""
    return self._call("calibration.discard", camera)

  def get_preview(
      self, camera: rpc_api.CameraType = rpc_api.CameraType.WRIST
  ) -> rpc_api.CameraCalibrationPreviewResponse:
    """#public How the staged calibration of `camera` changes its view."""
    result = _rpc_call(
        self._rpc_client,
        "calibration.get_preview",
        rpc_api.CameraCalibrationRequest(camera=camera),
    )
    assert isinstance(result, rpc_api.CameraCalibrationPreviewResponse)
    return result

  def get_scene(
      self,
      camera: rpc_api.CameraType = rpc_api.CameraType.WRIST,
      min_depth_mm: float = 250.0,
      max_depth_mm: float = 1000.0,
  ) -> rpc_api.CameraSceneResponse:
    """#public How much of `camera`'s current view a calibration could use.

    Movement is measured against the previous call's frame.
    """
    result = _rpc_call(
        self._rpc_client,
        "calibration.get_scene",
        rpc_api.CameraSceneQuery(
            camera=camera, min_depth_mm=min_depth_mm, max_depth_mm=max_depth_mm
        ),
    )
    assert isinstance(result, rpc_api.CameraSceneResponse)
    return result

  def _call(
      self, fn_name: str, camera: rpc_api.CameraType
  ) -> rpc_api.CameraCalibrationStateResponse:
    result = _rpc_call(
        self._rpc_client,
        fn_name,
        rpc_api.CameraCalibrationRequest(camera=camera),
    )
    assert isinstance(result, rpc_api.CameraCalibrationStateResponse)
    return result


class HardwareHealthClient:
  """Client for hardware health status."""

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def get_status(self) -> rpc_api.HardwareHealthResponse:
    result = _rpc_call(self._rpc_client, "hardware_health.get_status")
    assert isinstance(result, rpc_api.HardwareHealthResponse)
    return result


class ModelServicesClient:
  """#public Client for managing model inference services.

  Allows pre-loading models as services to eliminate load/warmup time when
  switching between different skill models.

  Example:
    # Start services for models
    address = robot.model_services.start("DCAM#tender-engineer-160")

    # Wait for service to become healthy
    robot.model_services.wait_until_ready(timeout=60)

    # Get all running services with updated health status
    services = robot.model_services.get_all()
    for svc in services:
        print(f"{svc.model_id} -> {svc.address} (healthy={svc.healthy})")

    # Stop all services to free GPU memory
    robot.model_services.stop_all()
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """#public Initialize the client.

    Args:
      rpc_client: RPC client for server communication. This should be a client
        connected to the training server since model services are managed by
        the training server to colocate with a GPU. Using a client connected to
        the main robot server will not work.
    """
    self._rpc_client = rpc_client

  def start(self, model_id: str, port: int | None = None) -> str:
    """#public Start an inference service for a model.

    Args:
      model_id: The model warehouse model ID to serve.
      port: Optional port to use. If None, a port is auto-assigned.

    Returns:
      The service address (e.g., "tcp://localhost:4601").
    """
    query = rpc_api.StartModelServiceQuery(model_id=model_id, port=port)
    result = _rpc_call(self._rpc_client, "model_services.start", query)
    assert isinstance(result, rpc_api.StartModelServiceResponse)
    return result.address

  def stop(self, model_id: str) -> None:
    """#public Stop an inference service.

    Args:
      model_id: The model ID of the service to stop.
    """
    query = rpc_api.StopModelServiceQuery(model_id=model_id)
    _rpc_call(self._rpc_client, "model_services.stop", query)

  def stop_all(self) -> None:
    """#public Stop all managed inference services."""
    _rpc_call(self._rpc_client, "model_services.stop_all")

  def get_all(self) -> list[rpc_api.ModelServiceInfo]:
    """#public Get all running inference services.

    Note: The 'healthy' flag in returned service info represents the last
    known health state, not real-time status. If you need current health
    information, call wait_until_ready() first to update the health status.

    Returns:
      List of service info objects with cached health status.
    """
    result = _rpc_call(self._rpc_client, "model_services.list")
    assert isinstance(result, rpc_api.ListModelServicesResponse)
    return result.services

  def wait_until_ready(
      self,
      model_ids: list[str] | None = None,
      timeout: float = 120.0,
      poll_interval: float = 1.0,
  ) -> rpc_api.WaitModelServicesResponse:
    """Wait for model services to become ready.

    Args:
      model_ids: List of model IDs to wait for. None = all services.
      timeout: Maximum seconds to wait.
      poll_interval: Seconds between health checks.

    Returns:
      WaitModelServicesResponse with success flag and lists of ready/pending
      models.
    """
    query = rpc_api.WaitModelServicesQuery(
        model_ids=model_ids,
        timeout=timeout,
        poll_interval=poll_interval,
    )
    result = _rpc_call(
        self._rpc_client,
        "model_services.wait",
        query,
        timeout=int(timeout * 1000),
    )
    assert isinstance(result, rpc_api.WaitModelServicesResponse)
    return result

  def get_address(self, model_id: str) -> str | None:
    """Get the service address for a model.

    Args:
      model_id: The model ID to look up.

    Returns:
      Service address if running, None otherwise.
    """
    for svc in self.get_all():
      if svc.model_id == model_id:
        return svc.address
    return None


# How often waiting for models polls their status.
_MODELS_POLL_INTERVAL_SECONDS = 0.1


class ModelsNotLoadedError(RuntimeError):
  """#public Raised when models are not loaded once loading has finished.

  `failed` maps each model whose load failed to the server's error.
  `not_loaded` holds the models the server does not have: never loaded, or
  evicted. After loading a set of models, the latter usually means a later
  model evicted it to make room (the set does not fit together).
  """

  def __init__(
      self, *, failed: dict[str, str | None], not_loaded: set[str]
  ) -> None:
    self.failed = failed
    self.not_loaded = not_loaded
    details = [
        f"{model_id}: failed: {error}"
        for model_id, error in sorted(failed.items())
    ] + [f"{model_id}: not loaded" for model_id in sorted(not_loaded)]
    super().__init__(f"models not loaded: {'; '.join(details)}")


class ModelsClient:
  """#public Client for the models on the robot's multi-model inference server.

  The server holds several models in GPU memory and runs any of them by model
  ID. It loads one model at a time in the order requested, and keeps loaded
  models within a memory budget, evicting the least recently used to make
  room. Loading pauses inference on every model for a few seconds, so preload
  a session's models during its setup, before the robot moves. A learned
  behaviour run by model ID loads its model if it is not loaded, holding the
  robot still while it does.
  `model_services` is the separate, older way to start one single-model
  inference service per model.

  Example:
    robot.models.preload(["insert#a", "finish#b"])
    robot.models.wait(["insert#a", "finish#b"], timeout_seconds=600)

  Every call raises `RuntimeError` when the robot's multi-model server cannot
  be reached.
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """#public Initialize the client.

    Args:
      rpc_client: RPC client connected to the robot's main server.
    """
    self._rpc_client = rpc_client

  def preload(self, model_ids: Sequence[str]) -> None:
    """#public Start loading models, returning without waiting.

    Preloading a model that is loaded or loading leaves it as it is. A model
    the server's warehouse cannot describe, such as one missing from it, raises
    `RuntimeError` here; a model that fails while loading is reported by
    `wait`.

    Args:
      model_ids: Model warehouse model IDs.
    """
    for model_id in model_ids:
      query = rpc_api.LoadModelQuery(model_id=model_id)
      result = _rpc_call(self._rpc_client, "models.load", query)
      assert isinstance(result, rpc_api.LoadModelResponse)
      if result.error:
        raise RuntimeError(result.error)

  def wait(self, model_ids: Sequence[str], *, timeout_seconds: float) -> None:
    """#public Wait until none of the models is loading, then check them all.

    Polls the server until none of `model_ids` is loading, then requires
    every one to be loaded, so it also reports a model that a later one
    evicted.

    Args:
      model_ids: The models that must be loaded.
      timeout_seconds: How long to wait for loading to finish. No poll
        starts after it, so it may give up up to one poll interval (0.1 s)
        early; 0 checks once.

    Raises:
      ModelsNotLoadedError: Some of `model_ids` are not loaded; it names each.
      TimeoutError: Some of `model_ids` were still loading at the timeout.
    """

    requested = set(model_ids)

    def still_loading(models: dict[str, rpc_api.ModelStatus]) -> set[str]:
      return {
          model_id
          for model_id, status in models.items()
          if model_id in requested
          and status.state == rpc_api.ModelState.LOADING
      }

    deadline = time.monotonic() + timeout_seconds
    while loading := still_loading(models := self.get_status().models):
      # Gives up when another poll would start after the deadline.
      if deadline - time.monotonic() < _MODELS_POLL_INTERVAL_SECONDS:
        raise TimeoutError(
            f"models still loading after {timeout_seconds} s: "
            f"{sorted(loading)}"
        )
      time.sleep(_MODELS_POLL_INTERVAL_SECONDS)

    not_loaded = requested - models.keys()
    failed = {
        model_id: status.error
        for model_id, status in models.items()
        if model_id in requested and status.state == rpc_api.ModelState.FAILED
    }
    if failed or not_loaded:
      raise ModelsNotLoadedError(failed=failed, not_loaded=not_loaded)

  def get_status(self) -> rpc_api.ModelServerStatus:
    """#public The models loading, loaded or failed on the server."""
    result = _rpc_call(self._rpc_client, "models.get_status")
    assert isinstance(result, rpc_api.GetModelServerStatusResponse)
    if result.error:
      raise RuntimeError(result.error)
    assert result.status is not None
    return result.status


class ObjectLibraryClient:
  """Client for managing the object library used for detection and grasping."""

  def __init__(self, rpc_client: client.BaseClient):
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def list_entries(self) -> rpc_api.ListObjectsResponse:
    """List all objects in the library."""
    result = _rpc_call(self._rpc_client, "object_library.list_entries")
    assert isinstance(result, rpc_api.ListObjectsResponse)
    return result

  def load_entry(self, object_name: str) -> rpc_api.LoadObjectQueryResponse:
    """Load one stored view of an object at full resolution.

    Args:
      object_name: Name of the object to load.
    """
    query = rpc_api.LoadObjectQuery(object_name=object_name)
    result = _rpc_call(self._rpc_client, "object_library.load_entry", query)
    assert isinstance(result, rpc_api.LoadObjectQueryResponse)
    return result

  def delete_entry(self, object_name: str) -> rpc_api.DeleteObjectQueryResponse:
    """Delete an object from the library.

    Args:
      object_name: Name of the object to delete.
    """
    entry = rpc_api.DeleteObjectQuery(object_name=object_name)
    result = _rpc_call(self._rpc_client, "object_library.delete_entry", entry)
    assert isinstance(result, rpc_api.DeleteObjectQueryResponse)
    return result

  def rename_entry(
      self, old_name: str, new_name: str, allow_overwrite: bool = False
  ) -> rpc_api.RenameObjectQueryResponse:
    """Rename an object in the library.

    Args:
      old_name: Current name of the object.
      new_name: New name for the object.
      allow_overwrite: Replace an existing entry named new_name.
    """
    query = rpc_api.RenameObjectQuery(
        old_name=old_name, new_name=new_name, allow_overwrite=allow_overwrite
    )
    result = _rpc_call(self._rpc_client, "object_library.rename_entry", query)
    assert isinstance(result, rpc_api.RenameObjectQueryResponse)
    return result

  def duplicate_entry(
      self, source_name: str, dest_name: str
  ) -> rpc_api.DuplicateObjectQueryResponse:
    """Duplicate an object under a new name.

    Args:
      source_name: Name of the object to copy.
      dest_name: Name for the new copy.
    """
    query = rpc_api.DuplicateObjectQuery(
        source_name=source_name, dest_name=dest_name
    )
    result = _rpc_call(
        self._rpc_client, "object_library.duplicate_entry", query
    )
    assert isinstance(result, rpc_api.DuplicateObjectQueryResponse)
    return result

  def segment_object(
      self,
      frames: np.ndarray,
      positive_points: Sequence[np.ndarray] | None = None,
      negative_points: Sequence[np.ndarray] | None = None,
      timeout: int | None = None,
  ) -> rpc_api.ObjectSegmentationQueryResponse:
    """Segment an object from video frames using point prompts.

    Args:
      frames: RGB video frames as [T, H, W, 3] uint8 array.
      positive_points: List of [N, 3] points (T, Y, X) on the object.
      negative_points: List of [N, 3] points (T, Y, X) off the object.
      timeout: RPC timeout in milliseconds, or None for default.
    """
    query = rpc_api.ObjectSegmentationQuery(
        frames=frames,
        positive_points=list(positive_points or []),
        negative_points=list(negative_points or []),
    )
    result = _rpc_call(
        self._rpc_client, "object_library.segment_object", query, timeout
    )
    assert isinstance(result, rpc_api.ObjectSegmentationQueryResponse)
    return result

  def segment_object_from_annotations(
      self,
      frames: np.ndarray,
      annotations: Sequence[ObjectAnnotationPoint],
      timeout: int | None = None,
  ) -> rpc_api.ObjectSegmentationQueryResponse:
    """Segment an object using a flat list of point annotations.

    This helper mirrors the HRI REST API payload by converting point
    annotations into the RPC query format.

    Args:
      frames: RGB video frames as [T, H, W, 3] uint8 array.
      annotations: Sequence of point annotations with frame indices and labels.
      timeout: RPC timeout in milliseconds, or None for default.

    Returns:
      Response containing segmentation masks for the queried object.
    """
    positive_points: list[np.ndarray] = []
    negative_points: list[np.ndarray] = []
    for annotation in annotations:
      if annotation.label not in (0, 1):
        raise ValueError(
            "annotation label must be 0 (negative) or 1 (positive)"
        )
      point = np.array(
          [[annotation.frame_index, annotation.y, annotation.x]],
          dtype=np.int32,
      )
      if annotation.label == 1:
        positive_points.append(point)
      else:
        negative_points.append(point)

    return self.segment_object(
        frames=frames,
        positive_points=positive_points,
        negative_points=negative_points,
        timeout=timeout,
    )

  def add_object_views(
      self,
      object_name: str,
      frames: np.ndarray,
      segmentation_mask: np.ndarray,
      object_description: str = "",
      timeout: int | None = None,
  ) -> rpc_api.AddObjectViewsQueryResponse:
    """Add views of an object to the library for recognition training.

    Args:
      object_name: Name of the object (creates new or updates existing).
      frames: RGB video frames as [T, H, W, 3] uint8 array.
      segmentation_mask: Object masks as [T, H, W] array.
      object_description: Human-readable description (ignored if empty).
      timeout: RPC timeout in milliseconds, or None for default.
    """
    query = rpc_api.AddObjectViewsQuery(
        object_name=object_name,
        object_description=object_description,
        frames=frames,
        segmentation_mask=segmentation_mask,
    )
    result = _rpc_call(
        self._rpc_client, "object_library.add_object_views", query, timeout
    )
    assert isinstance(result, rpc_api.AddObjectViewsQueryResponse)
    return result

  def get_heatmap(
      self,
      object_name: str,
      auto_scale: bool = False,
      timeout: int | None = None,
  ) -> rpc_api.ObjectHeatmapResponse:
    """Get a live detection heatmap for an object.

    Args:
      object_name: Name of the object to visualize.
      auto_scale: Scale colours within the frame rather than over the fixed
        range.
      timeout: RPC timeout in milliseconds, or None for default.
    """
    query = rpc_api.ObjectHeatmapQuery(
        object_name=object_name, auto_scale=auto_scale
    )
    result = _rpc_call(
        self._rpc_client, "object_library.get_heatmap", query, timeout
    )
    assert isinstance(result, rpc_api.ObjectHeatmapResponse)
    return result


class TrajectoryLibraryClient:
  """Client for managing stored trajectories for replay."""

  def __init__(self, rpc_client: client.BaseClient):
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def list_entries(self) -> rpc_api.ListTrajectoriesResponse:
    """List all trajectories in the library."""
    result = _rpc_call(self._rpc_client, "trajectory_library.list_entries")
    assert isinstance(result, rpc_api.ListTrajectoriesResponse)
    return result

  def add_entry(
      self,
      trajectory: rpc_api.TrajectoryLibraryEntry,
      allow_overwrite: bool = False,
  ) -> rpc_api.AddTrajectoryQueryResponse:
    """Add a trajectory to the library.

    Args:
      trajectory: Trajectory entry to add.
      allow_overwrite: Whether to overwrite existing trajectory with same name.
    """
    entry = rpc_api.AddTrajectoryQuery(
        trajectory=trajectory,
        allow_overwrite=allow_overwrite,
    )
    result = _rpc_call(self._rpc_client, "trajectory_library.add_entry", entry)
    assert isinstance(result, rpc_api.AddTrajectoryQueryResponse)
    return result

  def delete_entry(
      self, trajectory_name: str
  ) -> rpc_api.DeleteTrajectoryQueryResponse:
    """Delete a trajectory from the library.

    Args:
      trajectory_name: Name of the trajectory to delete.
    """
    entry = rpc_api.DeleteTrajectoryQuery(trajectory_name=trajectory_name)
    result = _rpc_call(
        self._rpc_client, "trajectory_library.delete_entry", entry
    )
    assert isinstance(result, rpc_api.DeleteTrajectoryQueryResponse)
    return result

  def rename_entry(
      self, old_name: str, new_name: str, allow_overwrite: bool = False
  ) -> rpc_api.RenameTrajectoryQueryResponse:
    """Rename a trajectory in the library.

    Args:
      old_name: Current name of the trajectory.
      new_name: New name for the trajectory.
      allow_overwrite: Replace an existing entry named new_name.
    """
    query = rpc_api.RenameTrajectoryQuery(
        old_name=old_name, new_name=new_name, allow_overwrite=allow_overwrite
    )
    result = _rpc_call(
        self._rpc_client, "trajectory_library.rename_entry", query
    )
    assert isinstance(result, rpc_api.RenameTrajectoryQueryResponse)
    return result

  def duplicate_entry(
      self, source_name: str, dest_name: str
  ) -> rpc_api.DuplicateTrajectoryQueryResponse:
    """Duplicate a trajectory under a new name.

    Args:
      source_name: Name of the trajectory to copy.
      dest_name: Name for the new copy.
    """
    query = rpc_api.DuplicateTrajectoryQuery(
        source_name=source_name, dest_name=dest_name
    )
    result = _rpc_call(
        self._rpc_client, "trajectory_library.duplicate_entry", query
    )
    assert isinstance(result, rpc_api.DuplicateTrajectoryQueryResponse)
    return result

  def load_entry(
      self, trajectory_name: str
  ) -> rpc_api.LoadTrajectoryQueryResponse:
    """Load a trajectory from the library by name.

    Args:
      trajectory_name: Name of the trajectory to load.
    """
    query = rpc_api.LoadTrajectoryQuery(trajectory_name=trajectory_name)
    result = _rpc_call(self._rpc_client, "trajectory_library.load_entry", query)
    assert isinstance(result, rpc_api.LoadTrajectoryQueryResponse)
    return result


class VisualPoseCaptureClient:
  """#public Client for capturing a visual pose reference frame server-side.

  The RGB and depth frames stay on the robot from grab to store, so depth
  keeps the dtype the camera produced instead of being squeezed through an
  image codec. Only the annotation travels from here. `get_frame` is the one
  way to read the pair out, and it is SDK-only: the REST surface the IDE uses
  serves RGB alone.

  One capturer serves the whole robot, holding one frame at a time, so the
  last `prepare` wins and two clients capturing at once will interfere. That
  is what the visual trajectory recorder does too, and it suits a robot one
  operator uses at a time.

  Usage:
    # 1. Arm the capturer (switches the arm to TEACH for hand-aiming)
    robot.visual_pose_capture.prepare()

    # 2. Grab a matched RGB+depth frame; the arm firms up again
    robot.visual_pose_capture.capture()

    # 3. Read the pair back to annotate against
    frame = robot.visual_pose_capture.get_frame()

    # 4. Save with the reference mask, or discard to release the capturer
    robot.visual_pose_capture.save(name="infeed", ...)
    robot.visual_pose_capture.discard()
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    self._rpc_client = rpc_client

  def prepare(
      self,
      camera_type: rpc_api.CameraType = rpc_api.CameraType.WRIST,
  ) -> None:
    """#public Arm the capturer and hand the arm over for aiming.

    Drops whatever was held before and switches the robot to TEACH so the
    camera can be positioned by hand. Capturing or discarding puts it back in
    READY, whatever mode the robot was in before.

    Args:
      camera_type: Which camera to capture from, until the next `prepare`.
    """
    query = rpc_api.PrepareVisualPoseCaptureQuery(camera_type=camera_type)
    _rpc_call(self._rpc_client, "visual_pose_capture.prepare", query)

  def capture(self) -> rpc_api.CaptureVisualPoseResponse:
    """#public Grab one matched RGB+depth frame and hold it on the robot.

    Requires an armed capturer. The pair is grabbed in one shot, so the depth
    is the depth of what the RGB shows, and the arm leaves TEACH because the
    aiming is done. Read the pair back with `get_frame`.

    Returns:
      A response whose `error` is None on success. `camera_unavailable` marks
      the one failure worth retrying — the camera had no frame to give;
      anything else means `prepare` was never called.
    """
    result = _rpc_call(self._rpc_client, "visual_pose_capture.capture")
    assert isinstance(result, rpc_api.CaptureVisualPoseResponse)
    return result

  def get_frame(self) -> rpc_api.GetVisualPoseCaptureFrameResponse:
    """#public Read back the matched RGB and depth pair being held.

    Depth comes back in millimetres in the camera's own dtype, unconverted —
    this is the only way to get it out, and the REST surface does not serve it
    at all.

    Both fields are None when nothing is held.
    """
    result = _rpc_call(self._rpc_client, "visual_pose_capture.get_frame")
    assert isinstance(result, rpc_api.GetVisualPoseCaptureFrameResponse)
    return result

  def discard(self) -> None:
    """#public Release the capturer: drop the held frame and disarm.

    Puts the arm back in READY, as capturing does.
    """
    _rpc_call(self._rpc_client, "visual_pose_capture.discard")

  def save(
      self,
      name: str,
      reference_type: rpc_api.VisualReference,
      reference_mask: np.ndarray,
      description: str = "",
      apriltag_metadata: rpc_api.AprilTagPoseMetadata | None = None,
      allow_overwrite: bool = False,
  ) -> rpc_api.SaveVisualPoseCaptureResponse:
    """#public Store the held frame as a visual pose.

    Args:
      name: Name for the visual pose entry.
      reference_type: OBJECT or APRILTAG.
      reference_mask: [H, W] mask marking the reference in the held frame.
      description: Optional description.
      apriltag_metadata: Tag family/id/size for APRILTAG references.
      allow_overwrite: If True, overwrite an existing entry with the same name.

    Returns:
      Response with error field set if the save failed.
    """
    query = rpc_api.SaveVisualPoseCaptureQuery(
        name=name,
        description=description,
        reference_type=reference_type,
        reference_mask=reference_mask,
        apriltag_metadata=apriltag_metadata,
        allow_overwrite=allow_overwrite,
    )
    result = _rpc_call(self._rpc_client, "visual_pose_capture.save", query)
    assert isinstance(result, rpc_api.SaveVisualPoseCaptureResponse)
    return result


class VisualPoseLibraryClient:
  """Client for managing visual poses used for visual servoing."""

  def __init__(self, rpc_client: client.BaseClient):
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def list_entries(self) -> rpc_api.ListVisualPosesResponse:
    """List all visual poses in the library."""
    result = _rpc_call(self._rpc_client, "visual_pose_library.list_entries")
    assert isinstance(result, rpc_api.ListVisualPosesResponse)
    return result

  def add_entry(
      self,
      pose: rpc_api.VisualPoseEntry,
      allow_overwrite: bool = False,
  ) -> rpc_api.AddVisualPoseQueryResponse:
    """Add a visual pose to the library.

    Args:
      pose: Visual pose entry to add.
      allow_overwrite: Whether to overwrite existing pose with same name.
    """
    entry = rpc_api.AddVisualPoseQuery(
        pose=pose,
        allow_overwrite=allow_overwrite,
    )
    result = _rpc_call(self._rpc_client, "visual_pose_library.add_entry", entry)
    assert isinstance(result, rpc_api.AddVisualPoseQueryResponse)
    return result

  def delete_entry(
      self, pose_name: str
  ) -> rpc_api.DeleteVisualPoseQueryResponse:
    """Delete a visual pose from the library.

    Args:
      pose_name: Name of the pose to delete.
    """
    entry = rpc_api.DeleteVisualPoseQuery(pose_name=pose_name)
    result = _rpc_call(
        self._rpc_client, "visual_pose_library.delete_entry", entry
    )
    assert isinstance(result, rpc_api.DeleteVisualPoseQueryResponse)
    return result

  def rename_entry(
      self, old_name: str, new_name: str, allow_overwrite: bool = False
  ) -> rpc_api.RenameVisualPoseQueryResponse:
    """Rename a visual pose in the library.

    Args:
      old_name: Current name of the pose.
      new_name: New name for the pose.
      allow_overwrite: Replace an existing entry named new_name.
    """
    query = rpc_api.RenameVisualPoseQuery(
        old_name=old_name, new_name=new_name, allow_overwrite=allow_overwrite
    )
    result = _rpc_call(
        self._rpc_client, "visual_pose_library.rename_entry", query
    )
    assert isinstance(result, rpc_api.RenameVisualPoseQueryResponse)
    return result

  def duplicate_entry(
      self, source_name: str, dest_name: str
  ) -> rpc_api.DuplicateVisualPoseQueryResponse:
    """Duplicate a visual pose under a new name.

    Args:
      source_name: Name of the pose to copy.
      dest_name: Name for the new copy.
    """
    query = rpc_api.DuplicateVisualPoseQuery(
        source_name=source_name, dest_name=dest_name
    )
    result = _rpc_call(
        self._rpc_client, "visual_pose_library.duplicate_entry", query
    )
    assert isinstance(result, rpc_api.DuplicateVisualPoseQueryResponse)
    return result

  def load_entry(self, pose_name: str) -> rpc_api.LoadVisualPoseQueryResponse:
    """Load a visual pose from the library by name.

    Args:
      pose_name: Name of the pose to load.
    """
    query = rpc_api.LoadVisualPoseQuery(pose_name=pose_name)
    result = _rpc_call(
        self._rpc_client, "visual_pose_library.load_entry", query
    )
    assert isinstance(result, rpc_api.LoadVisualPoseQueryResponse)
    return result

  def segment_reference(
      self,
      frame: np.ndarray,
      positive_points: np.ndarray | None = None,
      negative_points: np.ndarray | None = None,
      timeout: int | None = None,
  ) -> rpc_api.VisualReferenceSegmentationQueryResponse:
    """Segment a visual reference from a single frame using point prompts.

    Args:
      frame: RGB image as [H, W, 3] uint8 array.
      positive_points: Points on the reference as [N, 2] int32 (Y, X).
      negative_points: Points not on the reference as [N, 2] int32 (Y, X).
      timeout: RPC timeout in milliseconds, or None for default.
    """
    query = rpc_api.VisualReferenceSegmentationQuery(
        frame=frame,
        positive_points=(
            positive_points
            if positive_points is not None
            else np.zeros((0, 2), dtype=np.int32)
        ),
        negative_points=(
            negative_points
            if negative_points is not None
            else np.zeros((0, 2), dtype=np.int32)
        ),
    )
    result = _rpc_call(
        self._rpc_client,
        "visual_pose_library.segment_reference",
        query,
        timeout,
    )
    assert isinstance(result, rpc_api.VisualReferenceSegmentationQueryResponse)
    return result


class VisualTrajectoryLibraryClient:
  """Client for managing visual trajectories."""

  def __init__(self, rpc_client: client.BaseClient):
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def list_entries(self) -> rpc_api.ListVisualTrajectoriesResponse:
    """List all visual trajectories in the library."""
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.list_entries"
    )
    assert isinstance(result, rpc_api.ListVisualTrajectoriesResponse)
    return result

  def add_entry(
      self,
      visual_trajectory: rpc_api.VisualTrajectoryLibraryEntry,
      allow_overwrite: bool = False,
  ) -> rpc_api.AddVisualTrajectoryQueryResponse:
    """Add a visual trajectory to the library.

    Args:
      visual_trajectory: Visual trajectory entry to add.
      allow_overwrite: Whether to overwrite existing entry with same name.
    """
    entry = rpc_api.AddVisualTrajectoryQuery(
        visual_trajectory=visual_trajectory,
        allow_overwrite=allow_overwrite,
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.add_entry", entry
    )
    assert isinstance(result, rpc_api.AddVisualTrajectoryQueryResponse)
    return result

  def delete_entry(
      self, visual_trajectory_name: str
  ) -> rpc_api.DeleteVisualTrajectoryQueryResponse:
    """Delete a visual trajectory from the library.

    Args:
      visual_trajectory_name: Name of the visual trajectory to delete.
    """
    entry = rpc_api.DeleteVisualTrajectoryQuery(
        visual_trajectory_name=visual_trajectory_name
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.delete_entry", entry
    )
    assert isinstance(result, rpc_api.DeleteVisualTrajectoryQueryResponse)
    return result

  def rename_entry(
      self, old_name: str, new_name: str, allow_overwrite: bool = False
  ) -> rpc_api.RenameVisualTrajectoryQueryResponse:
    """Rename a visual trajectory in the library.

    Args:
      old_name: Current name of the visual trajectory.
      new_name: New name for the visual trajectory.
      allow_overwrite: Replace an existing entry named new_name.
    """
    query = rpc_api.RenameVisualTrajectoryQuery(
        old_name=old_name, new_name=new_name, allow_overwrite=allow_overwrite
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.rename_entry", query
    )
    assert isinstance(result, rpc_api.RenameVisualTrajectoryQueryResponse)
    return result

  def duplicate_entry(
      self, source_name: str, dest_name: str
  ) -> rpc_api.DuplicateVisualTrajectoryQueryResponse:
    """Duplicate a visual trajectory under a new name.

    Args:
      source_name: Name of the visual trajectory to copy.
      dest_name: Name for the new copy.
    """
    query = rpc_api.DuplicateVisualTrajectoryQuery(
        source_name=source_name, dest_name=dest_name
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.duplicate_entry", query
    )
    assert isinstance(result, rpc_api.DuplicateVisualTrajectoryQueryResponse)
    return result

  def load_entry(
      self, visual_trajectory_name: str
  ) -> rpc_api.LoadVisualTrajectoryQueryResponse:
    """Load a visual trajectory from the library by name.

    Args:
      visual_trajectory_name: Name of the visual trajectory to load.
    """
    query = rpc_api.LoadVisualTrajectoryQuery(
        visual_trajectory_name=visual_trajectory_name
    )
    result = _rpc_call(
        self._rpc_client,
        "visual_trajectory_library.load_entry",
        query,
        timeout=30_000,
    )
    assert isinstance(result, rpc_api.LoadVisualTrajectoryQueryResponse)
    return result

  def add_object_entry(
      self,
      visual_trajectory_name: str,
      visual_trajectory_object_id: str,
      start_idx: int,
      end_idx: int,
      reference_type: rpc_api.VisualReference,
      disp_name: str | None = None,
  ) -> rpc_api.AddVisualTrajectoryObjectResponse:
    """Add a visual trajectory object to a visual trajectory that exists in the
    library

    Args:
      visual_trajectory_name: Name of the visual trajectory that the object is
        to be saved in
      visual_trajectory_object_id: String object_id of the new object
      start_idx: index of where visual_trajectory object is first relevant
      end_idx: index of where visual_trajectory object is no longer relevant
      reference_type: type of visual reference that the object is
      disp_name: human-readable display name; falls back to the object id
        when not provided.
    """
    query = rpc_api.AddVisualTrajectoryObjectQuery(
        name=visual_trajectory_name,
        object_id=visual_trajectory_object_id,
        start_idx=start_idx,
        end_idx=end_idx,
        reference_type=reference_type,
        disp_name=disp_name,
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.add_object_entry", query
    )
    assert isinstance(result, rpc_api.AddVisualTrajectoryObjectResponse)
    return result

  def delete_object_entry(
      self, visual_trajectory_name: str, visual_trajectory_object_id: str
  ) -> rpc_api.DeleteVisualTrajectoryObjectResponse:
    """Delete a visual trajectory obejct from a visual trajectory that exists in
    the library

    Args:
      visual_trajectory_name: Name of the visual trajectory that the object is
        to be deleted from
      visual_trajectory_object_id: string object_id of the object to be deleted
    """
    query = rpc_api.DeleteVisualTrajectoryObjectQuery(
        name=visual_trajectory_name, object_id=visual_trajectory_object_id
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.delete_object_entry", query
    )
    assert isinstance(result, rpc_api.DeleteVisualTrajectoryObjectResponse)

    return result

  def trim(
      self,
      name: str,
      start_frame: int,
      end_frame: int,
  ) -> rpc_api.TrimVisualTrajectoryResponse:
    """Set the active window for a saved trajectory.

    Non-destructive: writes `active_start` / `active_end` attrs on the
    zarr group. Frames outside the window are not deleted from disk;
    downstream consumers see a sliced view at read time and the window
    can be widened later.

    Args:
      name: Name of the visual trajectory to trim.
      start_frame: First frame in the active window (original-frame
        coords, 0-indexed).
      end_frame: Last frame in the active window (original-frame
        coords, 0-indexed, inclusive).
    """
    query = rpc_api.TrimVisualTrajectoryQuery(
        name=name,
        start_frame=start_frame,
        end_frame=end_frame,
    )
    result = _rpc_call(
        self._rpc_client,
        "visual_trajectory_library.trim",
        query,
    )
    assert isinstance(result, rpc_api.TrimVisualTrajectoryResponse)
    return result

  def update_object(
      self,
      name: str,
      object_id: str,
      *,
      masks: np.ndarray | None = None,
      start_idx: int | None = None,
      end_idx: int | None = None,
      reference_type: rpc_api.VisualReference | None = None,
      apriltag_metadata: (
          rpc_api.AprilTagPoseMetadata | None | rpc_api.UnsetType
      ) = rpc_api.UNSET,
      disp_name: str | None = None,
  ) -> rpc_api.UpdateVisualTrajectoryObjectResponse:
    """Partial-update for an existing trajectory object.

    Only the fields the caller passes (i.e. anything not left at its
    `None` / `UNSET` default) are sent to the server.
    `apriltag_metadata=None` is explicit-clear, distinct from omitting
    it; the SDK uses the `UNSET` sentinel for that field's default.

    Args:
      name: Name of the visual trajectory to update.
      object_id: Id of the object to update.
      masks: New reference masks [T, H, W] bool array.
      start_idx: New start frame.
      end_idx: New end frame.
      reference_type: New reference type.
      apriltag_metadata: Set explicitly to `None` to clear; omit to
        leave the stored value alone.
      disp_name: New display name.
    """
    query = rpc_api.UpdateVisualTrajectoryObjectQuery(
        name=name,
        object_id=object_id,
    )
    if masks is not None:
      query.masks = masks
    if start_idx is not None:
      query.start_idx = start_idx
    if end_idx is not None:
      query.end_idx = end_idx
    if reference_type is not None:
      query.reference_type = reference_type
    if apriltag_metadata is not rpc_api.UNSET:
      query.apriltag_metadata = apriltag_metadata
    if disp_name is not None:
      query.disp_name = disp_name

    result = _rpc_call(
        self._rpc_client,
        "visual_trajectory_library.update_object",
        query,
    )
    assert isinstance(result, rpc_api.UpdateVisualTrajectoryObjectResponse)
    return result

  def restore_snapshot(
      self, name: str
  ) -> rpc_api.RestoreVisualTrajectorySnapshotResponse:
    """Restore the in-memory snapshot taken when the trajectory was
    loaded into the buffer. Fails when no snapshot exists for `name`.
    """
    query = rpc_api.RestoreVisualTrajectorySnapshotQuery(name=name)
    result = _rpc_call(
        self._rpc_client,
        "visual_trajectory_library.restore_snapshot",
        query,
    )
    assert isinstance(result, rpc_api.RestoreVisualTrajectorySnapshotResponse)
    return result

  def add_tool(
      self, name: str, object_id: str, start_idx: int, end_idx: int
  ) -> rpc_api.AddVisualTrajectoryToolResponse:
    """
    Add a tool that is used in the visual trajectory from time start_idx to
    end_idx.
    """
    query = rpc_api.AddVisualTrajectoryToolQuery(
        visual_trajectory_name=name,
        object_id=object_id,
        start_idx=start_idx,
        end_idx=end_idx,
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.add_tool", query
    )
    assert isinstance(result, rpc_api.AddVisualTrajectoryToolResponse)
    return result

  def delete_tool(
      self, name: str, start_idx: int, end_idx: int
  ) -> rpc_api.DeleteVisualTrajectoryToolResponse:
    """
    Delete any tool that is used in the visual trajectory from time start_idx to
    end_idx.
    """
    query = rpc_api.DeleteVisualTrajectoryToolQuery(
        visual_trajectory_name=name, start_idx=start_idx, end_idx=end_idx
    )
    result = _rpc_call(
        self._rpc_client, "visual_trajectory_library.delete_tool", query
    )
    assert isinstance(result, rpc_api.DeleteVisualTrajectoryToolResponse)
    return result


class AprilTagClient:
  """Client for AprilTag detection operations.

  Usage:
    # Get camera image first
    camera_data = robot.raw_robot.get_camera_data(rpc_api.CameraType.WRIST)

    # Detect AprilTags with pose estimation (5cm tags)
    response = robot.apriltag.detect(
        image=camera_data.rgb,
        families=[rpc_api.AprilTagFamily.TAG36H11],
        intrinsics=camera_data.intrinsics,
        tag_size=0.05,
    )
    for detection in response.detections:
        print(f"Tag {detection.id}: center={detection.center}")
        if detection.pose:
            print(f"  Translation: {detection.pose.translation}")
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def detect(
      self,
      image: np.ndarray,
      families: Sequence[rpc_api.AprilTagFamily] | None = None,
      intrinsics: np.ndarray | None = None,
      tag_size: float | None = None,
      timeout: int | None = None,
  ) -> rpc_api.AprilTagDetectResponse:
    """Detect AprilTags in a provided image.

    Args:
      image: RGB image as [H, W, 3] uint8 array.
      families: Tag families to detect, or None to detect all families.
      intrinsics: Camera intrinsic matrix for pose estimation.
      tag_size: Tag size in meters for pose estimation.
      timeout: Optional RPC timeout in milliseconds.

    Returns:
      Response containing list of detected AprilTags.
    """
    query = rpc_api.AprilTagDetectQuery(
        image=image,
        families=list(families) if families is not None else None,
        intrinsics=intrinsics,
        tag_size=tag_size,
    )
    result = _rpc_call(self._rpc_client, "apriltag.detect", query, timeout)
    assert isinstance(result, rpc_api.AprilTagDetectResponse)
    return result

  def get_service_info(
      self, timeout: int | None = None
  ) -> rpc_api.AprilTagServiceInfoResponse:
    """Get information about the AprilTag detection service.

    Args:
      timeout: Optional RPC timeout in milliseconds.

    Returns:
      Response containing service availability and model info.
    """
    result = _rpc_call(
        self._rpc_client, "apriltag.get_service_info", timeout=timeout
    )
    assert isinstance(result, rpc_api.AprilTagServiceInfoResponse)
    return result


class BehaviourClient:
  """#public Client for executing robot behaviours asynchronously.

  Behaviours are executed via a ticket system: initiate methods return a
  ticket ID, and the client polls for completion. Convenience methods return
  futures that handle polling automatically.
  """

  def __init__(self, rpc_client_factory: Callable[[], client.BaseClient]):
    """#public Initialize the client.

    Args:
      rpc_client_factory: Factory to create RPC clients (one per thread).
    """
    self._rpc_client_factory: Callable[[], client.BaseClient] = (
        rpc_client_factory
    )
    self._thread_local_client: threading.local = threading.local()
    self._executor: sdk_futures.SingleThreadExecutor = (
        sdk_futures.SingleThreadExecutor()
    )

  def _get_rpc_client(self) -> client.BaseClient:
    """Get or create a thread-local RPC client."""
    rpc_client = getattr(self._thread_local_client, "rpc_client", None)
    if rpc_client is None:
      rpc_client = self._rpc_client_factory()
      self._thread_local_client.rpc_client = rpc_client
    return rpc_client

  def _submit_behaviour(
      self,
      initiate_fn: Callable[[], rpc_api.BehaviourInitiatedResponse],
      timeout: float | None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
      behaviour_type: str = "behaviour",
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Submit a behaviour for async execution and return a future.

    Args:
      initiate_fn: Function that initiates the behaviour and returns ticket.
      timeout: Maximum time to wait for completion, or None for no limit.
      arm: Which arm(s) this behaviour requires.
      behaviour_type: Name for error messages.

    Returns:
      A future that resolves to the ticket status on completion.
    """
    cancel_event = threading.Event()
    ticket_holder: dict[str, str | None] = {"ticket_id": None}

    def _cancel_callback() -> None:
      cancel_event.set()
      if ticket_holder["ticket_id"] is not None:
        try:
          self.cancel_behaviour(ticket_holder["ticket_id"])
        except Exception:  # pylint: disable=broad-except
          pass

    # Registered so a SIGINT / atexit sweep can cancel this behaviour from the
    # main thread; unregistered in the finally once the behaviour resolves.
    token = cancellation.register_cancel(_cancel_callback)

    def _run() -> rpc_api.TicketStatusResponse:
      try:
        response = initiate_fn()
      except Exception as exc:  # pylint: disable=broad-except
        log.warning(
            "behaviour failed to start | type={} cause={}", behaviour_type, exc
        )
        raise RuntimeError(f"{behaviour_type} failed to start") from exc

      if not response.ticket_id:
        # No ticket to poll: the server rejected the request outright.
        raise RuntimeError(
            f"{behaviour_type} failed to start: {response.error}"
        )

      # wait_for_ticket raises BehaviourFailedError on a FAILED terminal
      # state; let it (and TimeoutError/ValueError) propagate unwrapped so
      # the structured server context reaches future.result().
      ticket_holder["ticket_id"] = response.ticket_id
      return self.wait_for_ticket(
          response.ticket_id,
          timeout=timeout,
          cancel_event=cancel_event,
          on_cancel=lambda: self.cancel_behaviour(response.ticket_id) and None,
      )

    def _task() -> rpc_api.TicketStatusResponse:
      try:
        return _run()
      finally:
        cancellation.unregister_cancel(token)

    return self._executor.submit_for_arm(
        arm, _task, cancel_callback=_cancel_callback
    )

  def cancel_behaviour(self, ticket_id: str) -> rpc_api.CancelTicketResponse:
    """Cancel a running behaviour by ticket ID.

    Args:
      ticket_id: Ticket ID to cancel.
    """
    query = rpc_api.CancelTicketQuery(ticket_id=ticket_id)
    result = _rpc_call(self._get_rpc_client(), "behaviour.cancel_ticket", query)
    assert isinstance(result, rpc_api.CancelTicketResponse)
    return result

  def wait_for_ticket(
      self,
      ticket_id: str,
      poll_interval: float = 0.1,
      timeout: float | None = None,
      cancel_event: threading.Event | None = None,
      on_cancel: Callable[[], None] | None = None,
  ) -> rpc_api.TicketStatusResponse:
    """Poll until the ticket completes, fails, or times out.

    Args:
      ticket_id: The ticket ID to wait for.
      poll_interval: Seconds between status checks.
      timeout: Maximum seconds to wait, or None for no limit.
      cancel_event: Event that triggers cancellation when set.
      on_cancel: Callback invoked when cancel_event is set.

    Returns:
      The ticket status once it reaches COMPLETED.

    Raises:
      ValueError: If the ticket is not found.
      TimeoutError: If timeout is reached before completion.
      BehaviourFailedError: If the ticket ends in a FAILED state.
      BehaviourCancelledError: If cancellation is requested and the server does
        not confirm a terminal state within the grace window.
    """
    start = time.time()
    cancel_called = False
    cancel_deadline: float | None = None
    while True:
      if (
          cancel_event is not None
          and cancel_event.is_set()
          and not cancel_called
      ):
        if on_cancel is not None:
          try:
            on_cancel()
          except Exception:  # pylint: disable=broad-except
            pass
        cancel_called = True
        cancel_deadline = time.time() + _CANCEL_GRACE_SECONDS
      status = self.get_ticket_status(ticket_id)
      if status.not_found:
        raise ValueError(f"ticket not found: {ticket_id}")
      if status.info is not None:
        if status.info.status is rpc_api.TicketStatus.FAILED:
          data = status.info.result_data
          if isinstance(data, dict) and "max_applied_force" in data:
            raise AppliedForceLimitError(
                ticket_id=ticket_id,
                termination_reason=status.info.termination_reason,
                error_message=status.info.error_message,
                peak_applied_force=data["peak_applied_force"],
                max_applied_force=data["max_applied_force"],
                result_data=data,
            )
          raise BehaviourFailedError(
              ticket_id=ticket_id,
              termination_reason=status.info.termination_reason,
              error_message=status.info.error_message,
              result_data=data if isinstance(data, dict) else None,
          )
        if status.info.status is rpc_api.TicketStatus.COMPLETED:
          return status
      # After cancellation, the server normally flips the ticket to FAILED
      # within a control step (handled above); this is the backstop for a
      # server that never confirms, so the caller unwinds instead of hanging.
      if cancel_deadline is not None and time.time() > cancel_deadline:
        raise BehaviourCancelledError(ticket_id=ticket_id)
      if timeout is not None and (time.time() - start) > timeout:
        raise TimeoutError(f"ticket {ticket_id} did not complete in {timeout}s")
      time.sleep(poll_interval)

  # non-blocking initiate methods (return ticket_id immediately)

  def initiate_trajectory_motion(
      self,
      trajectory_name: str,
      speed: float = 1.0,
      motion_type: rpc_api.TrajectoryMotionType = (
          rpc_api.TrajectoryMotionType.FULL
      ),
      static_gripper: bool = False,
      go_to_duration: float | None = None,
      steady_pacing: bool = False,
      allowance_factor: float = 1.0,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.2,
      controller: rpc_api.JointPositionsController = (
          rpc_api.JointPositionsController.RUCKIG
      ),
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
      go_to_start_first: bool = True,
      max_applied_force: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate trajectory motion. Returns immediately with ticket_id.

    Args:
      trajectory_name: Name of the trajectory in the library.
      speed: Multiple of the standard rate for a FULL replay; 2.0 plays twice
        as fast, 0.5 half speed. Under steady pacing it scales the cruise (top)
        speed limit rather than the whole timeline, so short moves may not reach
        it. 1.0 replays as recorded. For a go-to it multiplies the arm's
        standard pace.
      motion_type: How to execute the trajectory.
      static_gripper: Whether to keep the gripper static.
      go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      steady_pacing: Replay a FULL motion at the robot's steady traverse rate
        instead of the taught pace, speeding up slowly taught stretches while
        grasps and presses keep their timing. Applies to FULL only.
      allowance_factor: How much more coarsely than the recording steady pacing
        may cut a corner (>= 1.0). Ignored unless steady_pacing.
      controller: Which controller follows the replayed targets. RUCKIG
        reproduces the recorded path; EMA reproduces what the arm does when a
        policy sends that path.
      go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or
        the move to the start before a FULL replay, may take. It ends as soon
        as the arm arrives, and fails if it hasn't by then.
      go_to_start_first: Whether a FULL replay first moves to the trajectory's
        start pose, holding the gripper. Ignored for a relative trajectory,
        which starts wherever the arm is.
      max_applied_force: Force in newtons at the tool centre point, on any world
        axis relative to the start of the motion, held for three arm readings,
        above which the motion stops and fails with AppliedForceLimitError. A
        limited motion also fails if the arm cannot measure force. None only
        reports peak_applied_force.
    """
    query = rpc_api.TrajectoryMotionQuery(
        trajectory_name=trajectory_name,
        speed=speed,
        motion_type=motion_type,
        static_gripper=static_gripper,
        go_to_duration=go_to_duration,
        steady_pacing=steady_pacing,
        allowance_factor=allowance_factor,
        max_linear_error=max_linear_error,
        max_angular_error=max_angular_error,
        controller=controller,
        go_to_timeout_seconds=go_to_timeout_seconds,
        go_to_start_first=go_to_start_first,
        max_applied_force=max_applied_force,
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.trajectory_motion", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_visual_pose_motion(
      self,
      visual_pose_name: str,
      period_seconds: float | None = None,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.1,
      speed: float = 1.0,
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate visual pose motion. Returns immediately with ticket_id.

    Args:
      visual_pose_name: Name of the visual pose to execute.
      period_seconds: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      speed: Multiplies the arm's standard go-to pace.
      go_to_timeout_seconds: The longest the move may take, from looking for
        the visual target to settling on it. It ends as soon as the arm
        arrives.
    """
    query = rpc_api.VisualPoseMotionQuery(
        visual_pose_name=visual_pose_name,
        period_seconds=period_seconds,
        max_linear_error=max_linear_error,
        max_angular_error=max_angular_error,
        speed=speed,
        go_to_timeout_seconds=go_to_timeout_seconds,
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.visual_pose_motion", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_visual_trajectory_motion(
      self,
      visual_trajectory_name: str,
      static_gripper: bool = False,
      steady_pacing: bool = False,
      allowance_factor: float = 1.0,
      motion_type: rpc_api.TrajectoryMotionType = rpc_api.TrajectoryMotionType.FULL,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.2,
      max_dtw_path_cost: float | None = None,
      max_consecutive_missed_matches: int | None = (
          rpc_api.DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
      ),
      *,
      speed: float = 1.0,
      go_to_start_first: bool = True,
      go_to_duration: float | None = None,
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
      rgb_mask_type: rpc_api.VisualTrajectoryRgbMaskType = (
          rpc_api.VisualTrajectoryRgbMaskType.CROP_TO_MASK
      ),
      do_pcl: bool = False,
      max_applied_force: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate visual trajectory motion. Returns immediately with ticket_id.

    Args:
      visual_trajectory_name: Name of the visual trajectory to execute.
      speed: Multiple of the standard rate for a FULL replay; 2.0 plays twice
        as fast, 0.5 half speed. Under steady pacing it scales the cruise (top)
        speed limit rather than the whole timeline, so short moves may not reach
        it. 1.0 replays as recorded. For a go-to it multiplies the arm's
        standard pace.
      static_gripper: Whether to keep the gripper static.
      steady_pacing: Whether to replay at the robot's steady traverse rate
        instead of the taught pace, speeding up slowly taught stretches.
      motion_type: FULL plays the entire trajectory. GO_TO_START uses visual
        servoing to move to the first frame. GO_TO_END uses visual servoing
        to move to the last frame.
      max_consecutive_missed_matches: Number of consecutive visual matching
        attempts with no correspondences at which the motion fails. None allows
        the motion to continue open-loop until the reference is visible again.
      go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or
        the go-to-start before a FULL replay, may take, from looking for the
        visual target to settling on it. It ends as soon as the arm arrives.
      go_to_start_first: Whether a FULL replay first servos to the first
        frame. Ignored when the object isn't in view in the first frame.
      rgb_mask_type: How the recorded target image is masked before UFM
        matching.
      do_pcl: Whether to refine UFM matches with point cloud matching.
      max_applied_force: Force in newtons at the tool centre point, on any world
        axis relative to the start of the motion, held for three arm readings,
        above which the motion stops and fails with AppliedForceLimitError. A
        limited motion also fails if the arm cannot measure force. None only
        reports peak_applied_force.
    """
    query = rpc_api.VisualTrajectoryMotionQuery(
        visual_trajectory_name=visual_trajectory_name,
        speed=speed,
        motion_type=motion_type,
        static_gripper=static_gripper,
        go_to_start_first=go_to_start_first,
        go_to_duration=go_to_duration,
        go_to_timeout_seconds=go_to_timeout_seconds,
        rgb_mask_type=rgb_mask_type,
        do_pcl=do_pcl,
        steady_pacing=steady_pacing,
        allowance_factor=allowance_factor,
        max_linear_error=max_linear_error,
        max_angular_error=max_angular_error,
        max_dtw_path_cost=max_dtw_path_cost,
        max_consecutive_missed_matches=max_consecutive_missed_matches,
        max_applied_force=max_applied_force,
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.visual_trajectory_motion", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_open_gripper(
      self,
      target_position: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate open gripper. Returns immediately with ticket_id.

    Args:
      target_position: Target gripper position, or None for default.
    """
    query = (
        rpc_api.OpenGripperQuery(target_position=target_position)
        if target_position is not None
        else rpc_api.OpenGripperQuery()
    )
    result = _rpc_call(self._get_rpc_client(), "behaviour.open_gripper", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_close_gripper(
      self,
      target_position: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate close gripper. Returns immediately with ticket_id.

    Args:
      target_position: Target gripper position, or None for default.
    """
    query = (
        rpc_api.CloseGripperQuery(target_position=target_position)
        if target_position is not None
        else rpc_api.CloseGripperQuery()
    )
    result = _rpc_call(self._get_rpc_client(), "behaviour.close_gripper", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_go_to_joints(
      self,
      configuration: np.ndarray | Sequence[float],
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate go to joints. Returns immediately with ticket_id.

    Args:
      configuration: Target joint configuration for the arm.
    """
    query = rpc_api.GoToJointsQuery(configuration=np.array(configuration))
    result = _rpc_call(self._get_rpc_client(), "behaviour.go_to_joints", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_go_to_pose(
      self,
      position: np.ndarray | Sequence[float],
      rotation: np.ndarray | Sequence[float],
      rotation_tolerance: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate go to pose. Returns immediately with ticket_id.

    Args:
      position: Target tooltip position [x, y, z] in metres.
      rotation: Target tooltip rotation as a quaternion [w, x, y, z].
      rotation_tolerance: Radians of rotation error to tolerate.
    """
    query = rpc_api.GoToPoseQuery(
        position=np.array(position),
        rotation=np.array(rotation),
        rotation_tolerance=rotation_tolerance,
    )
    result = _rpc_call(self._get_rpc_client(), "behaviour.go_to_pose", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_online_skill_behavior(
      self,
      skill_name: str = "",
      skill_timeout_seconds: float | None = None,
      enable_training: bool = True,
      enable_override: bool = True,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiates a learned behavior. Returns immediately with ticket_id.

    Args:
      query: Query containing the behavior name.
    """
    query = rpc_api.OnlineSkillBehaviorQuery(
        skill_name=skill_name,
        skill_timeout_seconds=skill_timeout_seconds,
        enable_training=enable_training,
        enable_override=enable_override,
    )

    result = _rpc_call(
        self._get_rpc_client(), "behaviour.online_skill_behavior", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_execute_learned_behavior(
      self,
      query: rpc_api.ExecuteLearnedBehaviorQuery,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiates a learned behavior. Returns immediately with ticket_id.

    Args:
      query: Query containing the behavior name.
    """
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.execute_learned_behavior", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_go_to_neutral_pose(
      self,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate go to neutral pose. Returns immediately with ticket_id."""
    query = rpc_api.GoToNeutralPoseQuery()
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.go_to_neutral_pose", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_align_leader_with_follower(
      self,
      timeout_seconds: float = 5.0,
      threshold: float = 0.1,
      period_seconds: float = 0.0,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate align leader with follower. Returns immediately with ticket_id.

    Args:
      timeout_seconds: Maximum seconds to wait for alignment.
      threshold: Joint position threshold for alignment completion.
      period_seconds: Duration over which to linearly interpolate the
        commanded leader target from its initial position to the follower
        position. Zero sends the final target immediately.
    """
    query = rpc_api.AlignLeaderWithFollowerQuery(
        timeout_seconds=timeout_seconds,
        threshold=threshold,
        period_seconds=period_seconds,
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.align_leader_with_follower", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_joint_zeroing(
      self,
      timeout_seconds: float = 360.0,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate joint zeroing. Returns immediately with ticket_id.

    Args:
      timeout_seconds: Maximum seconds to wait for joint zeroing.
    """
    query = rpc_api.JointZeroingQuery(timeout_seconds=timeout_seconds)
    result = _rpc_call(self._get_rpc_client(), "behaviour.joint_zeroing", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_camera_calibration(
      self,
      camera: rpc_api.CameraType = rpc_api.CameraType.WRIST,
      min_depth_mm: float = 250.0,
      max_depth_mm: float = 1000.0,
      num_samples: int = 150,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate a camera calibration. Returns immediately with ticket_id.

    Args:
      camera: The camera to calibrate.
      min_depth_mm: Image regions nearer than this are ignored.
      max_depth_mm: Image regions further than this are ignored.
      num_samples: How many arm poses to sample at.
    """
    query = rpc_api.CameraCalibrationQuery(
        camera=camera,
        min_depth_mm=min_depth_mm,
        max_depth_mm=max_depth_mm,
        num_samples=num_samples,
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.camera_calibration", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_hold_still(
      self,
      timeout_seconds: float,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate hold still. Returns immediately with ticket_id.

    Args:
      timeout_seconds: How long to hold the arm still before ending.
    """
    query = rpc_api.HoldStillQuery(timeout_seconds=timeout_seconds)
    result = _rpc_call(self._get_rpc_client(), "behaviour.hold_still", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_hold_and_wait_for_input(
      self,
      inputs: Collection[rpc_api.OperatorInput],
      timeout_seconds: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate hold and wait for input. Returns immediately with ticket_id.

    Args:
      inputs: The inputs, a press of any of which ends the hold.
      timeout_seconds: How long to wait for a press before failing, or None to
        wait until cancelled.
    """
    query = rpc_api.HoldAndWaitForInputQuery(
        inputs=list(inputs), timeout_seconds=timeout_seconds
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.hold_and_wait_for_input", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_record_data(
      self,
      entry_prefix: str,
      stop_inputs: Collection[rpc_api.OperatorInput],
      teleop_device: rpc_api.TeleopDevice = rpc_api.TeleopDevice.SPACENAV,
      extra_tags: Sequence[str] = (),
      wait_for_write_confirmation: bool = False,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate record data. Returns immediately with ticket_id.

    Args:
      entry_prefix: The prefix of the recorded episode's entry id.
      stop_inputs: The inputs, a press of any of which ends the recording.
      teleop_device: The device the operator drives the arm with.
      extra_tags: Tags added to the recorded episode.
      wait_for_write_confirmation: Whether the episode is held back as a
        pending episode until it is confirmed, rather than saved straight away.
    """
    query = rpc_api.RecordDataQuery(
        entry_prefix=entry_prefix,
        stop_inputs=list(stop_inputs),
        teleop_device=teleop_device,
        extra_tags=list(extra_tags),
        wait_for_write_confirmation=wait_for_write_confirmation,
    )
    result = _rpc_call(self._get_rpc_client(), "behaviour.record_data", query)
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  def initiate_wait_for_object(
      self,
      object_names: Sequence[str],
      timeout_seconds: float | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    """Initiate wait for object. Returns immediately with ticket_id.

    Args:
      object_names: Names of objects to wait for (any match succeeds).
      timeout_seconds: Maximum seconds to wait for detection.
    """
    query = rpc_api.WaitForObjectQuery(
        object_names=list(object_names),
        timeout_seconds=timeout_seconds,
    )
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.wait_for_object", query
    )
    assert isinstance(result, rpc_api.BehaviourInitiatedResponse)
    return result

  # non-blocking convenience methods that return futures. The returned
  # future resolves to the COMPLETED ticket status; calling result() raises
  # BehaviourFailedError if the behaviour ends in a FAILED state (e.g. a
  # typoed trajectory name), so failures surface rather than passing silently.

  def trajectory_motion(
      self,
      trajectory_name: str,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
      speed: float = 1.0,
      motion_type: rpc_api.TrajectoryMotionType = (
          rpc_api.TrajectoryMotionType.FULL
      ),
      static_gripper: bool = False,
      go_to_duration: float | None = None,
      steady_pacing: bool = False,
      allowance_factor: float = 1.0,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.2,
      controller: rpc_api.JointPositionsController = (
          rpc_api.JointPositionsController.RUCKIG
      ),
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
      go_to_start_first: bool = True,
      max_applied_force: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue trajectory motion and return a future.

    Args:
      trajectory_name: Name of the trajectory in the library.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
      speed: Multiple of the standard rate for a FULL replay; 2.0 plays twice
        as fast, 0.5 half speed. Under steady pacing it scales the cruise (top)
        speed limit rather than the whole timeline, so short moves may not reach
        it. 1.0 replays as recorded. For a go-to it multiplies the arm's
        standard pace.
      motion_type: How to execute the trajectory.
      static_gripper: Whether to keep the gripper static.
      go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      steady_pacing: Replay a FULL motion at the robot's steady traverse rate
        instead of the taught pace, speeding up slowly taught stretches while
        grasps and presses keep their timing. Applies to FULL only.
      allowance_factor: How much more coarsely than the recording steady pacing
        may cut a corner (>= 1.0). Ignored unless steady_pacing.
      controller: Which controller follows the replayed targets. RUCKIG
        reproduces the recorded path; EMA reproduces what the arm does when a
        policy sends that path.
      go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or
        the move to the start before a FULL replay, may take. It ends as soon
        as the arm arrives, and fails if it hasn't by then.
      go_to_start_first: Whether a FULL replay first moves to the trajectory's
        start pose, holding the gripper. Ignored for a relative trajectory,
        which starts wherever the arm is.
      max_applied_force: Force in newtons at the tool centre point, on any world
        axis relative to the start of the motion, held for three arm readings,
        above which the motion stops and fails with AppliedForceLimitError. A
        limited motion also fails if the arm cannot measure force. None only
        reports peak_applied_force.

    Returns:
      A future whose result() raises BehaviourFailedError if the behaviour
      fails (e.g. an unknown trajectory_name), or TimeoutError on timeout.
    """
    return self._submit_behaviour(
        lambda: self.initiate_trajectory_motion(
            trajectory_name=trajectory_name,
            speed=speed,
            motion_type=motion_type,
            static_gripper=static_gripper,
            go_to_duration=go_to_duration,
            steady_pacing=steady_pacing,
            allowance_factor=allowance_factor,
            max_linear_error=max_linear_error,
            max_angular_error=max_angular_error,
            controller=controller,
            go_to_timeout_seconds=go_to_timeout_seconds,
            go_to_start_first=go_to_start_first,
            max_applied_force=max_applied_force,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="trajectory_motion",
    )

  def visual_pose_motion(
      self,
      visual_pose_name: str,
      period_seconds: float | None = None,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.1,
      speed: float = 1.0,
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue visual pose motion and return a future.

    Args:
      visual_pose_name: Name of the visual pose to execute.
      period_seconds: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
      speed: Multiplies the arm's standard go-to pace.
      go_to_timeout_seconds: The longest the move may take, from looking for
        the visual target to settling on it. It ends as soon as the arm
        arrives.
    """
    return self._submit_behaviour(
        lambda: self.initiate_visual_pose_motion(
            visual_pose_name=visual_pose_name,
            period_seconds=period_seconds,
            max_linear_error=max_linear_error,
            max_angular_error=max_angular_error,
            speed=speed,
            go_to_timeout_seconds=go_to_timeout_seconds,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="visual_pose_motion",
    )

  def visual_trajectory_motion(
      self,
      visual_trajectory_name: str,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
      static_gripper: bool = False,
      steady_pacing: bool = False,
      allowance_factor: float = 1.0,
      motion_type: rpc_api.TrajectoryMotionType = rpc_api.TrajectoryMotionType.FULL,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.2,
      max_consecutive_missed_matches: int | None = (
          rpc_api.DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
      ),
      *,
      speed: float = 1.0,
      go_to_start_first: bool = True,
      go_to_duration: float | None = None,
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
      rgb_mask_type: rpc_api.VisualTrajectoryRgbMaskType = (
          rpc_api.VisualTrajectoryRgbMaskType.CROP_TO_MASK
      ),
      do_pcl: bool = False,
      max_dtw_path_cost: float | None = None,
      max_applied_force: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue visual trajectory motion and return a future.

    The future's result carries what the matcher saw as
    `result().info.visual_motion_report`; a failed motion's
    BehaviourFailedError carries it as `visual_motion_report`.

    Args:
      visual_trajectory_name: Name of the visual trajectory to execute.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
      speed: Multiple of the standard rate for a FULL replay; 2.0 plays twice
        as fast, 0.5 half speed. Under steady pacing it scales the cruise (top)
        speed limit rather than the whole timeline, so short moves may not reach
        it. 1.0 replays as recorded. For a go-to it multiplies the arm's
        standard pace.
      static_gripper: Whether to keep the gripper static.
      steady_pacing: Whether to replay the path at the robot's own steady
        traverse rate rather than the pace it was taught at, so slowly taught
        stretches are sped up. The path through space is unchanged, and
        stretches where the gripper actuates or a force is applied keep their
        taught timing.
      motion_type: FULL plays the entire trajectory. GO_TO_START uses visual
        servoing to move to the first frame. GO_TO_END uses visual servoing
        to move to the last frame.
      max_consecutive_missed_matches: Number of consecutive visual matching
        attempts with no correspondences at which the motion fails. None allows
        the motion to continue open-loop until the reference is visible again.
      go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or
        the go-to-start before a FULL replay, may take, from looking for the
        visual target to settling on it. It ends as soon as the arm arrives.
      go_to_start_first: Whether a FULL replay first servos to the first
        frame. Ignored when the object isn't in view in the first frame.
      rgb_mask_type: How the recorded target image is masked before UFM
        matching.
      do_pcl: Whether to refine UFM matches with point cloud matching.
      max_dtw_path_cost: Maximum mean distance in metres between the replayed
        and recorded wrist poses before a FULL replay is stopped, or
        float("inf") to never stop it. None uses the robot's configured limit.
        See `rpc_api.VisualTrajectoryMotionQuery`.
      max_applied_force: Force in newtons at the tool centre point, on any world
        axis relative to the start of the motion, held for three arm readings,
        above which the motion stops and fails with AppliedForceLimitError. A
        limited motion also fails if the arm cannot measure force. None only
        reports peak_applied_force.
    """
    return self._submit_behaviour(
        lambda: self.initiate_visual_trajectory_motion(
            visual_trajectory_name=visual_trajectory_name,
            speed=speed,
            static_gripper=static_gripper,
            steady_pacing=steady_pacing,
            allowance_factor=allowance_factor,
            motion_type=motion_type,
            max_linear_error=max_linear_error,
            max_angular_error=max_angular_error,
            max_consecutive_missed_matches=max_consecutive_missed_matches,
            go_to_start_first=go_to_start_first,
            max_applied_force=max_applied_force,
            go_to_duration=go_to_duration,
            go_to_timeout_seconds=go_to_timeout_seconds,
            rgb_mask_type=rgb_mask_type,
            do_pcl=do_pcl,
            max_dtw_path_cost=max_dtw_path_cost,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="visual_trajectory_motion",
    )

  def open_gripper(
      self,
      target_position: float | None = None,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue open gripper and return a future.

    Args:
      target_position: Target gripper position, or None for default.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_open_gripper(
            target_position=target_position,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="open_gripper",
    )

  def close_gripper(
      self,
      target_position: float | None = None,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue close gripper and return a future.

    Args:
      target_position: Target gripper position, or None for default.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_close_gripper(
            target_position=target_position,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="close_gripper",
    )

  def go_to_joints(
      self,
      configuration: np.ndarray | Sequence[float],
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue go to joints and return a future.

    Args:
      configuration: Target joint configuration for the arm.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_go_to_joints(
            configuration=configuration,
        ),
        timeout=timeout,
        arm=arm,
    )

  def go_to_pose(
      self,
      position: np.ndarray | Sequence[float],
      rotation: np.ndarray | Sequence[float],
      rotation_tolerance: float | None = None,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue a tooltip move to a cartesian pose and return a future.

    The pose is expressed in the world frame, whose origin is the robot base
    and whose z axis points up. The gripper is left where it is.

    The future fails if no reachable joint configuration puts the tooltip at
    the requested position, or if the closest one misses the requested
    rotation by more than the tolerance.

    Args:
      position: Target tooltip position [x, y, z] in metres.
      rotation: Target tooltip rotation as a quaternion [w, x, y, z].
      rotation_tolerance: How far, in radians, the achieved rotation may sit
        from the requested one. Defaults to 0.1 rad.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_go_to_pose(
            position=position,
            rotation=rotation,
            rotation_tolerance=rotation_tolerance,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="go_to_pose",
    )

  def online_skill_behavior(
      self,
      skill_name: str = "",
      skill_timeout_seconds: float | None = None,
      enable_training: bool = True,
      enable_override: bool = True,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue execution of a learned behavior and return a future.

    Args:
      query: Query containing the behavior name.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_online_skill_behavior(
            skill_name=skill_name,
            skill_timeout_seconds=skill_timeout_seconds,
            enable_training=enable_training,
            enable_override=enable_override,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="online_skill_behavior",
    )

  def execute_learned_behavior(
      self,
      query: rpc_api.ExecuteLearnedBehaviorQuery,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue execution of a learned behavior and return a future.

    Args:
      query: Query containing the behavior name.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_execute_learned_behavior(query),
        timeout=timeout,
        arm=arm,
        behaviour_type="execute_learned_behavior",
    )

  def go_to_neutral_pose(
      self,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue go to neutral pose and return a future.

    Args:
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        self.initiate_go_to_neutral_pose,
        timeout=timeout,
        arm=arm,
        behaviour_type="go_to_neutral_pose",
    )

  def align_leader_with_follower(
      self,
      timeout_seconds: float = 5.0,
      threshold: float = 0.1,
      period_seconds: float = 0.0,
      timeout: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Align leader arm with follower and return a future.

    Args:
      timeout_seconds: Maximum seconds for alignment to complete.
      threshold: Joint position threshold for alignment.
      period_seconds: Duration over which to linearly interpolate the
        commanded leader target from its initial position to the follower
        position. Zero sends the final target immediately.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_align_leader_with_follower(
            timeout_seconds=timeout_seconds,
            threshold=threshold,
            period_seconds=period_seconds,
        ),
        timeout=timeout,
        arm=arm,
        behaviour_type="align_leader_with_follower",
    )

  def joint_zeroing(
      self,
      timeout_seconds: float = 360.0,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue joint zeroing and return a future.

    Calibrates every arm joint against its hard stop, so joint positions are
    true angles. A joint's reading can shift when the arm powers on or is
    stopped, since STOP resets it; the calibration lasts until the arm's next
    enable. The arm moves through each joint's range, starting from wherever it
    is, so the workspace must be clear. Takes one to two minutes.

    Args:
      timeout_seconds: Maximum seconds to wait for joint zeroing.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_joint_zeroing(timeout_seconds=timeout_seconds),
        timeout=None,
        arm=arm,
        behaviour_type="joint_zeroing",
    )

  def camera_calibration(
      self,
      camera: rpc_api.CameraType = rpc_api.CameraType.WRIST,
      min_depth_mm: float = 250.0,
      max_depth_mm: float = 1000.0,
      num_samples: int = 150,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue a camera calibration and return a future.

    The arm moves by itself through `num_samples` poses around two views,
    forward and down, for several minutes, then holds still while the camera's
    pose is fitted. Keep the area clear and the scene still. The robot must be
    zeroed first if it needs zeroing.

    The result is staged, not used: check it, then apply it with
    `robot.calibration.apply` and restart the robot's software.

    Args:
      camera: The camera to calibrate. Only the wrist camera is supported.
      min_depth_mm: Image regions nearer than this are ignored.
      max_depth_mm: Image regions further than this are ignored.
      num_samples: How many arm poses to sample at, an even number.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_camera_calibration(
            camera=camera,
            min_depth_mm=min_depth_mm,
            max_depth_mm=max_depth_mm,
            num_samples=num_samples,
        ),
        timeout=None,
        arm=arm,
        behaviour_type="camera_calibration",
    )

  def hold_still(
      self,
      timeout_seconds: float,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue hold still and return a future.

    The arm holds its current pose (and grip) for the duration.

    Args:
      timeout_seconds: How long to hold the arm still before ending.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_hold_still(
            timeout_seconds=timeout_seconds,
        ),
        timeout=None,
        arm=arm,
        behaviour_type="hold_still",
    )

  def hold_and_wait_for_input(
      self,
      inputs: Collection[rpc_api.OperatorInput],
      timeout_seconds: float | None = None,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue hold and wait for input and return a future.

    The arm holds its current pose (and grip) until the operator presses one of
    `inputs`. Only a press made after the hold starts counts, so an input
    already held down does not end it. The completed ticket's
    `info.result_data["input"]` names the input that was pressed.

    Args:
      inputs: The inputs, a press of any of which ends the hold.
      timeout_seconds: How long to wait for a press before failing, or None to
        wait until cancelled.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_hold_and_wait_for_input(
            inputs=inputs,
            timeout_seconds=timeout_seconds,
        ),
        timeout=None,
        arm=arm,
        behaviour_type="hold_and_wait_for_input",
    )

  def record_data(
      self,
      entry_prefix: str,
      stop_inputs: Collection[rpc_api.OperatorInput],
      teleop_device: rpc_api.TeleopDevice = rpc_api.TeleopDevice.SPACENAV,
      extra_tags: Sequence[str] = (),
      wait_for_write_confirmation: bool = False,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue record data and return a future.

    Records one episode of the operator driving the arm with `teleop_device`.
    The arm holds its pose (and grip) while the operator is not driving it, and
    the recording ends when the operator presses one of `stop_inputs` with the
    arm released. The episode is saved however the recording ends, including
    on a cancel. The completed ticket's `info.result_data["input"]` names the
    stop input that was pressed.

    Args:
      entry_prefix: The prefix of the recorded episode's entry id.
      stop_inputs: The inputs, a press of any of which ends the recording.
      teleop_device: The device the operator drives the arm with.
      extra_tags: Tags added to the recorded episode.
      wait_for_write_confirmation: Whether the episode is held back as a
        pending episode until it is confirmed, rather than saved straight away.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_record_data(
            entry_prefix=entry_prefix,
            stop_inputs=stop_inputs,
            teleop_device=teleop_device,
            extra_tags=extra_tags,
            wait_for_write_confirmation=wait_for_write_confirmation,
        ),
        timeout=None,
        arm=arm,
        behaviour_type="record_data",
    )

  def wait_for_object(
      self,
      object_names: Sequence[str],
      timeout_seconds: float = 30.0,
      arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """#public Enqueue wait for object and return a future.

    Args:
      object_names: Names of objects to wait for (any match succeeds).
      timeout_seconds: Maximum seconds to wait for detection.
      arm: Which arm this behaviour requires.
    """
    return self._submit_behaviour(
        lambda: self.initiate_wait_for_object(
            object_names=object_names,
            timeout_seconds=timeout_seconds,
        ),
        timeout=None,
        arm=arm,
        behaviour_type="wait_for_object",
    )

  # ticket status methods

  def get_ticket_status(self, ticket_id: str) -> rpc_api.TicketStatusResponse:
    """Get the current status of a behaviour ticket.

    Args:
      ticket_id: The ticket ID to query.
    """
    query = rpc_api.TicketStatusQuery(ticket_id=ticket_id)
    result = _rpc_call(self._get_rpc_client(), "behaviour.ticket_status", query)
    assert isinstance(result, rpc_api.TicketStatusResponse)
    return result

  def get_ticket_logs(
      self, ticket_id: str, since_index: int = 0
  ) -> rpc_api.TicketLogsResponse:
    """Get logs for a behaviour ticket.

    Args:
      ticket_id: The ticket ID to get logs for.
      since_index: Return logs starting from this index (for pagination).
    """
    query = rpc_api.TicketLogsQuery(
        ticket_id=ticket_id, since_index=since_index
    )
    result = _rpc_call(self._get_rpc_client(), "behaviour.ticket_logs", query)
    assert isinstance(result, rpc_api.TicketLogsResponse)
    return result

  def list_tickets(self) -> rpc_api.ListTicketsResponse:
    """List all behaviour tickets."""
    query = rpc_api.ListTicketsQuery()
    result = _rpc_call(self._get_rpc_client(), "behaviour.list_tickets", query)
    assert isinstance(result, rpc_api.ListTicketsResponse)
    return result

  def get_replay_notebook_cells(
      self, ticket_ids: Sequence[str]
  ) -> rpc_api.ReplayNotebookCellsResponse:
    """Build notebook replay cells for one or more behaviour tickets.

    Args:
      ticket_ids: Ticket IDs to translate into notebook cell source.
    """
    query = rpc_api.ReplayNotebookCellsQuery(ticket_ids=list(ticket_ids))
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.replay_notebook_cells", query
    )
    assert isinstance(result, rpc_api.ReplayNotebookCellsResponse)
    return result

  def render_sequence_script(
      self, steps: Sequence[rpc_api.SequenceStep], host: str = "localhost"
  ) -> rpc_api.RenderSequenceScriptResponse:
    """Render an authored sequence of steps into one runnable Python script.

    Args:
      steps: Ordered authored steps to translate into a single script.
      host: Hostname the generated script's bootstrap connects to.
    """
    query = rpc_api.RenderSequenceScriptQuery(steps=list(steps), host=host)
    result = _rpc_call(
        self._get_rpc_client(), "behaviour.render_sequence_script", query
    )
    assert isinstance(result, rpc_api.RenderSequenceScriptResponse)
    return result

  def get_viewer_url(self) -> rpc_api.VisualisationUrlResponse:
    """Get the Rerun viewer URL for behaviour visualisation."""
    result = _rpc_call(self._get_rpc_client(), "behaviour.viewer_url")
    assert isinstance(result, rpc_api.VisualisationUrlResponse)
    return result


class TrainerClient:
  """Client for training models.

  Usage:
    # Start training with automatic dataset building
    response = robot.trainer.train_skill_model(
        model_name="pick_up_can_model",
        entry_filters=["pick_up_can*"],
        training_steps=50000,
        batch_size=64,
        prediction_horizon=32,
        model_family="unconditioned",
    )
    if response.error:
        print(f"Failed to start training: {response.error}")
    else:
        print("Training started")

  Monitoring:
    # Poll for training completion
    while True:
        status = robot.trainer.get_training_status()
        if status.is_finished:
            break
        print(f"Training: {status.steps_completed} steps, loss={status.loss}")
        time.sleep(10.0)

    # To cancel training early:
    # robot.trainer.cancel_training()
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def train_skill_model(
      self,
      model_name: str,
      training_steps: int,
      entry_filters: list[str],
      entry_tags: list[str] | None = None,
      cameras: list[str] | None = None,
      model_save_dir: str = "",
      force_rebuild: bool = False,
      use_zero_fallback_for_missing_cameras: bool = False,
      batch_size: int = 64,
      prediction_horizon: int = 32,
      use_joint_torques: bool = False,
      checkpoint_interval_steps: int = 1000,
      max_checkpoints_to_keep: int = 10,
      enable_random_crop: bool = False,
      random_crop_cameras: list[str] | None = None,
      config_overrides: dict[str, Any] | None = None,
      timeout: int | None = None,
      *,
      model_family: rpc_api.SkillModelFamily = "demo_conditioned",
  ) -> rpc_api.StartSkillTrainingResponse:
    """Start model training for a robot skill.

    Initiates asynchronous model training on the server. Only one training
    run can be active at a time. Use get_training_status() to monitor
    progress and cancel_training() to stop early.

    Args:
      model_name: Name for the exported model in the model warehouse.
      training_steps: Total number of training steps to run.
      entry_filters: List of glob patterns for selecting data warehouse entries
          (e.g., ["pick_up_can*", "open_door*"]). Automatically builds and
          caches the dataset. Multiple patterns are combined.
      entry_tags: Required data warehouse tags for entry filtering.
      cameras: Camera names. None uses default cameras; empty list means
          no cameras.
      model_save_dir: Optional directory to save checkpoints. If empty,
          uses default location.
      force_rebuild: If True, rebuild the dataset even if cached version exists.
      use_zero_fallback_for_missing_cameras: If True, zero-fill missing cameras
          during dataset cache generation instead of raising.
      batch_size: Training batch size.
      prediction_horizon: Number of future timesteps to predict.
      use_joint_torques: Whether to include piper_joint_torques in proprio.
      checkpoint_interval_steps: Save checkpoint every N steps. Default 1000.
      max_checkpoints_to_keep: Max checkpoints to keep. Default 10.
      enable_random_crop: Enable random aspect-preserving crop on the
          letterboxed content area.
      random_crop_cameras: Cameras to crop. None or empty with
          enable_random_crop=True means crop every camera in `cameras`.
          Listed names must appear in `cameras`.
      config_overrides: Dotted-path overrides applied to the training
          Config dataclass after construction, e.g.
          {"optimizer.learning_rate": 1e-4}. Use this to set fields that
          are not exposed as dedicated parameters on this method.
      timeout: Optional RPC timeout in milliseconds.
      model_family: Model architecture to train. The default preserves the
          existing demo-conditioned trainer; "unconditioned" selects the
          unconditioned flow-matching trainer.

    Returns:
      Response containing:
        - error: Error message if training could not be started, None on success.

      Use get_training_status() to monitor progress. The status includes:
        - phase: Current phase ("idle", "preparing_dataset", "training", "finished", "failed")
        - export_entries_processed / export_entries_total: Dataset export progress

    Raises:
      ValueError: If entry_filters is empty.
      RuntimeError: If training is already running on the server.
    """
    if model_family not in ("demo_conditioned", "unconditioned"):
      raise ValueError(f"unknown skill model family {model_family!r}")
    if not entry_filters:
      raise ValueError("entry_filters must be a non-empty list")

    # Check if training is already running
    if self.is_training_running():
      status = self.get_training_status()
      raise RuntimeError(
          f"Training is already running on the server "
          f"(step {status.steps_completed}/{status.max_steps}, loss={status.loss:.4f}). "
          f"Please either wait for it to finish or call cancel_training() first."
      )

    query = rpc_api.StartSkillTrainingQuery(
        model_name=model_name,
        training_steps=training_steps,
        entry_filters=entry_filters,
        entry_tags=entry_tags or [],
        cameras=cameras,
        model_save_dir=model_save_dir,
        force_rebuild=force_rebuild,
        use_zero_fallback_for_missing_cameras=(
            use_zero_fallback_for_missing_cameras
        ),
        batch_size=batch_size,
        prediction_horizon=prediction_horizon,
        use_joint_torques=use_joint_torques,
        checkpoint_interval_steps=checkpoint_interval_steps,
        max_checkpoints_to_keep=max_checkpoints_to_keep,
        enable_random_crop=enable_random_crop,
        random_crop_cameras=list(random_crop_cameras or []),
        config_overrides=dict(config_overrides or {}),
    )
    request = (
        query
        if model_family == "demo_conditioned"
        else rpc_api.StartOfflineSkillTrainingQuery(
            model_family=model_family,
            training=query,
        )
    )
    result = _rpc_call(
        self._rpc_client,
        "trainer.train_skill_model",
        request,
        timeout=timeout,
    )
    assert isinstance(result, rpc_api.StartSkillTrainingResponse)
    return result

  def is_training_running(self) -> bool:
    """Check if training is currently running on the server.

    Returns:
      True if training is in progress, False otherwise.
    """
    status = self.get_training_status()
    # Not running if finished OR failed
    if status.is_finished or status.phase in ("finished", "failed", "idle"):
      return False
    return True

  def get_training_status(self) -> rpc_api.TrainingStatusResponse:
    """Get information about the current skill model training status.

    Returns:
      Response containing:
        - is_finished: Whether training has completed
        - steps_completed: Current training step
        - max_steps: Total steps configured
        - loss: Current training loss
        - fps: Training speed (steps per second)
        - seconds_per_step: Time per training step
        - metrics: Additional training metrics dict
        - phase: Current phase ("idle", "preparing_dataset", "training", "finished", "failed")
        - export_entries_processed: Number of entries exported so far
        - export_entries_total: Total entries to export
        - error: Failure reason when phase is "failed", otherwise None
    """
    result = _rpc_call(self._rpc_client, "trainer.get_training_status")
    assert isinstance(result, rpc_api.TrainingStatusResponse)
    return result

  def cancel_training(self) -> rpc_api.CancelTrainingResponse:
    """Cancel the current skill model training.

    Saves a checkpoint before stopping.

    Returns:
      Response containing:
        - success: Whether cancellation was successful
        - error: Error message if cancellation failed
    """
    query = rpc_api.CancelTrainingQuery()
    result = _rpc_call(
        self._rpc_client,
        "trainer.cancel_training",
        query,
        self._CANCEL_TIMEOUT_MS,
    )
    assert isinstance(result, rpc_api.CancelTrainingResponse)
    return result

  def start_online_training(
      self,
      model_name: str,
      training_steps: int,
      online_dataset_dir: str,
      online_model_dir: str,
      init_from_model_id: str = "",
      snapshot_interval_steps: int = 1000,
      cameras: list[str] | None = None,
      batch_size: int = 64,
      prediction_horizon: int = 32,
      use_joint_torques: bool = False,
      use_zero_fallback_for_missing_cameras: bool = False,
      checkpoint_interval_steps: int = 1000,
      max_checkpoints_to_keep: int = 10,
      config_overrides: dict[str, Any] | None = None,
      collect_only: bool = False,
      external_task_id: str = "",
      timeout: int | None = None,
      restart_online_learning: bool = False,
  ) -> rpc_api.StartSkillTrainingResponse:
    """Start online learning on the training server.

    The trainer runs continuously on the growing dataset at
    online_dataset_dir (episodes arrive via the robot backend's forwarder)
    and republishes the served model's safetensors to online_model_dir every
    snapshot_interval_steps for the inference service to hot-reload. To
    warm-start from existing demonstrations, point online_dataset_dir at an
    already-exported dataset's train/ zarr. Both directories are on the
    training server.

    Args:
      model_name: Name for checkpoints/ClearML.
      training_steps: Absolute step cap of the online run.
      online_dataset_dir: Server-side growing trajectory dataset directory.
      online_model_dir: Server-side served-snapshot directory watched by the
        inference service.
      init_from_model_id: Model warehouse ID to warm-start the weights from.
        Strongly recommended: without it the served startup snapshot is an
        untrained model.
      snapshot_interval_steps: Steps between safetensors republishes.
      cameras: Camera names; None uses the server default. Must match what
        the robot records.
      batch_size: Batch size for training.
      prediction_horizon: Number of future steps to predict.
      use_joint_torques: Include piper_joint_torques in proprio.
      use_zero_fallback_for_missing_cameras: Zero-fill missing cameras during
        episode conversion instead of dropping the episode.
      checkpoint_interval_steps: Save a checkpoint every N steps.
      max_checkpoints_to_keep: Number of recent checkpoints kept.
      config_overrides: Dotted-path overrides applied to the training Config
        (e.g. {"online_learning_rate": 3e-5}).
      collect_only: If True, keep the session live and append forwarded
        episodes to online_dataset_dir but run no training (no gradient steps,
        no snapshot republishing). For collecting rollouts into the growing
        dataset while evaluating a served policy.
      external_task_id: External-sim task id (e.g.
        "maniskill/PickCube-v1_MP1000"). When set, the server resolves the
        task's graph-baked schema (proprio/action dims, cameras, image size,
        symmetric norm) from the registry preset. Empty leaves the robot path
        untouched.
      timeout: Optional RPC timeout override in milliseconds.
      restart_online_learning: If True, preserve this model id's derived state
        as timestamped sibling copies, then re-seed from the model's weights
        with an empty growing dataset instead of resuming.

    Returns:
      Response with error=None on success. Use get_online_training_status()
      to monitor and cancel_online_training() to stop.
    """
    query = rpc_api.StartSkillTrainingQuery(
        model_name=model_name,
        training_steps=training_steps,
        online_mode=True,
        online_dataset_dir=online_dataset_dir,
        online_model_dir=online_model_dir,
        init_from_model_id=init_from_model_id,
        snapshot_interval_steps=snapshot_interval_steps,
        cameras=cameras,
        batch_size=batch_size,
        prediction_horizon=prediction_horizon,
        use_joint_torques=use_joint_torques,
        use_zero_fallback_for_missing_cameras=(
            use_zero_fallback_for_missing_cameras
        ),
        checkpoint_interval_steps=checkpoint_interval_steps,
        max_checkpoints_to_keep=max_checkpoints_to_keep,
        config_overrides=config_overrides or {},
        collect_only=collect_only,
        external_task_id=external_task_id,
        restart_online_learning=restart_online_learning,
    )
    result = _rpc_call(
        self._rpc_client, "trainer.start_online_training", query, timeout
    )
    assert isinstance(result, rpc_api.StartSkillTrainingResponse)
    return result

  def start_online_learning(
      self,
      init_from_model_id: str,
      inference_gpu: int | None = None,
      inference_port: int | None = None,
      serve_inference: bool = True,
      training_steps: int = 1_000_000,
      snapshot_interval_steps: int = 1000,
      checkpoint_interval_steps: int = 1000,
      max_checkpoints_to_keep: int = 10,
      cameras: list[str] | None = None,
      batch_size: int = 64,
      prediction_horizon: int = 32,
      use_joint_torques: bool = False,
      use_zero_fallback_for_missing_cameras: bool = False,
      config_overrides: dict[str, Any] | None = None,
      collect_only: bool = False,
      restart_online_learning: bool = False,
      external_task_id: str = "",
      model_name: str = "",
      timeout: int | None = None,
  ) -> rpc_api.StartSkillTrainingResponse:
    """Start an online learning session from one model id and its inference.

    The warm-start model id is the sole handle: the growing dataset, served
    snapshot and checkpoint directories and the exported model name all derive
    from it on the server. Training runs on the training server's boot GPU;
    with serve_inference the server also spawns a hot-reloading inference
    service on the derived served-snapshot directory (on inference_gpu),
    returning its address in the response.

    Args:
      init_from_model_id: Model warehouse id to warm-start from and derive the
        session's directories and export name.
      inference_gpu: CUDA device id for the inference service (None inherits
        the training server's environment).
      inference_port: Port for the inference service (None auto-assigns).
      serve_inference: Also start the hot-reloading inference service.
      training_steps: Absolute step cap of the online run.
      snapshot_interval_steps: Steps between served-snapshot republishes.
      checkpoint_interval_steps: Save a checkpoint every N steps.
      max_checkpoints_to_keep: Number of recent checkpoints kept.
      cameras: Camera names; None uses the server default. Must match the
        warm-start model.
      batch_size: Batch size for training.
      prediction_horizon: Number of future steps to predict.
      use_joint_torques: Include piper_joint_torques in proprio.
      use_zero_fallback_for_missing_cameras: Zero-fill missing cameras during
        episode conversion instead of dropping the episode.
      config_overrides: Dotted-path overrides applied to the training Config
        (e.g. {"online_learning_rate": 3e-5, "data.pretrained_dataset_dir":
        "..."}).
      collect_only: Append forwarded episodes but run no training.
      restart_online_learning: Preserve the id's derived state as timestamped
        sibling copies, then re-seed from the model's weights instead of
        resuming.
      external_task_id: External simulation task identifier. Empty selects the
        robot training path.
      model_name: Override the derived export name (empty derives it from the
        id's prefix lineage).
      timeout: Optional RPC timeout override in milliseconds.

    Returns:
      Response with error=None on success and
      online_learning_inference_address set
      when the inference service started. Monitor with
      get_online_learning_status() and stop with cancel_online_learning().
    """
    query = rpc_api.StartSkillTrainingQuery(
        model_name=model_name,
        training_steps=training_steps,
        online_mode=True,
        online_dataset_dir="",
        online_model_dir="",
        init_from_model_id=init_from_model_id,
        snapshot_interval_steps=snapshot_interval_steps,
        cameras=cameras,
        batch_size=batch_size,
        prediction_horizon=prediction_horizon,
        use_joint_torques=use_joint_torques,
        use_zero_fallback_for_missing_cameras=(
            use_zero_fallback_for_missing_cameras
        ),
        checkpoint_interval_steps=checkpoint_interval_steps,
        max_checkpoints_to_keep=max_checkpoints_to_keep,
        config_overrides=config_overrides or {},
        collect_only=collect_only,
        external_task_id=external_task_id,
        restart_online_learning=restart_online_learning,
        serve_online_learning_inference=serve_inference,
        online_learning_inference_gpu=inference_gpu,
        online_learning_inference_port=inference_port,
    )
    result = _rpc_call(
        self._rpc_client, "trainer.start_online_learning", query, timeout
    )
    assert isinstance(result, rpc_api.StartSkillTrainingResponse)
    return result

  def get_online_training_status(self) -> rpc_api.TrainingStatusResponse:
    """Get the status of the online training run.

    Same shape as get_training_status(), for the online trainer.
    """
    result = _rpc_call(self._rpc_client, "trainer.get_online_training_status")
    assert isinstance(result, rpc_api.TrainingStatusResponse)
    return result

  def get_online_learning_status(self) -> rpc_api.TrainingStatusResponse:
    """Get the status of the online learning session."""
    result = _rpc_call(self._rpc_client, "trainer.get_online_learning_status")
    assert isinstance(result, rpc_api.TrainingStatusResponse)
    return result

  # Longer than the server's stop() join (60s): cancel blocks server-side while
  # the training thread finishes its current step and saves a checkpoint, so a
  # shorter client timeout would raise before the real response arrives.
  _CANCEL_TIMEOUT_MS = 90_000

  def cancel_online_training(self) -> rpc_api.CancelTrainingResponse:
    """Cancel the online training run (a checkpoint is saved on stop)."""
    query = rpc_api.CancelTrainingQuery()
    result = _rpc_call(
        self._rpc_client,
        "trainer.cancel_online_training",
        query,
        self._CANCEL_TIMEOUT_MS,
    )
    assert isinstance(result, rpc_api.CancelTrainingResponse)
    return result

  def cancel_online_learning(self) -> rpc_api.CancelTrainingResponse:
    """Cancel online learning and its session-owned inference service.

    An inference service started separately through model_services.start is
    left untouched.
    """
    query = rpc_api.CancelTrainingQuery()
    result = _rpc_call(
        self._rpc_client,
        "trainer.cancel_online_learning",
        query,
        self._CANCEL_TIMEOUT_MS,
    )
    assert isinstance(result, rpc_api.CancelTrainingResponse)
    return result

  def reset_trainer(self) -> rpc_api.ResetTrainerResponse:
    """Reset the trainer to clean slate - cancel training and clear all state.

    This stops any running training and resets the trainer to initial idle state.

    Returns:
      Response containing:
        - success: Whether reset was successful
        - error: Error message if reset failed
    """
    result = _rpc_call(
        self._rpc_client,
        "trainer.reset_trainer",
        timeout=self._CANCEL_TIMEOUT_MS,
    )
    assert isinstance(result, rpc_api.ResetTrainerResponse)
    return result

  def list_models(self) -> list[dict[str, Any]]:
    """List all exported models from the model warehouse.

    Returns:
      List of model dicts with model_id, timestamp, description, tags.
    """
    result = _rpc_call(self._rpc_client, "trainer.list_models")
    assert isinstance(result, list)
    return result

  def list_model_names_from_checkpoints(self) -> list[str]:
    """List model names that have saved checkpoints.

    Returns:
      List of model names (from checkpoint directory names).
    """
    result = _rpc_call(
        self._rpc_client, "trainer.list_model_names_from_checkpoints"
    )
    assert isinstance(result, list)
    return result

  def list_entry_filters(
      self, search: str = ""
  ) -> rpc_api.ListEntryFiltersResponse:
    """List entry filter IDs from the data warehouse.

    Args:
      search: Optional search term to filter results.

    Returns:
      Response with list of unique entry filter IDs.
    """
    query = rpc_api.ListEntryFiltersQuery(search=search)
    result = _rpc_call(self._rpc_client, "trainer.list_entry_filters", query)
    assert isinstance(result, rpc_api.ListEntryFiltersResponse)
    return result

  def start_export(
      self,
      *,
      checkpoint_step: int | None = None,
      model_name: str | None = None,
      entry_filters: list[str] | None = None,
      entry_tags: list[str] | None = None,
      cameras: list[str] | None = None,
      model_save_dir: str | None = None,
      prediction_horizon: int | None = None,
      use_joint_torques: bool | None = None,
  ) -> rpc_api.StartExportResponse:
    """Export the current or a named historical demo-conditioned model.

    Use `start_current_export` for the current skill-training job, including an
    unconditioned model. This method also supports reconstructing a historical
    demo-conditioned run from its name and training parameters.

    Args:
      checkpoint_step: Export model from this checkpoint step. If None, uses
        the latest checkpoint.
      model_name: Optional name for the model to export.
      entry_filters: List of entry filters used to export the model. Required if
        model_name is provided. You do not need to provide ALL the prefixes
        used, you only need to provide one.
      entry_tags: Required data warehouse tags. Must match training.
      cameras: Camera names. Must match training.
      model_save_dir: Optional directory to where the model checkpoints are
        saved. If empty, uses default location.
      prediction_horizon: Optional prediction horizon to export the model with.
      use_joint_torques: Whether to include piper_joint_torques in proprio.

    Returns:
      Response containing error if export could not be started.
      Use get_export_status() to monitor progress.
    """
    query = rpc_api.StartExportQuery(
        checkpoint_step=checkpoint_step,
        model_name=model_name,
        entry_filters=entry_filters or [],
        entry_tags=entry_tags or [],
        cameras=cameras,
        model_save_dir=model_save_dir,
        prediction_horizon=prediction_horizon,
        use_joint_torques=use_joint_torques,
    )
    result = _rpc_call(self._rpc_client, "trainer.start_export", query)
    assert isinstance(result, rpc_api.StartExportResponse)
    return result

  def start_current_export(
      self,
      *,
      checkpoint_step: int | None = None,
  ) -> rpc_api.StartExportResponse:
    """Export a checkpoint from the current skill-training job.

    The current job remains the active or most recently completed job until
    another job starts, the trainer is reset, or the service restarts.
    A saved checkpoint can be exported while training continues. Concurrent
    export is best effort because checkpoint retention can remove the selected
    step before restoration finishes. Use get_export_status() to detect export
    failures.

    Args:
      checkpoint_step: Checkpoint to export, or None for the latest checkpoint.

    Returns:
      Response containing an error if export could not be started.
      Use get_export_status() to monitor progress and detect failures.
    """
    query = rpc_api.StartCurrentExportQuery(
        checkpoint_step=checkpoint_step,
    )
    result = _rpc_call(
        self._rpc_client,
        "trainer.start_current_export",
        query,
    )
    assert isinstance(result, rpc_api.StartExportResponse)
    return result

  def get_export_status(self) -> rpc_api.ExportStatusResponse:
    """Get the status of an ongoing or completed export.

    Returns:
      Response containing:
        - is_exporting: Whether export is in progress
        - is_finished: Whether export completed (success or failure)
        - error: Error message if export failed
        - model_id: The model ID if export completed successfully
    """
    result = _rpc_call(self._rpc_client, "trainer.get_export_status")
    assert isinstance(result, rpc_api.ExportStatusResponse)
    return result

  def list_checkpoints(self) -> rpc_api.ListCheckpointsResponse:
    """List available checkpoint steps.

    Returns:
      Response containing available checkpoint steps sorted ascending.
    """
    result = _rpc_call(self._rpc_client, "trainer.list_checkpoints")
    assert isinstance(result, rpc_api.ListCheckpointsResponse)
    return result


class ProgressPredictionTrainerClient:
  """Client for training progress prediction models.

  Trains models that predict task completion progress (0-1) from camera images.
  These models are used for behavior termination detection.

  The server automatically manages dataset caching based on entry filters:
  - First call with new filters: builds and caches the dataset
  - Subsequent calls: uses cached dataset if fresh, warns if stale
  - Use force_rebuild=True to get fresh data after a staleness warning

  Usage:
    # Start training from full episodes (single filter)
    response = robot.progress_trainer.train_model(
        model_name="pick_up_can_progress",
        entry_filters=["pick_up_can*"],
        training_steps=10000,
    )

    # Start training from multiple entry filters
    response = robot.progress_trainer.train_model(
        model_name="multi_task_progress",
        entry_filters=["pick_up_can*", "place_object*"],
        human_entry_filters=["dagger_*"],
        training_steps=10000,
    )

  Monitoring:
    # Poll for training completion
    while True:
        status = robot.progress_trainer.get_training_status()
        if status.is_finished:
            break
        print(f"Training: {status.steps_completed}/{status.max_steps}, "
              f"loss={status.loss:.4f}, acc={status.accuracy:.4f}")
        time.sleep(10.0)

    # To cancel training early:
    # robot.progress_trainer.cancel_training()
  """

  def __init__(self, rpc_client: client.BaseClient) -> None:
    """Initialize the client.

    Args:
      rpc_client: RPC client for server communication.
    """
    self._rpc_client = rpc_client

  def train_model(
      self,
      model_name: str,
      training_steps: int,
      entry_filters: list[str] | None = None,
      human_entry_filters: list[str] | None = None,
      force_rebuild: bool = False,
      batch_size: int = 32,
      task_type: str = "classification",
      cameras: list[str] | None = None,
      resume_from: str | None = None,
      checkpoint_interval_steps: int = 1000,
      max_checkpoints_to_keep: int = 10,
  ) -> rpc_api.StartProgressTrainingResponse:
    """Start training a progress prediction model.

    Initiates asynchronous model training on the server. Only one training
    run can be active at a time. Use get_training_status() to monitor
    progress and cancel_training() to stop early.

    At least one of entry_filters or human_entry_filters must be provided:
    - entry_filters: Processes full episodes matching the patterns
    - human_entry_filters: Extracts only human segments from matching episodes

    Args:
      model_name: Name for the exported model in the model warehouse.
      training_steps: Total number of training steps to run.
      entry_filters: Glob patterns for full episode entries
        (e.g., ["pick_up_can*", "place_object*"]).
      human_entry_filters: Glob patterns for human demonstration entries
        (e.g., ["dagger_*"]). Extracts only human segments.
      force_rebuild: If True, rebuild the dataset even if a fresh cache exists.
      batch_size: Training batch size.
      task_type: "classification" for binary done/not-done prediction,
        "regression" for continuous 0-1 progress.
      cameras: Camera names to use (e.g., ["wrist_camera"] or
        ["scene_camera", "wrist_camera"]). Required.
      resume_from: Checkpoint ID to resume from (e.g., "progress_model/20260202-150000").
        If None, starts fresh.
      checkpoint_interval_steps: Save checkpoint every N steps. Default 1000.
      max_checkpoints_to_keep: Max checkpoints to keep. Default 10.

    Returns:
      Response with dataset status and error field if training could not be
      started (e.g., another training run is already active).

    Raises:
      ValueError: If neither entry_filters nor human_entry_filters is provided.
      ValueError: If cameras is not provided.
      RuntimeError: If training is already running on the server.
    """
    if not entry_filters and not human_entry_filters:
      raise ValueError(
          "At least one of entry_filters or human_entry_filters must be provided"
      )

    if not cameras:
      raise ValueError(
          "cameras must be provided (e.g., ['wrist_camera'] or "
          "['scene_camera', 'wrist_camera'])"
      )

    # Check if training is already running
    if self.is_training_running():
      status = self.get_training_status()
      raise RuntimeError(
          f"Training is already running on the server "
          f"(step {status.steps_completed}/{status.max_steps}, loss={status.loss:.4f}). "
          f"Please either wait for it to finish or call cancel_training() first."
      )

    query = rpc_api.StartProgressTrainingQuery(
        model_name=model_name,
        training_steps=training_steps,
        entry_filters=entry_filters,
        human_entry_filters=human_entry_filters,
        force_rebuild=force_rebuild,
        batch_size=batch_size,
        task_type=task_type,
        cameras=cameras,
        resume_from=resume_from,
        checkpoint_interval_steps=checkpoint_interval_steps,
        max_checkpoints_to_keep=max_checkpoints_to_keep,
    )
    result = _rpc_call(self._rpc_client, "trainer.train_progress_model", query)
    assert isinstance(result, rpc_api.StartProgressTrainingResponse)
    return result

  def is_training_running(self) -> bool:
    """Check if training is currently running on the server.

    Returns:
      True if training is in progress, False otherwise.
    """
    status = self.get_training_status()
    # Not running if finished OR failed
    if status.is_finished or status.phase in ("finished", "failed", "idle"):
      return False
    return True

  def get_training_status(self) -> rpc_api.ProgressTrainingStatusResponse:
    """Get information about the current progress prediction training status.

    Returns:
      Response containing:
        - is_finished: Whether training has completed
        - steps_completed: Current training step
        - max_steps: Total steps configured
        - loss: Current training loss
        - fps: Training speed (steps per second)
        - seconds_per_step: Time per training step
        - accuracy: Classification accuracy (if applicable)
        - f1: F1 score (if applicable)
    """
    result = _rpc_call(self._rpc_client, "trainer.get_progress_training_status")
    assert isinstance(result, rpc_api.ProgressTrainingStatusResponse)
    return result

  def cancel_training(self) -> rpc_api.CancelProgressTrainingResponse:
    """Cancel the current progress prediction training.

    Saves a checkpoint before stopping.

    Returns:
      Response indicating success or failure.
    """
    query = rpc_api.CancelProgressTrainingQuery()
    result = _rpc_call(
        self._rpc_client, "trainer.cancel_progress_training", query
    )
    assert isinstance(result, rpc_api.CancelProgressTrainingResponse)
    return result

  def reset_trainer(self) -> rpc_api.ResetTrainerResponse:
    """Reset the progress prediction trainer to initial state.

    Stops any running training and clears all state.

    Returns:
      Response indicating success or failure.
    """
    result = _rpc_call(self._rpc_client, "trainer.reset_progress_trainer")
    assert isinstance(result, rpc_api.ResetTrainerResponse)
    return result

  def start_export(
      self, checkpoint_step: int | None = None
  ) -> rpc_api.StartExportResponse:
    """Start async model export from a specific checkpoint.

    Args:
      checkpoint_step: Export model from this checkpoint step. If None, uses
        the latest checkpoint.

    Returns:
      Response containing error if export could not be started.
      Use get_export_status() to monitor progress.
    """
    query = rpc_api.StartExportQuery(checkpoint_step=checkpoint_step)
    result = _rpc_call(self._rpc_client, "trainer.start_progress_export", query)
    assert isinstance(result, rpc_api.StartExportResponse)
    return result

  def get_export_status(self) -> rpc_api.ExportStatusResponse:
    """Get the status of an ongoing or completed export.

    Returns:
      Response containing:
        - is_exporting: Whether export is in progress
        - is_finished: Whether export completed (success or failure)
        - error: Error message if export failed
        - model_id: The model ID if export completed successfully
    """
    result = _rpc_call(self._rpc_client, "trainer.get_progress_export_status")
    assert isinstance(result, rpc_api.ExportStatusResponse)
    return result

  def list_checkpoints(self) -> rpc_api.ListCheckpointsResponse:
    """List available checkpoint steps.

    Returns:
      Response containing available checkpoint steps sorted ascending.
    """
    result = _rpc_call(self._rpc_client, "trainer.list_progress_checkpoints")
    assert isinstance(result, rpc_api.ListCheckpointsResponse)
    return result


class ArmClient:
  """Arm-scoped client for behaviour/query calls.

  Wraps BehaviourClient methods to automatically specify the arm parameter.
  """

  def __init__(
      self,
      behaviour_client: BehaviourClient,
      arm: sdk_futures.ArmSide,
      query_client: QueryClient,
  ) -> None:
    """Initialize the arm client.

    Args:
      behaviour_client: The behaviour client to delegate to.
      arm: Which arm this client is scoped to.
      query_client: Query client for synchronous operations.
    """
    self._behaviour_client = behaviour_client
    self._arm = arm
    self._query_client = query_client

  def trajectory_motion(
      self,
      trajectory_name: str,
      timeout: float | None = None,
      speed: float = 1.0,
      motion_type: rpc_api.TrajectoryMotionType = (
          rpc_api.TrajectoryMotionType.FULL
      ),
      static_gripper: bool = False,
      go_to_duration: float | None = None,
      steady_pacing: bool = False,
      allowance_factor: float = 1.0,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.2,
      controller: rpc_api.JointPositionsController = (
          rpc_api.JointPositionsController.RUCKIG
      ),
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
      go_to_start_first: bool = True,
      max_applied_force: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Execute a trajectory motion and return a future.

    Args:
      trajectory_name: Name of the trajectory in the library.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      speed: Multiple of the standard rate for a FULL replay; 2.0 plays twice
        as fast, 0.5 half speed. Under steady pacing it scales the cruise (top)
        speed limit rather than the whole timeline, so short moves may not reach
        it. 1.0 replays as recorded. For a go-to it multiplies the arm's
        standard pace.
      motion_type: How to execute the trajectory.
      static_gripper: Whether to keep the gripper static.
      go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      steady_pacing: Replay a FULL motion at the robot's steady traverse rate
        instead of the taught pace, speeding up slowly taught stretches while
        grasps and presses keep their timing. Applies to FULL only.
      allowance_factor: How much more coarsely than the recording steady pacing
        may cut a corner (>= 1.0). Ignored unless steady_pacing.
      controller: Which controller follows the replayed targets. RUCKIG
        reproduces the recorded path; EMA reproduces what the arm does when a
        policy sends that path.
      go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or
        the move to the start before a FULL replay, may take. It ends as soon
        as the arm arrives, and fails if it hasn't by then.
      go_to_start_first: Whether a FULL replay first moves to the trajectory's
        start pose, holding the gripper. Ignored for a relative trajectory,
        which starts wherever the arm is.
      max_applied_force: Force in newtons at the tool centre point, on any world
        axis relative to the start of the motion, held for three arm readings,
        above which the motion stops and fails with AppliedForceLimitError. A
        limited motion also fails if the arm cannot measure force. None only
        reports peak_applied_force.
    """
    return self._behaviour_client.trajectory_motion(
        trajectory_name=trajectory_name,
        timeout=timeout,
        arm=self._arm,
        speed=speed,
        motion_type=motion_type,
        static_gripper=static_gripper,
        go_to_duration=go_to_duration,
        steady_pacing=steady_pacing,
        allowance_factor=allowance_factor,
        max_linear_error=max_linear_error,
        max_angular_error=max_angular_error,
        controller=controller,
        go_to_timeout_seconds=go_to_timeout_seconds,
        go_to_start_first=go_to_start_first,
        max_applied_force=max_applied_force,
    )

  def visual_pose_motion(
      self,
      visual_pose_name: str,
      period_seconds: float | None = None,
      timeout: float | None = None,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.1,
      speed: float = 1.0,
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Execute a visual pose motion and return a future.

    Args:
      visual_pose_name: Name of the visual pose in the library.
      period_seconds: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      speed: Multiplies the arm's standard go-to pace.
      go_to_timeout_seconds: The longest the move may take, from looking for
        the visual target to settling on it. It ends as soon as the arm
        arrives.
    """
    return self._behaviour_client.visual_pose_motion(
        visual_pose_name=visual_pose_name,
        period_seconds=period_seconds,
        timeout=timeout,
        arm=self._arm,
        max_linear_error=max_linear_error,
        max_angular_error=max_angular_error,
        speed=speed,
        go_to_timeout_seconds=go_to_timeout_seconds,
    )

  def visual_trajectory_motion(
      self,
      visual_trajectory_name: str,
      timeout: float | None = None,
      static_gripper: bool = False,
      steady_pacing: bool = False,
      allowance_factor: float = 1.0,
      motion_type: rpc_api.TrajectoryMotionType = rpc_api.TrajectoryMotionType.FULL,
      max_linear_error: float = 0.05,
      max_angular_error: float = 0.2,
      max_consecutive_missed_matches: int | None = (
          rpc_api.DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
      ),
      *,
      speed: float = 1.0,
      go_to_start_first: bool = True,
      go_to_duration: float | None = None,
      go_to_timeout_seconds: float = rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS,
      rgb_mask_type: rpc_api.VisualTrajectoryRgbMaskType = (
          rpc_api.VisualTrajectoryRgbMaskType.CROP_TO_MASK
      ),
      do_pcl: bool = False,
      max_applied_force: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Execute a visual trajectory motion and return a future.

    The future's result carries what the matcher saw as
    `result().info.visual_motion_report`; a failed motion's
    BehaviourFailedError carries it as `visual_motion_report`.

    Args:
      visual_trajectory_name: Name of the visual trajectory in the library.
      timeout: Maximum seconds to wait for completion, or None for no limit.
      speed: Multiple of the standard rate for a FULL replay; 2.0 plays twice
        as fast, 0.5 half speed. Under steady pacing it scales the cruise (top)
        speed limit rather than the whole timeline, so short moves may not reach
        it. 1.0 replays as recorded. For a go-to it multiplies the arm's
        standard pace.
      static_gripper: Whether to keep the gripper static.
      steady_pacing: Whether to replay at the robot's steady traverse rate
        instead of the taught pace, speeding up slowly taught stretches.
      motion_type: FULL plays the entire trajectory. GO_TO_START uses visual
        servoing to move to the first frame. GO_TO_END uses visual servoing
        to move to the last frame.
      max_consecutive_missed_matches: Number of consecutive visual matching
        attempts with no correspondences at which the motion fails. None allows
        the motion to continue open-loop until the reference is visible again.
      go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a
        timeout of at least `rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place
        of a default `go_to_timeout_seconds`; passing it with any other timeout
        is an error.
      go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or
        the go-to-start before a FULL replay, may take, from looking for the
        visual target to settling on it. It ends as soon as the arm arrives.
      go_to_start_first: Whether a FULL replay first servos to the first
        frame. Ignored when the object isn't in view in the first frame.
      rgb_mask_type: How the recorded target image is masked before UFM
        matching.
      do_pcl: Whether to refine UFM matches with point cloud matching.
      max_applied_force: Force in newtons at the tool centre point, on any world
        axis relative to the start of the motion, held for three arm readings,
        above which the motion stops and fails with AppliedForceLimitError. A
        limited motion also fails if the arm cannot measure force. None only
        reports peak_applied_force.
    """
    return self._behaviour_client.visual_trajectory_motion(
        visual_trajectory_name=visual_trajectory_name,
        timeout=timeout,
        arm=self._arm,
        speed=speed,
        static_gripper=static_gripper,
        steady_pacing=steady_pacing,
        allowance_factor=allowance_factor,
        motion_type=motion_type,
        max_linear_error=max_linear_error,
        max_angular_error=max_angular_error,
        max_consecutive_missed_matches=max_consecutive_missed_matches,
        go_to_start_first=go_to_start_first,
        max_applied_force=max_applied_force,
        go_to_duration=go_to_duration,
        go_to_timeout_seconds=go_to_timeout_seconds,
        rgb_mask_type=rgb_mask_type,
        do_pcl=do_pcl,
    )

  def open_gripper(
      self,
      target_position: float | None = None,
      timeout: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Open the gripper and return a future.

    Args:
      target_position: Target gripper position, or None for default.
      timeout: Maximum seconds to wait for completion, or None for no limit.
    """
    return self._behaviour_client.open_gripper(
        target_position=target_position,
        timeout=timeout,
        arm=self._arm,
    )

  def close_gripper(
      self,
      target_position: float | None = None,
      timeout: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Close the gripper and return a future.

    Args:
      target_position: Target gripper position, or None for default.
      timeout: Maximum seconds to wait for completion, or None for no limit.
    """
    return self._behaviour_client.close_gripper(
        target_position=target_position,
        timeout=timeout,
        arm=self._arm,
    )

  def go_to_pose(
      self,
      position: np.ndarray | Sequence[float],
      rotation: np.ndarray | Sequence[float],
      rotation_tolerance: float | None = None,
      timeout: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Move the tooltip to a cartesian pose and return a future.

    The pose is expressed in the world frame, whose origin is the robot base
    and whose z axis points up. The gripper is left where it is.

    Args:
      position: Target tooltip position [x, y, z] in metres.
      rotation: Target tooltip rotation as a quaternion [w, x, y, z].
      rotation_tolerance: How far, in radians, the achieved rotation may sit
        from the requested one. Defaults to 0.1 rad.
      timeout: Maximum seconds to wait for completion, or None for no limit.
    """
    return self._behaviour_client.go_to_pose(
        position=position,
        rotation=rotation,
        rotation_tolerance=rotation_tolerance,
        timeout=timeout,
        arm=self._arm,
    )

  def go_to_neutral_pose(
      self,
      timeout: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Move the arm to a neutral pose and return a future.

    Args:
      timeout: Maximum seconds to wait for completion, or None for no limit.
    """
    return self._behaviour_client.go_to_neutral_pose(
        timeout=timeout, arm=self._arm
    )

  def align_leader_with_follower(
      self,
      timeout_seconds: float = 5.0,
      threshold: float = 0.1,
      period_seconds: float = 0.0,
      timeout: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Align leader arm with follower and return a future.

    Args:
      timeout_seconds: Maximum seconds for alignment to complete.
      threshold: Joint position threshold for alignment.
      period_seconds: Duration over which to linearly interpolate the
        commanded leader target from its initial position to the follower
        position. Zero sends the final target immediately.
      timeout: Maximum seconds to wait for completion, or None for no limit.
    """
    return self._behaviour_client.align_leader_with_follower(
        timeout_seconds=timeout_seconds,
        threshold=threshold,
        period_seconds=period_seconds,
        timeout=timeout,
        arm=self._arm,
    )

  def wait_for_object(
      self,
      object_names: Sequence[str],
      timeout_seconds: float = 30.0,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Wait until an object is detected and return a future.

    Args:
      object_names: Names of objects to wait for (any match succeeds).
      timeout_seconds: Maximum seconds to wait for detection.
    """
    return self._behaviour_client.wait_for_object(
        object_names=object_names,
        timeout_seconds=timeout_seconds,
        arm=self._arm,
    )

  def hold_still(
      self,
      timeout_seconds: float,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Hold the arm still at its current pose for a duration.

    Args:
      timeout_seconds: How long to hold the arm still before ending.
    """
    return self._behaviour_client.hold_still(
        timeout_seconds=timeout_seconds,
        arm=self._arm,
    )

  def hold_and_wait_for_input(
      self,
      inputs: Collection[rpc_api.OperatorInput],
      timeout_seconds: float | None = None,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Hold the arm still until the operator presses one of the given inputs.

    Args:
      inputs: The inputs, a press of any of which ends the hold.
      timeout_seconds: How long to wait for a press before failing, or None to
        wait until cancelled.
    """
    return self._behaviour_client.hold_and_wait_for_input(
        inputs=inputs,
        timeout_seconds=timeout_seconds,
        arm=self._arm,
    )

  def record_data(
      self,
      entry_prefix: str,
      stop_inputs: Collection[rpc_api.OperatorInput],
      teleop_device: rpc_api.TeleopDevice = rpc_api.TeleopDevice.SPACENAV,
      extra_tags: Sequence[str] = (),
      wait_for_write_confirmation: bool = False,
  ) -> sdk_futures.Future[rpc_api.TicketStatusResponse]:
    """Record an episode of the operator driving the arm with a teleop device.

    Args:
      entry_prefix: The prefix of the recorded episode's entry id.
      stop_inputs: The inputs, a press of any of which ends the recording.
      teleop_device: The device the operator drives the arm with.
      extra_tags: Tags added to the recorded episode.
      wait_for_write_confirmation: Whether the episode is held back as a
        pending episode until it is confirmed, rather than saved straight away.
    """
    return self._behaviour_client.record_data(
        entry_prefix=entry_prefix,
        stop_inputs=stop_inputs,
        teleop_device=teleop_device,
        extra_tags=extra_tags,
        wait_for_write_confirmation=wait_for_write_confirmation,
        arm=self._arm,
    )

  def can_see_object(
      self,
      object_names: Sequence[str],
      timeout_seconds: float = 15.0,
  ) -> rpc_api.CanSeeObjectResponse:
    """Check if any of the specified objects are visible (blocking).

    Args:
      object_names: Names of objects to look for.
      timeout_seconds: Maximum seconds to wait for detection.
    """
    return self._query_client.can_see_object(
        object_names=object_names,
        timeout_seconds=timeout_seconds,
    )


class Robot:
  """#public Main client for robot control, aggregating all sub-clients.

  Provides access to execution mode control, raw sensor data, behaviour
  execution, trajectory/object/visual pose libraries, and recording.

  Example:
    robot = Robot("tcp://localhost:7532", "tcp://localhost:7533")
    robot.activate()
    robot.arm.open_gripper().result()
  """

  def __init__(
      self,
      server_address: str,
      query_server_address: str,
      training_server_address: str,
      use_compression: bool = False,
      timeout: int = 5000,
      query_timeout: int | None = None,
      primary_arm: sdk_futures.ArmSide = sdk_futures.ArmSide.LEFT,
  ):
    """#public Initialize the robot client.

    All sub-clients are created lazily on first access, except for the main
    server client which is created eagerly to verify connectivity.

    Args:
      server_address: Main RPC server address (e.g., "tcp://host:7532").
      query_server_address: Query server address (e.g., "tcp://host:7533").
      training_server_address: Training server address (e.g., "tcp://host:7534").
        This server handles both imitation learning and progress prediction.
      use_compression: Whether to compress RPC payloads with zstd.
      timeout: Default timeout in milliseconds for RPC calls.
      query_timeout: Timeout for query server, defaults to timeout if None.
      primary_arm: Arm selection exposed by the `arm` property.
    """
    # Store configuration for lazy client creation
    self._server_address = server_address
    self._query_server_address = query_server_address
    self._training_server_address = training_server_address
    self._use_compression = use_compression
    self._timeout = timeout
    self._query_timeout = (
        query_timeout if query_timeout is not None else timeout
    )
    self._primary_arm_side = primary_arm

    # Eagerly create and ping the main server client to verify connectivity
    self._base_client = client.BaseClient(
        server_address,
        use_compression=use_compression,
        timeout=timeout,
        service_name="rpc server",
    )

    # Warn (don't block) when the SDK and backend are on mismatched r2_labs
    # versions — the ping reply carries the backend's version.
    mismatch = version.version_mismatch_message(
        version.get_version(), self._base_client.server_version
    )
    if mismatch:
      log.warning(mismatch)

    # Ensure Ctrl-C cancels in-flight behaviours across every Robot.
    cancellation.install_handlers()

  @functools.cached_property
  def _query_client(self) -> client.BaseClient:
    """Lazily create the query server client."""
    return client.BaseClient(
        self._query_server_address,
        use_compression=self._use_compression,
        timeout=self._query_timeout,
        service_name="query server",
    )

  @functools.cached_property
  def _training_client(self) -> client.BaseClient:
    """Lazily create the training server client."""
    return client.BaseClient(
        self._training_server_address,
        use_compression=self._use_compression,
        timeout=self._timeout,
        service_name="training server",
    )

  def _make_behaviour_client(self) -> client.BaseClient:
    """Create a new behaviour client (used for concurrent operations)."""
    return client.BaseClient(
        self._server_address,
        use_compression=self._use_compression,
        timeout=self._timeout,
        service_name="main server",
    )

  # --- Public sub-clients (lazy via cached_property) ---

  @functools.cached_property
  def exec_mode(self) -> ExecModeClient:
    """#public Client for execution mode control."""
    return ExecModeClient(self._base_client)

  @functools.cached_property
  def raw_robot(self) -> RawRobotClient:
    """#public Client for raw sensor data access."""
    return RawRobotClient(self._base_client)

  @functools.cached_property
  def column(self) -> ColumnClient:
    """#public Client for actuated column control."""
    return ColumnClient(self._base_client, self.behaviour)

  @functools.cached_property
  def query(self) -> QueryClient:
    """#public Client for synchronous query operations."""
    return QueryClient(self._query_client)

  @functools.cached_property
  def recording(self) -> RecordingClient:
    """#public Client for trajectory recording."""
    return RecordingClient(self._base_client)

  @functools.cached_property
  def visual_trajectory_recording(self) -> VisualRecordingClient:
    """#public Client for visual trajectory recording."""
    return VisualRecordingClient(self._base_client)

  @functools.cached_property
  def visual_pose_capture(self) -> VisualPoseCaptureClient:
    """#public Client for server-side visual pose capture."""
    return VisualPoseCaptureClient(self._base_client)

  @functools.cached_property
  def episode_observer(self) -> EpisodeObserverClient:
    """#public Client for episode recording observer (data gathering UI)."""
    return EpisodeObserverClient(self._base_client)

  @functools.cached_property
  def online_episode_forwarding(self) -> OnlineEpisodeForwardingClient:
    """#public Client for runtime online episode forwarding."""
    return OnlineEpisodeForwardingClient(
        self._base_client, lambda: self._training_client, timeout=self._timeout
    )

  @functools.cached_property
  def collect_data(self) -> CollectDataClient:
    """#public Client for collect-data workflow orchestration."""
    return CollectDataClient(self._base_client)

  @functools.cached_property
  def pending_episodes(self) -> PendingEpisodesClient:
    """#public Client for episodes awaiting confirmation to be saved."""
    return PendingEpisodesClient(self._base_client)

  @functools.cached_property
  def dagger(self) -> DaggerClient:
    """#public Client for DAgger policy-assist orchestration."""
    return DaggerClient(self._base_client)

  @functools.cached_property
  def eval(self) -> EvalClient:
    """#public Client for blinded model evaluation orchestration."""
    return EvalClient(self._base_client)

  @functools.cached_property
  def hardware_health(self) -> HardwareHealthClient:
    """#public Client for hardware health status."""
    return HardwareHealthClient(self._base_client)

  @functools.cached_property
  def zeroing(self) -> ZeroingClient:
    """#public Client for the arms' joint zeroing status."""
    return ZeroingClient(self._base_client)

  @functools.cached_property
  def calibration(self) -> CalibrationClient:
    """#public Client for camera calibrations."""
    return CalibrationClient(self._base_client)

  @functools.cached_property
  def object_library(self) -> ObjectLibraryClient:
    """#public Client for object library management."""
    return ObjectLibraryClient(self._base_client)

  @functools.cached_property
  def trajectory_library(self) -> TrajectoryLibraryClient:
    """#public Client for trajectory library management."""
    return TrajectoryLibraryClient(self._base_client)

  @functools.cached_property
  def visual_pose_library(self) -> VisualPoseLibraryClient:
    """#public Client for visual pose library management."""
    return VisualPoseLibraryClient(self._base_client)

  @functools.cached_property
  def visual_trajectory_library(self) -> VisualTrajectoryLibraryClient:
    """#public Client for visual trajectory library management."""
    return VisualTrajectoryLibraryClient(self._base_client)

  @functools.cached_property
  def apriltag(self) -> AprilTagClient:
    """#public Client for AprilTag detection services."""
    return AprilTagClient(self._base_client)

  @functools.cached_property
  def model_services(self) -> ModelServicesClient:
    """#public Client for managing model inference services."""
    return ModelServicesClient(self._training_client)

  @functools.cached_property
  def models(self) -> ModelsClient:
    """#public Client for the models on the robot's multi-model server."""
    return ModelsClient(self._base_client)

  @functools.cached_property
  def behaviour(self) -> BehaviourClient:
    """#public Client for behaviour execution."""
    return BehaviourClient(self._make_behaviour_client)

  @functools.cached_property
  def trainer(self) -> TrainerClient:
    """#public Client for model training."""
    return TrainerClient(self._training_client)

  @functools.cached_property
  def progress_trainer(self) -> ProgressPredictionTrainerClient:
    """#public Client for progress prediction model training."""
    return ProgressPredictionTrainerClient(self._training_client)

  @functools.cached_property
  def left_arm(self) -> ArmClient:
    """Client for left arm control."""
    return ArmClient(
        self.behaviour,
        sdk_futures.ArmSide.LEFT,
        query_client=self.query,
    )

  @functools.cached_property
  def right_arm(self) -> ArmClient:
    """Client for right arm control."""
    return ArmClient(
        self.behaviour,
        sdk_futures.ArmSide.RIGHT,
        query_client=self.query,
    )

  @property
  def arm(self) -> ArmClient:
    """#public Primary arm client for single-arm usage."""
    if self._primary_arm_side == sdk_futures.ArmSide.LEFT:
      return self.left_arm
    elif self._primary_arm_side == sdk_futures.ArmSide.RIGHT:
      return self.right_arm
    else:
      raise ValueError(f"unsupported primary arm: {self._primary_arm_side}")

  def add_visual_pose_from_frame(
      self,
      name: str,
      description: str,
      reference_type: rpc_api.VisualReference,
      rgb_image: np.ndarray,
      reference_mask: np.ndarray,
      allow_overwrite: bool = False,
      depth_image: np.ndarray | None = None,
      camera: rpc_api.CameraType = rpc_api.CameraType.WRIST,
  ) -> rpc_api.AddVisualPoseQueryResponse:
    """Add a visual pose using an RGB frame and mask.

    If no depth image is provided, the method captures depth from the specified
    robot camera. When depth is unavailable, a zero-filled depth image is used.

    Args:
      name: Name of the visual pose.
      description: Human-readable description for the pose.
      reference_type: Type of visual reference (AR marker or object).
      rgb_image: RGB frame as [H, W, 3] uint8 array.
      reference_mask: Binary mask for the reference as [H, W] array.
      allow_overwrite: Whether to overwrite an existing pose with the same name.
      depth_image: Optional depth image as [H, W, 1] array.
      camera: Camera to query for depth if depth_image is None.

    Returns:
      Response indicating whether the pose was added.
    """
    resolved_depth = depth_image
    if resolved_depth is None:
      camera_response = self.raw_robot.get_camera_data(camera=camera)
      resolved_depth = camera_response.depth

    if resolved_depth is None:
      resolved_depth = np.zeros((*rgb_image.shape[:2], 1), dtype=np.float32)

    pose = rpc_api.VisualPoseEntry(
        name=name,
        description=description,
        reference_type=reference_type,
        rgb_image=rgb_image,
        depth_image=resolved_depth,
        reference_mask=reference_mask,
        camera_type=camera,
    )
    return self.visual_pose_library.add_entry(
        pose=pose,
        allow_overwrite=allow_overwrite,
    )

  def detect_apriltags_from_camera(
      self,
      camera: rpc_api.CameraType = rpc_api.CameraType.WRIST,
      families: Sequence[rpc_api.AprilTagFamily] | None = None,
      tag_size: float | None = None,
      timeout: int | None = None,
  ) -> AprilTagCameraDetection:
    """Capture a camera frame and run AprilTag detection on it.

    Args:
      camera: Camera to capture the frame from.
      families: Tag families to detect, or None to detect all families.
      tag_size: Tag size in meters for pose estimation.
      timeout: Optional RPC timeout in milliseconds for detection.

    Returns:
      Combined camera data and AprilTag detection response.
    """
    resolved_families = list(families) if families is not None else None
    camera_data = self.raw_robot.get_camera_data(camera=camera)
    if camera_data.rgb is None:
      detections = rpc_api.AprilTagDetectResponse(
          detections=[],
          error="camera frame unavailable",
      )
      return AprilTagCameraDetection(
          camera_data=camera_data,
          detections=detections,
      )

    detections = self.apriltag.detect(
        image=camera_data.rgb,
        families=resolved_families,
        intrinsics=camera_data.intrinsics,
        tag_size=tag_size,
        timeout=timeout,
    )
    return AprilTagCameraDetection(
        camera_data=camera_data,
        detections=detections,
    )

  def activate(self) -> rpc_api.ExecutionModeQueryResponse:
    """#public Set the robot to READY mode for accepting behaviour commands.

    Raises:
      RuntimeError: If the mode transition fails.
    """
    response = self.exec_mode.set_execution_mode(
        new_mode=rpc_api.ExecutionMode.READY
    )
    confirmed = self.exec_mode.get_execution_mode()
    if confirmed.current_mode != rpc_api.ExecutionMode.READY:
      raise RuntimeError(
          "failed to set execution mode to READY "
          f"(got {confirmed.current_mode})"
      )
    return response

  def deactivate(self) -> rpc_api.ExecutionModeQueryResponse:
    """#public Set the robot to STOP mode, parking the arm at zero position.

    Raises:
      RuntimeError: If the mode transition fails.
    """
    response = self.exec_mode.set_execution_mode(
        new_mode=rpc_api.ExecutionMode.STOP
    )
    confirmed = self.exec_mode.get_execution_mode()
    if confirmed.current_mode != rpc_api.ExecutionMode.STOP:
      raise RuntimeError(
          f"failed to set execution mode to STOP (got {confirmed.current_mode})"
      )
    return response
