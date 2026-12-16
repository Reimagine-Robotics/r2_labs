"""Regression tests for rpc_api shapes that ride the pickle wire."""

import pickle

import pytest

from r2_labs.sdk import rpc_api

# The four rename queries share a shape (old/new name + allow_overwrite) but no
# common base, so their parametrized type is the union.
_RenameQuery = (
    rpc_api.RenameObjectQuery
    | rpc_api.RenameTrajectoryQuery
    | rpc_api.RenameVisualPoseQuery
    | rpc_api.RenameVisualTrajectoryQuery
)


def test_unset_survives_pickle_round_trip():
  # Partial-update queries use `UNSET` as a sentinel meaning "field
  # absent from this patch". The server side decides which fields to
  # forward via `query.X is rpc_api.UNSET`. If the sentinel doesn't
  # round-trip through pickle as the same singleton, every default
  # field leaks through the filter — the original bare `object()` was
  # reconstructed as a fresh instance on the unpickling side.
  payload = pickle.dumps(rpc_api.UNSET)
  restored = pickle.loads(payload)
  assert restored is rpc_api.UNSET


def test_unset_in_query_round_trips_as_singleton():
  # The realistic shape of the bug: an UpdateVisualTrajectoryObjectQuery
  # built with only an explicit start_idx must arrive on the server
  # with every untouched field still passing `is rpc_api.UNSET`.
  query = rpc_api.UpdateVisualTrajectoryObjectQuery(
      name="t", object_id="o", start_idx=3
  )
  restored = pickle.loads(pickle.dumps(query))

  assert restored.start_idx == 3
  assert restored.masks is rpc_api.UNSET
  assert restored.end_idx is rpc_api.UNSET
  assert restored.reference_type is rpc_api.UNSET
  assert restored.apriltag_metadata is rpc_api.UNSET
  assert restored.disp_name is rpc_api.UNSET


def test_training_status_from_legacy_server_has_no_error():
  response = rpc_api.TrainingStatusResponse(
      is_finished=True,
      steps_completed=0,
      max_steps=0,
      loss=0.0,
      fps=0.0,
      seconds_per_step=0.0,
  )
  del response.online_mode
  del response.error
  del response.model_family
  del response.training_mode

  restored = pickle.loads(pickle.dumps(response))

  assert restored.error is None
  assert not restored.online_mode
  assert restored.model_family is None
  assert restored.training_mode is None


# Each query whose go-to has a timeout: how to build it, and the duration field
# it deprecates.
_GO_TO_QUERIES = [
    pytest.param(
        lambda **fields: rpc_api.TrajectoryMotionQuery(
            trajectory_name="t", **fields
        ),
        "go_to_duration",
        id="trajectory",
    ),
    pytest.param(
        lambda **fields: rpc_api.VisualTrajectoryMotionQuery(
            visual_trajectory_name="t", **fields
        ),
        "go_to_duration",
        id="visual_trajectory",
    ),
    pytest.param(
        lambda **fields: rpc_api.VisualPoseMotionQuery(
            visual_pose_name="p", **fields
        ),
        "period_seconds",
        id="visual_pose",
    ),
]


@pytest.mark.parametrize("make_query, _duration_field", _GO_TO_QUERIES)
@pytest.mark.parametrize("speed", [0.0, -1.0, float("nan"), float("inf")])
def test_go_to_query_rejects_non_positive_or_non_finite_speed(
    make_query, _duration_field, speed
):
  with pytest.raises(ValueError, match="speed must be positive"):
    make_query(speed=speed)


@pytest.mark.parametrize("make_query, _duration_field", _GO_TO_QUERIES)
@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
def test_go_to_query_rejects_non_positive_or_non_finite_go_to_timeout(
    make_query, _duration_field, timeout
):
  with pytest.raises(
      ValueError, match="go_to_timeout_seconds must be positive"
  ):
    make_query(go_to_timeout_seconds=timeout)


@pytest.mark.parametrize("make_query, duration_field", _GO_TO_QUERIES)
@pytest.mark.parametrize(
    "duration, expected_timeout",
    [(2.0, rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS), (15.0, 15.0)],
)
def test_go_to_query_duration_becomes_a_timeout(
    make_query, duration_field, duration, expected_timeout
):
  with pytest.warns(FutureWarning, match=f"{duration_field} is deprecated"):
    query = make_query(**{duration_field: duration})
  assert query.go_to_timeout_seconds == expected_timeout
  assert getattr(query, duration_field) is None


@pytest.mark.parametrize("make_query, duration_field", _GO_TO_QUERIES)
def test_go_to_query_rejects_both_duration_and_timeout(
    make_query, duration_field
):
  with pytest.raises(ValueError, match="not both"):
    make_query(**{duration_field: 3.0, "go_to_timeout_seconds": 12.0})


@pytest.mark.parametrize("allowance_factor", [0.5, float("nan"), float("inf")])
def test_trajectory_motion_rejects_invalid_allowance_factor(allowance_factor):
  with pytest.raises(ValueError, match="allowance_factor"):
    rpc_api.TrajectoryMotionQuery(
        trajectory_name="t", allowance_factor=allowance_factor
    )


def test_trajectory_motion_defaults():
  query = rpc_api.TrajectoryMotionQuery(trajectory_name="t")
  assert query.speed == 1.0
  assert query.go_to_timeout_seconds == rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS


def test_trajectory_motion_survives_pickle_round_trip():
  # The query is pickled onto the wire. Python's default pickle protocol
  # restores instances via __new__ + __setstate__, so __post_init__ does
  # NOT re-run on the server — validation is client-side only. This test
  # ensures the field values are faithfully preserved across the round-trip.
  query = rpc_api.TrajectoryMotionQuery(
      trajectory_name="t", speed=2.0, go_to_timeout_seconds=12.0
  )
  restored = pickle.loads(pickle.dumps(query))

  assert restored.speed == 2.0
  assert restored.go_to_timeout_seconds == 12.0


@pytest.mark.parametrize("make_query, duration_field", _GO_TO_QUERIES)
@pytest.mark.parametrize(
    "duration, expected_timeout",
    [(None, rpc_api.DEFAULT_GO_TO_TIMEOUT_SECONDS), (15.0, 15.0)],
)
def test_go_to_query_from_an_older_client_gets_a_timeout(
    make_query, duration_field, duration, expected_timeout
):
  # An older client pickles the duration and no go_to_timeout_seconds.
  query = make_query()
  state = dict(query.__dict__)
  del state["go_to_timeout_seconds"]
  state[duration_field] = duration
  restored = object.__new__(type(query))
  restored.__setstate__(state)

  assert restored.go_to_timeout_seconds == expected_timeout
  assert getattr(restored, duration_field) is None


@pytest.mark.parametrize("max_dtw_path_cost", [-0.01, float("nan")])
def test_visual_trajectory_motion_rejects_invalid_max_dtw_path_cost(
    max_dtw_path_cost: float,
) -> None:
  with pytest.raises(ValueError, match="max_dtw_path_cost"):
    rpc_api.VisualTrajectoryMotionQuery(
        visual_trajectory_name="t", max_dtw_path_cost=max_dtw_path_cost
    )


@pytest.mark.parametrize(
    "limit", [0.0, -1.0, float("nan"), float("inf"), -float("inf")]
)
def test_visual_trajectory_motion_rejects_invalid_force_limit(
    limit: float,
) -> None:
  with pytest.raises(
      ValueError, match="max_applied_force must be positive and finite"
  ):
    rpc_api.VisualTrajectoryMotionQuery(
        visual_trajectory_name="t", max_applied_force=limit
    )


@pytest.mark.parametrize("limit", [None, 52.0])
def test_visual_trajectory_force_limit_survives_pickle(
    limit: float | None,
) -> None:
  query = rpc_api.VisualTrajectoryMotionQuery(
      visual_trajectory_name="t", max_applied_force=limit
  )
  restored = pickle.loads(pickle.dumps(query))
  assert restored.max_applied_force == limit


@pytest.mark.parametrize(
    "limit", [0.0, -1.0, float("nan"), float("inf"), -float("inf")]
)
def test_trajectory_motion_rejects_invalid_force_limit(limit: float) -> None:
  with pytest.raises(
      ValueError, match="max_applied_force must be positive and finite"
  ):
    rpc_api.TrajectoryMotionQuery(trajectory_name="t", max_applied_force=limit)


@pytest.mark.parametrize("limit", [None, 52.0])
def test_trajectory_force_limit_survives_pickle(limit: float | None) -> None:
  query = rpc_api.TrajectoryMotionQuery(
      trajectory_name="t", max_applied_force=limit
  )
  restored = pickle.loads(pickle.dumps(query))
  assert restored.max_applied_force == limit


def test_trajectory_motion_is_unlimited_by_default() -> None:
  assert (
      rpc_api.TrajectoryMotionQuery(trajectory_name="t").max_applied_force
      is None
  )


def test_visual_trajectory_motion_defaults_speed_to_one() -> None:
  query = rpc_api.VisualTrajectoryMotionQuery(visual_trajectory_name="t")
  assert query.speed == 1.0
  assert query.max_applied_force is None


def test_visual_trajectory_defaults_to_unbounded_missed_matches() -> None:
  query = rpc_api.VisualTrajectoryMotionQuery(visual_trajectory_name="t")

  assert query.max_consecutive_missed_matches == (
      rpc_api.DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
  )
  assert query.max_consecutive_missed_matches is None


def test_visual_trajectory_motion_allows_disabling_missed_match_limit() -> None:
  query = rpc_api.VisualTrajectoryMotionQuery(
      visual_trajectory_name="t", max_consecutive_missed_matches=None
  )

  assert query.max_consecutive_missed_matches is None


@pytest.mark.parametrize("value", [0, -1])
def test_visual_trajectory_motion_rejects_non_positive_missed_match_limit(
    value: int,
) -> None:
  with pytest.raises(ValueError, match="must be positive"):
    rpc_api.VisualTrajectoryMotionQuery(
        visual_trajectory_name="t", max_consecutive_missed_matches=value
    )


@pytest.mark.parametrize("value", [0.0, -1.0, float("nan"), float("inf")])
def test_visual_trajectory_motion_rejects_bad_go_to_duration(
    value: float,
) -> None:
  with pytest.raises(ValueError, match="go_to_duration must be positive"):
    rpc_api.VisualTrajectoryMotionQuery(
        visual_trajectory_name="t", go_to_duration=value
    )


def test_legacy_visual_trajectory_query_defaults_missed_match_limit() -> None:
  query = object.__new__(rpc_api.VisualTrajectoryMotionQuery)
  query.__setstate__({"visual_trajectory_name": "t"})

  assert query.max_consecutive_missed_matches == (
      rpc_api.DEFAULT_MAX_CONSECUTIVE_MISSED_MATCHES
  )
  assert query.max_consecutive_missed_matches is None
  assert query.go_to_duration is None


@pytest.mark.parametrize(
    "query_cls",
    [
        rpc_api.RenameObjectQuery,
        rpc_api.RenameTrajectoryQuery,
        rpc_api.RenameVisualPoseQuery,
        rpc_api.RenameVisualTrajectoryQuery,
    ],
)
def test_legacy_rename_query_defaults_allow_overwrite_false(
    query_cls: type[_RenameQuery],
) -> None:
  # A rename query from a client predating allow_overwrite arrives with the
  # field absent; it must default to False, not raise AttributeError.
  query = object.__new__(query_cls)
  query.__setstate__({"old_name": "a", "new_name": "b"})

  assert query.allow_overwrite is False


def _legacy_execution_mode_response() -> rpc_api.ExecutionModeQueryResponse:
  """A response as a server predating `available_modes` puts it on the wire.

  Pickle restores instances via __new__ + __setstate__, never __init__, so the
  state dict holds exactly the fields the SENDING side's class declared.
  Building it that way here reproduces the cross-version payload without
  vendoring a copy of the old class.
  """
  response = object.__new__(rpc_api.ExecutionModeQueryResponse)
  response.__setstate__({"current_mode": rpc_api.ExecutionMode.READY})
  return response


def test_legacy_execution_mode_response_defaults_to_every_mode():
  # Field defaults don't run on unpickle, so without __setstate__ the attribute
  # would be missing outright and every reader (the REST adapter included)
  # would raise AttributeError. The documented fallback is the pre-gating
  # behaviour: all modes offered, a doomed teleop request failing server-side
  # as it did before.
  restored = _legacy_execution_mode_response()

  assert restored.available_modes == list(rpc_api.ExecutionMode)


def test_execution_mode_available_modes_survives_pickle_round_trip():
  # A current server's value must pass through untouched — the default must not
  # shadow what was actually sent.
  teach_only = [
      rpc_api.ExecutionMode.STOP,
      rpc_api.ExecutionMode.READY,
      rpc_api.ExecutionMode.TEACH,
  ]
  response = rpc_api.ExecutionModeQueryResponse(
      current_mode=rpc_api.ExecutionMode.READY, available_modes=teach_only
  )

  restored = pickle.loads(pickle.dumps(response))

  assert restored.available_modes == teach_only


def test_empty_available_modes_is_not_mistaken_for_a_legacy_payload():
  # The default is applied on ABSENCE, not falsiness. A truthiness check would
  # promote a genuinely empty set to "every mode available" — re-enabling
  # teleop on precisely the robot that supports none of it.
  response = rpc_api.ExecutionModeQueryResponse(
      current_mode=rpc_api.ExecutionMode.STOP, available_modes=[]
  )

  restored = pickle.loads(pickle.dumps(response))

  assert restored.available_modes == []


def test_ticket_without_a_visual_motion_report_has_none() -> None:
  info = rpc_api.TicketInfo(
      ticket_id="t1",
      status=rpc_api.TicketStatus.COMPLETED,
      behaviour_type="open_gripper",
      created_at=0.0,
  )

  assert info.visual_motion_report is None
  info.result_data = {"peak_applied_force": 1.0}
  assert info.visual_motion_report is None
