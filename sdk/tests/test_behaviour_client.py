"""Tests for BehaviourClient failure propagation through futures."""

import pickle
from unittest import mock

import pytest

from r2_labs.sdk import client as sdk_client
from r2_labs.sdk import futures as sdk_futures
from r2_labs.sdk import rpc_api

_INITIATE_FN = "behaviour.trajectory_motion"
_STATUS_FN = "behaviour.ticket_status"


class _DispatchingRpcClient:
  """Fake RPC client returning a different pickled response per fn_name."""

  def __init__(self, responses: dict[str, object]) -> None:
    self._responses: dict[str, bytes] = {
        fn_name: pickle.dumps(resp) for fn_name, resp in responses.items()
    }

  def __call__(
      self,
      fn_name: str,
      data: bytes | None = None,
      timeout: int | None = None,
  ) -> bytes:
    if fn_name not in self._responses:
      raise AssertionError(f"unexpected rpc call: {fn_name}")
    return self._responses[fn_name]


def _make_client(
    responses: dict[str, object],
) -> sdk_client.BehaviourClient:
  fake = _DispatchingRpcClient(responses)
  return sdk_client.BehaviourClient(lambda: fake)  # type: ignore[arg-type]


def _ticket_status(
    status: rpc_api.TicketStatus,
    termination_reason: str | None = None,
    error_message: str | None = None,
) -> rpc_api.TicketStatusResponse:
  return rpc_api.TicketStatusResponse(
      info=rpc_api.TicketInfo(
          ticket_id="t1",
          status=status,
          behaviour_type="trajectory_motion",
          created_at=0.0,
          termination_reason=termination_reason,
          error_message=error_message,
      )
  )


def test_failed_ticket_raises_behaviour_failed_error() -> None:
  client = _make_client(
      {
          _INITIATE_FN: rpc_api.BehaviourInitiatedResponse(
              ticket_id="t1", error="trajectory not found: typo"
          ),
          _STATUS_FN: _ticket_status(
              rpc_api.TicketStatus.FAILED,
              termination_reason="INVALID_INPUT",
              error_message="trajectory not found: typo",
          ),
      }
  )
  future = client.trajectory_motion(trajectory_name="typo")
  with pytest.raises(sdk_client.BehaviourFailedError) as exc_info:
    future.result()
  exc = exc_info.value
  assert exc.ticket_id == "t1"
  assert exc.termination_reason == "INVALID_INPUT"
  assert "trajectory not found" in str(exc)


def test_completed_ticket_returns_normally() -> None:
  client = _make_client(
      {
          _INITIATE_FN: rpc_api.BehaviourInitiatedResponse(ticket_id="t1"),
          _STATUS_FN: _ticket_status(rpc_api.TicketStatus.COMPLETED),
      }
  )
  future = client.trajectory_motion(trajectory_name="rest")
  result = future.result()
  assert result.info is not None
  assert result.info.status is rpc_api.TicketStatus.COMPLETED


def test_initiate_error_without_ticket_raises_runtime_error() -> None:
  # Only the initiate fn is registered: an erroneous status poll would trip
  # the fake's AssertionError, catching a regression.
  client = _make_client(
      {
          _INITIATE_FN: rpc_api.BehaviourInitiatedResponse(
              ticket_id="", error="server rejected request"
          ),
      }
  )
  future = client.trajectory_motion(trajectory_name="rest")
  with pytest.raises(RuntimeError) as exc_info:
    future.result()
  exc = exc_info.value
  assert not isinstance(exc, sdk_client.BehaviourFailedError)
  assert "server rejected request" in str(exc)


def test_wait_for_ticket_raises_on_failed_state() -> None:
  client = _make_client(
      {
          _STATUS_FN: _ticket_status(
              rpc_api.TicketStatus.FAILED,
              termination_reason="INVALID_INPUT",
              error_message="trajectory not found: typo",
          ),
      }
  )
  with pytest.raises(sdk_client.BehaviourFailedError) as exc_info:
    client.wait_for_ticket("t1")
  assert exc_info.value.error_message == "trajectory not found: typo"


@pytest.mark.parametrize("limit", [None, 52.0])
@pytest.mark.parametrize("queued", [False, True])
def test_visual_trajectory_motion_forwards_limits(
    monkeypatch: pytest.MonkeyPatch,
    limit: float | None,
    queued: bool,
) -> None:
  captured_query: rpc_api.VisualTrajectoryMotionQuery | None = None

  def fake_rpc_call(
      rpc_client: object,
      fn_name: str,
      data: object | None = None,
      timeout: int | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse | rpc_api.TicketStatusResponse:
    del rpc_client, timeout
    nonlocal captured_query
    if fn_name == _STATUS_FN:
      return _ticket_status(rpc_api.TicketStatus.COMPLETED)
    assert fn_name == "behaviour.visual_trajectory_motion"
    assert isinstance(data, rpc_api.VisualTrajectoryMotionQuery)
    captured_query = data
    return rpc_api.BehaviourInitiatedResponse(ticket_id="t1")

  monkeypatch.setattr(sdk_client, "_rpc_call", fake_rpc_call)

  def get_rpc_client() -> object:
    return object()

  client = sdk_client.BehaviourClient(get_rpc_client)  # type: ignore[arg-type]

  if queued:
    client.visual_trajectory_motion(
        visual_trajectory_name="open-loop",
        max_consecutive_missed_matches=None,
        max_applied_force=limit,
    ).result()
  else:
    client.initiate_visual_trajectory_motion(
        visual_trajectory_name="open-loop",
        max_consecutive_missed_matches=None,
        max_applied_force=limit,
    )

  assert captured_query is not None
  assert captured_query.max_consecutive_missed_matches is None
  assert captured_query.max_applied_force == limit


@pytest.mark.parametrize("limit", [None, 52.0])
@pytest.mark.parametrize("queued", [False, True])
def test_trajectory_motion_forwards_force_limit(
    monkeypatch: pytest.MonkeyPatch,
    limit: float | None,
    queued: bool,
) -> None:
  captured_query: rpc_api.TrajectoryMotionQuery | None = None

  def fake_rpc_call(
      rpc_client: object,
      fn_name: str,
      data: object | None = None,
      timeout: int | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse | rpc_api.TicketStatusResponse:
    del rpc_client, timeout
    nonlocal captured_query
    if fn_name == _STATUS_FN:
      return _ticket_status(rpc_api.TicketStatus.COMPLETED)
    assert fn_name == "behaviour.trajectory_motion"
    assert isinstance(data, rpc_api.TrajectoryMotionQuery)
    captured_query = data
    return rpc_api.BehaviourInitiatedResponse(ticket_id="t1")

  monkeypatch.setattr(sdk_client, "_rpc_call", fake_rpc_call)

  def get_rpc_client() -> object:
    return object()

  client = sdk_client.BehaviourClient(get_rpc_client)  # type: ignore[arg-type]

  if queued:
    client.trajectory_motion(
        trajectory_name="home", max_applied_force=limit
    ).result()
  else:
    client.initiate_trajectory_motion(
        trajectory_name="home", max_applied_force=limit
    )

  assert captured_query is not None
  assert captured_query.max_applied_force == limit


def test_visual_trajectory_motion_forwards_matching_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
  captured_query: rpc_api.VisualTrajectoryMotionQuery | None = None

  def fake_rpc_call(
      rpc_client: object,
      fn_name: str,
      data: object | None = None,
      timeout: int | None = None,
  ) -> rpc_api.BehaviourInitiatedResponse:
    del rpc_client, fn_name, timeout
    nonlocal captured_query
    assert isinstance(data, rpc_api.VisualTrajectoryMotionQuery)
    captured_query = data
    return rpc_api.BehaviourInitiatedResponse(ticket_id="t1")

  monkeypatch.setattr(sdk_client, "_rpc_call", fake_rpc_call)
  client = sdk_client.BehaviourClient(lambda: object())  # type: ignore[arg-type]

  client.initiate_visual_trajectory_motion(
      visual_trajectory_name="masked",
      rgb_mask_type=rpc_api.VisualTrajectoryRgbMaskType.REMOVE_BACKGROUND,
      do_pcl=True,
  )

  assert captured_query is not None
  assert (
      captured_query.rgb_mask_type
      == rpc_api.VisualTrajectoryRgbMaskType.REMOVE_BACKGROUND
  )
  assert captured_query.do_pcl is True


def test_arm_client_visual_trajectory_motion_forwards_all_kwargs() -> None:
  # The replay notebook calls robot.arm.visual_trajectory_motion(...), so the
  # wrapper must forward every argument to the behaviour client.
  behaviour_client = mock.create_autospec(
      sdk_client.BehaviourClient, instance=True
  )
  arm_client = sdk_client.ArmClient(
      behaviour_client,
      sdk_futures.ArmSide.LEFT,
      mock.create_autospec(sdk_client.QueryClient, instance=True),
  )

  arm_client.visual_trajectory_motion(
      visual_trajectory_name="open-loop",
      timeout=1.5,
      static_gripper=True,
      motion_type=rpc_api.TrajectoryMotionType.GO_TO_START,
      max_linear_error=0.01,
      max_angular_error=0.02,
      max_consecutive_missed_matches=None,
      max_applied_force=52.0,
      steady_pacing=True,
      allowance_factor=2.0,
      go_to_timeout_seconds=12.0,
      go_to_start_first=False,
      rgb_mask_type=rpc_api.VisualTrajectoryRgbMaskType.CROP_TO_MASK,
      do_pcl=True,
  )

  _, forwarded = behaviour_client.visual_trajectory_motion.call_args
  assert forwarded == {
      "visual_trajectory_name": "open-loop",
      "timeout": 1.5,
      "arm": sdk_futures.ArmSide.LEFT,
      "speed": 1.0,
      "static_gripper": True,
      "motion_type": rpc_api.TrajectoryMotionType.GO_TO_START,
      "max_linear_error": 0.01,
      "max_angular_error": 0.02,
      "max_consecutive_missed_matches": None,
      "max_applied_force": 52.0,
      "steady_pacing": True,
      "allowance_factor": 2.0,
      "go_to_duration": None,
      "go_to_timeout_seconds": 12.0,
      "go_to_start_first": False,
      "rgb_mask_type": rpc_api.VisualTrajectoryRgbMaskType.CROP_TO_MASK,
      "do_pcl": True,
  }


def test_arm_client_visual_trajectory_motion_positional_arg_is_not_speed() -> (
    None
):
  # `speed` is keyword-only, so a third positional argument still binds
  # static_gripper as it did before speed existed, not the new field.
  behaviour_client = mock.create_autospec(
      sdk_client.BehaviourClient, instance=True
  )
  arm_client = sdk_client.ArmClient(
      behaviour_client,
      sdk_futures.ArmSide.LEFT,
      mock.create_autospec(sdk_client.QueryClient, instance=True),
  )

  arm_client.visual_trajectory_motion("open-loop", 1.5, True)

  _, forwarded = behaviour_client.visual_trajectory_motion.call_args
  assert forwarded["static_gripper"] is True
  assert forwarded["speed"] == 1.0


_VISUAL_INITIATE_FN = "behaviour.visual_trajectory_motion"


def _visual_motion_report() -> rpc_api.VisualMotionReport:
  return rpc_api.VisualMotionReport(
      outcome_counts={rpc_api.VisualMatchOutcome.LOW_CONFIDENCE: 1},
      max_dtw_path_cost=0.03,
  )


def _visual_ticket_status(
    status: rpc_api.TicketStatus, **result_data: object
) -> rpc_api.TicketStatusResponse:
  """A visual trajectory ticket whose result carries a motion report, as the
  server stores it: plain dicts with enums by name."""
  report = {
      "outcome_counts": {"LOW_CONFIDENCE": 1},
      "max_dtw_path_cost": 0.03,
  }
  return rpc_api.TicketStatusResponse(
      info=rpc_api.TicketInfo(
          ticket_id="t1",
          status=status,
          behaviour_type="visual_trajectory_motion",
          created_at=0.0,
          termination_reason="FAILURE",
          error_message="visual_trajectory_motion failed: FAILURE: lost it",
          result_data={
              **result_data,
              rpc_api.VisualMotionReport.RESULT_DATA_KEY: report,
          },
      )
  )


def test_completed_visual_trajectory_carries_its_motion_report() -> None:
  client = _make_client(
      {
          _VISUAL_INITIATE_FN: rpc_api.BehaviourInitiatedResponse(
              ticket_id="t1"
          ),
          _STATUS_FN: _visual_ticket_status(rpc_api.TicketStatus.COMPLETED),
      }
  )

  result = client.visual_trajectory_motion("pick_cup").result()

  assert result.info is not None
  assert result.info.visual_motion_report == _visual_motion_report()


def test_failed_visual_trajectory_carries_its_motion_report() -> None:
  client = _make_client(
      {
          _VISUAL_INITIATE_FN: rpc_api.BehaviourInitiatedResponse(
              ticket_id="t1"
          ),
          _STATUS_FN: _visual_ticket_status(
              rpc_api.TicketStatus.FAILED, last_error="lost it"
          ),
      }
  )

  with pytest.raises(sdk_client.BehaviourFailedError) as exc_info:
    client.visual_trajectory_motion("pick_cup").result()

  exc = exc_info.value
  assert "visual_trajectory_motion failed: FAILURE: lost it" in str(exc)
  assert exc.visual_motion_report == _visual_motion_report()
  assert exc.result_data is not None
  assert exc.result_data["last_error"] == "lost it"


def test_applied_force_failure_carries_the_motion_report_too() -> None:
  client = _make_client(
      {
          _STATUS_FN: _visual_ticket_status(
              rpc_api.TicketStatus.FAILED,
              peak_applied_force=12.0,
              max_applied_force=10.0,
          ),
      }
  )

  with pytest.raises(sdk_client.AppliedForceLimitError) as exc_info:
    client.wait_for_ticket("t1")

  assert exc_info.value.visual_motion_report == _visual_motion_report()
