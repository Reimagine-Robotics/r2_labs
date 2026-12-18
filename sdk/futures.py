"""Futures and the executor that runs robot behaviours one at a time."""

import threading
import weakref
from concurrent.futures import (
    ALL_COMPLETED,
    FIRST_COMPLETED,
    FIRST_EXCEPTION,
    Executor,
    Future,
    ThreadPoolExecutor,
    as_completed,
    wait,
)
from typing import Any, Callable, TypeVar

_T = TypeVar("_T")


class CancellableFuture(Future[_T]):
  """Future with an optional cancellation hook.

  When cancelled, invokes the callback before the standard cancel logic.
  """

  def __init__(self, cancel_callback: Callable[[], None] | None = None):
    """Initialize the future.

    Args:
      cancel_callback: Optional callback invoked when cancel() is called.
    """
    super().__init__()
    self._cancel_callback = cancel_callback

  def cancel(self) -> bool:
    """Cancel the future and invoke the cancellation callback if set."""
    if self._cancel_callback is not None:
      try:
        self._cancel_callback()
      except Exception:  # pylint: disable=broad-except
        pass
    return super().cancel()


class SingleThreadExecutor(Executor):
  """Executor that runs tasks one at a time, in submission order.

  Its futures are never marked running, so cancel() always succeeds, even while
  the task runs, and whatever the task goes on to produce is discarded. When
  Python exits, tasks that have not started are cancelled rather than started;
  a running task is left to finish.
  """

  def __init__(self) -> None:
    """Initialize the executor with a single worker thread."""
    self._executor: ThreadPoolExecutor = ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="sdk"
    )
    _live_executors.add(self)

  def submit(
      self,
      fn: Callable[..., _T],
      /,
      *args: Any,
      cancel_callback: Callable[[], None] | None = None,
      **kwargs: Any,
  ) -> Future[_T]:
    """Submit a task to run once every earlier task has finished.

    Args:
      fn: The callable to execute.
      *args: Positional arguments for fn.
      cancel_callback: Optional callback invoked if the future is cancelled.
      **kwargs: Keyword arguments for fn.

    Returns:
      A Future that will contain the result of fn(*args, **kwargs).

    Raises:
      RuntimeError: If the executor has been shut down.
    """
    future: Future[_T] = CancellableFuture(cancel_callback=cancel_callback)

    def _cancel_if_dropped(task: Future[None]) -> None:
      # shutdown(cancel_futures=True) drops tasks that have not started.
      if task.cancelled():
        future.cancel()

    task = self._executor.submit(_run_task, future, fn, *args, **kwargs)
    task.add_done_callback(_cancel_if_dropped)
    return future

  def shutdown(  # pylint: disable=redefined-outer-name
      self, wait: bool = True, cancel_futures: bool = False
  ) -> None:
    """Shut down the executor.

    Args:
      wait: If True, block until all tasks complete.
      cancel_futures: If True, cancel pending tasks before shutdown.
    """
    self._executor.shutdown(wait=wait, cancel_futures=cancel_futures)


def _run_task(
    future: Future[_T], fn: Callable[..., _T], /, *args: Any, **kwargs: Any
) -> None:
  """Execute the task and set the result or exception on its future."""
  if future.cancelled():
    return
  try:
    result = fn(*args, **kwargs)
  except BaseException as exc:  # pylint: disable=broad-except
    if not future.cancelled():
      future.set_exception(exc)
  else:
    if not future.cancelled():
      future.set_result(result)


_live_executors: weakref.WeakSet[SingleThreadExecutor] = weakref.WeakSet()


def _cancel_unstarted_tasks() -> None:
  """Cancel every live executor's queued tasks, leaving running ones be."""
  for executor in list(_live_executors):
    executor.shutdown(wait=False, cancel_futures=True)


# Python's exit joins each worker thread only once it has run every queued task,
# and does so before atexit callbacks run. Threading exit hooks run in reverse
# registration order, so this one runs before the hook ThreadPoolExecutor
# registered when it was imported above, and queued tasks never start.
# pylint: disable-next=protected-access
threading._register_atexit(  # pyright: ignore[reportAttributeAccessIssue]
    _cancel_unstarted_tasks
)


__all__ = [
    "ALL_COMPLETED",
    "FIRST_COMPLETED",
    "FIRST_EXCEPTION",
    "Future",
    "SingleThreadExecutor",
    "as_completed",
    "wait",
]
