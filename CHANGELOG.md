# R2 coordinated release notes

Release notes for the coordinated client release — the r2_labs SDK wheel, the
VS Code extension (.vsix), and the robot backend, shipped together under one
`vX.Y.Z`. Entries are grouped by surface (SDK / Extension / Onboard / Backend).

This file is generated from changelog fragments by changie; do not edit it by
hand. Contributors record changes by adding a fragment on their PR (`changie new`
or the `/changelog` command).


## v0.48.0 - 2026-12-22
### SDK
#### Breaking
* Remove the `controller` parameter from `trajectory_motion` and the `JointPositionsController` enum: every behaviour now runs under the Ruckig controller, and SDKs older than this release can no longer call `trajectory_motion` against this backend.
* Remove arm selection, since each robot stack drives a single arm: `ArmSide`, `ArmSelection` and `ArmExecutor` are gone, behaviour methods no longer take `arm`, and `Robot` no longer takes `primary_arm` or offers `left_arm`/`right_arm`; the MCP server no longer reads `R2_PRIMARY_ARM`.
* Remove `ArmClient` and `robot.arm`: call behaviours on `robot.behaviour`, which takes the same arguments, and check for objects with `robot.query.can_see_object`, which waits up to 30 s by default rather than 15 s.
#### Added
* `robot.visual_trajectory_recording.record(name)` records the wrist camera and arm state around ordinary scripted motion and saves it as a visual trajectory, so a script can author one without TEACH mode.
* A visual trajectory or visual pose motion reports how its visual matching went (match outcome counts and the longest run it moved without a usable match): `future.result().info.visual_motion_report` on success and `BehaviourFailedError.visual_motion_report` on failure.
* A visual trajectory replay's `visual_motion_report` says how closely the arm followed the recorded path: the `max_dtw_path_cost` it was held to and the peak commanded and sensed path costs it reached.
* Hold the arm still until the operator presses a cuff button, turns or presses the cuff knob, or presses a foot pedal, with `robot.behaviour.hold_and_wait_for_input(inputs)`.
* Record an episode of the operator driving the arm with the SpaceNav until they press a chosen cuff button or pedal, with `robot.behaviour.record_data(entry_prefix, stop_inputs)`, optionally held as a pending episode until it is saved.
* Let `online_skill_behavior` take `success_conditions`, such as `rpc_api.WristNear`, that end the skill as a rewarded success, and report whether it succeeded in the ticket's result data.
* `visual_trajectory_library.load_entry` now reports which frame of the original recording a trimmed visual trajectory starts at, as `original_start_frame`.
### Extension
#### Added
* A Versions section in the sidebar shows the extension and robot versions, and flags a mismatch with a link to install the matching extension.
* A Payload card in the Robot Status sidebar to measure, set, and clear active TCP payload mass.
#### Fixed
* A Sequence step added from a trajectory or visual trajectory run with Gripper set to Hold now holds the gripper when the Sequence runs, instead of opening and closing it as recorded.
### Backend
#### Added
* Adding RPC calls to query and modify any pending staged episodes.
* IDE now has a new tab for Pending epispodes that have been recorded but not yet committed to the Data Warehouse. Here you can modify the episodes.
* A visual trajectory replay tracks the peak commanded and sensed path costs it reached, for its motion report.
* The cuff pad's screen shows the arm's state (OFF, READY, TEACH, TELEOP) in a colour per state, with HOLD and REC indicators for the hold button and trajectory recording, and OFFLINE when the robot stops reporting.
* Runtime TCP payload compensation and sensorless mass estimation via ArmModel, SDK (`get_payload`, `set_payload`, `estimate_payload`), and REST (`/robot/payload`, `/robot/payload/estimate`).
#### Changed
* Run learned behaviours, teleop, teach mode and data recording under the Ruckig joint-position controller like every other behaviour; saved episodes still carry a `joint_positions_controller` tag naming the controller.
* Replay notebook cells and sequence scripts call `robot.behaviour` instead of `robot.arm`, so a replayed `go_to_joints` step now runs instead of failing.
* Train the online skill by DDPG, and let the operator end it from the cuff pad: the knob for a success, button C for a failure.

## v0.47.0 - 2026-12-15
### Backend
#### Changed
* Labelling a tool on a visual trajectory with `add_tool` or `delete_tool` now explains a refusal: it names the rule that was broken, the offending frame range or object id, the valid range, the objects the trajectory has, and that frame indices count the full recorded trajectory rather than the trimmed view.
* A visual trajectory replay that cannot locate its object because too few matched points agree says how many agreed, of how many, and how many it needs.

## v0.46.0 - 2026-12-15
### SDK
#### Added
* `segment_recording()` takes an optional `name` of the trajectory loaded with `load_from_saved()`, and fails instead of segmenting if the buffer now holds a different trajectory or a new recording.
### Extension
#### Changed
* Visual trajectory recordings now stop automatically after 65 seconds instead of 5 minutes, keeping their memory use within what a robot can handle.
* Running a motion from the IDE places far less load on the robot server, and the IDE notices a motion has finished as soon as the robot reports it.
### Backend
#### Breaking
* Dagger lifecycle management has been removed, so clients that try to use the old Dagger functionality will fail.
#### Added
* Record the camera calibration (intrinsics and wrist-to-camera extrinsic) used to capture each visual trajectory and visual pose
#### Changed
* Keep recording through a lost SpaceMouse reading instead of discarding the episode; starting an episode still needs a working SpaceMouse.
* Replay visual trajectories and poses using the wrist-camera calibration they were recorded with, so a recording taught on one arm replays correctly on another.
* Replay visual trajectories and poses using the camera intrinsics they were recorded with, so a recording replays correctly through a camera of a different resolution.
#### Fixed
* Annotating visual trajectories uses less memory on the robot, and segmenting no longer runs on the wrong trajectory when a different one was opened elsewhere.

## v0.45.1 - 2026-12-10
### Backend
#### Fixed
* The VT match tab of the capture-time Rerun recording clears the last match, and the matched object's points in the base frame, once a visual trajectory has no object left to match, instead of keeping them until the trajectory ends.
* Visual trajectories now more reliably turn a held tool to match how it was held in the recording.

## v0.45.0 - 2026-12-07
### Extension
#### Breaking
* Require VS Code 1.123 or later.
#### Added
* Press Enter in a dialog to click its highlighted button, such as Save, Next, Duplicate or Execute. Delete and other destructive confirmations still need a click.
### Backend
#### Added
* Initial experimental online skill learning.

## v0.44.0 - 2026-12-02
### SDK
#### Breaking
* Record the robot's sensed arm and gripper positions alongside the commanded positions when recording trajectories, and expose them as TrajectoryLibraryEntry.sensed_trajectory_data (None for trajectories recorded earlier). TrajectoryLibraryEntry now requires a sensed_trajectory_data argument.
#### Changed
* A visual trajectory replay's path limit (max_dtw_path_cost) now defaults to a per-robot setting in the robot's config. Pass a value to override it, or float("inf") for no limit.
### Extension
#### Fixed
* Put the arm in Teach mode while capturing a new object, and return it to Ready after capture.
### Backend
#### Fixed
* Fix wait_for_object timing out by using the calibrated wrist camera pose

## v0.43.0 - 2026-11-30
### Backend
#### Added
* Stop visual trajectory replay when the arm's sensed path strays from the recorded sensed path, and name which path strayed in the failure message.
#### Changed
* Record sensed joint positions in visual trajectories' joint_positions; commanded positions are kept in commanded_joint_positions, which replay follows.

## v0.42.0 - 2026-11-26
### SDK
#### Added
* robot.arm.trajectory_motion(..., max_applied_force=15.0) stops a joint or cartesian trajectory, or the move to its start, when the arm pushes harder than the limit, exactly as visual_trajectory_motion does. Off by default.
#### Changed
* examples/scripts/applied_force_limits.py suggests a max_applied_force a margin above what nearly all the good runs applied (1.2 times their 98th percentile) and says how many good runs and failures it stops. It used to suggest the highest force any good run applied, which one unusual run could set far too high.

## v0.41.0 - 2026-11-25
### SDK
#### Added
* robot.arm.visual_trajectory_motion(..., max_applied_force=52.0) sets a per-call sustained tool-centre-point force limit in newtons, off by default, and stops with AppliedForceLimitError when exceeded. Visual trajectory results report peak_applied_force when gravity efforts are available, so you can choose a limit from good runs.
* A behaviour ticket carries entry_id, the data warehouse entry its run is recorded under, on robots that record deployment data.
* robot.query.get_recorded_applied_force(entry_id) returns the force a recorded visual trajectory run applied at each step, in newtons, as max_applied_force is compared with it. The robot works it out from the joint torques the run recorded, so it answers for runs made before this release.

## v0.40.1 - 2026-11-24
### Backend
#### Fixed
* Fix steady-paced visual trajectories running slowly when the visual correction is large.

## v0.40.0 - 2026-11-23
### SDK
#### Changed
* The execute_trajectory MCP tool takes go_to_timeout_seconds instead of go_to_duration.
* The execute_visual_pose_motion MCP tool takes speed and go_to_timeout_seconds instead of period_seconds.
#### Deprecated
* Deprecate go_to_duration on trajectory motions; use speed to control how fast a go-to moves and go_to_timeout_seconds for how long it may take. An existing go_to_duration is still accepted and used as the timeout, raised to the 10 s default if it is shorter.
* Deprecate period_seconds on visual pose motions and go_to_duration on visual trajectory motions; use speed and go_to_timeout_seconds. An existing value is still accepted and used as the timeout, raised to the 10 s default if it is shorter.
#### Fixed
* Let robot.behaviour.visual_trajectory_motion set max_dtw_path_cost, the path limit of a full visual trajectory replay, which was stuck at the 3 cm default.
### Extension
#### Changed
* Upgrade trajectory previews to a 3D player with play/pause and scrubbing.
* Trajectory and visual trajectory replays, including sequence steps, go to the start first by default. Choose From current pose under Advanced, or in a step's motion menu, to skip it.
* Go to start, Go to end and visual pose runs take a Pace and a Timeout instead of a duration, in the trajectory, visual trajectory and visual pose dialogs.
* Each Library tab keeps its own search text when you switch between tabs.
### Backend
#### Breaking
* Full trajectory and visual trajectory replays now move to the recording's start first, holding the gripper, and fail if the robot can't get there within the go-to timeout. Pass `go_to_start_first=False` to replay from where the arm is. Relative trajectories, and visual trajectories whose object isn't in view in their first frame, replay from where the arm is as before.
#### Added
* The capture viewer (`just robot capture-viewer`) has a "motor temperature" tab that plots each AgileX arm joint's motor and driver temperature in °C, about once a second.
* The capture-time Rerun recording's VT match tab shows the live wrist camera image beside the match, at 5 Hz, also while no visual trajectory runs.
* Plot how far a visual trajectory has strayed from its recorded path, against the abort limit, in the VT diagnostics view, and include both values when the motion is stopped for straying too far.
#### Changed
* Go to start and Go to end now always head straight for their target and finish as soon as the robot gets there. The time you set is now a timeout and no longer changes how fast the robot moves: the move fails if the robot can't reach its target within it.
* Visual pose moves, and Go to start and Go to end for visual trajectories, now glide to their target at a set pace and finish as soon as the robot gets there. The time you set is now a timeout: the move fails if the robot can't reach its target within it, and gives up after 2 s if it can't find the object.
* Use the Ruckig controller for SpaceNav teleop on Nero arms, giving smoother, jerk-limited motion.
#### Fixed
* The behaviour visualiser's Rerun server stays on port 9876 across RPC restarts. The port search no longer skips a port a previous server left in TIME_WAIT, which Rerun can bind.
* A visual trajectory no longer loosens its grip on a held object while it locates the target before moving, or when it stops on a failure.
* Stop visual trajectory replays failing on path deviation after passing through frames where the object is out of view, and wait for consistent sightings of the object before replay sets off.

## v0.39.0 - 2026-11-19
### SDK
#### Added
* Stop a visual trajectory replay when it strays too far from the recorded path, with the limit set by the new max_dtw_path_cost parameter (default 0.03).
### Backend
#### Fixed
* Visual pose and visual trajectory stay on the same object while moving when there are similar objects in view.
* Fix steady-paced replay steering toward raw recorded joint positions instead of the corrected path.

## v0.38.1 - 2026-11-18
### Backend
#### Fixed
* Visual pose and visual trajectory matching crops to the target's mask unless the target fills more than 90% of the image. Previously it stopped cropping above 30%, so large targets such as panels were matched against the whole image and got less specific matches.

## v0.38.0 - 2026-11-18
### SDK
#### Changed
* Visual pose and visual trajectory now crop to the target object before matching by default, so matching is more reliable when the object is turned or small in the camera view. Pass rgb_mask_type to choose another mode.
### Extension
#### Changed
* Go to start is disabled for relative trajectories, since they start wherever the arm is.
* The embedded Rerun viewer and the backend use Rerun 0.43.2.
### Backend
#### Changed
* Visual trajectories that start with the object in view now wait for several visual matches in a row before moving, and fail if they don't get them.
#### Fixed
* Fix replays stopping short or failing when the arm falls behind or pauses briefly.
* A visual trajectory's go to start and go to end match with the rgb_mask_type the request asks for, as its replay does. They ignored it and always blurred the target's background, so a VT could align and replay with different matching. A request left at NONE, which the IDE and an unset query send, still blurs.
* Hold the arm in place in READY when it reconnects instead of driving back to its pre-disconnect target, and ignore mode changes other than STOP while the arm is disconnected.
* Visual pose and visual trajectory no longer accept matches that imply an unreachable camera pose.
* Visual trajectories no longer swerve when a camera match is wrong after correct ones.
* Visual pose and visual trajectory no longer accept an ambiguous match that implies an unreachable camera pose.
* A visual trajectory that starts or fails while a joint rests on its limit no longer crashes the robot's control loop and disables the arm. Its hold-still command is now kept within the joint limits like every other command.

## v0.37.2 - 2026-11-16
### Backend
#### Fixed
* Report a trajectory replay that stops short of its end pose as a failure, with advice on what to change.

## v0.37.1 - 2026-11-13
### Extension
#### Fixed
* The latest eval trial can be relabelled or redone before the next one launches, so a wrong label or a spoiled trial no longer waits for the session to end.

## v0.37.0 - 2026-11-13
### SDK
#### Added
* `robot.calibration.get_preview()` shows how a staged calibration changes the wrist camera's view: a frame from the calibration as captured, and redrawn where the robot would think its contents are with the new pose. A staged calibration's summary also gives its change along and about the camera's own axes.
### Extension
#### Added
* A Calibrate tab calibrates the wrist camera. It shows the camera's two views to set up the scene in, runs the calibration with progress and Stop, then shows how far the result moves the camera. The result is only used once applied and the robot's software restarts.
* The Calibrate tab shows how much of the wrist camera's view a calibration could use: what is within its depth range, a heatmap of how distinctive each part looks, and what moved.
* The Calibrate tab's review shows what a calibration changes in pictures: a camera frame with a divider to drag between the current calibration and the new one, and side and top views of how the camera moved on the wrist.
* The Column section in the Robot Status sidebar can move the column to a height. It shows a move's target while the column travels, and offers Stop for any moving column, whoever started the move.
#### Changed
* Number fields take their colours from the theme and no longer show the browser's spin buttons. Run Policy's advanced numbers are checked as typed and block Start while invalid.
### Backend
#### Changed
* Visual poses wait for a steady view of the object before moving, and only succeed once the arm has reached the target. The duration now counts from when the arm starts moving. This also applies to a visual trajectory's move to its start or end.

## v0.36.0 - 2026-11-13
### Backend
#### Added
* The capture-time Rerun recording draws the TCP's actual path in blue while a trajectory plays, and removes it with the planned path when the motion ends. A plot below the base frame view shows the TCP tracking error, the actual minus the commanded TCP position, in millimetres, as its norm and x, y and z components.
* The VT match tab of the capture-time Rerun recording gives each matched object, and a held tool, its own colour. Its reference mask is filled in on the reference frame, its outline moved by the match is filled in on the live frame, and bowed lines join a few of its RANSAC inliers, spread over the object. A graph under the match plots each match's inlier fraction, from 0 for a failed match to 1.
#### Fixed
* A visual trajectory that TrajOpt cannot plan now fails with TrajOpt's error, instead of replaying the recording without visual correction.
* Visual poses keep the gripper's orientation when the target is slightly out of reach, instead of tilting the wrist and failing the move.

## v0.35.0 - 2026-11-12
### SDK
#### Added
* Calibrate the wrist camera from the SDK or REST API. `robot.behaviour.camera_calibration()` moves the arm through sample poses and fits where the camera sits on the wrist; the result is held until `robot.calibration.apply()` saves it, taking effect when the robot software restarts, or `robot.calibration.discard()` drops it. The depth range and number of samples can be set for each run.
* `robot.calibration.get_scene()` measures how much of the wrist camera's current view a calibration could use: the fraction within its depth range and how far it spreads in depth, how distinctive each part looks, and what moved since the last call, each also as a grid for drawing over the image. `robot.calibration.get_state()` now gives the arm pose of each view the calibration samples around.
### Extension
#### Fixed
* Updated the embedded Rerun viewer alongside the backend to fix a startup deadlock that could leave the robot unresponsive.
### Backend
#### Changed
* Visual poses plan their motion ahead, so the arm moves more smoothly.
#### Fixed
* Visual poses hold position instead of making erratic movements when the object can't be reliably matched.
* Fixed some VT jerkiness issues. Observations now integrate over a longer period of time, and seconds per radian limits are better respected.

## v0.34.3 - 2026-11-10
### Backend
#### Fixed
* Fix jerky arm motion when replaying a visual trajectory at its taught pace.

## v0.34.2 - 2026-11-09
### Backend
#### Security
* Release images no longer trust the emSign ECC Root CA - G3 and Comodo AAA Certificate Services roots, which were distrusted after the eMudhra intermediate CA compromise.
* The data warehouse no longer trusts the emSign ECC Root CA - G3 and Comodo AAA Certificate Services roots, which were distrusted after the eMudhra intermediate CA compromise.

## v0.34.1 - 2026-11-09
### Extension
#### Fixed
* Number fields can be cleared and retyped, and an invalid entry is now shown as an error that blocks running or starting until it is fixed, instead of being silently replaced.

## v0.34.0 - 2026-11-05
### Extension
#### Removed
* Stop automatically replaying zeroing_smoke_test after successful arm zeroing.
### Backend
#### Breaking
* Training replaces `history_length` with `observation_steps`, the steps at which the model observes each observation, e.g. `{"wrist_camera_rgb_img": (-10, -5, 0)}`. Observations it does not list observe `default_observation_steps`, so `history_length=2` becomes `default_observation_steps=(-1, 0)`. Exported models record the steps, which robots observe at inference. Online training accepts only the same dense history for every observation.
#### Added
* Train `model.prediction_mode=direct_regression` models by the mean squared error of their predicted actions, an opt-in alternative to flow matching.

## v0.33.0 - 2026-11-04
### SDK
#### Added
* Choose the target image masking mode (rgb_mask_type) and turn point-cloud pose refinement on or off (do_pcl) per VisualTrajectoryMotionQuery.
#### Changed
* Visual trajectory motions no longer run point-cloud pose refinement unless do_pcl=True is set on the query.

## v0.32.1 - 2026-11-03
### Backend
#### Fixed
* Restore held-tool correction in visual trajectory replay, easing the grasp correction in smoothly instead of snapping to the first tool match.

## v0.32.0 - 2026-11-03
### SDK
#### Added
* Add a go_to_duration parameter to visual trajectory go-to moves.
### Extension
#### Added
* Add a go-to duration control for visual trajectory start and end moves.
### Backend
#### Breaking
* Internal change to the transformer encoder of flow-matching models to support different observation steps per camera; breaks support for re-exporting old checkpoints of models with `history_length > 1`.
#### Changed
* Learned behaviours take their observation history from the model, observing each observation at the steps the model records, or the dense history its input spec implies. `obs_history_len` is ignored, so a value that disagrees with the model no longer raises. Update LeRobot policy servers before robots, which reject a server that does not declare the observations it consumes.

## v0.31.0 - 2026-10-30
### Extension
#### Changed
* Rectify evals and rectify_ collection assert mount_build_plate at 0 mm instead of 20 mm. The retired insert_build_plate task no longer has a column height, so rectify_insert_bp prefixes only need a readable column and evals on it are rejected.
### Backend
#### Added
* Camera-synced joint velocities, joint torques and gripper position (`<arm>_cam_synced_joint_vel`, `<arm>_cam_synced_joint_torques`, `<arm>_cam_synced_gripper_pos`) are interpolated at the wrist frame's capture time alongside the camera-synced joint positions and share their `_joint_pos_valid` flag.
* Add a CROP_TO_MASK_TARGET_ONLY visual pose matching mode that crops only the reference image to its mask and matches it against the full, uncropped camera frame.

## v0.30.1 - 2026-10-28
### Backend
#### Fixed
* Tune and optimise robot configuration defaults.

## v0.30.0 - 2026-10-27
### Extension
#### Added
* A Column section in the Robot Status sidebar shows the column height, or that the column is uncalibrated or locked out, and can calibrate it or clear its fault, on platforms with a connected column.
#### Fixed
* Configure the 20 mm column height for the mount_build_plate task.
* Starting a rectify_ collection episode needs a readable column and, when the prefix names a task, the column at that task's height, as evals already require.
* Column height tags keep one decimal place (column_height_mm:20.4) instead of rounding to the nearest millimetre.
* Rename the finish insert eval task to finish_insert_build_plate, matching the other build plate tasks.
### Backend
#### Added
* Set `rerun_capture_port` to serve a live 3D Rerun view of the robot on a `capture_time` timeline, where every sample sits at the time it was captured. It shows the arm, the wrist-camera point cloud, and the wrist image on the camera's frustum, in the Z-up base frame. View it with `just robot capture-viewer <robot>` (port 9890).
* The capture-time Rerun recording shows the commanded arm as a translucent copy of the arm model, next to the actual arm.
* The capture-time Rerun recording draws the wrist path of the trajectory being played. Visual trajectories show their remaining, visually corrected path each step; joint trajectory motions show their whole path when they start. The path is removed when the motion ends.
* The capture-time Rerun recording shows what a visual trajectory matched. The matched points are drawn in their camera colours, tinted teal, at the matched frame's capture time. A VT match tab shows the live wrist frame beside its reference frame, joined by a sample of the matched pixels. Both clear when the trajectory ends.
* The capture-time Rerun recording draws the wrist path of a learned policy's next second of predicted actions, updated every step and removed when the behaviour ends.
* `just robot vt-preview <robot> <visual trajectory>` opens a 3D Rerun preview of a recorded visual trajectory: its TCP path, and on a `vt_frame` timeline the arm and the wrist camera's point cloud and image at each frame, with the object masks tinted the VT preview silhouette green.
#### Changed
* In the capture-time Rerun recording, planned paths are drawn through the TCP rather than the wrist, in magenta so they stand out against a yellow gripper, and the commanded arm is fainter, at 25% opacity.
* The zeroing effort warning fires at 25 Nm above gravity, and the arm service logs each joint's peak effort above gravity whenever it sets a new peak, plus the final peaks of a calibration when it is discarded.
* Sync recorded visual-trajectory commands (arm, gripper, wrench) to the wrist-camera capture time so each sample matches its frame.
#### Fixed
* Behaviour option changes now appear on the episode_step timeline in the behaviour visualizer, in the recording of the episode they belong to.
* Rerun viewers can connect to the behaviour visualiser's server at any time. Previously the server stopped accepting new viewers as soon as the first episode's recording was created, so only connections made before then received data.

## v0.29.0 - 2026-10-23
### SDK
#### Breaking
* Replace ExecuteLearnedBehaviorQuery.prefer_service with in_process_inference; a model_id without it is now rejected instead of loading the model in-process.
* DaggerFinishEpisodeQuery requires entry_prefix for DISCARD as well as SAVE; a discarded episode is kept as discarded_<prefix> instead of being deleted.
#### Added
* Add robot.models to load models onto the robot's multi-model inference server and wait until they are loaded.
* Run a learned behaviour by model ID on the robot's multi-model inference server; it loads the model when the behaviour starts, unless it was preloaded with robot.models.
* robot.models.get_status reports the models loading, loaded or failed on the robot's multi-model inference server, with their memory use.
* Optional `controller` parameter on `trajectory_motion`, for advanced clients.
### Extension
#### Changed
* DAgger discard needs an entry prefix, like save does, and the toast shows the discarded_ name the episode was kept under.
### Backend
#### Added
* Robot observations include `<camera>_capture_time_us` for each camera frame and `<arm>_joint_capture_time_us` for the joint reading, as int64 microseconds on the hardware host's clock. Within a step, a camera's image, depth, intrinsics and capture time all come from the same frame.
* The REST server runs a learned behaviour by model_id on the robot's multi-model inference server, preloads a model onto it (POST /models/preload), and reports its models (GET /models).
#### Changed
* Camera-synced joint positions are interpolated at the wrist frame's capture time. When no joint samples cover that time, they fall back to the latest joint positions, the new `<arm>_cam_synced_joint_pos_valid` observation is False and an error is logged, and visual pose and visual trajectory skip matching that frame. The camera-synced observations are only present when the wrist camera is enabled.
#### Fixed
* Slow trajectory replay is smoother — the low-speed stutter is fixed.
* Discarded DAgger episodes are kept under a discarded_ prefix again, so training can use them as failures. Since v0.19.0 they were deleted.

## v0.28.3 - 2026-10-22
### Backend
#### Removed
* Remove the always-empty "PCL Alignment" and "Depth" views from the visual trajectory Rerun panel; the match view now fills the left column.
#### Fixed
* Fix steady-paced visual trajectory replay stalling at a pause during a grasp.

## v0.28.2 - 2026-10-20
### SDK
#### Fixed
* Pass the selected training server when attaching episode forwarding in online learning examples.
### Backend
#### Fixed
* Allow episode forwarding to select a training server over RPC while preserving the configured default and queued episode destinations.
* Retry online learning episodes when training becomes available again.

## v0.28.1 - 2026-10-20
### Backend
#### Fixed
* Fix path resolution for online learning and trajectory visualization.

## v0.28.0 - 2026-10-20
### Backend
#### Added
* Add a system config option to replay visual trajectories without pulling the wrist roll toward the recorded joints.
#### Fixed
* Cancelling a queued behaviour now stops it from starting.
* Make online episode conversion and forwarding asynchronous.

## v0.27.2 - 2026-10-19
### Backend
#### Fixed
* Improve logging for the arm zeroing routine.

## v0.27.1 - 2026-10-16
### Extension
#### Fixed
* Fix premature timeouts and misleading CORS errors when opening large visual trajectories, reduce loading time and memory use, and offer a Retry button instead of automatic retries.
### Backend
#### Fixed
* Restore joint trajectory visualization after the switch to embodiment-based robot models.

## v0.27.0 - 2026-10-16
### SDK
#### Breaking
* Add a required num_arm_joints field to VisualTrajectoryLibraryEntry and VisualTrajectoryMetadataEntry; joint arrays are now [N, num_arm_joints + gripper] rather than a fixed [N, 7].
#### Added
* Add robot.zeroing.get_status(), which reports whether each arm is zeroed, when, and the most effort each joint has taken above gravity since.
#### Fixed
* Stop eval trial outcomes from failing to record due to timeout.
### Extension
#### Added
* Cancel and fail a running eval trial with the left pedal (A) or the takeover button, then enter teleop or hold in Ready if teleop is unavailable. Prepare the next trial only when the operator is ready.
* An Arm Zero section in the Robot Status sidebar shows whether the arm is zeroed, when, and the most torque each joint has taken since, on cells that declare a joint zero reference. Zero, re-zero or drive to the zero markers from there; the run blocks the panel like any motion and ends with a notification that reports each joint's shift since the previous zero.
#### Changed
* Dock the running-behaviour banner at the bottom so it no longer shifts the page, and mark which tab the active run is on.
#### Fixed
* Keep the trajectory detail dialog from resizing while a trajectory loads.
* Match the Rectify finish-insert column height to the warehouse task name finish_insert_buildplate, so Finish Insert Buildplate evals pass the 23 mm column check.
### Backend
#### Added
* Visual trajectory replays export per-step Prometheus histograms of how far the corrected target, TrajOpt plan, IK solution, and command move each step, and write a per-step `.rrd` recording when `R2_RERUN_FILE_SINK_ENABLED=1`.
* Tag trained models with the embodiment version(s) of their training data, so you can tell which embodiment revisions a model is compatible with.
* Add a robot RPC endpoint that returns the joint torque coefficients (k, b, c per joint) for the upright or leader upright arm.
* Support visual pose motions, visual trajectory replay and SpaceMouse teleoperation on the Nero arm.
* Flag an arm that has not been zeroed as the arm.zeroing health component on cells that declare a joint zero reference, and with zeroing_required block recording, evals and policies until it is.
* Warn in hardware health when a joint has been pushed past zeroing_effort_warning_threshold since it was zeroed.
* Tag episodes with joint_zeroing and joint_zero_reference, so a dataset can be filtered by the joint frame it was recorded in.
* POST /behaviours/go-to-joints moves the arm to a joint configuration, mirroring robot.behaviour.initiate_go_to_joints.
* event.zeroing pushes the joint zeroing status, in the shape of GET /robot/zeroing, whenever an arm's status changes.
#### Changed
* Read the spacenav pucks through a standalone spacenav service on the hardware host instead of inside the backend, so split deployments plug the pucks into the robot box and a puck plugged in after startup is picked up without a restart.
* Record the arm's joint count with each visual trajectory, and refuse to replay a trajectory on an arm with a different joint count.
* Report the arm control loop in hardware health as "arm" instead of "piper".
* Load zarr training data faster by keeping each episode's opened arrays for the life of the reader; set `cache_zarr_arrays=False` to reopen them per sample.
#### Fixed
* Stop teleop, camera updates and the control loop from stalling for up to half a second on every behaviour switch.
* Report Piper joint efforts in the legacy piper_control convention on robots running policies trained on it, and correct gravity compensation for legacy-calibrated arms during position control.
* Show the configured arm's model in the Rerun viewer instead of always showing Piper.

## v0.26.1 - 2026-10-07
### Extension
#### Fixed
* Include the connected robot hostname on eval sessions and collection episodes, replacing stale host tags when switching robots.

## v0.26.0 - 2026-10-07
### SDK
#### Added
* Move the column to a requested height with a simple script that calibrates when needed and prints the final measured height.
### Extension
#### Added
* Require Rectify printer tags and check eval task column heights in the extension. Stamp the measured column height on evals and collection episodes.
#### Fixed
* Preserve colons, capitals, spaces, and punctuation in eval tags, with the same 512-character limit as recorded data tags.

## v0.25.1 - 2026-10-05
### Extension
#### Fixed
* Eval and Collect Data use the same tag input, save pending tag text when leaving the field, and keep their tags separate; eval tags also appear on the recorded episodes.
* Eval now uses the same trajectory dropdown as Collect Data in the VS Code extension.
### Backend
#### Fixed
* Eval recordings include session tags without changing Collect Data tags.

## v0.25.0 - 2026-10-02
### SDK
#### Breaking
* Require num_arm_joints when constructing a TrajectoryLibraryEntry; it records the arm joint count so joint trajectory rows split correctly into arm and gripper.
#### Added
* visual_trajectory_motion accepts a speed multiplier for a FULL replay — it scales the taught pace, and under steady pacing raises the cruise (top) speed limit. 1.0 replays as recorded.
* Add `robot.behaviour.joint_zeroing()`, which calibrates the arm's joints against their hard stops and returns the calibration offsets.
#### Removed
* Remove `robot.behaviour.calibrate_j0()`; use `robot.behaviour.joint_zeroing()`.
#### Fixed
* Steady-paced trajectory replay now honours a speed above 1.0, previously capped at the base traverse rate.
* With edge padding, the trajectory reader pads explicit index selections as it pads slices, so positions outside the trajectory read its first or last frame whichever form a slicer returns.
### Extension
#### Added
* The plain and visual trajectory execute dialogs are reorganised around a Motion selector (go to start / full replay / go to end) that shows only the field that motion uses, so speed and go-to duration can no longer be set and silently ignored. An Advanced section adds the replay speed, Pacing (the recorded pace or a steady cruise), Path accuracy chosen from visual icons (how far the arm may cut corners from the recording), and a Gripper control (replay the recorded gripper or hold the current grip). Steady pacing replays a recording at the robot's own steady rate rather than the taught pace.
* A persistent banner now appears while a run is in progress, with a Stop that works from any tab, so a running trajectory, pose, or whole sequence keeps going — and stays stoppable from the banner — when you switch tabs or close the dialog that started it. It briefly confirms a clean finish, and holds a failed run's reason until you dismiss it — in the banner, and inline in the execute dialog you launched from.
#### Fixed
* The visual pose dialog now shows an error message when its details fail to load, instead of appearing empty.
### Backend
#### Changed
* Improve visual matching.
* Record and replay joint trajectories on arms with any number of joints, and reject replaying a joint trajectory recorded on an arm with a different joint count.

## v0.24.0 - 2026-09-24
### SDK
#### Added
* trajectory_motion accepts steady_pacing, which replays a recorded joint or wrist-cartesian trajectory at the robot's steady traverse rate instead of the taught pace, following the taught path as closely as the recording captured it. Stretches where the gripper is opening or closing, or where a force is being applied, keep their taught timing. allowance_factor trades some path fidelity for a smoother pace, and speed scales the traverse rate.
* DAgger state reports whether its configuration has been explicitly set, so clients can distinguish saved settings from startup defaults.
### Extension
#### Added
* Preview the segmentation live as you place points when creating a visual pose or object.
#### Changed
* DAgger and Run Policy now default to 14 buffered actions instead of 20, matching eval. All three share the same client policy defaults and preserve explicit overrides.
#### Fixed
* A running sequence no longer stops when you switch to another tab in the panel; it keeps running to completion regardless of which tab is open.
* Starting a robot motion — a trajectory, pose, or whole sequence — is blocked while another is already running, so a second motion can no longer be sent to the robot from a different tab.
* Collect Data preserves form drafts and camera preferences per robot when switching tabs, including unfinished tag text, and validates restored starting trajectories before preparing.
### Backend
#### Added
* Optionally save deployment data for RPC arm behaviours as warehouse episodes, with request and response tags and episode links in the RPC logs.
#### Changed
* Stage deployment data incrementally and convert episodes in the warehouse worker to reduce RPC memory use and pauses between behaviours.
#### Fixed
* Fix jerky DAgger rollouts by preserving the learned policy's EMA requirement through the SpaceNav takeover wrapper. Concurrent behaviours reject missing or conflicting controller requirements before execution.

## v0.23.0 - 2026-09-23
### SDK
#### Added
* Let a spacenav puck take over a running learned behaviour, with allow_spacenav_takeover.
### Backend
#### Added
* Run teleop from two spacenav pucks at once, one desk-mounted and one wrist-mounted.
#### Fixed
* Keep a robot running when one of its spacenav pucks is absent or unplugged.
* Start a robot teach-only when the spacenav pucks named in its config are all absent, instead of leaving the backend in a restart loop.

## v0.22.0 - 2026-09-23
### SDK
#### Added
* Add align_raise_on_timeout to CollectDataPrepareQuery to control whether a leader/follower alignment timeout aborts the prepare or is logged as a warning.
### Extension
#### Added
* Start and stop object recording with cuff button D, matching the other capture flows.
### Backend
#### Changed
* Gate the joint-angle augmentation under the same probability as image augmentations during online learning.

## v0.21.0 - 2026-09-22
### SDK
#### Breaking
* Trajectory replay speed is now set with a single `speed` multiplier (1.0 replays as recorded, 2.0 twice as fast), and go-to moves take a `go_to_duration`. The `period_seconds` and `playback_speed` arguments to `trajectory_motion` are removed.
#### Added
* visual_trajectory_motion accepts steady_pacing, which replays the trajectory at the robot's steady traverse rate instead of the taught pace, following the taught path as closely as the recording captured it. Stretches where the gripper is opening or closing, or where a force is being applied, keep their taught timing.
* Library rename now accepts allow_overwrite to replace an existing entry, matching save. Renaming onto a name that already exists still fails without it, as before.
* Sequence-script export can now run its steps across multiple robots.
* Hold the arm still at its current pose (and grip) for a set duration with `robot.arm.hold_still(timeout_seconds=...)`, also available over REST at `POST /behaviours/hold-still`.
* Run an online-learning session from the shell with `r2_labs/examples/scripts/online_learning.py`: it starts the session, attaches episode forwarding, and follows training. The session belongs to the server, so Ctrl-C leaves it running; `--mode attach` rejoins it and `--mode stop` ends it cleanly.
#### Changed
* Default `action_offset` to 0 in the DAgger, eval, and learned-behaviour request types; previously 2.
#### Deprecated
* DATA_COLLECTION_TELEOP is deprecated — use TELEOP instead. That mode assumed you had already aligned the leader arm to the follower yourself; TELEOP does the alignment for you, or pass align_leader=False to keep doing it yourself.
#### Fixed
* RPC clients accept empty byte responses and restore unlimited default timeouts after per-call overrides.
### Extension
#### Added
* The visual trajectory execute dialog has a Steady Pacing option under Execution settings, which runs the trajectory at the robot's steady traverse rate instead of the pace it was taught at.
* Power the robot off from the Robot Status sidebar, with a confirmation.
* Build and run behaviour sequences in the extension: assemble an ordered list of steps from your saved recordings and waits, reorder them, and run the whole sequence or a single step on the robot.
  - Re-record a step's recording in place instead of deleting and re-adding it — record a new take (or, for a visual trajectory, re-annotate its masks alone), verify it on the robot, then accept to replace the recording or discard to keep the old one. Offered only for a step on the connected robot.
  - Visual pose steps show a live match view — the saved reference beside the live camera, with the matched silhouette overlaid — during a full run and a single-step run.
  - Run sequences across multiple robots — add recordings from another robot, see which robot each step runs on with a coloured chip and legend, and run each step live on its own robot, with its live view shown even for a step on another robot.
  - Your in-progress sequence is kept as you build it, so it is still there when you reopen the panel or switch robots.
  - Add a Hold step from the new Utility tab to keep the arm still — holding its pose and grip — for a set time, and tune a hold's or a wait's seconds inline on its step row.
* The Robot Status mode pendant shows a "stopping…" hint and disables its mode buttons while the arms are parking and de-energising after a STOP, so a mode change cannot be issued and lost during the stop. The buttons re-enable once the stop completes.
#### Changed
* Default the Action Offset field to 0 in the DAgger and Run Policy forms; previously 2.
* The trajectory dialog now sets full-replay playback with a Speed multiplier that shows the resulting replay time, replacing the execution-duration field.
#### Removed
* Remove AprilTag as a visual pose reference option for now.
#### Fixed
* Add space below the Sequence Builder's export-warnings banner so it no longer touches the steps beneath it.
### Backend
#### Breaking
* Replace ROS-based arm and gello communication with ZMQ; SDK config replaces teleop_hostname / left_teleop_hostname / right_teleop_hostname with arm_service_address and leader_arm_service_address
* The trajectory-motion request replaces `period_seconds` and `playback_speed` with a `speed` multiplier for full replays and a `go_to_duration` for go-to moves. Requests still sending the old fields are now rejected.
#### Added
* Skill training can keep the policy near its initial weights (the `init_from_model_id` model when fine-tuning or learning online): set `optimizer.l2_toward_init` in `config_overrides` to replace weight decay toward zero with decay toward the initial parameters, and watch the reported `init_drift` metric.
#### Changed
* The TrajOpt service selects its optimizer at launch via `cfg.backend` (`TRAJOPT_BACKEND` in compose). `gpu` (default) keeps the JAX sampling optimizer; `cpu` runs a NumPy/SciPy/MuJoCo Gauss-Newton solver with per-waypoint posture regularization.
* Default `action_offset` to 0 for REST requests and the `learned_behavior` CLI that omit it; previously 2.
* Motion behaviours and trajectory recording now derive the arm joint count from the embodiment instead of assuming 6-DOF, so arms with other joint counts are handled.
#### Removed
* Remove bimanual (dual-arm) support from embodiments, SDK server configuration, and teleop sources
#### Fixed
* Fix unconditional cloud training failures caused by mismatched dataset caches between preparation and training.
* Fix action-target alignment for LeRobot policy training with more than one observation frame of history (H > 1). Single-frame history (H = 1) was already aligned correctly.
* Trajectory dataset custom slicers now interpret Python lists as explicit timestep indices, matching NumPy arrays and replay datasets. Pi0 training slicers retain their existing ranges using explicit slice objects.
* A mode change requested while the arms are parking on a STOP is now rejected instead of being applied against the blocked control loop and lost, so TEACH or READY re-engages correctly once the stop completes. A resume from STOP seeds the arm from the settled pose it parked at rather than the pose it held before stopping.

## v0.20.0 - 2026-09-09
### Extension
#### Added
* A new Sequence tab for building, running, and exporting an ordered sequence of recorded behaviours without writing Python. Add trajectory, visual pose, and wait-for-object steps from the library or from recent behaviour history, reorder or remove them, and choose how each trajectory step runs — full playback, a lead-in to its start pose, or a skip straight to its end. Run the whole sequence or replay a single step in the editor, with per-step success, failure, and duration shown as it runs, then export the sequence as a runnable Python script. The sequence you are building is kept when you switch tabs or reload, and a Clear button empties it to start again. This replaces the earlier visual-trajectory-only Sequence Builder that lived in the visual trajectory library.
#### Fixed
* Dialogs no longer close when a click or text selection that began inside the dialog is released on the backdrop; a dialog dismisses only on a click that both starts and ends on the backdrop.
### Backend
#### Added
* Support GO_TO_END for visual trajectory motion, servoing to the trajectory's last frame.
#### Fixed
* Fix visual trajectory replay aborting when replay time lands exactly on a frame deadline.
* Object detection no longer places an object 10 m away when no pixel of a matched patch has a valid depth; the detection is reported as not found.

## v0.19.0 - 2026-09-07
### SDK
#### Breaking
* The DAgger client now uses `configure`, `advance`, `finish_episode`, `abort`, and `get_state` as its workflow API, with separate episode and control phases in state responses, including `AWAITING_ALIGNMENT_OVERRIDE` for a timed-out GELLO alignment. GELLO alignment settings now come from the robot profile.
### Extension
#### Fixed
* DAgger save and discard now begin a human-control handoff; GELLO waits for alignment and operator support, and a timed-out alignment requires an explicit operator override. SpaceNav and kinesthetic teaching resume immediately. Selecting no start trajectory skips the robot's collect-data default.

## v0.18.0 - 2026-09-04
### SDK
#### Added
* `can_see_object` accepts `detection_thresholds` paired with its object names, so each object carries the score it must reach rather than all sharing 0.9.
* Added an API to turn a sequence of recorded behaviours into a runnable Python script.
### Extension
#### Added
* The detection heatmap has a "Scale to this frame" toggle, and its legend names the scores the colours mean rather than just "low" and "high".
### Backend
#### Added
* The detector honours a per-object detection threshold, so an object scoring below 0.9 can be detected without a code change.
#### Changed
* Training and GPU inference services fail immediately when a GPU is requested but unavailable, instead of falling back to CPU.
#### Fixed
* Visual trajectory replays start smoothly when the robot begins far from where the trajectory was recorded, instead of the arm making an abrupt reconfiguration at the start.
* Resuming from STOP holds the arm at the rest position it parked at, instead of moving it back to the pose it was in before stopping.
* Heatmap colours mean a fixed similarity score so two frames can be compared by eye, the detection threshold is outlined rather than used as the top of the scale, and the query can ask for per-frame scaling instead.
* Trajectory dataset reads retry once when a chunk fails to decompress, so a training run no longer dies on a single bad read. Online learning also drops the episode and samples another if the retry fails, so a live collection session stays up.

## v0.17.1 - 2026-08-31
### Backend
#### Fixed
* Stop the arm and gripper twitching when the robot changes execution mode.

## v0.17.0 - 2026-08-28
### Backend
#### Changed
* Robot episode forwarding attaches to and detaches from an online-learning session through the SDK without restarting the RPC backend.
* Judge visual trajectory IK error over recorded frames rather than control steps, so a frame the replay dwells on can no longer trip the tolerance check on its own.

## v0.16.0 - 2026-08-27
### Extension
#### Changed
* Remove the duplicate execution-mode selector from the Behaviour tab; set the robot's execution mode from the Robot Status sidebar instead.
* The Behaviour tab now shows the name of the recording each entry ran, not just the behaviour type, so entries are easier to tell apart.
### Backend
#### Changed
* `visual_trajectory_motion` terminates with a `camera_stale` failure when the wrist camera stops delivering fresh frames, instead of visually correcting against re-served pixels.
* Pedals can now be enabled without being required. Optional pedals report as disconnected without making hardware unhealthy or blocking recording, and reconnect automatically when plugged in.
#### Fixed
* A camera that wedges and keeps re-serving the same image under a fresh arrival timestamp is now reported unhealthy: stream health tracks the camera's own device clock, not the time the host received the frame.

## v0.15.0 - 2026-08-26
### SDK
#### Added
* Rename and duplicate library artefacts (objects, visual poses, visual trajectories, trajectories) through the library clients.
* Add a quick start notebook for online learning with safe defaults.
#### Fixed
* Fixed `robot.arm.visual_trajectory_motion` rejecting the `max_consecutive_missed_matches` argument when rendering a notebook from past behaviours.
### Extension
#### Added
* Show the matched object silhouette over the reference frame and the live camera during visual trajectory execution, so you can see where the match landed.
* Show the matched object silhouette when executing visual poses over the reference image and live camera. This includes displaying during a visual trajectory's go to start
* Switch the robot's execution mode (Ready, Teach, Teleop) from the Robot Status sidebar, so it's always available beyond the panel.
* Rename and duplicate objects, visual poses, visual trajectories, and trajectories directly in the library views.
#### Changed
* Use consistent icons for the library row rename, duplicate, and delete actions.
#### Fixed
* Stop tab changes from cancelling a motion started from a library quick execute button.
* Keep the IDE live status and event updates working when the robot uses a non-default web stream port.
### Backend
#### Added
* Support mixed-precision training in the uncond flow-matching trainer: model.precision_cfg=compute_precision.BF16_COMPUTE selects bfloat16 compute with float32 params and optimizer state (use_bf16 remains the full-bfloat16 shorthand).
* Start an online learning session and its hot-reloading inference service with TrainerClient.start_online_learning, using one warm-start model ID to derive the session storage and model lineage. The session updates one stable warehouse model during training and when it ends.
* System-config knob eval_save_episodes (default true): set false on a robot to run eval sessions without recording episodes — no camera footage is saved on the box and no eval-sync push to the cloud warehouse is requested, for every eval session regardless of client. Uploaded sessions carry only trial metadata.
#### Changed
* Offline unconditioned flow-matching training now builds successes-only datasets by default. It excludes discarded episodes and intermediate policy-only segments that later require online corrections while retaining successful demonstrations, human corrections, and the terminal policy segment of successful trajectories. Existing full-dataset caches are not reused because this selection has a distinct cache key.
#### Fixed
* Model-warehouse overwrites are atomic, so concurrent readers cannot observe partially written model archives, metadata, or journal entries.
* Trajectory dataset schema mismatches and rejected episodes are reported accurately, and restarting an online learning session preserves the existing dataset schema.
* A resumed online learning session warns when its requested warm-start model differs from the model stored in the checkpoint.
* The served-model watcher falls back to polling when it cannot create an inotify watch, so inference continues to receive updated weights.
* Visual trajectory replays now hold J4 at its recorded per-waypoint angle instead of pulling it toward zero, so tasks that require a non-zero wrist roll (e.g. J4 near 90 degrees) replay correctly while the wrist stays stable near singularities.
* Fixed rerun memory leak. Each episode built a new RecordingStream, and rerun keeps the recording — and its two native threads — alive after the last Python reference goes away, so a long-running frontend eventually could not spawn threads at all. Observers now retire the stream each new episode displaces.

## v0.14.0 - 2026-08-19
### SDK
#### Added
* Add VisualPoseErrorQuery and VisualPoseErrorResponse RPC types for measuring alignment error against a stored visual pose.
* Add QueryClient.get_visual_pose_error for measuring the current camera alignment error against a stored visual pose.
### Backend
#### Added
* Add a visual_pose_error query to the robot query server that measures the wrist camera alignment error against a stored visual pose (feature-matching or AprilTag reference).
* Add camera pose error measurement against stored visual poses to the visual pose library, with feature-matching and AprilTag measurers.
* Run data and model warehouse synchronization asynchronously between hosts, with independently configurable destinations and schedules.

## v0.13.0 - 2026-08-19
### Extension
#### Fixed
* Visual trajectory playback tracks the robot at the rate the motion steps instead of the slower ticket poll, so the frame indicator no longer lags or stutters.
### Backend
#### Changed
* Reduce peak VRAM use when training the reference policy with transformer rematerialization, and avoid an extra compilation on its second update.
* Reduce peak VRAM use when training DINO ConvNeXt image encoders with rematerialization.

## v0.12.1 - 2026-08-18
### Backend
#### Fixed
* Publish the column service image with the release, so deploying to a column-equipped robot no longer fails on a missing r2-column image.

## v0.12.0 - 2026-08-18
### SDK
#### Breaking
* Drive the column from the SDK: go_to and calibrate return futures, cancel_ticket abandons one motion without stopping another, and column state gains connected and limits_enabled with position_mm renamed to height_mm.
#### Added
* Set per-motion pose tolerances with max_linear_error and max_angular_error on trajectory, visual pose, and visual trajectory motions.
### Backend
#### Changed
* The backend no longer opens the column serial device itself: the column is served by its own node on the robot box, so sdk_cfg.column_serial_port is replaced by sdk_cfg.column_service_address and the device path moves to column_cfg.serial_device, read only by the service that owns the link.
* Reduce peak VRAM use for default unconditioned flow-matching training without materially reducing throughput.
* Visual pose and trajectory depth is now stored as full-precision float32 millimetres, regardless of camera type.
#### Fixed
* Fresh unconditional skill training no longer pauses for an extra compilation on its second update.
* Visual poses now keep the full depth accuracy the camera provides, instead of rounding it to whole millimetres.
* Unconditioned training limits concurrent dataset reads to prevent intermittent Blosc decompression failures.
* Support marker-based checkpoint finalization on bucket-mounted storage, and exclude incomplete checkpoints from training RPC discovery.
* Keep every JAX operation in dataset-worker augmentation on CPU so setup does not consume training GPU memory.

## v0.11.0 - 2026-08-13
### SDK
#### Added
* robot.arm.visual_trajectory_motion continues open-loop by default while its visual reference is out of view; set max_consecutive_missed_matches to a positive integer to fail after that many matching attempts.

## v0.10.0 - 2026-08-13
### SDK
#### Added
* robot.arm.go_to_pose(position=..., rotation=...) moves the tooltip to a cartesian pose in the world frame, taking the rotation as a [w, x, y, z] quaternion. The optional rotation_tolerance sets how far the achieved rotation may sit from the requested one before the pose is rejected as out of reach.
#### Removed
* ColumnClient.set_pwm and the COLUMN_MIN_DUTY/COLUMN_MAX_DUTY constants are removed; the column now always travels at its full-duty firmware default, with no SDK control over speed.
#### Fixed
* Current skill export supports best-effort export of a saved Uncond checkpoint while training continues, with restoration failures reported through export status.
### Backend
#### Added
* The robot resolves a cartesian tooltip pose into an arm motion, solving IK against the tool centre point from the arm's current configuration. A pose no configuration reaches, or whose rotation the closest configuration misses by more than the tolerance, is rejected before the arm moves rather than part-way through the motion.
#### Changed
* A visual trajectory motion now fails with a perception error when the reference object goes unmatched for several consecutive frames, instead of continuing to follow a trajectory it can no longer see.
* A failed behaviour now reports the option-level diagnosis (IK failure, TrajOpt infeasibility, lost visual reference) in BehaviourFailedError.error_message, where previously the SDK caller saw only the termination type.
* Enable the episode observer by default so data collection works without a per-config opt-in; recording still only starts when explicitly requested.
* Enable hue and color-temperature image augmentation by default in uncond flow-matching training (hue max-delta 0.05, color temperature 4500-8000 K)
#### Fixed
* Demo-conditioned skill training no longer fails at its first update when NNX train-state graph caching is enabled.
* Finalize training checkpoints with both a commit marker and an atomic directory rename so RPC exports cannot discover an incomplete asynchronous write

## v0.9.0 - 2026-08-11
### SDK
#### Added
* TrainerClient.train_skill_model accepts model_family="unconditioned" to train an unconditioned flow-matching skill through the learned-skills service.
#### Changed
* Learned-skills clients can train either offline model family through one endpoint and use the same current job for status, cancellation, checkpoint listing, and export.
#### Fixed
* Executing a visual trajectory via the MCP tools no longer fails with a type error.
* The offline skill-training example now uses the current TrainerClient API, defaults explicitly to unconditioned flow matching, and reports server-side training failures.
### Extension
#### Fixed
* A foot pedal that is already held down when the robot connection is established or recovers no longer registers as a press, so it can no longer advance an evaluation trial or start a recording on its own.
* A visual pose that is re-saved or replaced under an existing name now shows its current reference image in the detail dialog, instead of the previous pose's.
### Backend
#### Added
* The learned-skills service exposes standard offline unconditioned flow-matching training, with shared status, cancellation, checkpoint, and current-run export endpoints.
#### Changed
* Backend training reuses traversal of stable NNX train-state graphs to reduce host overhead and garbage-collection stalls; eager or graph-changing update functions can disable the cache.
* Visual trajectory motions use the max_linear_error and max_angular_error arguments to check the planned joint solution against the commanded pose; outside the specified threshold the motion reports a pose error instead of continuing with drifting motion.
* A foot pedal can be plugged into the machine the robot hardware is attached to, not only the machine running the backend. Setups that split the two across separate boxes can now use pedals.
* Listing the object library is much faster and transfers far less data, so the Objects view opens quickly even with a large library. Opening an object still shows its full-resolution image.
* Trajectory optimizers now accept natural-length NumPy targets and guesses through a shared interface, and greedy tracking is provided through `IKTracker`.
* Trajectory optimizers now configure joint-velocity and joint-acceleration smoothing independently; NumPy Gauss–Newton accepts guesses that violate step bounds, and `IKTracker` exposes waypoint-solve termination controls.
* `mujoco_model.KinematicModel` is now `mujoco_model.JointSpace`; NumPy Gauss-Newton trajectory optimization accepts this bounded joint domain directly, and `joint_names=None` selects every scalar, finitely limited model joint.
* Adam trajectory optimization now accepts `mujoco_model.JointSpace`, matching the Gauss-Newton configuration interface, and uses the shared MJX forward-kinematics evaluator to reduce first-solve time without changing its objective.
* Unconditioned flow-matching training avoids synchronizing accelerator state after every step, improving throughput while retaining configurable per-step ClearML loss reporting.
#### Fixed
* Synchronous skill-training startup failures now return an error response instead of escaping the RPC handler.
* Prevent excessive J4 rotation during visual trajectory replays near wrist singularities.
* Return every requested future waypoint from full-horizon visual trajectory plans.
* The notebook cell generated from a visual trajectory run no longer fails with a type error.
* Offline dataset preparation now stops as soon as its configured entry-failure limit is exceeded.
* Avoid an invalid band matrix when NumPy Gauss-Newton uses zero difference weights and no joint-step constraint.

## v0.8.0 - 2026-08-05
### SDK
#### Added
* TrainerClient.start_online_training accepts external_task_id to run online BC against an external simulation task (e.g. "maniskill/PickCube-v1_MP1000"), whose observation/action schema, cameras, and action normalization the server resolves from the task registry.
* The execution-mode query reports which modes the robot can enter, so callers can tell teleop is unavailable before requesting it.
* Set per-motion IK tolerances via max_linear_error and max_angular_error on trajectory, visual pose, and visual trajectory motion queries.
#### Fixed
* Prevent a failed RPC connection attempt from blocking unrelated SDK calls during garbage collection.
### Extension
#### Changed
* Teleop is greyed out in the mode picker on a robot with no teleop device configured, with a tooltip explaining why, instead of accepting the selection and then failing.
* Behaviour status and history update the moment they change, with less load on the robot.
#### Fixed
* Reduce robot load while a foot pedal is connected.
* Live status displays now recover on their own if updates from the robot stop arriving, instead of staying stale until you reconnect.
* Show the robot's actual execution mode in the mode picker, including modes it does not offer such as Stop.
* Deduplicate the requests a client makes when re-syncing after an events-plane interruption.
* Show readable names for visual trajectory and visual pose motions in the Behaviour tab, instead of raw type names.
### Onboard
#### Changed
* Teleop is greyed out in the mode picker, with the reason shown beneath it, on a robot with no teleop device configured — instead of accepting the tap and then failing.
### Backend
#### Added
* start_online_training accepts external_task_id: the training server configures its online-dataset exporter from the task registry preset (cameras, image size, proprio keys, dagger-split, successes-only), so external-sim (e.g. maniskill/PickCube) online-BC episodes ingest through the existing trainer.add_online_episode endpoint. The robot training path is unchanged.
* Added whole-trajectory optimisation to Visual Trajectories. This now necessitates a new service (trajopt), that must be run.
* Add an opt-in use_img_compression frontend config flag that compresses camera frames in transit — JPEG for colour, lossless 16-bit PNG for depth — cutting camera stream bandwidth. Off by default, so existing setups transport raw frames as before.
* Data Warehouse now reports SkyPilot compute that disagrees with its training-job records.
* Uncond flow-matching training takes model.dino_image_size to size the DINOv3 input, instead of always upsampling to 224x224. Default unchanged.
#### Changed
* External sim tasks train augmentation-free by default, keeping the trained policy consistent with the frames it is served.
* Visual Trajectories are now smoother due to better trajectory planning and better robot control timing.
* Visual Pose is now more accurate and moves in a linear motion from the initial pose to the target pose.
* The robot server now fails to start when its broadcast ports are unavailable, instead of starting with live camera and status displays frozen.
* Record when a live status update fails to reach connected clients, so the fault can be diagnosed instead of passing unnoticed.
* Skip random crop augmentation for cameras a dataset lacks instead of failing the training run, and crop both scene cameras by default.
* Fail a motion when the arm cannot reach its commanded poses within the configured tolerance, instead of tracking them loosely.
* Schedule blind A/B eval trials with a randomized complete block design so every model runs exactly once per round, guaranteeing balanced per-position coverage instead of only balanced totals.
#### Fixed
* Fix online BC for external sim tasks: pretrained mixing no longer crashes on a fresh growing dataset and dataset validation uses the task's proprio keys.
* Training retries now wait for the previous SkyPilot VM to be deleted before starting.

## v0.7.0 - 2026-07-24
### SDK
#### Fixed
* Raise the eval.start() timeout so starting an evaluation no longer times out.
### Extension
#### Added
* Add a "hold position until recording starts" option when recording absolute/relative trajectories, mirroring the visual trajectory workflow — the robot stays in place during setup instead of entering teach mode immediately.
#### Changed
* Visual trajectory recording now places less load on the robot server.
#### Fixed
* Preserve the recording setup form (name, type, source, and hold option) when stepping back from recording, instead of resetting it to defaults — for both trajectory and visual trajectory recording.
* Fix stale data from the previous robot after switching robots (e.g. object, trajectory, and ticket lists)
### Backend
#### Added
* Support hold-until-recording-start on the trajectory recording prepare endpoint, so the robot holds its pose during prepare instead of entering teach/teleop immediately (mirrors visual trajectory recording).
* Add an optional reset-to-home duration to collect-data/eval prepare, so callers can slow the return-home motion.
#### Changed
* Improve loading time for visual trajectory library list
* Improve loading time for visual pose library list

## v0.6.0 - 2026-07-21
### Backend
#### Changed
* Improve the gravity compensation for Piper H 1.8.6.

## v0.5.0 - 2026-07-20
### SDK
#### Added
* Record Prometheus metrics for every RPC call: request duration, server busy time, network overhead, and errors.
#### Changed
* `joint_move` example now reports measured joints and their max error from the target during the hold (instead of holding silently), with a configurable `--hold_seconds`.
### Extension
#### Changed
* The eval panel's warehouse URL prefills from the connected robot's cloud profile (via the REST `/config` endpoint) instead of a hardcoded default; an operator-edited or cleared URL is left alone.
### Backend
#### Breaking
* Refuse to start the RPC backend without an explicit system config (R2_CONFIG) and cloud profile (R2_CLOUD_PROFILE), failing with a clear error instead of silently using defaults.
#### Added
* Add online behaviour cloning — collected episodes stream live into a growing dataset that an infinite-mode flow-matching trainer consumes, publishing fresh model snapshots for hot reload; launchable via the SDK (TrainerClient.start_online_training), with the robot frontend forwarding saved episodes to the live trainer.
* The SDK artefact libraries (trajectories, visual trajectories, visual poses, objects) sync with the deployment's cloud app in the background, so an artefact taught on one robot reaches every robot and survives the loss of a compute box.
* Expose application performance metrics (control loop pacing, RPC latency, stream freshness, behaviour outcomes, visual trajectory convergence) on :9210 for site monitoring.
* The online-BC episode forwarder can drain its queued and in-flight uploads before the owning process exits (OnlineEpisodeForwarder.flush), so an online-BC run no longer loses its final episodes when the background upload worker dies with the process.
#### Changed
* Every cloud endpoint the backend touches (data warehouse, model warehouse, Sentry) resolves through the box's `R2_CLOUD_PROFILE`, and the REST `/config` endpoint reports the profile's warehouse URL for clients to default to.
* Read the data-warehouse API token from DW_API_AUTH_TOKEN on every cloud profile; the old per-profile token names are gone.
* Derive all data and library roots from R2_ROOT, so a box's .env only needs R2_ROOT instead of a dozen per-path variables.
* Declare whether a box syncs SDK artefacts to the cloud in its system config (enable_artefact_sync) instead of an env var.
#### Fixed
* SpaceNav mode transitions preserve active arm and gripper targets, and the first teleop tick holds position until a valid IK interval has elapsed.
* Keep the /health endpoint responsive when the robot backend is under heavy load, so clients no longer see spurious disconnects.
* SpaceNav teleop consistently uses the EMA joint-position controller instead of inheriting the controller selected by the previous behaviour.

## v0.4.0 - 2026-07-08
### SDK
#### Breaking
* Remove `episode_prefix` from `EvalConfigQuery`; eval episodes always save under a fixed `eval_{task}` prefix.
* `EvalConfigQuery` requires a `location` and accepts optional `tags`; eval episodes save under `eval_{location}_{task}` and task/location are validated against the warehouse at configure time.
#### Removed
* `r2_labs.sdk.logging.configure` no longer writes rotating log files to `R2_LOG_DIR` (default `/var/log/r2`); services log to stderr and container logs are shipped centrally.
### Extension
#### Changed
* Drop the episode-prefix field from the eval panel; a task name is required to start a session and episodes always save.
* Stream Collect Data camera previews over MJPEG instead of polling frames
* The eval panel's free-text Task input becomes a dropdown of warehouse-defined tasks with a guided flow for adding new ones, alongside a Location dropdown and a session tags input that surfaces existing tags.
#### Fixed
* Fix trajectory visualization timing out in the IDE after the robot's backend is restarted; the viewer now re-establishes its connection when you reconnect to the robot.
* Keep live camera feeds streaming after repeatedly switching between tabs or refocusing the window, instead of freezing on "Loading camera...".
* After an eval session completes, Upload is the primary action (starting over is confirmed while results are un-uploaded), a finished upload links to the warehouse session, and the operator field suggests known names from the warehouse.
### Backend
#### Added
* Link each eval trial to its recorded episode in the data warehouse, and push eval episodes to the cloud warehouse automatically after a session uploads.
* Saved episodes (data collection and evals) carry a firmware:<version> tag read from the arms at save time, plus a joint_positions_controller:<description> tag with the running controller's type and key parameters (gains, limits, ki), so datasets can be filtered by the robot software that produced them.
* Canonical task and location vocabularies for eval sessions. Prod rows are migrated, uploads are validated, clients read values from GET /api/eval/enums/, new tasks are added via POST /api/eval/tasks/, sessions carry reusable tags, and the eval stats endpoints take a location filter.
* Select which on-robot system config runs by name (R2_CONFIG), so operators can switch between shipped config variants — including whether teleop (gello) and cuff-button controls are enabled — without editing source.
#### Changed
* Behaviours now run under the jerk-limited Ruckig joint position controller by default; learned behaviours run under EMA to match the controller their training data was recorded with. The controller is rebuilt only when the requirement changes between behaviours, and operator modes (teach, teleop) keep using the configured type.
* Lower the default camera web-stream frame rate from 20 to 10 fps.
#### Fixed
* Fix execution-mode and cuff-press state going stale in the extension and onboard views instead of updating live.
* Eval UX fixes from the workflow review — the sessions table's task and location columns no longer overlap, leaderboard ranks only show within a task partition, compare selections are shareable URLs with A/B mutually excluded and errors explained, and session detail reconciles machine and hardware info.

## v0.3.0 - 2026-07-02
### SDK
#### Added
* Train from a pre-staged dataset by setting `dataset_cache_key` on a skill training query.
### Extension
#### Changed
* Trajectory recording status now updates in real time via server push instead of polling.

## v0.2.0 - 2026-06-22

First coordinated client release: the r2_labs wheel, the VS Code extension, and
the backend cut together under one version. This entry is the baseline for the
fragment-based release notes; later versions are generated from PR fragments.
