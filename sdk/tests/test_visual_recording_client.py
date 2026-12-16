"""Tests for recording visual trajectories around scripted SDK motion."""

import pickle
from typing import Any

import pytest

from r2_labs.sdk import client as sdk_client
from r2_labs.sdk import rpc_api

_PREFIX = "visual_recording."


class _FakeRpcClient:
  """Answers visual_recording.* calls and logs them in order."""

  def __init__(
      self,
      prepare_error: str | None = None,
      stop_error: str | None = None,
      save_error: str | None = None,
      timed_out: bool = False,
  ) -> None:
    self.calls: list[tuple[str, Any]] = []
    self._replies: dict[str, Any] = {
        "prepare": rpc_api.PrepareVisualRecordingResponse(error=prepare_error),
        "start": rpc_api.StartVisualRecordingResponse(),
        "stop": rpc_api.StopVisualRecordingResponse(
            error=stop_error, frame_count=5
        ),
        "get_state": rpc_api.VisualRecordingStateResponse(
            is_recording=False,
            sample_count=5,
            elapsed_seconds=0.4,
            timed_out=timed_out,
        ),
        "save": rpc_api.SaveVisualRecordingResponse(error=save_error),
    }

  @property
  def fn_names(self) -> list[str]:
    return [fn_name.removeprefix(_PREFIX) for fn_name, _ in self.calls]

  def query_for(self, fn_name: str) -> Any:
    return next(q for name, q in self.calls if name == _PREFIX + fn_name)

  def __call__(
      self,
      fn_name: str,
      data: bytes | None = None,
      timeout: int | None = None,
  ) -> bytes:
    del timeout
    self.calls.append((fn_name, pickle.loads(data) if data else None))
    return pickle.dumps(self._replies[fn_name.removeprefix(_PREFIX)])


def _recording_client(
    rpc_client: _FakeRpcClient,
) -> sdk_client.VisualRecordingClient:
  return sdk_client.VisualRecordingClient(rpc_client)  # type: ignore[arg-type]


def test_record_saves_the_block_on_a_clean_exit() -> None:
  rpc = _FakeRpcClient()
  recording = _recording_client(rpc)

  with recording.record("place", description="demo"):
    rpc.calls.append(("motion", None))

  assert rpc.fn_names == [
      "prepare",
      "start",
      "motion",
      "stop",
      "get_state",
      "save",
  ]
  assert rpc.query_for("prepare").observe_only
  save_query = rpc.query_for("save")
  assert (save_query.name, save_query.description) == ("place", "demo")
  assert not save_query.allow_overwrite


def test_record_stops_without_saving_when_the_block_raises() -> None:
  rpc = _FakeRpcClient()

  with pytest.raises(ValueError, match="boom"):
    with _recording_client(rpc).record("place"):
      raise ValueError("boom")

  assert rpc.fn_names == ["prepare", "start", "stop"]


def test_record_stops_when_the_block_is_interrupted() -> None:
  rpc = _FakeRpcClient()

  with pytest.raises(KeyboardInterrupt):
    with _recording_client(rpc).record("place"):
      raise KeyboardInterrupt

  assert rpc.fn_names == ["prepare", "start", "stop"]


def test_record_refused_prepare_never_runs_the_block() -> None:
  rpc = _FakeRpcClient(prepare_error="recording already in progress")
  ran_block = False

  with pytest.raises(RuntimeError, match="already in progress"):
    with _recording_client(rpc).record("place"):
      ran_block = True

  assert not ran_block
  assert rpc.fn_names == ["prepare"]


def test_record_fails_when_no_frames_were_recorded() -> None:
  rpc = _FakeRpcClient(stop_error="no frames recorded")

  with pytest.raises(RuntimeError, match="no frames recorded"):
    with _recording_client(rpc).record("place"):
      pass

  assert "save" not in rpc.fn_names


def test_record_fails_without_saving_when_it_timed_out() -> None:
  rpc = _FakeRpcClient(timed_out=True)

  with pytest.raises(RuntimeError, match="timeout"):
    with _recording_client(rpc).record("place", timeout_seconds=1.0):
      pass

  assert "save" not in rpc.fn_names


def test_record_reports_a_refused_save() -> None:
  rpc = _FakeRpcClient(save_error="visual trajectory 'place' already exists")

  with pytest.raises(RuntimeError, match="already exists"):
    with _recording_client(rpc).record("place"):
      pass
