"""Run ordinary Python commands over one asynchronous cell connection.

Scripts are local, trusted Python programs, not a sandbox. The CLI injects a
``robot`` instance; its blocking calls keep the network event loop responsive.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import pathlib
import sys
import threading
import types
import typing
from dataclasses import dataclass

from .cell import CellSession
from .session import ControlsError

_Result = typing.TypeVar("_Result")


@dataclass(frozen=True)
class Script:
    """A compiled file whose syntax was checked before connecting to a cell."""

    path: pathlib.Path
    code: types.CodeType
    arguments: tuple[str, ...] = ()

    @classmethod
    def load(cls, filename: str, arguments: typing.Sequence[str] = ()) -> Script:
        path = pathlib.Path(filename).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"Python script not found: {filename}")
        # Compile bytes to honor a Python encoding declaration. Execute this
        # exact code later, rather than rereading a changed file after admission.
        code = compile(path.read_bytes(), str(path), "exec")
        return cls(path, code, tuple(arguments))


class ScriptStopped(BaseException):
    """Unblock a script when its runner ends, without permitting another command."""


class Robot:
    """Synchronous commands supplied as ``robot`` by ``worldcompute run``.

    Call these from the script's main thread. Each move waits for confirmed
    completion through the existing CellSession, using the same control claim.
    """

    def __init__(self, cell: CellSession, loop: asyncio.AbstractEventLoop) -> None:
        self._cell = cell
        self._loop = loop
        self._lock = threading.Lock()
        self._accepting = True
        self._thread_id: int | None = None
        self._pending: concurrent.futures.Future[typing.Any] | None = None
        self._tasks: set[asyncio.Task[typing.Any]] = set()

    def _call(self, operation: typing.Callable[[], typing.Awaitable[_Result]]) -> _Result:
        with self._lock:
            if not self._accepting:
                raise ScriptStopped("The script's control session has ended")
            if threading.get_ident() != self._thread_id:
                raise ControlsError("Call robot commands from the script's main thread")
            future = asyncio.run_coroutine_threadsafe(self._invoke(operation), self._loop)
            self._pending = future
        try:
            return future.result()
        except concurrent.futures.CancelledError:
            raise ScriptStopped("The script was stopped") from None
        finally:
            with self._lock:
                if self._pending is future:
                    self._pending = None

    async def _invoke(self, operation: typing.Callable[[], typing.Awaitable[_Result]]) -> _Result:
        task = asyncio.current_task()
        assert task is not None
        # This guard also covers a callback queued just before shutdown, which
        # has not yet entered the event loop when aclose snapshots active tasks.
        with self._lock:
            if not self._accepting:
                raise asyncio.CancelledError
            self._tasks.add(task)
        try:
            return await operation()
        finally:
            self._tasks.discard(task)

    async def aclose(self) -> None:
        """Revoke script calls and finish cancellation before the session closes."""
        with self._lock:
            self._accepting = False
            pending = self._pending
            tasks = tuple(self._tasks)
        if pending is not None:
            pending.cancel()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def move_joints(self, positions: typing.Sequence[float], *, degrees: bool = False,
                    duration_s: float = 2, timeout: float = 30) -> dict[str, typing.Any]:
        """Move six absolute joints, wait for arrival, and keep the target held."""
        return self._call(lambda: self._cell.move_joints(
            positions, degrees=degrees, duration_s=duration_s, timeout=timeout))

    def move_gripper(self, opening: float, *, duration_s: float = 1,
                     timeout: float = 30) -> dict[str, typing.Any]:
        """Move the gripper to 0–1 opening and wait for confirmed arrival."""
        return self._call(lambda: self._cell.move_gripper(opening, duration_s=duration_s, timeout=timeout))

    def move_to_pose(self, name: str, *, duration_s: float = 2,
                     timeout: float = 30) -> dict[str, typing.Any]:
        """Return to saved measured joints and gripper, then keep holding."""
        return self._call(lambda: self._cell.move_to_pose(name, duration_s=duration_s, timeout=timeout))

    def save_pose(self, name: str) -> dict[str, typing.Any]:
        """Save the current measured pose; existing names are not overwritten."""
        return self._call(lambda: self._cell.save_pose(name))

    def poses(self) -> list[str]:
        """List saved pose names."""
        return self._call(self._cell.poses)

    def get_pose(self, name: str) -> dict[str, typing.Any]:
        """Read a saved pose without moving."""
        return self._call(lambda: self._cell.get_pose(name))

    def status(self) -> dict[str, typing.Any]:
        """Read current feedback and its freshness."""
        return self._call(self._cell.status)

    def info(self) -> dict[str, typing.Any]:
        """Read connected-device metadata."""
        return self._call(self._cell.info)

    def hold(self) -> dict[str, typing.Any]:
        """Hold the currently measured pose; moves already retain their target."""
        return self._call(self._cell.hold)

    def gravity(self) -> dict[str, typing.Any]:
        """Switch the connected cell to its native gravity mode."""
        return self._call(self._cell.gravity)

    def zero_torque(self) -> dict[str, typing.Any]:
        """Switch the connected cell to its native zero-torque mode."""
        return self._call(self._cell.zero_torque)


async def run_script(script: Script, cell: CellSession) -> None:
    """Execute a script once, returning or raising only after command cleanup.

    Sibling imports work as for ``python file.py``; the working directory stays
    unchanged. ``sys.argv`` contains the filename and arguments after ``--``.
    Arbitrary user code cannot be forcibly killed in a thread, so the worker is
    a daemon: interrupting a sleeping or busy script does not prevent CLI exit.
    Its robot facade is revoked before cleanup, even if user code catches errors.
    """
    loop = asyncio.get_running_loop()
    robot = Robot(cell, loop)
    finished: asyncio.Future[BaseException | None] = loop.create_future()
    previous_argv, previous_path = sys.argv, sys.path[:]
    previous_main = sys.modules.get("__main__")
    module = types.ModuleType("__main__")
    module.__dict__.update(__file__=str(script.path), __package__=None, __spec__=None, robot=robot)
    sys.argv = [str(script.path), *script.arguments]
    sys.path.insert(0, str(script.path.parent))
    sys.modules["__main__"] = module

    def complete(error: BaseException | None) -> None:
        if not finished.done():
            finished.set_result(error)

    def worker() -> None:
        robot._thread_id = threading.get_ident()
        error = None
        try:
            exec(script.code, module.__dict__)
        except BaseException as caught:
            error = caught
        finally:
            try:
                loop.call_soon_threadsafe(complete, error)
            except RuntimeError:
                pass  # The interrupted CLI already shut its event loop down.

    thread = threading.Thread(target=worker, name="worldcompute-script", daemon=True)
    try:
        thread.start()
        error = await finished
        if error is not None:
            raise error
    finally:
        await robot.aclose()
        sys.argv, sys.path = previous_argv, previous_path
        if previous_main is None:
            sys.modules.pop("__main__", None)
        else:
            sys.modules["__main__"] = previous_main
