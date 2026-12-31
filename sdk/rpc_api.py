"""RPC API data models for robot control queries and responses."""

import dataclasses
import enum
import math
import os
import warnings
from typing import Any, ClassVar, Literal

import numpy as np

EvalOutcome = Literal["success", "failure"]

# Why a rename/duplicate failed, so callers can distinguish a name clash from a
# missing source or an invalid name. None on success.
ArtefactNameError = Literal["not_found", "conflict", "invalid_name"]


def _env_port(name: str, default: str) -> int:
  """Read a port number from an environment variable.

  Falls back to *default* when the variable is unset or empty.  Raises
  ``ValueError`` with a descriptive message for non-integer values or
  ports outside the valid range (1–65535).

  Port env vars are evaluated at import time, so they must be present in
  the process environment before Python starts (e.g. ``export RPC_PORT=9000``
  or Docker ``env_file``).  Values loaded later by ``dotenv.load_dotenv()``
  will NOT take effect.

  A matching copy of this helper lives in ``bot01/sdk/rest_server/__init__.py``
  for REST/rerun port constants — they're duplicated to avoid a
  cross-package import between r2_labs and bot01.
  """
  raw = os.environ.get(name) or default
  try:
    port = int(raw)
  except ValueError:
    raise ValueError(
        f"Environment variable {name}={raw!r} is not a valid port number"
    ) from None
  if not 1 <= port <= 65535:
    raise ValueError(
        f"Environment variable {name}={port} is outside the valid port range (1–65535)"
    )
  return port


# RPC port defaults — override via env vars RPC_PORT, QUERY_RPC_PORT,
# MODEL_TRAINER_PORT, EVENTS_PUB_PORT.  Setting RPC_PORT shifts all four ports
# unless the others are set independently.
DEFAULT_PORT = _env_port("RPC_PORT", "7532")
DEFAULT_QUERY_PORT = _env_port("QUERY_RPC_PORT", str(DEFAULT_PORT + 1))
DEFAULT_MODEL_TRAINER_PORT = _env_port(
    "MODEL_TRAINER_PORT", str(DEFAULT_PORT + 2)
)
# Port for the pub/sub events broadcast socket (cuff presses, behaviour
# events, ...). Override via EVENTS_PUB_PORT.
DEFAULT_EVENTS_PUB_PORT = _env_port("EVENTS_PUB_PORT", str(DEFAULT_PORT + 3))
# Port for the pub/sub camera broadcast socket (latest-wins JPEG frames).
# Separate socket because camera is drop-stale, unlike never-drop events.
# Override via CAMERA_PUB_PORT.
DEFAULT_CAMERA_PUB_PORT = _env_port("CAMERA_PUB_PORT", str(DEFAULT_PORT + 4))


@enum.unique
class ExecutionMode(enum.Enum):
  """Robot arm execution mode controlling available operations."""

  # In STOP mode, the arm is parked at the zero position and relaxed. While in
  # STOP mode, all execution commands are ignored, but you can still read
  # sensor data.
  STOP = enum.auto()

  # In READY mode, the arm is ready to receive high level commands (eg: execute
  # behaviour, go to object, etc). In this mode, the arm is still and cannot
  # be moved around kinesthetically.
  READY = enum.auto()

  # In TEACH mode, the arm responds to kinesthetic teaching and cuff button
  # presses. All high level and raw commands are ignored in this mode, however
  TEACH = enum.auto()

  # In TELEOP mode, the arm can be controlled via teleoperation.
  TELEOP = enum.auto()

  # Deprecated alias for TELEOP, kept for backwards compatibility with older
  # SDK clients. It behaves like TELEOP with align_leader=False: it never runs
  # the inline leader alignment. New code should use TELEOP. We recommend using
  # the default and letting the mode align the leader for you, otherwise you can
  # pass align_leader=False.
  DATA_COLLECTION_TELEOP = enum.auto()


class ArmsStoppingError(Exception):
  """Raised when a mode change is requested while the arms are stopping.

  The exec-mode RPC handler turns this into an unchanged-mode response carrying
  arms_stopping=True; a direct caller (e.g. a recorder) catches it to report a
  normal rejection instead of failing mid-operation.
  """


class ArmsDisconnectedError(Exception):
  """Raised when a mode change other than STOP is requested while the arm is
  not reporting its state.

  The exec-mode RPC handler turns this into an unchanged-mode response.
  """


@dataclasses.dataclass
class ExecutionModeQuery:
  """Query to get or set the robot execution mode.

  Attributes:
    new_mode: Target mode to transition to, or None to query current mode.
    align_leader: For a gello TELEOP transition, whether to align the leader to
      the follower first so the follower does not snap at switch time. Leave True
      to let the mode align for you; set False only if you have already aligned
      the leader yourself. Ignored for non-teleop modes and spacenav.
  """

  # If the query mode is None, then mode remains unchanged.
  new_mode: ExecutionMode | None = None
  align_leader: bool = True


@dataclasses.dataclass
class ExecutionModeQueryResponse:
  """Response containing the current execution mode.

  Attributes:
    current_mode: The robot's current execution mode after the query.
    available_modes: Modes this robot can actually enter, given the hardware it
      was launched with. Requesting a mode outside this set is rejected. Fixed
      at SDK startup. Defaults to every mode, so a client talking to a server
      that predates the field sees the old, ungated behaviour.
  """

  current_mode: ExecutionMode
  available_modes: list[ExecutionMode] = dataclasses.field(
      default_factory=lambda: list(ExecutionMode)
  )
  # Momentary: true while the arms are parking then de-energising during a STOP.
  # Mode changes are rejected while true. Defaults to False so a client talking
  # to a server that predates the field sees the old, ungated behaviour.
  arms_stopping: bool = False

  def __setstate__(self, state: dict[str, Any]) -> None:
    # Unpickling builds the instance without calling __init__, so field
    # defaults never run: a payload from a server that predates
    # available_modes would otherwise yield an instance missing the attribute
    # entirely, and every reader would raise AttributeError. `state` holds
    # exactly the fields the sender's class had, so its absence is the version
    # signal. Tested for membership, not truthiness — an empty list is a real
    # answer (no modes available) and must not be replaced by the default.
    self.__dict__.update(state)
    if "available_modes" not in state:
      self.available_modes = list(ExecutionMode)
    if "arms_stopping" not in state:
      self.arms_stopping = False


########################
# Robot Sensor queries #
########################


@enum.unique
class CameraType(enum.Enum):
  """Available camera sources on the robot."""

  WRIST = enum.auto()
  SCENE_LEFT = enum.auto()
  SCENE_RIGHT = enum.auto()


@enum.unique
class CameraAvailability(enum.Enum):
  """Availability status for a camera source in current config/runtime state."""

  PRESENT = enum.auto()
  NOT_PRESENT = enum.auto()
  TEMPORARILY_UNAVAILABLE = enum.auto()


@dataclasses.dataclass
class CameraQuery:
  """Query to retrieve camera data.

  Attributes:
    camera: Which camera to read from.
  """

  camera: CameraType


@dataclasses.dataclass
class CameraQueryResponse:
  """Camera data response.

  Attributes:
    availability: Camera availability classification.
    rgb: RGB image as [H, W, 3] uint8 array, or None if unavailable.
    depth: Depth image as [H, W] array, or None if unavailable.
    intrinsics: Camera intrinsic matrix as [3, 3] array, or None.
  """

  availability: CameraAvailability = CameraAvailability.NOT_PRESENT
  rgb: np.ndarray | None = None
  depth: np.ndarray | None = None
  intrinsics: np.ndarray | None = None


@dataclasses.dataclass
class ArmStateQueryResponse:
  """Proprioceptive state of the robot arm.

  Attributes:
    joint_positions: Joint angles in radians as [N] array.
    joint_velocities: Joint velocities as [N] array.
    joint_efforts: Joint torques/forces as [N] array.
    gripper_positions: Gripper finger positions.
    gripper_efforts: Gripper forces.
    wrist_pose: End-effector pose as [7] array (xyz + quaternion).
  """

  joint_positions: np.ndarray | None = None
  joint_velocities: np.ndarray | None = None
  joint_efforts: np.ndarray | None = None

  gripper_positions: np.ndarray | None = None
  gripper_efforts: np.ndarray | None = None
  wrist_pose: np.ndarray | None = None


@enum.unique
class ButtonPeripheralSource(enum.Enum):
  """Source device for a button peripheral input."""

  CUFF = enum.auto()
  PEDAL = enum.auto()


@dataclasses.dataclass
class ButtonPeripheralQuery:
  """Query for button peripheral states."""


@dataclasses.dataclass
class ButtonPeripheralQueryResponse:
  """Raw button states for each control source.

  Attributes:
    buttons_by_source: Mapping from source to button states.
      - For cuff, state order is [A, B, C, D].
      - For pedal, state order is [A, B, C].
      - Value is None when source is unavailable.
  """

  buttons_by_source: dict[ButtonPeripheralSource, list[bool] | None]


@dataclasses.dataclass
class JointTorqueCoefficientQuery:
  """
  Query for the joint torque coefficients
  """

  pass


@dataclasses.dataclass
class JointTorqueCoefficientQueryResponse:
  """
  Joint torque coefficients that are scalar multipliers of the joint torque
  values
  """

  k: tuple[float, ...] | None = None
  b: tuple[float, ...] | None = None
  c: tuple[float, ...] | None = None


##########################
# Object Library queries #
##########################


@dataclasses.dataclass
class ObjectLibraryEntry:
  """One stored view of an object, at full resolution.

  Attributes:
    name: Unique identifier for the object.
    description: Human-readable description.
    rgb_image: RGB frame as [H, W, 3] uint8 array. Empty when the object has
      no stored views.
    object_mask: Binary mask as [H, W] bool array, marking where the object is
      in rgb_image.
  """

  name: str
  description: str
  rgb_image: np.ndarray
  object_mask: np.ndarray


@dataclasses.dataclass
class ObjectMetadataEntry:
  """Lightweight list-card view of an object: identity + compressed preview.

  Used by the list path so it ships small precompressed thumbnails instead of
  the full-resolution frame + mask that `ObjectLibraryEntry` carries.
  """

  name: str
  description: str
  # JPEG-encoded preview image (thumbnail). b"" when there is no preview.
  preview_rgb: bytes
  # PNG-encoded preview mask (lossless), same dimensions as preview_rgb;
  # b"" when there is no preview.
  preview_mask: bytes


@dataclasses.dataclass
class ListObjectsResponse:
  """Response containing metadata for all objects in the library.

  Attributes:
    objects: List of object metadata entries (identity + preview).
  """

  objects: list[ObjectMetadataEntry]


@dataclasses.dataclass
class LoadObjectQuery:
  """Query to load an object from the library.

  Attributes:
    object_name: Name of the object to load.
  """

  object_name: str


@dataclasses.dataclass
class LoadObjectQueryResponse:
  """Response containing the loaded object.

  Attributes:
    object_entry: The object entry, or None if not found. Named to avoid
      shadowing the `object` builtin.
  """

  object_entry: ObjectLibraryEntry | None


@dataclasses.dataclass
class DeleteObjectQuery:
  """Query to delete an object from the library.

  Attributes:
    object_name: Name of the object to delete.
  """

  object_name: str


@dataclasses.dataclass
class DeleteObjectQueryResponse:
  """Response after attempting to delete an object.

  Attributes:
    success: True if the object was deleted.
  """

  success: bool


@dataclasses.dataclass
class RenameObjectQuery:
  """Query to rename an object in the library.

  Attributes:
    old_name: Current name of the object.
    new_name: New name for the object.
    allow_overwrite: Replace an existing entry named new_name.
  """

  old_name: str
  new_name: str
  allow_overwrite: bool = False

  def __setstate__(self, state: dict[str, Any]) -> None:
    # Dataclass defaults are not applied when unpickling a query from an older
    # client, so allow_overwrite would otherwise be absent.
    self.__dict__.update(state)
    if "allow_overwrite" not in state:
      self.allow_overwrite = False


@dataclasses.dataclass
class RenameObjectQueryResponse:
  """Response after attempting to rename an object.

  Attributes:
    success: True if the object was renamed.
    error: Why the rename failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class DuplicateObjectQuery:
  """Query to duplicate an object under a new name.

  Attributes:
    source_name: Name of the object to copy.
    dest_name: Name for the new copy.
  """

  source_name: str
  dest_name: str


@dataclasses.dataclass
class DuplicateObjectQueryResponse:
  """Response after attempting to duplicate an object.

  Attributes:
    success: True if the copy was created.
    error: Why the duplicate failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class DetectObjectQuery:
  """Query to detect a specific object in the scene.

  Attributes:
    name: Name of the object to detect.
  """

  name: str


@dataclasses.dataclass
class ObjectDetectionEntry:
  """A detected object instance in the scene.

  Attributes:
    object_name: Name of the detected object.
    aabb_centre: Center of axis-aligned bounding box in world coords [3].
    aabb_extents: Half-extents of the bounding box [3].
    confidence: Detection confidence score in [0, 1].
  """

  object_name: str

  # Axis aligned bounding box (in world coordinates) of detected object surface
  # points.
  aabb_centre: np.ndarray  # 3-vector
  aabb_extents: np.ndarray  # 3-vector symmetric half-extents from centre.

  # Some heuristic value between 0 and 1 indicating confidence of detection.
  # Probably something proportional to the number of matches patches across all
  # 3 cameras?
  confidence: float


@dataclasses.dataclass
class DetectObjectQueryResponse:
  """Response containing detected object instances.

  Attributes:
    detected_instances: List of detected objects with positions.
  """

  detected_instances: list[ObjectDetectionEntry]


@dataclasses.dataclass
class ObjectSegmentationQuery:
  """Query to segment an object from video frames using point prompts.

  Attributes:
    frames: RGB video frames as [T, H, W, 3] uint8 array.
    positive_points: Points on the object as list of [N, 3] int32 (T, Y, X).
    negative_points: Points not on the object as list of [N, 3] int32 (T, Y, X).
  """

  # [T H W 3] shaped tensor of RGB frames. Dtype is uint8.
  frames: np.ndarray

  # List of 3D (Time, Y, X) tensors of points specified by the user as being on
  # the object. The dtype of each tensor is int32.
  positive_points: list[np.ndarray]

  # List of 3D (Time, Y, X) tensors of points specified by the user as being not
  # on the object. The dtype of each tensor is int32.
  negative_points: list[np.ndarray]


@dataclasses.dataclass
class ObjectSegmentationQueryResponse:
  """Response containing segmentation masks for the queried object.

  Attributes:
    segmentation_mask: Binary masks as [T, H, W] bool array.
  """

  # [T H W] shaped tensor of segmentation masks. Dtype is np.bool_.
  segmentation_mask: np.ndarray


@dataclasses.dataclass
class AddObjectViewsQuery:
  """Query to add views of an object to the library.

  Attributes:
    object_name: Name of the object (creates new or updates existing).
    object_description: Human-readable description (ignored if empty).
    frames: RGB video frames as [T, H, W, 3] uint8 array.
    segmentation_mask: Object masks as [T, H, W] array (castable to float).
  """

  object_name: str

  # Description of the object. If this is an empty string, then it is ignored.
  object_description: str

  # [T H W 3] shaped tensor of RGB frames. Dtype is uint8.
  frames: np.ndarray

  # [T H W] shaped tensor of segmentation masks. Dtype is can be anything that
  # converts to 1.0 and 0.0 when cast to a np.float32.
  segmentation_mask: np.ndarray


@dataclasses.dataclass
class AddObjectViewsQueryResponse:
  """Empty response, maybe will have data in the future."""


##############################
# Trajectory Library queries #
##############################


@enum.unique
class TrajectoryType(enum.Enum):
  """Enum for the different trajectory types."""

  # Absolute trajectory is a series of raw arm and gripper angles.
  JOINT_ABSOLUTE = enum.auto()

  # Joint relative trajctory is a series of arm and gripper angle deltas
  # that are relative to the arm configuration at the start of execution of the
  # trajectory.
  JOINT_RELATIVE = enum.auto()

  # Wrist cartesian relative trajectory is a series of 6-dof wrist poses
  # relative to the wrist pose at the start of execution of the trajectory.
  # The poses are expressed as XYZ position and Quaternion orientation.
  WRIST_CARTESIAN_RELATIVE = enum.auto()


@enum.unique
class TrajectorySource(enum.Enum):
  """Source of joint data for trajectory recording (for metadata tracking)."""

  # Recorded from main robot via kinesthetic teaching.
  ROBOT = enum.auto()

  # Recorded from teleop device with mirroring to main robot.
  TELEOP = enum.auto()


@dataclasses.dataclass
class TrajectoryLibraryEntry:
  """Entry in the trajectory library.

  Includes all of the information needed to replay a trajectory.

  Attributes:
    name: Unique identifier for the trajectory.
    description: Human-readable description.
    trajectory_type: Type indicating how joint positions or poses are defined.
    period_seconds: Total duration of the trajectory in seconds.
    trajectory_init: Starting position configuration of the arm/gripper.
    trajectory_data: Series of robot configurations across trajectory, shaped [N, D].
    trajectory_source: Hardware source the joint data was recorded from.
    num_arm_joints: Number of arm joints on the arm the trajectory was recorded
      with.
    applied_wrench: Wrench forces applied at EE during recording, shaped [N, 6].
  """

  name: str

  description: str

  trajectory_type: TrajectoryType

  # The number of seconds the trajectory spans from start to end.
  period_seconds: float

  # The initial joint configuration of the arm/gripper at the start of the
  # trajectory, during definition time. This is only used for visualisation
  # purposes.
  trajectory_init: np.ndarray

  # The commanded trajectory, a series of robot arm/gripper configurations
  # through time. The shape of this tensor is [N, D] where N is the time
  # dimension. For joint trajectory types each row is [arm joints, gripper]; for
  # the TCP trajectory type it is [x, y, z, qw, qx, qy, qz, gripper].
  trajectory_data: np.ndarray

  # The sensed trajectory that the robot arm/gripper goes through in time. The
  # shape of this tensor is the same as trajectory_data [N,D], where N is the
  # time dimension and D is either [arm joints, gripper] or [tcp pose, gripper]
  # None value is for trajectories recorded pre the commit that this field was
  # introduced as the sensed data was previously not recorded and shouldn't be
  # backfilled for correctness reasons.
  sensed_trajectory_data: np.ndarray | None

  # The source of the joint data used to record this trajectory.
  trajectory_source: TrajectorySource

  # The number of arm joints on the arm this trajectory was recorded with. For
  # joint trajectory types, the first `num_arm_joints` columns of each row are
  # the arm and the rest the gripper.
  num_arm_joints: int

  # Optional per-tick 6D wrench [Fx,Fy,Fz,Tx,Ty,Tz] the operator applied
  # at the EE during recording (e.g. via the cuff DOWN button). Shape
  # [N, 6]. World frame for JOINT_ABSOLUTE / JOINT_RELATIVE;
  # initial-wrist-frame for WRIST_CARTESIAN_RELATIVE. None on trajectories
  # recorded before this field existed.
  applied_wrench: np.ndarray | None = None


@dataclasses.dataclass
class ListTrajectoriesResponse:
  """Response containing all trajectories in the library.

  Attributes:
    trajectories: List of trajectory entries.
  """

  trajectories: list[TrajectoryLibraryEntry]


@dataclasses.dataclass
class AddTrajectoryQuery:
  """Query to add a trajectory to the library.

  Attributes:
    trajectory: The trajectory entry to add.
    allow_overwrite: If True, overwrite existing trajectory with same name.
  """

  trajectory: TrajectoryLibraryEntry

  # Whether to allow overwriting an existing trajectory with the same name.
  allow_overwrite: bool = False


@dataclasses.dataclass
class AddTrajectoryQueryResponse:
  """Response after attempting to add a trajectory.

  Attributes:
    success: True if the trajectory was added.
  """

  success: bool


@dataclasses.dataclass
class DeleteTrajectoryQuery:
  """Query to delete a trajectory from the library.

  Attributes:
    trajectory_name: Name of the trajectory to delete.
  """

  trajectory_name: str


@dataclasses.dataclass
class DeleteTrajectoryQueryResponse:
  """Response after attempting to delete a trajectory.

  Attributes:
    success: True if the trajectory was deleted.
  """

  success: bool


@dataclasses.dataclass
class RenameTrajectoryQuery:
  """Query to rename a trajectory in the library.

  Attributes:
    old_name: Current name of the trajectory.
    new_name: New name for the trajectory.
    allow_overwrite: Replace an existing entry named new_name.
  """

  old_name: str
  new_name: str
  allow_overwrite: bool = False

  def __setstate__(self, state: dict[str, Any]) -> None:
    # Dataclass defaults are not applied when unpickling a query from an older
    # client, so allow_overwrite would otherwise be absent.
    self.__dict__.update(state)
    if "allow_overwrite" not in state:
      self.allow_overwrite = False


@dataclasses.dataclass
class RenameTrajectoryQueryResponse:
  """Response after attempting to rename a trajectory.

  Attributes:
    success: True if the trajectory was renamed.
    error: Why the rename failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class DuplicateTrajectoryQuery:
  """Query to duplicate a trajectory under a new name.

  Attributes:
    source_name: Name of the trajectory to copy.
    dest_name: Name for the new copy.
  """

  source_name: str
  dest_name: str


@dataclasses.dataclass
class DuplicateTrajectoryQueryResponse:
  """Response after attempting to duplicate a trajectory.

  Attributes:
    success: True if the copy was created.
    error: Why the duplicate failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class LoadTrajectoryQuery:
  """Query to load a trajectory from the library.

  Attributes:
    trajectory_name: Name of the trajectory to load.
  """

  trajectory_name: str


@dataclasses.dataclass
class LoadTrajectoryQueryResponse:
  """Response containing the loaded trajectory.

  Attributes:
    trajectory: The trajectory entry, or None if not found.
  """

  trajectory: TrajectoryLibraryEntry | None


########################
# Recording queries    #
########################d


@dataclasses.dataclass
class PrepareRecordingQuery:
  """Query to prepare for trajectory recording.

  Attributes:
    trajectory_type: Type of trajectory to record, e.g. JOINT_ABSOLUTE.
    trajectory_source: The source of the joint data used to record this trajectory.
    timeout_seconds: Duration before auto-stopping recording. None for no limit.
    hold_until_start: If True, keep robot in current mode during prepare and only switch to
      TEACH/TELEOP when start() is called. If False (default), switch mode
      immediately in prepare() so user can move robot before recording starts.
  """

  trajectory_type: TrajectoryType = TrajectoryType.JOINT_ABSOLUTE

  trajectory_source: TrajectorySource = TrajectorySource.ROBOT
  timeout_seconds: float | None = 300.0
  hold_until_start: bool = False


@dataclasses.dataclass
class PrepareRecordingResponse:
  """Response after preparing for recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class StartRecordingResponse:
  """Response after starting recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class StopRecordingResponse:
  """Response after stopping recording, contains the recorded trajectory.

  Attributes:
    trajectory: The resulting recorded trajectory.
    error: Error message documenting reason for failure, otherwise None.
  """

  trajectory: TrajectoryLibraryEntry | None = None
  error: str | None = None


@dataclasses.dataclass
class RecordingStateResponse:
  """Response containing the current recording state."""

  is_recording: bool
  sample_count: int = 0
  trajectory_type: TrajectoryType | None = None
  trajectory_source: TrajectorySource | None = None
  timeout_seconds: float | None = None
  elapsed_seconds: float = 0.0
  timed_out: bool = False


###############################
# Visual Pose Library queries #
###############################


@enum.unique
class VisualReference(enum.Enum):
  """Enum for the different visual reference types."""

  # The visual reference is an Aruco marker
  AR_MARKER = enum.auto()

  # The visual reference is an object or mart of an object. Matching is done
  # with the UFM (or similar) model.
  OBJECT = enum.auto()

  # The visual reference is an AprilTag fiducial marker
  APRILTAG = enum.auto()

  # no visual reference — joint data only
  NONE = enum.auto()


@dataclasses.dataclass
class VisualPoseEntry:
  """A visual pose stored in the library for visual servoing.

  Attributes:
    name: Unique identifier for the pose.
    description: Human-readable description.
    reference_type: Type of visual reference (AR marker or object).
    camera_type: Which camera was used to capture the pose.
    rgb_image: RGB reference image as [H, W, 3] uint8 array.
    depth_image: Depth reference image in millimetres as [H, W, 1] float32
      array, where 0 means "no depth here".
    reference_mask: Mask indicating reference location as [H, W] array.
    apriltag_metadata: Optional metadata for AprilTag-based poses.
  """

  # Name of the visual pose, must be unique.
  name: str

  # Human readable description of pose. Largely optional.
  description: str

  # What kind of visual reference is used for this pose.
  reference_type: VisualReference

  # Which camera was used to capture the visual pose.
  camera_type: CameraType

  # RGB image from the camera taken during pose definition time.
  # Tensor shape is [H W 3] and dtype np.uint8.
  rgb_image: np.ndarray

  # Depth image from the camera taken during pose definition time, in
  # millimetres, with 0 meaning "no depth here".
  # Tensor shape is [H W 1] and dtype np.float32.
  depth_image: np.ndarray

  # Mask for the above RGB and Depth images, defining where the visual reference
  # is the image. Tensor shape is [H W]
  reference_mask: np.ndarray

  # Optional AprilTag metadata for APRILTAG reference types.
  apriltag_metadata: "AprilTagPoseMetadata | None" = None


@dataclasses.dataclass
class VisualPoseMetadataEntry:
  """Lightweight list-card view of a visual pose: identity + compressed preview.

  Used by the list path so it ships small precompressed thumbnails instead of
  the full-resolution RGB + depth + mask that `VisualPoseEntry` carries.
  """

  name: str
  description: str
  reference_type: VisualReference
  # JPEG-encoded preview image (thumbnail). b"" when there is no preview.
  preview_rgb: bytes
  # PNG-encoded preview mask (lossless), same dimensions as preview_rgb;
  # b"" when there is no preview.
  preview_mask: bytes


@dataclasses.dataclass
class ListVisualPosesResponse:
  """Response containing metadata for all visual poses in the library.

  Attributes:
    poses: List of visual pose metadata entries (identity + preview).
  """

  poses: list[VisualPoseMetadataEntry]


@dataclasses.dataclass
class AddVisualPoseQuery:
  """Query to add a visual pose to the library.

  Attributes:
    pose: The visual pose entry to add.
    allow_overwrite: If True, overwrite existing pose with same name.
  """

  pose: VisualPoseEntry

  # Whether to allow overwriting an existing trajectory with the same name.
  allow_overwrite: bool = False


@dataclasses.dataclass
class AddVisualPoseQueryResponse:
  """Response after attempting to add a visual pose.

  Attributes:
    success: True if the pose was added.
  """

  success: bool


@dataclasses.dataclass
class DeleteVisualPoseQuery:
  """Query to delete a visual pose from the library.

  Attributes:
    pose_name: Name of the pose to delete.
  """

  pose_name: str


@dataclasses.dataclass
class DeleteVisualPoseQueryResponse:
  """Response after attempting to delete a visual pose.

  Attributes:
    success: True if the pose was deleted.
  """

  success: bool


@dataclasses.dataclass
class RenameVisualPoseQuery:
  """Query to rename a visual pose in the library.

  Attributes:
    old_name: Current name of the pose.
    new_name: New name for the pose.
    allow_overwrite: Replace an existing entry named new_name.
  """

  old_name: str
  new_name: str
  allow_overwrite: bool = False

  def __setstate__(self, state: dict[str, Any]) -> None:
    # Dataclass defaults are not applied when unpickling a query from an older
    # client, so allow_overwrite would otherwise be absent.
    self.__dict__.update(state)
    if "allow_overwrite" not in state:
      self.allow_overwrite = False


@dataclasses.dataclass
class RenameVisualPoseQueryResponse:
  """Response after attempting to rename a visual pose.

  Attributes:
    success: True if the pose was renamed.
    error: Why the rename failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class DuplicateVisualPoseQuery:
  """Query to duplicate a visual pose under a new name.

  Attributes:
    source_name: Name of the pose to copy.
    dest_name: Name for the new copy.
  """

  source_name: str
  dest_name: str


@dataclasses.dataclass
class DuplicateVisualPoseQueryResponse:
  """Response after attempting to duplicate a visual pose.

  Attributes:
    success: True if the copy was created.
    error: Why the duplicate failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class LoadVisualPoseQuery:
  """Query to load a visual pose from the library.

  Attributes:
    pose_name: Name of the pose to load.
  """

  pose_name: str


@dataclasses.dataclass
class LoadVisualPoseQueryResponse:
  """Response containing the loaded visual pose.

  Attributes:
    pose: The visual pose entry, or None if not found.
  """

  pose: VisualPoseEntry | None


@dataclasses.dataclass
class PrepareVisualPoseCaptureQuery:
  """Query to arm the capturer.

  Attributes:
    camera_type: Which camera to capture from. The IDE only ever uses the
      wrist camera, which is why it is the default.
  """

  camera_type: CameraType = CameraType.WRIST


@dataclasses.dataclass
class CaptureVisualPoseResponse:
  """Response after grabbing one matched RGB+depth frame.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
    camera_unavailable: True when the failure was the camera having no frame
      to give, which is transient and worth retrying. Every other failure
      means the capturer was never armed, which retrying will not fix.
  """

  error: str | None = None
  camera_unavailable: bool = False


@dataclasses.dataclass
class GetVisualPoseCaptureFrameResponse:
  """The matched RGB and depth pair held by the capturer.

  Both were grabbed in one shot, so the depth is the depth of what the RGB
  shows. Depth is millimetres in whatever dtype the camera produced — float32
  on a Gemini 305, uint16 on a 335 — with 0 meaning "no depth here". It is not
  converted, which is the reason the frames are held here rather than encoded
  and shipped out.

  Both fields are None when the capturer holds no frame.

  Attributes:
    rgb: [H, W, 3] uint8.
    depth: [H, W, 1] millimetres, camera dtype.
  """

  rgb: np.ndarray | None = None
  depth: np.ndarray | None = None


@dataclasses.dataclass
class SaveVisualPoseCaptureQuery:
  """Query to store the held frame as a visual pose.

  The frames never leave the server: only the annotation the operator produced
  travels with this query.

  Attributes:
    name: Unique identifier for the pose.
    description: Human-readable description.
    reference_type: Type of visual reference (AR marker or object).
    reference_mask: Mask indicating reference location as [H, W] array.
    apriltag_metadata: Optional metadata for APRILTAG reference types.
    allow_overwrite: Replace an existing pose of the same name.
  """

  name: str
  description: str
  reference_type: VisualReference
  reference_mask: np.ndarray
  apriltag_metadata: "AprilTagPoseMetadata | None" = None
  allow_overwrite: bool = False


@dataclasses.dataclass
class SaveVisualPoseCaptureResponse:
  """Response after storing the held frame as a visual pose.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class VisualReferenceSegmentationQuery:
  """Query to segment a visual reference from a single frame.

  Attributes:
    frame: RGB image as [H, W, 3] uint8 array.
    positive_points: Points on the reference as [N, 2] int32 (Y, X).
    negative_points: Points not on the reference as [N, 2] int32 (Y, X).
  """

  # [H W 3] shaped RGB image tensor. Dtype is uint8.
  frame: np.ndarray

  # (N, Y, X) tensor of points specified by the user as being on the visual pose
  # reference. The dtype of each tensor is int32.
  positive_points: np.ndarray

  # (N, Y, X) tensor of points specified by the user as being not on the visual
  # pose reference. The dtype of each tensor is int32.
  negative_points: np.ndarray


@dataclasses.dataclass
class VisualReferenceSegmentationQueryResponse:
  """Response containing the segmentation mask for the visual reference.

  Attributes:
    segmentation_mask: Binary mask as [H, W] bool array.
  """

  # [H W] shaped tensor of segmentation masks. Dtype is np.bool_.
  segmentation_mask: np.ndarray


@dataclasses.dataclass
class VisualPoseErrorQuery:
  """Query to measure the current alignment error against a stored visual pose.

  Attributes:
    visual_pose_name: Name of the stored visual pose to measure against.
  """

  visual_pose_name: str


@dataclasses.dataclass
class VisualPoseErrorResponse:
  """Response containing the measured visual pose alignment error.

  Positions are [3] float arrays; quaternions are [4] float arrays in
  [w, x, y, z] order. Pose fields are None when the measurement failed.

  Attributes:
    pose_base_camcur_position: Current camera position in the arm-base frame.
    pose_base_camcur_quaternion: Current camera orientation in the arm-base
      frame.
    pose_camcur_camtarget_position: Target camera position in the current
      camera frame.
    pose_camcur_camtarget_quaternion: Target camera orientation in the current
      camera frame.
    reference_type: Visual reference type of the measured pose.
    num_inliers: Number of correspondence inliers; None for AprilTag poses.
    pcl_converged: Whether PCL refinement converged; None for AprilTag poses.
    pcl_mean_error: Mean PCL refinement error; None for AprilTag poses.
    frame_timestamp: Timestamp of the camera frame used for the measurement.
    error: Error message documenting reason for failure, otherwise None.
  """

  pose_base_camcur_position: np.ndarray | None = None
  pose_base_camcur_quaternion: np.ndarray | None = None
  pose_camcur_camtarget_position: np.ndarray | None = None
  pose_camcur_camtarget_quaternion: np.ndarray | None = None
  reference_type: VisualReference | None = None
  num_inliers: int | None = None
  pcl_converged: bool | None = None
  pcl_mean_error: float | None = None
  frame_timestamp: float | None = None
  error: str | None = None


######################################
# Visual Trajectory Library queries  #
######################################


@dataclasses.dataclass
class VisualTrajectoryObjectEntry:
  """
  object in the object_mapping in the visual trajectory
  """

  # object display name
  disp_name: str

  # Inclusive frame range over the whole video that the mask array sits within.
  # An object covering the whole video has start_idx = 0, end_idx = T - 1.
  start_idx: int
  end_idx: int

  # What kind of visual reference is used for masks.
  reference_type: VisualReference

  # Mask over the rgb and depth video defining where the object is [T, H, W].
  # T = end_idx - start_idx + 1 (end_idx is inclusive).
  masks: np.ndarray

  # Optional Apriltag metadata for APRILTAG reference types
  apriltag_metadata: "AprilTagPoseMetadata | None" = None


@dataclasses.dataclass
class VisualTrajectoryLibraryEntry:
  """Entry in the visual trajectory library.

  Combines trajectory joint data with visual frame data for visual-guided
  trajectory execution. All per-frame data is captured at the same sample rate.
  """

  name: str

  description: str

  # Which camera was used to capture frames.
  camera_type: CameraType

  # The source of the joint data used to record this trajectory.
  trajectory_source: TrajectorySource

  # The number of seconds the trajectory spans from start to end.
  period_seconds: float

  # RGB frames at each sample. Shape is [N, H, W, 3], dtype uint8.
  rgb_frames: np.ndarray

  # Depth frames at each sample, in millimetres, with 0 meaning "no depth
  # here". Shape is [N, H, W, 1], dtype float32.
  depth_frames: np.ndarray

  # Dictionary of VisualTrajectoryObjects - enforces unique object ids
  object_mapping: dict[str, VisualTrajectoryObjectEntry]

  # Length-T list where current_tool[i] is the object id of the tool held at
  # frame i, or "" if no tool is held at that frame.
  current_tool: list[str]

  # The number of arm joints on the arm this trajectory was recorded with. The
  # first `num_arm_joints` columns of each joint row are the arm and the rest
  # the gripper.
  num_arm_joints: int

  # Joint absolute positions at each sample. Shape is [N, D] for arm joints +
  # gripper.
  joint_positions: np.ndarray

  # Commanded joint absolute positions at each sample. Shape is [N, D].
  commanded_joint_positions: np.ndarray

  # Joint efforts at each sample. Shape is [N, D].
  joint_efforts: np.ndarray

  # Wrist cartesian poses at each sample. Shape is [N, 8] for xyz + quaternion + gripper.
  wrist_poses: np.ndarray

  # Per-tick 6D world-frame wrench [Fx,Fy,Fz,Tx,Ty,Tz] the operator
  # applied at the EE during recording (e.g. via the cuff DOWN button).
  # Shape is [N, 6]. All-zero where no wrench was applied.
  applied_wrench: np.ndarray = dataclasses.field(
      default_factory=lambda: np.empty(0)
  )

  # The original recording's frame number of this entry's frame 0. A trimmed
  # visual trajectory comes back renumbered from 0, so its frame i is frame
  # original_start_frame + i of the original. None on an entry that was not
  # loaded from the library, or that came from a robot too old to report it.
  original_start_frame: int | None = None

  # The robot column's height when the recording started, which a replay checks
  # the column against. None when it wasn't known, or on an entry that came from
  # a robot too old to report it.
  recorded_column_height_mm: float | None = None


@dataclasses.dataclass
class VisualTrajectoryMetadataEntry:
  """Lightweight metadata for a visual trajectory, without heavy arrays."""

  name: str
  description: str
  camera_type: CameraType
  trajectory_source: TrajectorySource
  period_seconds: float
  num_frames: int
  # Number of arm joints on the arm the trajectory was recorded with.
  num_arm_joints: int
  # JPEG-encoded preview frame (thumbnail). b"" when there is no preview.
  preview_rgb: bytes
  # PNG-encoded preview mask (lossless), same dimensions as preview_rgb;
  # b"" when there is no preview.
  preview_mask: bytes
  # The robot column's height when the recording started, or None when unknown
  # or on an entry from a robot too old to report it.
  recorded_column_height_mm: float | None = None


class UnsetType:
  """Pickle-stable singleton sentinel for partial-update RPC queries.

  A bare `object()` survives pickle as a *new* instance, breaking the
  `value is UNSET` identity check on the unpickling end. Forcing pickle
  to round-trip through the constructor preserves the singleton.

  Typed as a real class (not `Any`) so dataclass fields can declare
  `T | UnsetType` and identity checks narrow correctly:

      if query.masks is not UNSET:
          # type checker now sees `query.masks` as np.ndarray
  """

  _instance: "UnsetType | None" = None

  def __new__(cls) -> "UnsetType":
    if cls._instance is None:
      cls._instance = super().__new__(cls)
    return cls._instance

  def __reduce__(self) -> tuple:
    return (UnsetType, ())

  def __repr__(self) -> str:
    return "UNSET"


UNSET: UnsetType = UnsetType()


@dataclasses.dataclass
class UpdateVisualTrajectoryObjectQuery:
  """Partial-update query for an existing object within a visual trajectory.

  Every field is optional. Fields left as the module-level `UNSET`
  sentinel are not applied on the server. `apriltag_metadata=None`
  (explicit) clears the stored metadata; absent leaves it alone.
  """

  name: str
  object_id: str
  masks: "np.ndarray | UnsetType" = UNSET
  start_idx: "int | UnsetType" = UNSET
  end_idx: "int | UnsetType" = UNSET
  reference_type: "VisualReference | UnsetType" = UNSET
  apriltag_metadata: "AprilTagPoseMetadata | None | UnsetType" = UNSET
  disp_name: "str | UnsetType" = UNSET


@dataclasses.dataclass
class UpdateVisualTrajectoryObjectResponse:
  """Response for partial-update of an object."""

  success: bool
  error: str | None = None


@dataclasses.dataclass
class TrimVisualTrajectoryQuery:
  """Query to trim a saved visual trajectory, keeping frames [start, end]."""

  name: str
  start_frame: int
  end_frame: int


@dataclasses.dataclass
class TrimVisualTrajectoryResponse:
  """Response for trimming a trajectory."""

  success: bool
  error: str | None = None


@dataclasses.dataclass
class SetVisualTrajectoryColumnHeightQuery:
  """Query to set or clear a saved visual trajectory's recorded column height."""

  name: str
  recorded_column_height_mm: float | None


@dataclasses.dataclass
class SetVisualTrajectoryColumnHeightResponse:
  """Response for setting a trajectory's recorded column height."""

  success: bool
  error: str | None = None


@dataclasses.dataclass
class ListVisualTrajectoriesResponse:
  """Response containing all visual trajectories in the library.

  Attributes:
    visual_trajectories: List of visual trajectory metadata entries.
  """

  visual_trajectories: list[VisualTrajectoryMetadataEntry]


@dataclasses.dataclass
class AddVisualTrajectoryQuery:
  """Query to add a visual trajectory to the library.

  Attributes:
    visual_trajectory: The visual trajectory entry to add.
    allow_overwrite: If True, overwrite existing entry with same name.
  """

  visual_trajectory: VisualTrajectoryLibraryEntry
  allow_overwrite: bool = False


@dataclasses.dataclass
class AddVisualTrajectoryQueryResponse:
  """Response after attempting to add a visual trajectory.

  Attributes:
    success: True if the visual trajectory was added.
  """

  success: bool


@dataclasses.dataclass
class DeleteVisualTrajectoryQuery:
  """Query to delete a visual trajectory from the library.

  Attributes:
    visual_trajectory_name: Name of the visual trajectory to delete.
  """

  visual_trajectory_name: str


@dataclasses.dataclass
class DeleteVisualTrajectoryQueryResponse:
  """Response after attempting to delete a visual trajectory.

  Attributes:
    success: True if the visual trajectory was deleted.
  """

  success: bool


@dataclasses.dataclass
class RenameVisualTrajectoryQuery:
  """Query to rename a visual trajectory in the library.

  Attributes:
    old_name: Current name of the visual trajectory.
    new_name: New name for the visual trajectory.
    allow_overwrite: Replace an existing entry named new_name.
  """

  old_name: str
  new_name: str
  allow_overwrite: bool = False

  def __setstate__(self, state: dict[str, Any]) -> None:
    # Dataclass defaults are not applied when unpickling a query from an older
    # client, so allow_overwrite would otherwise be absent.
    self.__dict__.update(state)
    if "allow_overwrite" not in state:
      self.allow_overwrite = False


@dataclasses.dataclass
class RenameVisualTrajectoryQueryResponse:
  """Response after attempting to rename a visual trajectory.

  Attributes:
    success: True if the visual trajectory was renamed.
    error: Why the rename failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class DuplicateVisualTrajectoryQuery:
  """Query to duplicate a visual trajectory under a new name.

  Attributes:
    source_name: Name of the visual trajectory to copy.
    dest_name: Name for the new copy.
  """

  source_name: str
  dest_name: str


@dataclasses.dataclass
class DuplicateVisualTrajectoryQueryResponse:
  """Response after attempting to duplicate a visual trajectory.

  Attributes:
    success: True if the copy was created.
    error: Why the duplicate failed, or None on success.
  """

  success: bool
  error: ArtefactNameError | None = None


@dataclasses.dataclass
class AddVisualTrajectoryObjectQuery:
  """
  Query to add a visual trajectory object to a specific visual trajectory

  Attributes:
    name: name of visual trajectory to add the object to
    object_id: string id of object (used as disp_name when disp_name is None)
    start_idx: idx of visual trajectory where the object is first relevant
    end_idx: last idx of visual trajectory where the object is relevant (inclusive)
    reference_type: whether an object should be masked via apriltag or visually
    disp_name: human-readable display name; falls back to object_id when None.
  """

  name: str
  object_id: str
  start_idx: int
  end_idx: int
  reference_type: VisualReference
  disp_name: str | None = None


@dataclasses.dataclass
class AddVisualTrajectoryObjectResponse:
  """Response after attempting to add a visual trajectory object

  Attributes:
    success: True is the visual trajectory object was successfully added
    error: Human-readable failure reason when success is False.
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class DeleteVisualTrajectoryObjectQuery:
  """
  Query to delete a visual trajectory object from a visual trajectory

  Attributes:
    name: name of visual trajectory
    object_id: string id of object to be deleted
  """

  name: str
  object_id: str


@dataclasses.dataclass
class DeleteVisualTrajectoryObjectResponse:
  """
  Response after attempting to delete a visual trajectory

  Attributes:
    success: True if visual trajectory object was succesfully deleted
    error: Human-readable failure reason when success is False.
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class LoadVisualTrajectoryQuery:
  """Query to load a visual trajectory from the library.

  Attributes:
    visual_trajectory_name: Name of the visual trajectory to load.
  """

  visual_trajectory_name: str


@dataclasses.dataclass
class LoadVisualTrajectoryQueryResponse:
  """Response containing the loaded visual trajectory.

  Attributes:
    visual_trajectory: The visual trajectory entry, or None if not found.
  """

  visual_trajectory: VisualTrajectoryLibraryEntry | None


@dataclasses.dataclass
class AddVisualTrajectoryToolQuery:
  """Query to add a tool to the current_tool list for a specified visual
  trajectory

  Attributes:
    visual_trajectory_name: name of the visual trajectory
    object_id: string id of object to set as tool
    start_idx: inclusive first frame where object will be used as a tool
    end_idx: inclusive end frame where object is used as a tool
  """

  visual_trajectory_name: str
  object_id: str
  start_idx: int
  end_idx: int


@dataclasses.dataclass
class AddVisualTrajectoryToolResponse:
  """Response after attempting to add a tool

  Attributes:
    success: True if the tool was added correctly
    error: Human readable failure reason when success is False
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class DeleteVisualTrajectoryToolQuery:
  """Query to delete a tool range from the current_tool list for a specified
  visual trajectory

  Attributes:
    visual_trajectory_name: name of the visual trajectory
    start_idx: inclusive first frame range where you no longer want the tool to
    be used from
    end_idx: inclusive end frame range where you no longer want the tool to be
    used
  """

  visual_trajectory_name: str
  start_idx: int
  end_idx: int


@dataclasses.dataclass
class DeleteVisualTrajectoryToolResponse:
  """Response after attempting to delete a tool

  Attributes:
    success: True if the tool is deleted successfully
    error: Human readable failure reason when success is False
  """

  success: bool
  error: str | None = None


################################
# Visual Recording queries     #
################################


@dataclasses.dataclass
class PrepareVisualRecordingQuery:
  """Query to prepare for visual trajectory recording.

  Attributes:
    trajectory_source: The source of the joint data used to record this trajectory.
    timeout_seconds: Duration before auto-stopping recording.
    hold_until_start: Switch to teleop mode on start instead of prepare.
    observe_only: Record while something else moves the arm, such as a script.
      Leaves the execution mode and the cuff button alone.
  """

  trajectory_source: TrajectorySource = TrajectorySource.ROBOT
  timeout_seconds: float | None = (
      300.0  # Auto-stop after duration, None = no limit
  )
  observe_only: bool = False

  # If True, keep robot in current mode during prepare and only switch to
  # TEACH/TELEOP when start() is called. If False (default), switch mode
  # immediately in prepare() so user can move robot before recording starts.
  hold_until_start: bool = False


@dataclasses.dataclass
class PrepareVisualRecordingResponse:
  """Response after preparing for visual recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class StartVisualRecordingResponse:
  """Response after starting visual recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class StopVisualRecordingResponse:
  """Response after stopping visual recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
    frame_count: The number of tracked visual frames recorded.
    period_seconds: Time taken for the visual trajectory.
    joint_positions: Joint position matching recordings, [T, 7].
  """

  error: str | None = None
  frame_count: int = 0
  period_seconds: float = 0.0
  joint_positions: np.ndarray | None = None  # [T, 7]


@dataclasses.dataclass
class VisualRecordingStateResponse:
  """Response containing the current visual recording state."""

  is_recording: bool
  sample_count: int
  elapsed_seconds: float
  timed_out: bool
  trajectory_source: TrajectorySource | None = None
  timeout_seconds: float | None = None


@dataclasses.dataclass
class GetVisualRecordingFrameQuery:
  """Query to fetch a single recorded frame.

  Attributes:
    frame_index: The numerical index of the requested frame.
  """

  frame_index: int = 0


@dataclasses.dataclass
class GetVisualRecordingFrameResponse:
  """Response containing a single recorded frame."""

  rgb: np.ndarray | None = None  # [H, W, 3]
  depth: np.ndarray | None = None  # [H, W, 1]


@dataclasses.dataclass
class GetVisualRecordingFrameThumbnailsResponse:
  """Response containing thumbnails of all recorded frames."""

  thumbnails: list[np.ndarray]  # List of [H, W, 3] uint8 arrays (small JPEGs)


# Subsample every Nth recorded frame for display and processing. 1 = all
# frames — the IDE timeline and segmentation both operate at full frame
# density. The knob is kept on the query API in case a future caller
# wants to trade fidelity for SAM2 throughput.
DEFAULT_ANNOTATION_SUBSAMPLE = 1


SegmentationMode = Literal["sam2", "depth"]


@dataclasses.dataclass
class SegmentVisualRecordingQuery:
  """Query to segment an object in the recorded visual frames.

  Unlike ObjectSegmentationQuery, frames are NOT included — the server
  reads them directly from the in-memory recording buffer.

  Attributes:
    positive_points: Points on the object as list of [N, 3] int32 (T, Y, X).
    negative_points: Points not on the object as list of [N, 3] int32 (T, Y, X).
    subsample: Keep every Nth frame for segmentation. 1 = all frames.
    mode: Segmentation method — "sam2" or "depth".
    name: Saved trajectory the caller is segmenting. When set, the request
      fails if the buffer now holds a different trajectory or a new recording.
  """

  positive_points: list[np.ndarray]
  negative_points: list[np.ndarray]
  subsample: int = DEFAULT_ANNOTATION_SUBSAMPLE
  start_frame: int | None = None
  end_frame: int | None = None
  mode: SegmentationMode = "sam2"
  name: str | None = None


@dataclasses.dataclass
class SegmentVisualRecordingResponse:
  """Response containing segmentation masks for the requested frame range.

  `segmentation_mask` is dense over `[start_frame..end_frame]` — index 0
  corresponds to `start_frame`, not absolute frame 0. Callers that need
  absolute-frame placement (e.g. the IDE's per-object mask storage) embed
  this slice at `start_frame` themselves.

  Attributes:
    segmentation_mask: Boolean masks generated via segmentation, shape [T, H, W].
    error: Error message documenting reason for failure, otherwise None.
  """

  segmentation_mask: np.ndarray  # [end_frame - start_frame + 1, H, W] bool
  error: str | None = None


@dataclasses.dataclass
class GenerateAprilTagMasksQuery:
  """Query to detect an AprilTag across all recorded frames and generate masks.

  The server reads frames from the in-memory recording buffer, runs AprilTag
  detection on each frame, and generates binary masks from the tag corners.

  Attributes:
    tag_family: The AprilTag family to detect.
    tag_id: The specific tag ID to track.
    tag_size: Physical tag size in meters.
  """

  tag_family: "AprilTagFamily"
  tag_id: int
  tag_size: float
  start_frame: int | None = None
  end_frame: int | None = None


@dataclasses.dataclass
class GenerateAprilTagMasksResponse:
  """Response containing per-frame masks generated from AprilTag corners."""

  segmentation_mask: np.ndarray  # [T, H, W] bool
  apriltag_metadata: "AprilTagPoseMetadata"
  error: str | None = None


@dataclasses.dataclass
class LoadVisualTrajectoryIntoBufferQuery:
  """Query to load a saved trajectory's frames into the recording buffer.

  Attributes:
    name: The name of the visual trajectory to load.
  """

  name: str


@dataclasses.dataclass
class LoadVisualTrajectoryIntoBufferResponse:
  """Response for loading a trajectory into the recording buffer.

  `active_start` / `active_end` carry the trajectory's active-window
  attrs in original-frame coords. `snapshot_available` reflects whether
  the server stashed an in-memory snapshot during the load — the IDE
  gates the Reset button on this.
  """

  success: bool
  current_tool: list[str]
  object_mapping: dict[str, VisualTrajectoryObjectEntry]
  num_frames: int = 0
  active_start: int = 0
  active_end: int = -1
  snapshot_available: bool = False


@dataclasses.dataclass
class RestoreVisualTrajectorySnapshotQuery:
  """Query to restore an in-memory snapshot taken when the trajectory was
  loaded into the buffer.

  Attributes:
    name: The name of the visual trajectory to restore.
  """

  name: str


@dataclasses.dataclass
class RestoreVisualTrajectorySnapshotResponse:
  """Response for restoring a snapshot. `success=False` with an error
  message when no snapshot exists for the requested name.

  Attributes:
    success: Whether the request was successful.
    error: Error message documenting reason for failure, otherwise None.
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class SaveVisualRecordingQuery:
  """Query to save the current visual recording to the library."""

  name: str
  description: str = ""
  object_mapping: dict[str, VisualTrajectoryObjectEntry] = dataclasses.field(
      default_factory=dict
  )
  current_tool: list[str] = dataclasses.field(default_factory=list)
  camera_type: CameraType = CameraType.WRIST
  allow_overwrite: bool = False


@dataclasses.dataclass
class SaveVisualRecordingResponse:
  """Response after saving a visual recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


######################
# Behaviour  queries #
######################


@enum.unique
class TicketStatus(enum.Enum):
  """Status of a behaviour execution ticket."""

  PENDING = enum.auto()
  RUNNING = enum.auto()
  COMPLETED = enum.auto()
  FAILED = enum.auto()


@dataclasses.dataclass
class LogEntry:
  """A single log entry associated with a ticket.

  Attributes:
    timestamp: Timestamp of the log entry.
    level: The level of severity of the log entry.
    message: The logged message.
  """

  timestamp: float
  level: str
  message: str


@dataclasses.dataclass
class TicketInfo:
  """Information about a behaviour execution ticket."""

  ticket_id: str
  status: TicketStatus
  behaviour_type: str
  created_at: float
  started_at: float | None = None
  finished_at: float | None = None
  request_data: dict | None = None
  result_data: dict | None = None
  termination_reason: str | None = None
  error_message: str | None = None
  execution_mode_before: str | None = None
  execution_mode_after: str | None = None
  progress_data: dict | None = None
  # Problems that didn't stop the behaviour, oldest first.
  warnings: tuple[str, ...] = ()

  @property
  def visual_motion_report(self) -> "VisualMotionReport | None":
    """What a finished visual motion's matcher saw, None for other tickets."""
    return VisualMotionReport.from_result_data(self.result_data)


@dataclasses.dataclass
class BehaviourInitiatedResponse:
  """Response when a behaviour is initiated, returns ticket ID for tracking.

  Attributes:
    ticket_id: The unique ticket id referencing the initiated behaviour.
    error: Error message documenting reason for failure, otherwise None.
  """

  ticket_id: str
  error: str | None = None


@dataclasses.dataclass
class TicketStatusQuery:
  """Query the status of a behaviour ticket.

  Attributes:
    ticket_id: The id of the target ticket.
  """

  ticket_id: str


@dataclasses.dataclass
class TicketStatusResponse:
  """Response containing ticket status information.

  Attributes:
    info: Info data for the target ticket, None if it doesn't exist.
    not_found: Flag indicating whether the target ticket id exists.
  """

  info: TicketInfo | None = None
  not_found: bool = False


@dataclasses.dataclass
class TicketLogsQuery:
  """Query logs for a specific ticket.

  Attributes:
    ticket_id: Target ticket id.
    since_index: Start index for the logs.
  """

  ticket_id: str
  since_index: int = 0


@dataclasses.dataclass
class TicketLogsResponse:
  """Response containing logs for a ticket.

  Attributes:
    logs: Logs associated with the requested ticket.
    next_index: Index to query next time to get new logs, skipping already
      queried logs.
  """

  logs: list[LogEntry]
  next_index: int


@dataclasses.dataclass
class CancelTicketQuery:
  """Request to cancel a ticketed operation.

  Attributes:
    ticket_id: Ticket id of the operation to cancel.
  """

  ticket_id: str


@dataclasses.dataclass
class CancelTicketResponse:
  """Result of a cancel ticket request.

  Attributes:
    success: Whether the operation was cancelled successfully.
    error: Error message documenting reason for failure, otherwise None.
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class ListTicketsQuery:
  """Query to list all tickets."""

  pass


@dataclasses.dataclass
class ListTicketsResponse:
  """Response containing all tickets.

  Attributes:
    tickets: The requested current ticket info.
  """

  tickets: list[TicketInfo]


@dataclasses.dataclass
class BehaviourReplayNotebookCell:
  """Rendered Python source for replaying one ticket."""

  ticket_id: str
  behaviour_type: str
  supported: bool
  unsupported_reason: str | None = None
  python_source: str | None = None


@dataclasses.dataclass
class ReplayNotebookCellsQuery:
  """Query notebook replay cells for specific tickets."""

  ticket_ids: list[str]


@dataclasses.dataclass
class ReplayNotebookCellsResponse:
  """Notebook replay cells for requested tickets."""

  cells: list[BehaviourReplayNotebookCell]
  missing_ticket_ids: list[str] = dataclasses.field(default_factory=list)


# The behaviours a sequence step can run.
SEQUENCE_BEHAVIOUR_TYPES: frozenset[str] = frozenset(
    {
        "trajectory_motion",
        "visual_trajectory_motion",
        "visual_pose_motion",
        "wait_for_object",
        "hold_still",
    }
)


@dataclasses.dataclass
class SequenceStep:
  """One step of a sequence: which behaviour to run, and its settings.

  Make one with `sequence_steps`, such as `sequence_steps.trajectory("wave")`.
  `request_data` holds the settings, named the way the behaviour itself names
  them, for example `{"trajectory_name": "wave", "motion_type": "FULL"}`.
  """

  behaviour_type: str
  request_data: dict[str, Any] | None = None
  # None routes the step to the sequence's default (connected) robot host; a
  # value targets that robot, so a sequence can span more than one.
  host: str | None = None
  # Identifies the step within a stored sequence, which requires it; rendering
  # a script ignores it.
  id: str | None = None


@dataclasses.dataclass
class Sequence:
  """An editable, ordered list of steps.

  Attributes:
    revision: Goes up by one on every accepted change; 0 for a sequence never
      written.
    steps: The steps, in order.
  """

  revision: int = 0
  steps: list[SequenceStep] = dataclasses.field(default_factory=list)


@dataclasses.dataclass
class ReplaceSequenceQuery:
  """Replace the sequence's steps, based on the revision the caller read."""

  revision: int
  steps: list[SequenceStep]


# Why a change to a sequence was refused: it changed since the caller read it,
# or the steps are malformed.
SequenceError = Literal["conflict", "invalid_request"]


@dataclasses.dataclass
class SequenceResponse:
  """The sequence after a request, and why a change was refused.

  Attributes:
    sequence: The robot's sequence. On a conflict it is the current one, so
      the caller can adopt it without reading again.
    error: Why the change was refused, or None.
    error_code: The kind of refusal, or None.
  """

  sequence: Sequence
  error: str | None = None
  error_code: SequenceError | None = None


@dataclasses.dataclass
class RenderSequenceScriptQuery:
  """Query to render an authored sequence of steps into one script."""

  steps: list[SequenceStep]
  host: str = "localhost"


@dataclasses.dataclass
class RenderSequenceScriptResponse:
  """Rendered runnable Python script for an authored sequence."""

  script: str
  warnings: list[str] = dataclasses.field(default_factory=list)


# Behaviour initiation queries


@dataclasses.dataclass
class JointZeroingQuery:
  """Calibrate every arm joint against its hard stop.

  Attributes:
    timeout_seconds: Maximum time allowed for joint zeroing. None allows enough
      for the number of joints zeroed.
    joints: Joint numbers, from 1, to zero in order. None zeroes every joint.
    check_only: Measure the joints' stops without committing new offsets,
      failing if any joint's zero is more than 5 mrad from where the arm's
      offsets put it.
  """

  timeout_seconds: float | None = None
  joints: list[int] | None = None
  check_only: bool = False


@dataclasses.dataclass
class JointZeroResponse:
  """The arm's joint zero offsets.

  Attributes:
    supported: Whether the arm can zero its joints with `joint_zeroing`.
    offsets: The arm's offset for each joint (rad), or None when it has none
      set.
    last_zeroed_at: When a full joint zeroing set the offsets, seconds since
      the epoch, or None when they were set some other way.
  """

  supported: bool
  offsets: list[float] | None
  last_zeroed_at: float | None


@dataclasses.dataclass
class CameraCalibrationQuery:
  """Calibrate a camera's pose by sampling it at many arm poses.

  The arm moves by itself for several minutes. The result is staged, not
  used: apply it with `calibration.apply`, then restart the robot's software.

  Attributes:
    camera: The camera to calibrate. Only the wrist camera is supported.
    min_depth_mm: Image regions nearer than this are ignored.
    max_depth_mm: Image regions further than this are ignored.
    num_samples: How many arm poses to sample at, split across the views.
  """

  camera: CameraType = CameraType.WRIST
  min_depth_mm: float = 250.0
  max_depth_mm: float = 1000.0
  num_samples: int = 150


@dataclasses.dataclass
class CameraCalibrationRequest:
  """Names the camera a calibration request is about."""

  camera: CameraType = CameraType.WRIST


# Why a camera calibration request failed: the camera is not supported, the
# request is invalid, a calibration is running, there is nothing staged, the
# camera has no frame, or the robot failed.
CameraCalibrationError = Literal[
    "unsupported_camera",
    "invalid_request",
    "running",
    "nothing_staged",
    "camera_unavailable",
    "failed",
]


@dataclasses.dataclass
class CameraCalibrationStateResponse:
  """Which calibration of a camera is in use, on disk and staged.

  Poses are of the camera relative to the frame it is mounted on, as [x, y, z,
  qw, qx, qy, qz].

  Attributes:
    camera: The camera.
    loaded_pose: The pose the robot's software is using, or None for none.
    on_disk_pose: The pose it would use after a restart.
    restart_required: Whether a restart would change the pose in use.
    applied: Summary of the calibration applied on this robot, or None when it
      uses the default.
    staged: Summary of the calibration waiting to be applied or discarded.
    running: Whether a calibration of this camera is running, from anywhere.
    views: The joint positions of each view the calibration samples around,
      by view name, for moving the arm there to set up the scene.
    error: Why the request failed, or None.
    error_code: The kind of failure, or None.
  """

  camera: CameraType
  loaded_pose: list[float] | None = None
  on_disk_pose: list[float] | None = None
  restart_required: bool = False
  applied: dict | None = None
  staged: dict | None = None
  running: bool = False
  views: dict[str, list[float]] | None = None
  error: str | None = None
  error_code: CameraCalibrationError | None = None


@dataclasses.dataclass
class CameraCalibrationPreviewResponse:
  """How the staged calibration changes the camera's view, as JPEGs. Each is
  None for a calibration staged without a preview.

  Attributes:
    camera: The camera.
    current_jpeg: A frame from the calibration, as captured.
    new_jpeg: The same frame redrawn to show where the robot would think its
      contents are with the staged pose. Parts nothing lands on are black.
    error: Why the request failed, or None.
    error_code: The kind of failure, or None.
  """

  camera: CameraType
  current_jpeg: bytes | None = None
  new_jpeg: bytes | None = None
  error: str | None = None
  error_code: CameraCalibrationError | None = None


@dataclasses.dataclass
class CameraSceneQuery:
  """Measure how much of a camera's current view a calibration could use.

  Attributes:
    camera: The camera. Only the wrist camera is supported.
    min_depth_mm: The nearest a calibration would use.
    max_depth_mm: The furthest a calibration would use.
  """

  camera: CameraType = CameraType.WRIST
  min_depth_mm: float = 250.0
  max_depth_mm: float = 1000.0


@dataclasses.dataclass
class CameraSceneResponse:
  """How much of a camera's current view a calibration could use.

  Fractions run from 0 to 1. Cells are a coarse grid over the image, listed row
  by row from the top left.

  Attributes:
    camera: The camera.
    in_range: The fraction of pixels within the depth range.
    nearer: The fraction of pixels nearer than the range.
    farther: The fraction of pixels farther than the range.
    no_depth: The fraction of pixels with no depth reading, such as shiny
      surfaces.
    depth_spread_mm: The nearest and farthest depths within the range, or
      None with nothing in range.
    movement: The fraction of cells that changed over about the last second,
      or None without a recent earlier frame.
    grid_rows: Rows of cells.
    grid_columns: Columns of cells.
    distance_cells: Each cell's distance: 0 in range, 1 nearer, 2 farther or
      3 no depth.
    movement_cells: Whether each cell changed, or None.
    distinctiveness_rows: Rows of distinctiveness patches.
    distinctiveness_columns: Columns of distinctiveness patches.
    distinctiveness_cells: How distinctive each patch looks, from 0 for plain
      to 1 for distinctive, or None where it is outside the depth range; or
      None when distinctiveness can't be measured.
    error: Why the request failed, or None.
    error_code: The kind of failure, or None.
  """

  camera: CameraType
  in_range: float = 0.0
  nearer: float = 0.0
  farther: float = 0.0
  no_depth: float = 0.0
  depth_spread_mm: tuple[float, float] | None = None
  movement: float | None = None
  grid_rows: int = 0
  grid_columns: int = 0
  distance_cells: list[int] = dataclasses.field(default_factory=list)
  movement_cells: list[bool] | None = None
  distinctiveness_rows: int = 0
  distinctiveness_columns: int = 0
  distinctiveness_cells: list[float | None] | None = None
  error: str | None = None
  error_code: CameraCalibrationError | None = None


@dataclasses.dataclass
class HoldStillQuery:
  """Hold the arm still at its current pose for a fixed duration.

  Attributes:
    timeout_seconds: How long to hold before the behaviour ends.
  """

  timeout_seconds: float


@enum.unique
class OperatorInput(enum.Enum):
  """A cuff button, cuff knob action or foot pedal the operator can press."""

  CUFF_BUTTON_A = enum.auto()
  CUFF_BUTTON_B = enum.auto()
  CUFF_BUTTON_C = enum.auto()
  CUFF_BUTTON_D = enum.auto()
  CUFF_BUTTON_UP = enum.auto()
  CUFF_BUTTON_DOWN = enum.auto()
  CUFF_BUTTON_LEFT = enum.auto()
  CUFF_BUTTON_RIGHT = enum.auto()
  CUFF_KNOB_PRESS = enum.auto()
  CUFF_KNOB_CLOCKWISE = enum.auto()
  CUFF_KNOB_COUNTERCLOCKWISE = enum.auto()
  PEDAL_A = enum.auto()
  PEDAL_B = enum.auto()
  PEDAL_C = enum.auto()


@dataclasses.dataclass
class HoldAndWaitForInputQuery:
  """Hold the arm still until the operator presses one of the given inputs.

  Attributes:
    inputs: The inputs, a press of any of which ends the hold.
    timeout_seconds: How long to wait for a press before failing, or None to
      wait until cancelled.
  """

  inputs: list[OperatorInput]
  timeout_seconds: float | None = None


@enum.unique
class TeleopDevice(enum.Enum):
  """A device the operator can drive the arm with."""

  SPACENAV = enum.auto()


@dataclasses.dataclass
class RecordDataQuery:
  """Record an episode of the operator driving the arm with a teleop device.

  The arm holds still unless the operator is driving it, and the episode ends
  when the operator presses one of the stop inputs.

  Attributes:
    entry_prefix: The prefix of the recorded episode's entry id.
    stop_inputs: The inputs, a press of any of which ends the recording.
    teleop_device: The device the operator drives the arm with.
    extra_tags: Tags added to the recorded episode.
    wait_for_write_confirmation: Whether the episode is held back as a pending
      episode until it is confirmed, rather than saved straight away.
  """

  entry_prefix: str
  stop_inputs: list[OperatorInput]
  teleop_device: TeleopDevice = TeleopDevice.SPACENAV
  extra_tags: list[str] = dataclasses.field(default_factory=list)
  wait_for_write_confirmation: bool = False


@enum.unique
class TrajectoryMotionType(enum.Enum):
  """How to execute a trajectory motion behaviour."""

  # Execute the full trajectory sequence.
  FULL = enum.auto()

  # Move the arm/gripper to the start configuration of the trajectory.
  GO_TO_START = enum.auto()

  # Move the arm/gripper to the end configuration of the trajectory.
  GO_TO_END = enum.auto()


DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES: int | None = None

# The longest a go-to may take to reach its target unless told otherwise. A
# go-to moves at a set speed, and the biggest ordinary move takes about 7 s at
# the default speed.
DEFAULT_GO_TO_TIMEOUT_SECONDS = 10.0

# The path limit of a visual trajectory replay on a robot whose config sets no
# other. See `VisualTrajectoryMotionQuery.max_dtw_path_cost`.
DEFAULT_MAX_DTW_PATH_COST = 0.03


def go_to_timeout_from_duration(go_to_duration: float) -> float:
  """The timeout for a go-to given a deprecated `go_to_duration`.

  A duration was picked as how long the move should take, often a few seconds,
  so it is raised to at least the default: taken as it is, it would fail moves
  that take longer at the set speed.
  """
  if not math.isfinite(go_to_duration) or go_to_duration <= 0.0:
    raise ValueError("go_to_duration must be positive and finite.")
  return max(go_to_duration, DEFAULT_GO_TO_TIMEOUT_SECONDS)


def _go_to_timeout(
    duration_field: str, duration: float | None, timeout_seconds: float
) -> float:
  """The go-to timeout for a query given its deprecated duration, if set."""
  if duration is None:
    return timeout_seconds
  if timeout_seconds != DEFAULT_GO_TO_TIMEOUT_SECONDS:
    raise ValueError(
        f"Pass go_to_timeout_seconds or the deprecated {duration_field}, not"
        " both."
    )
  warnings.warn(
      f"{duration_field} is deprecated: a go-to now moves at a set speed, so"
      " pass go_to_timeout_seconds for the longest it may take.",
      FutureWarning,
      stacklevel=4,
  )
  return go_to_timeout_from_duration(duration)


def _go_to_timeout_from_state(
    state: dict[str, Any], duration_field: str
) -> float:
  """The go-to timeout for a query pickled before it had one."""
  duration = state.get(duration_field)
  return (
      DEFAULT_GO_TO_TIMEOUT_SECONDS
      if duration is None
      else go_to_timeout_from_duration(duration)
  )


def _check_go_to_timeout(timeout_seconds: float) -> None:
  if not math.isfinite(timeout_seconds) or timeout_seconds <= 0.0:
    raise ValueError("go_to_timeout_seconds must be positive and finite.")


def _check_max_applied_force(max_applied_force: float | None) -> None:
  if max_applied_force is not None and (
      not math.isfinite(max_applied_force) or max_applied_force <= 0
  ):
    raise ValueError("max_applied_force must be positive and finite.")


@dataclasses.dataclass
class TrajectoryMotionQuery:
  """Execute a trajectory from the trajectory library.

  Attributes:
    trajectory_name: The name of the trajectory to execute.
    speed: Multiple of the standard rate at which to move; 2.0 moves twice as
      fast, 0.5 half speed. A FULL replay scales its recorded timeline, or its
      cruise speed under steady pacing. For a go-to it multiplies the arm's
      standard pace.
    motion_type: Whether to execute the full trajectory end to end, or to go to
      either the start or end directly.
    static_gripper: Whether to replay the gripper part of the trajectory.
    go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a timeout
      of at least `DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place of a default
      `go_to_timeout_seconds`; passing it with any other timeout is an error.
    steady_pacing: Whether to replay a FULL motion at the robot's own steady
      traverse rate rather than the pace it was taught at, so slowly taught
      stretches are sped up. The path through space is unchanged, and stretches
      where the gripper actuates or a force is applied keep their taught timing.
      Only applies to FULL; a go-to is always steadily paced.
    allowance_factor: How many times more coarsely than the recording steady
      pacing may cut a corner. At 1.0 it may not cut more coarsely at all;
      raising it trades fidelity for speed. Ignored unless `steady_pacing`.
    max_linear_error: Maximum linear error threshold for IK to fail
    max_angular_error: Maximum angular error threshold for IK to fail
    go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or the
      move to the start before a FULL replay, may take. It ends as soon as the
      arm arrives, and fails if it hasn't by then.
    go_to_start_first: Whether a FULL replay first moves to the trajectory's
      start pose, holding the gripper. Only applies to FULL, and only to a
      trajectory with a fixed start; a relative one starts wherever the arm is.
    max_applied_force: As `VisualTrajectoryMotionQuery.max_applied_force`.
  """

  trajectory_name: str

  # Multiple of the standard rate: the recorded pace for a FULL replay, the
  # cruise speed under steady pacing, and the arm's standard pace for a go-to.
  speed: float = 1.0

  # How to execute the trajectory. This can be either the full trajectory,
  # or just the start or end configuration.
  motion_type: TrajectoryMotionType = TrajectoryMotionType.FULL

  # If this is set to True, then the gripper component of the trajectory is
  # ignored and the gripper position does not change through the trajectory.
  static_gripper: bool = False

  # Deprecated, folded into go_to_timeout_seconds on construction.
  go_to_duration: float | None = None

  # Whether the taught pace is reproduced or the dawdle taken out of it. Governs
  # how time is distributed along the path, not how fast it is traversed (that is
  # speed). Applies only to FULL; a go-to is always steadily paced.
  steady_pacing: bool = False

  # Steady pacing holds a step to the finest detail the recording resolves among
  # the frames it crosses. This loosens that by a multiple, so 1.0 is the only
  # value that never cuts a corner the recording did not already cut. Ignored
  # unless steady_pacing.
  allowance_factor: float = 1.0

  # If IK error exceeds this value the option terminates. - only relevant for
  # wrist cartesian relative motion
  max_linear_error: float = 0.05
  max_angular_error: float = 0.2

  # The longest a go-to may take, including the move to the start before a
  # FULL replay.
  go_to_timeout_seconds: float = DEFAULT_GO_TO_TIMEOUT_SECONDS

  go_to_start_first: bool = True

  max_applied_force: float | None = None

  def __post_init__(self):
    if not math.isfinite(self.speed) or self.speed <= 0.0:
      raise ValueError("speed must be positive and finite.")
    self.go_to_timeout_seconds = _go_to_timeout(
        "go_to_duration", self.go_to_duration, self.go_to_timeout_seconds
    )
    self.go_to_duration = None
    _check_go_to_timeout(self.go_to_timeout_seconds)
    if not math.isfinite(self.allowance_factor) or self.allowance_factor < 1.0:
      raise ValueError("allowance_factor must be a finite value at least 1.0.")
    _check_max_applied_force(self.max_applied_force)

  def __setstate__(self, state: dict[str, Any]) -> None:
    self.__dict__.update(state)
    if "go_to_timeout_seconds" not in state:
      # Pickled by an older client, which only knew go_to_duration.
      self.go_to_timeout_seconds = _go_to_timeout_from_state(
          state, "go_to_duration"
      )
      self.go_to_duration = None


@dataclasses.dataclass
class VisualPoseMotionQuery:
  """Moves to a visual pose from the visual pose library.

  Attributes:
    visual_pose_name: Name of the visual pose to move to.
    period_seconds: Deprecated: use `go_to_timeout_seconds`. Read as a timeout
      of at least `DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place of a default
      `go_to_timeout_seconds`; passing it with any other timeout is an error.
    max_linear_error: Maximum linear error threshold for IK to fail
    max_angular_error: Maximum angular error threshold for IK to fail
    speed: Multiplies the arm's standard go-to pace.
    go_to_timeout_seconds: The longest the move may take, from looking for the
      visual target to settling on it. It ends as soon as the arm arrives.
  """

  visual_pose_name: str

  # Deprecated, folded into go_to_timeout_seconds on construction.
  period_seconds: float | None = None

  # Kinematics error thresholds. If the IK cannot achieve the desired pose
  # relative to the visual target, then stay at the current joint configuration.
  max_linear_error: float = 0.05
  max_angular_error: float = 0.1

  speed: float = 1.0
  go_to_timeout_seconds: float = DEFAULT_GO_TO_TIMEOUT_SECONDS

  def __post_init__(self) -> None:
    if not math.isfinite(self.speed) or self.speed <= 0.0:
      raise ValueError("speed must be positive and finite.")
    self.go_to_timeout_seconds = _go_to_timeout(
        "period_seconds", self.period_seconds, self.go_to_timeout_seconds
    )
    self.period_seconds = None
    _check_go_to_timeout(self.go_to_timeout_seconds)

  def __setstate__(self, state: dict[str, Any]) -> None:
    self.__dict__.update(state)
    if "go_to_timeout_seconds" not in state:
      # Pickled by an older client, which only knew period_seconds.
      self.speed = 1.0
      self.go_to_timeout_seconds = _go_to_timeout_from_state(
          state, "period_seconds"
      )
      self.period_seconds = None


@enum.unique
class VisualTrajectoryRgbMaskType(enum.Enum):
  # The target RGB image remains unchanged.
  NONE = enum.auto()

  # The target image is cropped to include the masked part.
  CROP_TO_MASK = enum.auto()

  # The background (inverse mask) is blacked out.
  REMOVE_BACKGROUND = enum.auto()

  # Blur background
  BLUR_BACKGROUND = enum.auto()

  # crop and blur (crop the image and blur anything outside the mask)
  CROP_TO_MASK_AND_BLUR = enum.auto()

  # Rotation template matching - guess rotation
  TEMPLATE_MATCH = enum.auto()

  # Crop the target to the mask; the current frame is left uncropped.
  CROP_TO_MASK_TARGET_ONLY = enum.auto()


@enum.unique
class VisualMatchOutcome(enum.Enum):
  """What became of one visual match of the live view against a recorded frame.

  Only APPLIED matches correct the motion. NO_CORRESPONDENCES means the object
  was not found in view at all; POSE_FIT_FAILED and LOW_CONFIDENCE mean it was
  found but its matched points did not agree on one camera pose.
  REFINEMENT_FAILED means a pose was found but could not be refined against
  depth. MATCHING_SERVICE_FAILED means the matching service timed out or
  returned an error.
  """

  APPLIED = enum.auto()
  NO_CORRESPONDENCES = enum.auto()
  POSE_FIT_FAILED = enum.auto()
  LOW_CONFIDENCE = enum.auto()
  REFINEMENT_FAILED = enum.auto()
  MATCHING_SERVICE_FAILED = enum.auto()


@dataclasses.dataclass
class VisualMotionReport:
  """What a visual motion's matcher saw and did, for judging the run afterwards.

  Attributes:
    outcome_counts: How many matches against the object ended in each outcome.
      Matches against the tool are not counted.
    longest_unapplied_run: The most object matches in a row that could not be
      used, during which the motion ran open-loop.
    unapplied_run_at_end: How many object matches in a row could not be used
      when the motion ended; above 0 it ended open-loop.
    max_dtw_path_cost: The path cost above which a replay stops. None for a
      go-to.
    peak_commanded_path_cost: The highest mean distance in metres between the
      commanded path and the recording's, over the replay. None when no step
      was compared.
    peak_sensed_path_cost: The same for the sensed path, None when the
      recording has no sensed joints.
    go_to_start: The report of the move to the start that preceded a replay.
      When that move fails the replay does not run, and this is the only part
      filled in.
  """

  # The ticket result key the report is stored under.
  RESULT_DATA_KEY: ClassVar[str] = "visual_motion_report"

  outcome_counts: dict[VisualMatchOutcome, int] = dataclasses.field(
      default_factory=dict
  )
  longest_unapplied_run: int = 0
  unapplied_run_at_end: int = 0
  max_dtw_path_cost: float | None = None
  peak_commanded_path_cost: float | None = None
  peak_sensed_path_cost: float | None = None
  go_to_start: "VisualMotionReport | None" = None

  @classmethod
  def from_dict(cls, data: dict[str, Any]) -> "VisualMotionReport":
    go_to_start = data.get("go_to_start")
    return cls(
        outcome_counts={
            VisualMatchOutcome[outcome]: count
            for outcome, count in data.get("outcome_counts", {}).items()
        },
        longest_unapplied_run=data.get("longest_unapplied_run", 0),
        unapplied_run_at_end=data.get("unapplied_run_at_end", 0),
        max_dtw_path_cost=data.get("max_dtw_path_cost"),
        peak_commanded_path_cost=data.get("peak_commanded_path_cost"),
        peak_sensed_path_cost=data.get("peak_sensed_path_cost"),
        go_to_start=None if go_to_start is None else cls.from_dict(go_to_start),
    )

  @classmethod
  def from_result_data(
      cls, result_data: dict[str, Any] | None
  ) -> "VisualMotionReport | None":
    """The report in a ticket's result data, or None when it carries none."""
    report = (result_data or {}).get(cls.RESULT_DATA_KEY)
    return None if report is None else cls.from_dict(report)


@dataclasses.dataclass
class VisualTrajectoryMotionQuery:
  """Executes a visual trajectory from the visual trajectory library.

  Attributes:
    visual_trajectory_name: Name of the visual trajectory to execute.
    speed: Multiple of the standard rate at which to move; 2.0 moves twice as
      fast, 0.5 half speed. A FULL replay scales its active timeline, so 1.0
      reproduces the trajectory as it was recorded. For a go-to it multiplies
      the arm's standard pace.
    motion_type: Whether to execute the full trajectory, or to move directly to
      the start/end of the trajectory.
    static_gripper: Whether to ignore the gripper part of the trajectory.
    steady_pacing: Whether to replay the path at the robot's own steady traverse
      rate rather than the pace it was taught at, so slowly taught stretches are
      sped up. The path through space is unchanged, and stretches where the
      gripper actuates or a force is applied keep their taught timing.
    allowance_factor: How many times more coarsely than the recording steady
      pacing may cut a corner. At 1.0 it may not cut more coarsely at all;
      raising it trades fidelity for speed. Ignored unless `steady_pacing`.
    max_linear_error: Maximum linear error threshold for IK to fail, higher
      values mean that more difference between commanded positions and actual
      positions are tolerated.
    max_angular_error: Maximum angular error threshold for IK to fail, higher
      values mean that more difference between commanded positions and actual
      positions are tolerated.
    max_dtw_path_cost: Maximum mean distance in metres between the replayed and
      recorded wrist poses, aligned by dynamic time warping and averaged over
      the replay steps so far. Recorded frames a replay step passes over are not
      charged, so the cost is comparable between taught and steady pacing.
      Checked every step; higher values are less strict, and float("inf")
      never stops the replay. None uses the robot's configured limit,
      `DEFAULT_MAX_DTW_PATH_COST` unless its config sets another. Orientation
      error counts as the arc swept by the tool tip, taken as 14cm from the
      wrist, so 1 deg counts as ~2.4mm. Position and orientation errors add in
      quadrature: 0.03 allows 3cm of position error alone, ~12.3 deg of
      orientation error alone, or ~2.1cm and ~8.7 deg together. 0.001 allows
      1mm or ~0.4 deg; 0.1 allows 10cm or ~41 deg.
    max_consecutive_missed_matches: Number of consecutive visual matching
      attempts with no correspondences at which the motion fails. None allows
      the motion to continue open-loop until the reference is visible again.
    go_to_duration: Deprecated: use `go_to_timeout_seconds`. Read as a timeout
      of at least `DEFAULT_GO_TO_TIMEOUT_SECONDS`, in place of a default
      `go_to_timeout_seconds`; passing it with any other timeout is an error.
    go_to_timeout_seconds: The longest a GO_TO_START / GO_TO_END move, or the
      move to the start before a FULL replay, may take, from looking for the
      visual target to settling on it. It ends as soon as the arm arrives.
    go_to_start_first: Whether a FULL replay first servos to the first frame.
      Only applies to FULL, and is ignored when the object isn't in view in
      the first frame.
    max_applied_force: Force in newtons at the tool centre point, on any world
      axis relative to the start of the motion, held for three arm readings,
      above which the motion stops and fails with AppliedForceLimitError. A
      limited motion also fails if the arm cannot measure force. None only
      reports peak_applied_force.
  """

  visual_trajectory_name: str

  # Multiple of the standard rate: it scales the taught timeline under
  # as-recorded pacing, the traverse rate under steady pacing, and the arm's
  # standard pace for a go-to.
  speed: float = 1.0

  # How to execute the visual trajectory. FULL plays the entire trajectory,
  # GO_TO_START moves to the first frame using visual servoing.
  motion_type: TrajectoryMotionType = TrajectoryMotionType.FULL

  # If this is set to True, then the gripper component of the trajectory is
  # ignored and the gripper position does not change through the trajectory.
  static_gripper: bool = False

  # Whether the taught pace is reproduced or the dawdle taken out of it. This
  # governs how time is distributed along the path, not how fast the path is
  # traversed, so a tunable traverse speed belongs beside this flag rather than
  # replacing it.
  steady_pacing: bool = False

  # Steady pacing holds a step to the finest detail the recording resolves among
  # the frames it crosses. This loosens that by a multiple, so 1.0 is the only
  # value that never cuts a corner the recording did not already cut. A plain
  # literal default, so a client built before the field existed still
  # deserialises.
  allowance_factor: float = 1.0

  max_linear_error: float = 0.05
  max_angular_error: float = 0.2
  max_dtw_path_cost: float | None = None
  max_consecutive_missed_matches: int | None = (
      DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
  )

  # Deprecated, folded into go_to_timeout_seconds on construction.
  go_to_duration: float | None = None

  rgb_mask_type: VisualTrajectoryRgbMaskType = (
      VisualTrajectoryRgbMaskType.CROP_TO_MASK
  )

  do_pcl: bool = False
  max_applied_force: float | None = None

  # The longest a go-to may take, including the move to the start before a
  # FULL replay.
  go_to_timeout_seconds: float = DEFAULT_GO_TO_TIMEOUT_SECONDS

  go_to_start_first: bool = True

  def __post_init__(self) -> None:
    if not math.isfinite(self.speed) or self.speed <= 0.0:
      raise ValueError("speed must be positive and finite.")
    if (
        self.max_consecutive_missed_matches is not None
        and self.max_consecutive_missed_matches <= 0
    ):
      raise ValueError("max_consecutive_missed_matches must be positive.")
    if self.max_dtw_path_cost is not None and (
        math.isnan(self.max_dtw_path_cost) or self.max_dtw_path_cost < 0.0
    ):
      raise ValueError("max_dtw_path_cost must be non-negative.")
    self.go_to_timeout_seconds = _go_to_timeout(
        "go_to_duration", self.go_to_duration, self.go_to_timeout_seconds
    )
    self.go_to_duration = None
    _check_go_to_timeout(self.go_to_timeout_seconds)
    _check_max_applied_force(self.max_applied_force)

  def __setstate__(self, state: dict[str, Any]) -> None:
    self.__dict__.update(state)
    if "speed" not in state:
      self.speed = 1.0
    if "max_consecutive_missed_matches" not in state:
      self.max_consecutive_missed_matches = (
          DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
      )
    if "max_applied_force" not in state:
      self.max_applied_force = None
    if "go_to_timeout_seconds" not in state:
      # Pickled by an older client, which only knew go_to_duration.
      self.go_to_timeout_seconds = _go_to_timeout_from_state(
          state, "go_to_duration"
      )
      self.go_to_duration = None


@dataclasses.dataclass
class OpenGripperQuery:
  """Open the gripper to a target position.

  Attributes:
    target_position: Position of the gripper. Nominally this is the distance
      between the gripper fingers in metres.
  """

  target_position: float = 0.1  # default 10cm open


@dataclasses.dataclass
class CloseGripperQuery:
  """Close the gripper to a target position.

  Attributes:
    target_position: Position of the gripper. Nominally this is the distance
      between the gripper fingers in metres.
  """

  target_position: float = 0.0


@dataclasses.dataclass
class WaitForObjectQuery:
  """Wait until one of the specified objects is detected.

  Attributes:
    object_names: Names of the objects to wait for.
    timeout_seconds: Timeout duration.
  """

  object_names: list[str]
  timeout_seconds: float | None = None


@dataclasses.dataclass
class GoToJointsQuery:
  """Moves the arm to the given joint configuration.

  If the configuration is 6-dim, only the arm is moved and the gripper remains
  at its current position. If it is 7-dim, then the 7th dim is assumed to
  correspond to the gripper, and both the arm and gripper are moved.

  Attributes:
    configuration: Absolute joint/gripper position values, 6 or 7 dimensional.
  """

  configuration: np.ndarray


@dataclasses.dataclass
class GoToPoseQuery:
  """Moves the tooltip to a cartesian pose.

  The pose is expressed in the world frame, whose origin is the robot base and
  whose z axis points up. The gripper is left where it is.

  Attributes:
    position: Tooltip position [x, y, z] in metres.
    rotation: Tooltip rotation as a quaternion [w, x, y, z].
    rotation_tolerance: How far, in radians, the achieved rotation may sit
      from the requested one before the motion is rejected as unreachable.
  """

  position: np.ndarray
  rotation: np.ndarray
  rotation_tolerance: float | None = None


@dataclasses.dataclass
class WristNear:
  """Holds while the wrist is near where a joint configuration puts it.

  The wrist's pose is compared, not the joints, so the arm may be in another
  configuration that reaches the same pose.

  Attributes:
    joint_positions: Joint angles of the arm in radians, as
      `ArmStateQueryResponse.joint_positions`.
    position_tolerance: The greatest distance between the wrist positions, in
      metres.
    rotation_tolerance: The greatest angle of the rotation between the wrist
      orientations, in radians.
  """

  joint_positions: np.ndarray
  position_tolerance: float
  rotation_tolerance: float


Condition = WristNear


@dataclasses.dataclass
class OnlineSkillBehaviorQuery:
  skill_name: str = ""
  skill_timeout_seconds: float | None = None
  enable_training: bool = True
  enable_override: bool = True
  # The skill ends as a success, which is rewarded, as soon as any of these
  # holds. It also ends when the operator presses a button of the cuff pad:
  # the knob for a success, or C for a failure.
  success_conditions: tuple[Condition, ...] = ()


class InferenceSeedBehavior(enum.Enum):
  """Mode for random seed generation in inference.

  CONSTANT: Use the same seed (0) for all inference calls.
  PER_EPISODE: Compute the seed from the episode index.
  PER_CHUNK: Compute the seed from the episode and step index.
  """

  CONSTANT = "constant"
  PER_EPISODE = "per_episode"
  PER_CHUNK = "per_chunk"


@dataclasses.dataclass
class ExecuteLearnedBehaviorQuery:
  """Execute a learned behaviour on a model chosen by the fields below.

  Set exactly one of ``model_id`` or ``service_address``:
  1. ``service_address``: runs the model served by that single-model server.
     The server's ``ModelInfo.wire_format`` selects the agent (``"bc"`` for
     the StableHLO/TF-saved-model stack, ``"lerobot"`` for
     ``run_serve_lerobot_policy``).
  2. ``model_id``: runs the model on the robot's multi-model inference server,
     whose address is part of the robot's configuration. If the server does
     not hold the model, the behaviour loads it when it starts, holding the
     robot still; preload with ``robot.models`` to avoid that wait.
  3. ``model_id`` with ``in_process_inference``: loads the model into the
     process that runs the behaviour, rather than using an inference server,
     before the ticket is issued.

  Nothing falls back from one to another. Models run by ID must be BC models.
  ``timeout_seconds`` counts from when the policy starts.
  """

  model_id: str = ""
  service_address: str = ""
  in_process_inference: bool = False
  timeout_seconds: float | None = None
  # Ignored: learned behaviours observe the model's observation steps.
  obs_history_len: int = 1
  buffer_actions: int = 20
  action_offset: int = 0
  action_key: str = "action"
  inference_seed: InferenceSeedBehavior = InferenceSeedBehavior.CONSTANT

  # Per-step language instruction shipped to a lerobot VLA server. Empty
  # string falls back to whatever ``--cfg.default_task`` the server was
  # started with. Ignored when the resolved wire format is ``"bc"``.
  task: str = ""

  # Let a spacenav puck take the behaviour over while it runs: the operator
  # corrects by moving a puck and the policy resumes on release, with no
  # button at either end. Off by default so a measurement run cannot be
  # contaminated by someone brushing a puck -- an evaluation asks what the
  # policy does unaided, and only a caller collecting corrections wants the
  # human in the loop. Requires a spacenav leader on the robot; without one
  # this is ignored.
  allow_spacenav_takeover: bool = False


@dataclasses.dataclass
class RecordedAppliedForceQuery:
  """Query for the force a recorded visual trajectory run applied.

  Attributes:
    entry_id: Data warehouse entry id of the run, with or without its prefix.
    payload_mass_kg: Optional TCP payload mass (kg) to subtract from gravity.
    payload_com_tcp: Optional payload CoM offset (m) in the TCP frame.
    kp_phys: Optional per-joint physical stiffness (N*m/rad) for action
      inversion q_action = q + tau_ext / kp_phys.
  """

  entry_id: str
  payload_mass_kg: float = 0.0
  payload_com_tcp: tuple[float, float, float] | None = None
  kp_phys: tuple[float, ...] | None = None


@dataclasses.dataclass
class RecordedAppliedForceResponse:
  """Response containing the force a recorded run applied at each step.

  The force is the one `max_applied_force` is compared with: the largest change
  on any world axis since the start of the run, held for three arm readings. It
  is worked out from the joint torques the run recorded. Fields other than
  error are None when the force is unavailable.

  Attributes:
    visual_trajectory_name: The recording the run replayed.
    motion_type: The part of the recording the run replayed.
    applied_forces: [steps] float array of force in newtons, 0 for the steps
      before the first value.
    step_seconds: Time between steps.
    external_efforts: [steps, joints] payload-compensated external joint torque
      in N*m (measured minus arm+payload gravity).
    virtual_joint_actions: [steps, joints] force-equivalent virtual joint
      targets q + tau_ext / kp_phys when kp_phys was supplied.
    error: Why the force is unavailable, otherwise None.
  """

  visual_trajectory_name: str | None = None
  motion_type: TrajectoryMotionType | None = None
  applied_forces: np.ndarray | None = None
  step_seconds: float | None = None
  external_efforts: np.ndarray | None = None
  virtual_joint_actions: np.ndarray | None = None
  error: str | None = None


@dataclasses.dataclass
class SetPayloadRequest:
  """Request to set the active TCP payload on the arm service.

  Attributes:
    mass_kg: Payload mass in kilograms (clamped >= 0).
    com_tcp: Optional payload centre-of-mass offset (m) in the TCP frame.
  """

  mass_kg: float
  com_tcp: tuple[float, float, float] | None = None


@dataclasses.dataclass
class EstimatePayloadRequest:
  """Request to estimate TCP payload mass via a gentle weigh wiggle.

  Attributes:
    apply: If True, immediately ramp the estimated payload onto the arm.
  """

  apply: bool = False


@dataclasses.dataclass
class PayloadResponse:
  """Response describing the active or estimated TCP payload.

  Attributes:
    mass_kg: Payload mass in kilograms.
    com_tcp: Payload centre-of-mass offset (m) in the TCP frame.
    applied: Whether the payload is now active on the arm service.
    in_progress: Whether a payload estimation wiggle is still running.
    error: Error message if the request failed, otherwise None.
  """

  mass_kg: float = 0.0
  com_tcp: tuple[float, float, float] = (0.0, 0.0, 0.0)
  applied: bool = False
  in_progress: bool = False
  error: str | None = None


@dataclasses.dataclass
class PredictProgressQuery:
  """Predict task completion progress from current camera image.

  Uses a progress prediction model to estimate how close the current
  task is to completion. Returns a value in [0, 1].

  Specify exactly one of model_id (for local inference) or service_address
  (for remote inference).
  """

  model_id: str = ""
  service_address: str = ""


@dataclasses.dataclass
class PredictProgressResponse:
  """Response containing predicted progress value.

  If error is set, progress will be None and should not be used.
  Callers must check error before using the progress value.
  """

  progress: float | None
  error: str | None = None


@dataclasses.dataclass
class GoToNeutralPoseQuery:
  """Move the arm to a neutral pose."""

  pass


@dataclasses.dataclass
class AlignLeaderWithFollowerQuery:
  """Align the leader arm with the follower arm position."""

  timeout_seconds: float = 5.0
  threshold: float = 0.1
  # Duration over which to linearly interpolate the commanded leader target
  # from its initial position to the follower position. Zero sends the final
  # target immediately.
  period_seconds: float = 0.0


@dataclasses.dataclass
class CanSeeObjectQuery:
  """Check if any of the specified objects are visible.

  Attributes:
    object_names: Names of the objects to check visibility of.
    timeout_seconds: Maximum time to wait for the objects to be seen.
    detection_thresholds: Heatmap score each object must reach to count as
      seen, paired with object_names. Defaults to 0.9 for every object.
  """

  object_names: list[str]
  timeout_seconds: float = 15.0
  detection_thresholds: list[float] | None = None


@dataclasses.dataclass
class CanSeeObjectResponse:
  """Response for can see object query.

  Attributes:
    visible: Whether the specified object is currently visible.
    object_name: The name of the target object.
    object_position: The world coordinates/extends of the object bounding box,
      None if the object is not visible.
    error: Error message documenting reason for failure, otherwise None.
  """

  visible: bool
  object_name: str | None = None
  object_position: ObjectDetectionEntry | None = None
  error: str | None = None


@dataclasses.dataclass
class ObjectHeatmapQuery:
  """Get live heatmap for object detection.

  Attributes:
    object_name: Name of the target object.
    auto_scale: Scale colours between the frame's own lowest and highest
      score instead of the fixed range. Shows structure within a frame at
      the cost of comparability between frames.
  """

  object_name: str
  auto_scale: bool = False


@dataclasses.dataclass
class ObjectHeatmapResponse:
  """Heatmap visualization as base64 PNG.

  Attributes:
    image: Base64 URI encoding for the heatmap.
    error: Error message documenting reason for failure, otherwise None.
    score_low: Similarity score the colormap's low end represents.
    score_high: Similarity score its high end represents.
  """

  image: str  # base64 data URI
  error: str | None = None
  score_low: float | None = None
  score_high: float | None = None


#############################
# Visualisation queries     #
#############################


@dataclasses.dataclass
class VisualisationUrlResponse:
  """Response containing the Rerun viewer URL.

  Attributes:
    url: URL of the Rerun service.
    error: Error message documenting reason for failure, otherwise None.
  """

  url: str | None = None
  error: str | None = None


#############################
# Episode Observer queries  #
#############################


@dataclasses.dataclass
class ComponentHealthStatus:
  """Health status for a single hardware component.

  Attributes:
    name: Name of the hardware component.
    status: Description of the component's current status.
    last_update_time: Timestamp of the most recent update from the component.
    message: Message describing the hardware component.
  """

  name: str
  status: str
  last_update_time: float
  message: str = ""


@dataclasses.dataclass
class HardwareHealthResponse:
  """Aggregated hardware health response.

  Attributes:
    is_healthy: Whether the overall system is healthy on aggregate.
    summary: Descriptive summary of the health status of the system.
    checked_at_sec: Timestamp when the health was last checked.
    components: Individual component health status.
  """

  is_healthy: bool
  summary: str
  checked_at_sec: float
  components: list[ComponentHealthStatus]


@enum.unique
class CollectDataPhase(enum.Enum):
  """Backend-owned collect-data workflow phase."""

  IDLE = enum.auto()
  PREPARING = enum.auto()
  READY_FOR_START = enum.auto()
  RECORDING = enum.auto()
  RECORDING_PAUSED = enum.auto()
  PENDING_SAVE = enum.auto()
  ERROR = enum.auto()


@dataclasses.dataclass
class CollectDataPrepareQuery:
  """Query to prepare collect-data recording workflow."""

  continuous_teleop: bool | None = None
  start_trajectory: str | None = None
  align_leader: bool | None = None
  align_timeout_seconds: float | None = None
  align_threshold: float | None = None
  align_raise_on_timeout: bool | None = None
  behaviour_wait_timeout_seconds: float | None = None
  # Optional limit on the reset-to-home motion, read as a go-to timeout of at
  # least DEFAULT_GO_TO_TIMEOUT_SECONDS. None keeps the default.
  reset_period_seconds: float | None = None


@dataclasses.dataclass
class CollectDataPrepareResponse:
  """Response after preparing collect-data workflow."""

  error: str | None = None


@dataclasses.dataclass
class CollectDataStartResponse:
  """Response after starting collect-data recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class CollectDataStopResponse:
  """Response after stopping collect-data recording.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class CollectDataSaveQuery:
  """Query to save the current collect-data episode."""

  entry_prefix: str


@dataclasses.dataclass
class CollectDataSaveResponse:
  """Response after saving the current collect-data episode.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
    entry_id: The minted ``prefix#uuid`` entry id of the saved episode, or
      None if no episode was saved (or on error).
  """

  error: str | None = None
  entry_id: str | None = None


@dataclasses.dataclass
class CollectDataDiscardResponse:
  """Response after discarding the current collect-data episode."""

  error: str | None = None


@dataclasses.dataclass
class CollectDataStateResponse:
  """Response containing the current collect-data state."""

  is_available: bool
  phase: CollectDataPhase
  control_message: str
  fps: float | None
  is_recording: bool
  pending_save_decision: bool
  ready_for_start: bool
  task_description: str
  has_error: bool
  is_human: bool = False
  hardware_healthy: bool = True
  hardware_summary: str = ""
  tags: tuple[str, ...] = ()


#############################
# Pending episode types     #
#############################


@dataclasses.dataclass
class PendingEpisode:
  """An episode staged awaiting confirmation before it enters the warehouse.

  Attributes:
    entry_id: The episode's ``prefix#uuid`` warehouse entry id.
    recorded_at_sec: When the episode was recorded, in seconds since the epoch.
    tags: The tags the episode would be saved with.
    preview_frames: JPEG-encoded wrist camera frames, evenly spaced from the
      first frame of the episode to the last.
  """

  entry_id: str
  recorded_at_sec: float
  tags: list[str]
  preview_frames: list[bytes]


@dataclasses.dataclass
class ListPendingEpisodesResponse:
  """Response listing the episodes awaiting confirmation, newest first."""

  episodes: list[PendingEpisode]


@dataclasses.dataclass
class SavePendingEpisodeQuery:
  """Query to save a pending episode to the warehouse with the given tags."""

  entry_id: str
  tags: list[str]


@dataclasses.dataclass
class SavePendingEpisodeResponse:
  """Response after saving a pending episode.

  Attributes:
    found: Whether an episode with the entry id was awaiting confirmation.
  """

  found: bool


@dataclasses.dataclass
class DiscardPendingEpisodeQuery:
  """Query to delete a pending episode's staged data."""

  entry_id: str


@dataclasses.dataclass
class DiscardPendingEpisodeResponse:
  """Response after discarding a pending episode.

  Attributes:
    found: Whether an episode with the entry id was awaiting confirmation.
  """

  found: bool


#############################
# DAgger types              #
#############################


@enum.unique
class DaggerEpisodePhase(enum.Enum):
  """Lifecycle of the episode being coordinated by DAgger."""

  IDLE = enum.auto()
  PREPARING = enum.auto()
  READY = enum.auto()
  RECORDING = enum.auto()
  FINALIZING = enum.auto()
  ERROR = enum.auto()


@enum.unique
class DaggerControlPhase(enum.Enum):
  """Current owner of robot motion within a DAgger session."""

  HELD = enum.auto()
  POLICY = enum.auto()
  PREPARING_HUMAN_CONTROL = enum.auto()
  AWAITING_OPERATOR = enum.auto()
  AWAITING_ALIGNMENT_OVERRIDE = enum.auto()
  HUMAN_CONTROL = enum.auto()


@dataclasses.dataclass
class DaggerConfigQuery:
  """Configuration for DAgger policy-assist."""

  service_address: str = ""
  timeout_seconds: float | None = None
  # Ignored: learned behaviours observe the model's observation steps.
  obs_history_len: int = 1
  buffer_actions: int = 20
  action_offset: int = 0
  action_key: str = "action"

  start_trajectory: str | None = None
  reset_period_seconds: float | None = None

  termination_service_address: str = ""
  termination_threshold: float = 0.95
  termination_min_frames: int = 2
  termination_poll_interval_seconds: float = 0.1

  behaviour_wait_timeout_seconds: float = 30.0


@dataclasses.dataclass
class DaggerStateResponse:
  """Current DAgger workflow state."""

  episode_phase: DaggerEpisodePhase
  control_phase: DaggerControlPhase
  control_message: str
  has_error: bool
  error_message: str | None
  policy_ticket_id: str | None
  is_human: bool
  intervention_count: int
  last_progress: float | None
  termination_frames_above: int
  active_source: str
  config: DaggerConfigQuery
  # None preserves configs returned by backends predating this flag.
  is_configured: bool | None = None


@dataclasses.dataclass
class DaggerConfigureResponse:
  """Response after applying DAgger configuration."""

  error: str | None = None


@dataclasses.dataclass
class DaggerAdvanceResponse:
  """Response after advancing the DAgger workflow."""

  error: str | None = None


@enum.unique
class DaggerEpisodeDisposition(enum.Enum):
  """How a completed DAgger episode should be retained.

  A discarded episode is kept under a ``discarded_`` entry prefix so that
  training can treat it as a failure.
  """

  SAVE = enum.auto()
  DISCARD = enum.auto()


@dataclasses.dataclass
class DaggerFinishEpisodeQuery:
  """Conclude an episode, apply its disposition, and begin the next handoff.

  ``entry_prefix`` is required for both dispositions.
  """

  disposition: DaggerEpisodeDisposition
  entry_prefix: str | None = None


@dataclasses.dataclass
class DaggerFinishEpisodeResponse:
  """Response after finishing a DAgger episode."""

  error: str | None = None


@dataclasses.dataclass
class DaggerAbortResponse:
  """Response after aborting the active DAgger workflow."""

  error: str | None = None


class EvalPhase(enum.Enum):
  """Blinded evaluation workflow phase."""

  IDLE = enum.auto()
  READY = enum.auto()
  TRIAL_SETUP = enum.auto()
  TRIAL_RUNNING = enum.auto()
  AWAITING_OUTCOME = enum.auto()
  TRIAL_TEARDOWN = enum.auto()
  UPLOADING = enum.auto()
  COMPLETED = enum.auto()
  ERROR = enum.auto()


@dataclasses.dataclass
class EvalModelPoolEntry:
  """One model server in the evaluation pool."""

  address: str = ""
  model_id: str = ""


@dataclasses.dataclass
class EvalConfigQuery:
  """Configuration for a blinded evaluation session."""

  task: str = ""
  # Canonical eval-site value; allowed values come from the warehouse's
  # /api/eval/enums/ endpoint.
  location: str = ""
  # Setup qualifier tags ("white_tape"), a reusable open vocabulary.
  tags: list[str] = dataclasses.field(default_factory=list)
  operator: str = ""
  model_pool: list[EvalModelPoolEntry] = dataclasses.field(default_factory=list)
  num_trials: int = 1
  warehouse_url: str = ""

  # Reset trajectory to run before each trial (empty = skip).
  start_trajectory: str = ""

  # Execution mode between trials for repositioning. One of:
  #   TELEOP — teleop via leader arm (requires leader arm connected)
  #   TEACH  — kinesthetic, user moves robot by hand
  #   READY  — robot holds position, no repositioning
  setup_mode: str = "TELEOP"

  # Policy execution params (same as DAgger). These defaults are the
  # established contract for callers that omit them; the IDE eval form sends
  # its own values explicitly
  timeout_seconds: float | None = None
  # Ignored: learned behaviours observe the model's observation steps.
  obs_history_len: int = 1
  buffer_actions: int = 20
  action_offset: int = 0
  action_key: str = "action"


@dataclasses.dataclass
class EvalTrialSummary:
  """Summary of a completed trial, for the UI trials list.

  Attributes:
    trial_id: Stable id used to target the trial for editing or discarding.
    outcome: The outcome of the evaluation trial.
  """

  trial_id: str = ""
  outcome: EvalOutcome = "success"


@dataclasses.dataclass
class EvalStateResponse:
  """Current blinded evaluation workflow state."""

  phase: EvalPhase = EvalPhase.IDLE
  control_message: str = ""
  has_error: bool = False
  error_message: str | None = None

  # Session info.
  session_id: str = ""
  task: str = ""
  operator: str = ""

  # Trial progress.
  trial_index: int = 0
  trial_total: int = 0

  # Time the current trial's policy has been running (seconds). Measured from
  # policy launch; zero before launch. Drives the IDE auto-fail countdown.
  trial_elapsed: float = 0.0

  # Running stats.
  success_count: int = 0
  failure_count: int = 0

  # Policy state.
  policy_ticket_id: str | None = None

  # Recorded trials, oldest first. Editable/discardable once COMPLETED.
  trials: list[EvalTrialSummary] = dataclasses.field(default_factory=list)

  # The latest trial while its outcome can still be edited or the trial
  # redone: from when it is recorded until the next trial launches.
  redoable_trial_id: str | None = None

  # Whether episode saving is active (false if observer not initialized).
  episodes_enabled: bool = True

  # True when preparation is done and the operator can advance to launch.
  awaiting_advance: bool = False

  # True when the operator must confirm they are holding the leader.
  awaiting_teleop: bool = False

  # Echo of the current configuration.
  config: EvalConfigQuery = dataclasses.field(default_factory=EvalConfigQuery)


@dataclasses.dataclass
class EvalConfigureResponse:
  """Response after configuring an eval session.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalStartResponse:
  """Response after starting an eval session.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalRecordOutcomeQuery:
  """Record the outcome of the current trial."""

  outcome: EvalOutcome = "success"


@dataclasses.dataclass
class EvalRecordOutcomeResponse:
  """Response after recording a trial outcome.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalEditTrialQuery:
  """Change the recorded outcome of a completed trial."""

  trial_id: str = ""
  outcome: EvalOutcome = "success"


@dataclasses.dataclass
class EvalEditTrialResponse:
  """Response after editing a trial outcome.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalDiscardTrialQuery:
  """Remove a single completed trial from the session."""

  trial_id: str = ""


@dataclasses.dataclass
class EvalDiscardTrialResponse:
  """Response after discarding a single trial.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalRedoTrialQuery:
  """Remove the latest trial and run it again with the same model."""

  trial_id: str = ""


@dataclasses.dataclass
class EvalRedoTrialResponse:
  """Response after sending the latest trial back to be redone.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalAdvanceResponse:
  """Response after advancing from AWAITING_START to TRIAL_RUNNING.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalStopTrialPolicyResponse:
  """Response after stopping the policy mid-trial.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalEnableTeleopResponse:
  """Response after enabling teleop in AWAITING_OUTCOME.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalStopResponse:
  """Response after stopping an eval session.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
  """

  error: str | None = None


@dataclasses.dataclass
class EvalUploadResponse:
  """Response after uploading session to eval_warehouse."""

  error: str | None = None
  upload_url: str = ""


@dataclasses.dataclass
class OnlineEpisodeForwardingStateResponse:
  """Robot-side online episode forwarding state."""

  server_address: str
  enabled: bool = False
  generation: str = ""
  model_name: str = ""
  error: str | None = None
  base_model_id: str = ""


@dataclasses.dataclass
class OnlineEpisodeForwardingStartQuery:
  """Attach forwarding to an explicitly identified online-learning model."""

  model_name: str
  base_model_id: str = ""
  server_address: str | None = None


@dataclasses.dataclass
class EpisodeObserverStateResponse:
  """Response containing the current episode observer state for UI display."""

  is_available: bool
  is_recording: bool
  control_message: str
  fps: float | None
  pending_save_decision: bool
  task_description: str
  has_error: bool
  is_human: bool = False  # Current is_human state for DAgger tracking
  hardware_healthy: bool = True
  hardware_summary: str = ""


@dataclasses.dataclass
class EpisodeObserverSaveQuery:
  """Query to save the current episode with an optional entry prefix."""

  entry_prefix: str


@dataclasses.dataclass
class EpisodeObserverSaveResponse:
  """Response after saving the current episode.

  Attributes:
    entry_id: The minted ``prefix#uuid`` entry id of the saved episode, or
      None if there was nothing to save.
  """

  entry_id: str | None = None


@dataclasses.dataclass
class SetTaskDescriptionQuery:
  """Query to set the task description for the current episode."""

  description: str


@dataclasses.dataclass
class SetTagsQuery:
  """Query to set the tags applied to subsequent saved episodes."""

  tags: tuple[str, ...]


@dataclasses.dataclass
class SetIsHumanQuery:
  """Query to set the is_human flag for subsequent timesteps.

  When is_human=True, the episode observer will inject is_human=True into
  observations for all timesteps recorded until is_human is set to False.
  This is used for DAgger-style data collection where human interventions
  need to be tracked per-timestep.
  """

  is_human: bool


##############################
# AprilTag Detection queries #
##############################


@enum.unique
class AprilTagFamily(enum.Enum):
  """Supported AprilTag families."""

  TAG16H5 = "tag16h5"
  TAG36H11 = "tag36h11"
  TAG36H10 = "tag36h10"
  TAG25H9 = "tag25h9"
  TAGCIRCLE21H7 = "tagCircle21h7"
  TAGCIRCLE49H12 = "tagCircle49h12"
  TAGCUSTOM48H12 = "tagCustom48h12"
  TAGSTANDARD41H12 = "tagStandard41h12"
  TAGSTANDARD52H13 = "tagStandard52h13"


@dataclasses.dataclass
class AprilTagPoseMetadata:
  """Metadata for AprilTag-based visual pose.

  Attributes:
    tag_family: The AprilTag family used.
    tag_id: The ID of the specific tag.
    tag_size: The physical size of the tag in meters.
  """

  tag_family: AprilTagFamily
  tag_id: int
  tag_size: float


@dataclasses.dataclass
class AprilTagPose:
  """6DoF pose of a detected AprilTag in camera frame.

  The pose is in OpenCV camera convention (Z forward, Y down).

  Attributes:
    rotation: 3D rotation matrix of the April-tag.
    translation: The x,y,z position of the April-tag.
  """

  rotation: np.ndarray  # (3, 3) rotation matrix
  translation: np.ndarray  # (3,) translation vector [x, y, z] in meters


@dataclasses.dataclass
class AprilTagDetection:
  """A single AprilTag detection result."""

  id: int
  family: AprilTagFamily
  hamming: int
  margin: float
  center: np.ndarray  # (2,) - [x, y] pixel coordinates
  corners: np.ndarray  # (4, 2) - [lb, rb, rt, lt] corner coordinates
  pose: AprilTagPose | None = None  # 6DoF pose if intrinsics provided


@dataclasses.dataclass
class AprilTagDetectQuery:
  """Query for AprilTag detection from a provided image.

  Attributes:
    image: RGB image as numpy array with shape (H, W, 3), dtype uint8.
    families: Tag families to detect, or None to detect all supported families.
    intrinsics: Camera intrinsic matrix [3, 3] for pose estimation. If None,
      no pose.
    tag_size: Tag size in meters for pose estimation (required with intrinsics).
  """

  image: np.ndarray
  families: list[AprilTagFamily] | None = None
  intrinsics: np.ndarray | None = None
  tag_size: float | None = None


@dataclasses.dataclass
class AprilTagDetectResponse:
  """Result from AprilTag detection.

  Attributes:
    detections: List of detected AprilTags.
    error: Error message if detection failed, None on success.
  """

  detections: list[AprilTagDetection]
  error: str | None = None


@dataclasses.dataclass
class AprilTagServiceInfoResponse:
  """Information about the AprilTag detection service.

  Attributes:
    available: Whether the service is available.
    model_type: Type of the detection model.
    model_description: Description of the detection model.
    error: Error message if service unavailable.
  """

  available: bool
  model_type: str | None = None
  model_description: str | None = None
  error: str | None = None


####################
# Training queries #
####################

SkillModelFamily = Literal["demo_conditioned", "unconditioned"]
SkillTrainingMode = Literal["offline", "online"]


@dataclasses.dataclass
class StartSkillTrainingQuery:
  """Start skill model training.

  Uses entry_filters to automatically build/cache a dataset from the data
  warehouse using the SDK default configuration.

  Attributes:
    model_name: Name for the exported model in the model warehouse.
    training_steps: Total number of training steps to run.
    entry_filters: List of glob patterns for selecting entries from data
      warehouse (e.g., ["pick_up_can*", "open_door*"]). Multiple patterns
      are combined.
    entry_tags: Required data warehouse tags for entry filtering.
    cameras: Camera names. None uses default cameras; empty list means
      no cameras.
    force_rebuild: If True, force rebuild dataset even if cached version exists.
    dataset_cache_key: Pre-staged dataset key. When set, train directly from
      the dataset extracted at <cache_root>/<dataset_cache_key>, bypassing the
      warehouse build/staleness check; entry_filters may be empty.
    use_zero_fallback_for_missing_cameras: If True, zero-fill missing cameras
      during dataset cache generation instead of raising.
    batch_size: Batch size for training.
    prediction_horizon: Number of future steps to predict.
    enable_advantage_weighting: Enable CRR-style advantage weighting.
    value_function_model_id: Model warehouse ID for the frozen V(s).
    crr_type: CRR weighting mode: "hard", "soft", or "soft_cutoff".
    crr_negative_weight: Weight for negative advantage (soft_cutoff mode).
    advantage_gae_lambda: GAE lambda (0=1-step, 1=H-step, 0.95=blended).
    advantage_cutoff: Advantage threshold for sample acceptance.
    enable_random_crop: Enable random aspect-preserving crop on the
      letterboxed content area. Gated by augmentations being enabled
      server-side.
    random_crop_cameras: Names of cameras to crop. Empty list with
      enable_random_crop=True means crop every camera in `cameras`.
      Listed names must appear in `cameras`.
    init_from_model_id: Model warehouse ID to initialize the model weights
      from (fine-tuning, and the warm start for online mode). Empty trains
      from scratch (pretrained encoders only).
    online_mode: Online learning: train continuously on a growing
      trajectory dataset and republish the served model's safetensors for
      hot-reload, instead of a fixed-dataset run. training_steps becomes the
      absolute step cap. The two dataset flows are mutually exclusive: online
      mode forbids entry_filters / dataset_cache_key, while offline mode
      forbids the online_* fields. Queries mixing the two are rejected.
    online_dataset_dir: Server-side directory of the growing trajectory
      dataset (the zarr itself) that the online trainer reads and newly
      collected episodes are appended into. Deliberately independent of the
      entry_filters / dataset_cache_key export flow: online episodes are not
      warehouse-derived, so they never mix into the exported-dataset cache
      layout. To warm-start from existing demonstrations, point this at an
      already-exported dataset's train/ zarr (e.g.
      <cache_root>/<cache_key>/train). May be omitted when
      init_from_model_id is supplied, in which case the server derives it.
    online_model_dir: Server-side directory of the served StableHLO snapshot;
      the trainer republishes model.safetensors there every
      snapshot_interval_steps for the inference service to hot-reload. May be
      omitted when init_from_model_id is supplied, in which case the server
      derives it.
    snapshot_interval_steps: How often (in steps) online mode republishes the
      served safetensors.
  """

  model_name: str
  training_steps: int
  # List of glob patterns for selecting entries from data warehouse
  entry_filters: list[str] = dataclasses.field(default_factory=list)
  # Required data warehouse tags for entry filtering.
  entry_tags: list[str] = dataclasses.field(default_factory=list)
  # Camera names. None uses default cameras; empty list means no cameras.
  cameras: list[str] | None = None
  model_save_dir: str = ""
  # If True, force rebuild dataset even if cached version exists.
  force_rebuild: bool = False
  # If True, zero-fill missing cameras during dataset cache generation.
  use_zero_fallback_for_missing_cameras: bool = False
  # Training configuration
  batch_size: int = 64
  prediction_horizon: int = 32
  use_joint_torques: bool = False  # Include piper_joint_torques in proprio
  # Checkpoint configuration
  checkpoint_interval_steps: int = 1000  # Save checkpoint every N steps
  max_checkpoints_to_keep: int = 10  # Keep 10 most recent checkpoints
  # Dotted-path overrides applied to the Config dataclass after construction.
  # Example: {"model.width": 128, "optimizer.learning_rate": 1e-3}
  config_overrides: dict[str, Any] = dataclasses.field(default_factory=dict)
  # Pre-staged dataset key. When set, training reads the dataset already
  # extracted at `<cache_root>/<dataset_cache_key>` and skips the
  # warehouse-backed build and staleness check; `entry_filters` may be empty.
  # Used for datasets staged out of band (e.g. simulation episodes) that have
  # no data-warehouse entries.
  dataset_cache_key: str = ""
  # Random crop augmentation
  enable_random_crop: bool = False
  random_crop_cameras: list[str] = dataclasses.field(default_factory=list)
  # CRR advantage weighting
  enable_advantage_weighting: bool = False
  value_function_model_id: str = ""
  crr_type: str = "hard"  # "hard", "soft", or "soft_cutoff"
  crr_negative_weight: float = 0.1
  advantage_gae_lambda: float = 0.95
  advantage_cutoff: float = -0.02
  # Model warehouse ID to initialize model weights from (fine-tuning, and the
  # warm start for online mode). Empty = from scratch (pretrained encoders
  # only).
  init_from_model_id: str = ""
  # External-sim task id (e.g. "maniskill/PickCube-v1_MP1000"). When set, the
  # server resolves this task's graph-baked schema (proprio keys/dim, action
  # dim, cameras, image size, symmetric norm) from the registry preset and
  # applies it to the training Config. Empty leaves the robot/piper training
  # path untouched and bit-identical. This is a query field, deliberately not a
  # Config field, so it cannot be reached via config_overrides.
  external_task_id: str = ""
  # Online learning: train continuously on a growing trajectory
  # dataset and republish the served safetensors for hot-reload.
  # training_steps becomes the absolute step cap. entry_filters /
  # dataset_cache_key are unused.
  online_mode: bool = False
  # Server-side growing trajectory dataset directory (the zarr itself) the
  # online trainer reads and new episodes are appended into. Deliberately
  # separate from the entry_filters export flow — online episodes are not
  # warehouse entries. To warm-start from existing demos, point this at an
  # already-exported dataset's train/ zarr. Required when online_mode.
  online_dataset_dir: str = ""
  # Server-side served-snapshot directory watched by the inference service.
  # Required when online_mode.
  online_model_dir: str = ""
  # How often (in steps) online mode republishes the served safetensors.
  snapshot_interval_steps: int = 1000
  # Collect-only online session: attach the episode exporter and keep the
  # session live (so the robot's forwarder engages and forwarded episodes are
  # appended to online_dataset_dir) but run NO gradient steps and publish no
  # snapshots. For collecting rollouts for online corrections and evaluation
  # into the growing dataset without training the model. Only meaningful with
  # online_mode=True.
  collect_only: bool = False
  # Start an online session from scratch even if this model id has been trained
  # online before: preserve its derived checkpoint, growing dataset and served
  # snapshot as timestamped sibling copies, then re-seed from the model's
  # weights with an empty growing dataset. Only meaningful with online_mode.
  restart_online_learning: bool = False
  # Also start a hot-reloading inference service for the derived served-snapshot
  # directory, so a single call brings up both the session and inference. The
  # spawned service watches online_model_dir and reloads each republished
  # snapshot. Only meaningful with online_mode=True.
  serve_online_learning_inference: bool = False
  # CUDA device id for the spawned inference service (None = inherit the
  # training server's environment). Training runs on the server's boot GPU.
  online_learning_inference_gpu: int | None = None
  # Port for the spawned inference service (None = auto-assign).
  online_learning_inference_port: int | None = None

  def __setstate__(self, state: dict[str, Any]) -> None:
    """Supply online-learning fields missing from older client payloads."""
    self.__dict__.update(state)
    if "restart_online_learning" not in state:
      self.restart_online_learning = False
    if "serve_online_learning_inference" not in state:
      self.serve_online_learning_inference = False
    if "online_learning_inference_gpu" not in state:
      self.online_learning_inference_gpu = None
    if "online_learning_inference_port" not in state:
      self.online_learning_inference_port = None


@dataclasses.dataclass
class StartOfflineSkillTrainingQuery:
  """Request offline skill training for an explicit model family.

  Attributes:
    model_family: Architecture family to train.
    training: Dataset, optimization, and checkpoint settings for the run.
  """

  model_family: SkillModelFamily
  training: StartSkillTrainingQuery


@dataclasses.dataclass
class StartSkillTrainingResponse:
  """Response when skill training is started.

  Use get_training_status() to monitor progress and get phase details.

  Attributes:
    error: Error message documenting reason for failure, otherwise None.
    online_learning_inference_address: Address of the inference service started
      alongside the session (serve_online_learning_inference=True), otherwise
      None.
    online_learning_model_name: Exact model identity of the online-learning
      session, used to attach episode forwarding to the same generation.
  """

  error: str | None = None
  online_learning_inference_address: str | None = None
  online_learning_model_name: str | None = None

  def __setstate__(self, state: dict[str, Any]) -> None:
    """Supply fields missing from older server responses."""
    self.__dict__.update(state)
    if "online_learning_inference_address" not in state:
      self.online_learning_inference_address = None
    if "online_learning_model_name" not in state:
      self.online_learning_model_name = None


@dataclasses.dataclass
class AddOnlineEpisodeResponse:
  """Response to forwarding one collected episode to the online trainer.

  New senders append the full base model ID to the legacy
  (entry_data, entry_metadata, model_name) payload. Episodes may replay across
  fresh restarts from that same base model; legacy senders must match the
  current session name.

  Attributes:
    written: True when the episode was appended to the growing online
      dataset; False when it was dropped (e.g. by the successes-only
      selection) or on error.
    error: Error message on failure, otherwise None.
  """

  written: bool = False
  error: str | None = None
  retryable: bool = True


@dataclasses.dataclass
class TrainingStatusResponse:
  """Progress and identity of the learned-skills service's current job.

  The current job is the active or most recently completed run and remains
  current until another run starts, the trainer is reset, or the service
  restarts. `model_family` and `training_mode` are None when there is no current
  job or when an older service does not provide job identity. `online_mode`
  remains as a compatibility field and is true exactly when `training_mode` is
  "online" on an updated service.
  """

  is_finished: bool
  steps_completed: int
  max_steps: int
  loss: float
  fps: float  # Steps per second
  seconds_per_step: float
  metrics: dict[str, float] | None = None  # Additional metrics from training
  # Phase: "idle", "preparing_dataset", "training", "finished", "failed"
  phase: str = "idle"
  export_entries_processed: int = 0  # Number of entries exported so far
  export_entries_total: int = 0  # Total entries to export
  # Training configuration - populated when training starts, persists after
  # training finishes, cleared on hard reset. None if trainer never used or
  # after hard reset.
  model_name: str | None = None
  entry_filters: list[str] | None = None
  batch_size: int | None = None
  prediction_horizon: int | None = None
  # True when the reported run is an online learning session (growing dataset +
  # snapshot republish). Always False from the offline skill trainer.
  online_mode: bool = False
  error: str | None = None
  model_family: SkillModelFamily | None = None
  training_mode: SkillTrainingMode | None = None
  # The warehouse model id an online session republishes into, so the client
  # can serve/evaluate/warm-start from it mid-run. None off the offline trainer
  # or before the online session's first export.
  model_id: str | None = None
  base_model_id: str = ""

  def __setstate__(self, state: dict[str, Any]) -> None:
    # Dataclass defaults are not applied when unpickling responses produced by
    # an older server.
    self.__dict__.update(state)
    if "online_mode" not in state:
      self.online_mode = False
    if "error" not in state:
      self.error = None
    if "model_family" not in state:
      self.model_family = None
    if "training_mode" not in state:
      self.training_mode = "online" if self.online_mode else None
    if "model_id" not in state:
      self.model_id = None
    if "base_model_id" not in state:
      self.base_model_id = ""


@dataclasses.dataclass
class CancelTrainingQuery:
  """Query to cancel training."""

  pass


@dataclasses.dataclass
class CancelTrainingResponse:
  """Result of a cancel training request.

  Attributes:
    success: Whether the cancelation was successful.
    error: Error message documenting reason for failure, otherwise None.
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class ResetTrainerResponse:
  """Result of a reset trainer request.

  Attributes:
    success: Whether the reset was successful.
    error: Error message documenting reason for failure, otherwise None.
  """

  success: bool
  error: str | None = None


@dataclasses.dataclass
class StartExportQuery:
  """Query to start async model export.

  Attributes:
    checkpoint_step: Export model from this checkpoint step. If None, uses the
      latest checkpoint. Must match an existing checkpoint step.
  """

  checkpoint_step: int | None = None  # None = latest checkpoint
  model_name: str | None = None  # None = the most recent/current model trained.
  # List of glob patterns for selecting entries from data warehouse. This is
  # required if you specify model_name.
  entry_filters: list[str] | None = None
  # Required data warehouse tags. Must match training to resolve the cached dataset.
  entry_tags: list[str] = dataclasses.field(default_factory=list)
  # Camera names. Must match training to resolve the cached dataset.
  cameras: list[str] | None = None
  # The following parameters should be specified if the model was trained with
  # a custom setting that differs from the defaults in StartSkillTrainingQuery,
  # to ensure the model is exported correctly.
  # If None, defaults to the same values as used in StartSkillTrainingQuery.
  model_save_dir: str | None = None
  prediction_horizon: int | None = None
  use_joint_torques: bool | None = None


@dataclasses.dataclass
class StartCurrentExportQuery:
  """Export a checkpoint from the current skill-training job.

  The current job is the active or most recently completed run retained by the
  service. A saved checkpoint can be exported while training continues.
  Concurrent export is best effort because checkpoint retention can remove the
  selected step before restoration finishes. Export status reports restoration
  failures.

  Attributes:
    checkpoint_step: Checkpoint to export, or None for the latest checkpoint.
  """

  checkpoint_step: int | None = None


@dataclasses.dataclass
class StartExportResponse:
  """Response when export is started."""

  error: str | None = None
  # Available checkpoints if the requested step was not found
  available_checkpoints: list[int] | None = None


@dataclasses.dataclass
class ExportStatusResponse:
  """Response containing export status."""

  is_exporting: bool
  is_finished: bool
  error: str | None = None
  model_id: str | None = None  # Set when export completes successfully
  checkpoint_step: int | None = None  # The checkpoint being exported


@dataclasses.dataclass
class ListCheckpointsResponse:
  """Response containing available checkpoint steps."""

  checkpoint_steps: list[int]  # Available checkpoint steps, sorted ascending
  error: str | None = None


@dataclasses.dataclass
class ListEntryFiltersQuery:
  """Query to list entry filter IDs from the data warehouse."""

  search: str = ""


@dataclasses.dataclass
class ListEntryFiltersResponse:
  """Response containing available entry filter IDs."""

  success: bool
  filters: list[str] = dataclasses.field(default_factory=list)
  error: str | None = None


#####################################
# Progress prediction training APIs #
#####################################


@dataclasses.dataclass
class StartProgressTrainingQuery:
  """Start progress prediction model training.

  Attributes:
    model_name: Name for the exported model in the model warehouse.
    entry_filters: Glob patterns for full episode entries from data warehouse
      (e.g., ["pick_up_can*", "place_object*"]). Processes entire episodes.
    human_entry_filters: Glob patterns for human demonstration entries
      (e.g., ["dagger_*"]). Extracts only the human segments from episodes.
    training_steps: Total number of training steps to run.
    force_rebuild: If True, rebuild the dataset even if a fresh cache exists.
    batch_size: Training batch size.
    task_type: "classification" for binary done/not-done, "regression" for
      continuous 0-1 progress.
    cameras: Camera names to use (e.g., ["wrist_camera"]).
    resume_from: Checkpoint ID to resume from (e.g., "progress_model/20260202-150000").
      If None, starts fresh training with a new checkpoint directory.
    checkpoint_interval_steps: Save checkpoint every N steps. Default 1000.
    max_checkpoints_to_keep: Max checkpoints to keep. Default 10.
  """

  model_name: str
  training_steps: int
  entry_filters: list[str] | None = None
  human_entry_filters: list[str] | None = None
  force_rebuild: bool = False
  batch_size: int = 32
  task_type: str = "classification"  # "classification" or "regression"
  cameras: list[str] | None = None
  resume_from: str | None = None
  checkpoint_interval_steps: int = 1000  # Save checkpoint every N steps
  max_checkpoints_to_keep: int = 10  # Keep 10 most recent checkpoints


@dataclasses.dataclass
class StartProgressTrainingResponse:
  """Response when progress prediction training is started.

  Attributes:
    error: Error message if training could not be started, None on success.
    dataset_was_rebuilt: True if the dataset was built/rebuilt for this request.
    dataset_is_stale: True if using stale cached data.
    cached_entry_count: Number of entries in the cached dataset.
    current_entry_count: Current number of matching entries in data warehouse.
  """

  error: str | None = None
  dataset_was_rebuilt: bool = False
  dataset_is_stale: bool = False
  cached_entry_count: int | None = None
  current_entry_count: int | None = None


@dataclasses.dataclass
class ProgressTrainingStatusResponse:
  """Response containing progress prediction training status."""

  is_finished: bool
  phase: str  # idle, preparing_dataset, training, finished, failed
  steps_completed: int
  max_steps: int
  loss: float
  fps: float  # Steps per second
  seconds_per_step: float
  accuracy: float | None = None  # Classification accuracy (if applicable)
  f1: float | None = None  # F1 score (if applicable)
  val_loss: float | None = None  # Validation loss
  val_accuracy: float | None = None  # Validation accuracy
  val_f1: float | None = None  # Validation F1 score
  checkpoint_id: str | None = None  # e.g., "progress_model/20260202-150000"
  error: str | None = None  # Error message if phase is "failed"
  export_entries_processed: int = 0  # Number of entries exported so far
  export_entries_total: int = 0  # Total entries to export
  # Training configuration - for UI auto-fill on reconnect
  model_name: str | None = None
  entry_filters: list[str] | None = None
  batch_size: int | None = None
  task_type: str | None = None


@dataclasses.dataclass
class CancelProgressTrainingQuery:
  """Query to cancel progress prediction training."""

  pass


@dataclasses.dataclass
class CancelProgressTrainingResponse:
  """Result of cancelling progress prediction training."""

  success: bool
  error: str | None = None


#########################
# Model Service queries #
#########################


@dataclasses.dataclass
class StartModelServiceQuery:
  """Query to start an inference service for a model.

  Attributes:
    model_id: The model warehouse model ID to serve.
    port: Optional port to use. If None, a port is auto-assigned.
  """

  model_id: str
  port: int | None = None


@dataclasses.dataclass
class StartModelServiceResponse:
  """Response from starting an inference service.

  Attributes:
    address: The service address (e.g., "tcp://localhost:4601").
  """

  address: str


@dataclasses.dataclass
class StopModelServiceQuery:
  """Query to stop an inference service.

  Attributes:
    model_id: The model ID of the service to stop.
  """

  model_id: str


@dataclasses.dataclass
class ModelServiceInfo:
  """Info about a running inference service.

  Attributes:
    model_id: The model warehouse model ID being served.
    address: The service address.
    healthy: Whether the service is responding to health checks.
  """

  model_id: str
  address: str
  healthy: bool


@dataclasses.dataclass
class ListModelServicesResponse:
  """Response listing all running inference services.

  Attributes:
    services: List of running service info.
  """

  services: list[ModelServiceInfo]


@dataclasses.dataclass
class WaitModelServicesQuery:
  """Query to wait for model services to become ready."""

  model_ids: list[str] | None = None  # None = all services
  timeout: float = 120.0
  poll_interval: float = 1.0


@dataclasses.dataclass
class WaitModelServicesResponse:
  """Response from waiting for model services."""

  success: bool  # True if all became ready, False on timeout
  ready_models: list[str]  # Models that became ready
  pending_models: list[str]  # Models still not ready (if timeout)


##################
# Models queries #
##################


class ModelState(enum.Enum):
  """A model's state on the robot's multi-model inference server.

  LOADING: queued or being loaded.
  LOADED: ready to run.
  FAILED: its last load failed; `ModelStatus.error` says why.

  A model that was never loaded, or was evicted, has no state.
  """

  LOADING = "loading"
  LOADED = "loaded"
  FAILED = "failed"


@dataclasses.dataclass
class ModelStatus:
  """One model on the robot's multi-model inference server.

  Attributes:
    state: The model's state.
    error: Why the model FAILED to load, or None.
    memory_bytes: The server's estimate of the memory the model needs while
      LOADED (its weights plus one inference's workspace), or None.
  """

  state: ModelState
  error: str | None = None
  memory_bytes: int | None = None


@dataclasses.dataclass
class ModelServerStatus:
  """A snapshot of the models on the robot's multi-model inference server.

  It can change as soon as it is returned. Inference on every model pauses
  while any model is LOADING.

  Attributes:
    models: Each model loading, loaded or failed, by model ID. A model that
      is missing is not loaded: it was never loaded, or was evicted.
    memory_budget_bytes: The memory the server may use for models, or None if
      it has no budget.
    memory_estimate_bytes: The server's estimate of the memory its loaded
      models need, or None if unknown. It counts weights and the largest
      inference workspace, not runtime overhead, so it does not measure GPU
      memory.
  """

  models: dict[str, ModelStatus]
  memory_budget_bytes: int | None
  memory_estimate_bytes: int | None


@dataclasses.dataclass
class LoadModelQuery:
  """Query to load a model onto the robot's multi-model inference server."""

  model_id: str


@dataclasses.dataclass
class LoadModelResponse:
  """Response from requesting a model load; error is empty on success."""

  error: str = ""


@dataclasses.dataclass
class GetModelServerStatusResponse:
  """Response with the models' status, or an error."""

  status: ModelServerStatus | None = None
  error: str = ""


# ---------------------------------------------------------------------------
# Column
# ---------------------------------------------------------------------------


@enum.unique
class ColumnDirection(enum.Enum):
  STOPPED = enum.auto()
  EXTENDING = enum.auto()
  RETRACTING = enum.auto()


@dataclasses.dataclass
class ColumnStateResponse:
  """Snapshot of the column's current state.

  connected is false when the serial link to the column is down. Every other
  field then holds its last known value, so a dead link is indistinguishable
  from a stationary column without checking it.

  calibrated means height_mm is trustworthy; limits_enabled means the
  firmware will refuse to drive past its travel limits.
  """

  height_mm: float
  speed_mm_s: float
  direction: ColumnDirection
  calibrated: bool
  limits_enabled: bool
  locked: bool
  lock_fault: str | None
  last_event: str
  connected: bool


@dataclasses.dataclass
class ColumnGoToQuery:
  """Request to move the column to a target height."""

  height_mm: float


@dataclasses.dataclass
class ColumnClearFaultQuery:
  """Request to clear column fault lockout."""

  force: bool = False


@dataclasses.dataclass
class ColumnCommandResponse:
  """Response for column commands that complete as they are issued."""

  ok: bool
  error: str | None = None


@dataclasses.dataclass
class ColumnMotionInitiatedResponse:
  """Result of asking the column to start moving.

  A populated error means the column refused and never moved -- an
  uncalibrated column, a fault lockout, a busy motor. The ticket is already
  terminal in that case, so waiting on it returns the same failure.
  """

  ticket_id: str
  error: str | None = None
