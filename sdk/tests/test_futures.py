"""Tests for the executor that runs SDK behaviours one at a time."""

import os
import pathlib
import subprocess
import sys
import textwrap
import threading
from unittest import mock

import pytest

from r2_labs.sdk import futures as sdk_futures

_TIMEOUT_S = 5.0


def _blocking_task(started: threading.Event, release: threading.Event) -> str:
  started.set()
  assert release.wait(_TIMEOUT_S), "the task was never released"
  return "done"


def test_tasks_run_one_at_a_time_in_submission_order() -> None:
  started, release = threading.Event(), threading.Event()
  ran: list[int] = []

  with sdk_futures.SingleThreadExecutor() as executor:
    executor.submit(_blocking_task, started, release)
    assert started.wait(_TIMEOUT_S), "the first task never started"
    for index in range(3):
      executor.submit(ran.append, index)
    assert not ran
    release.set()

  assert ran == [0, 1, 2]


def test_cancelling_a_queued_task_skips_it() -> None:
  started, release = threading.Event(), threading.Event()
  cancel_callback = mock.Mock()
  queued_task = mock.Mock()

  with sdk_futures.SingleThreadExecutor() as executor:
    running = executor.submit(_blocking_task, started, release)
    assert started.wait(_TIMEOUT_S), "the first task never started"
    queued = executor.submit(queued_task, cancel_callback=cancel_callback)
    assert queued.cancel()
    release.set()

  cancel_callback.assert_called_once_with()
  queued_task.assert_not_called()
  assert running.result() == "done"


def test_cancelling_a_running_task_succeeds_and_discards_its_result() -> None:
  started, release = threading.Event(), threading.Event()
  cancel_callback = mock.Mock()

  with sdk_futures.SingleThreadExecutor() as executor:
    future = executor.submit(
        _blocking_task, started, release, cancel_callback=cancel_callback
    )
    assert started.wait(_TIMEOUT_S), "the task never started"
    assert future.cancel()
    release.set()

  cancel_callback.assert_called_once_with()
  assert future.cancelled()


def test_a_failing_task_raises_from_result() -> None:
  def _fail() -> None:
    raise ValueError("boom")

  with sdk_futures.SingleThreadExecutor() as executor:
    future = executor.submit(_fail)

  with pytest.raises(ValueError, match="boom"):
    future.result()


def test_shutdown_cancelling_futures_cancels_tasks_not_yet_started() -> None:
  started, release = threading.Event(), threading.Event()
  cancel_callback = mock.Mock()
  executor = sdk_futures.SingleThreadExecutor()

  running = executor.submit(_blocking_task, started, release)
  assert started.wait(_TIMEOUT_S), "the first task never started"
  queued = executor.submit(mock.Mock(), cancel_callback=cancel_callback)
  executor.shutdown(wait=False, cancel_futures=True)
  release.set()

  assert queued.cancelled()
  cancel_callback.assert_called_once_with()
  assert running.result(timeout=_TIMEOUT_S) == "done"


def test_a_task_still_queued_when_python_exits_is_cancelled_not_started() -> (
    None
):
  # Interpreter exit can only be observed from outside, so a child process
  # queues a task behind a running one and then fails, as a script would.
  script = textwrap.dedent(
      """
      import threading
      import time

      from r2_labs.sdk import futures

      executor = futures.SingleThreadExecutor()
      started = threading.Event()

      def running_task():
        started.set()
        time.sleep(1.0)
        print("running task finished")

      executor.submit(running_task)
      assert started.wait(5.0)
      executor.submit(
          lambda: print("queued task started"),
          cancel_callback=lambda: print("queued task cancelled"),
      )
      raise RuntimeError("the script failed with a task still queued")
  """
  )

  # The child imports the r2_labs under test, not whichever copy is installed.
  package_parent = pathlib.Path(sdk_futures.__file__).parents[2]
  child = subprocess.run(
      [sys.executable, "-c", script],
      env={
          **os.environ,
          "PYTHONPATH": os.pathsep.join(
              filter(None, [str(package_parent), os.environ.get("PYTHONPATH")])
          ),
      },
      capture_output=True,
      text=True,
      timeout=30.0,
      check=False,
  )

  assert "the script failed" in child.stderr
  assert child.stdout.splitlines() == [
      "queued task cancelled",
      "running task finished",
  ]
