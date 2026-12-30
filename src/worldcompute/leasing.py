"""Synchronous leased sessions backed by an independently running network loop."""

from __future__ import annotations

import asyncio
import dataclasses
import math
import sys
import threading
import time
import typing
import uuid
import webbrowser
from collections.abc import Iterator, Sequence
from datetime import datetime, timezone
from urllib.parse import urlparse

from .client import WorldCompute
from .resources import Cell, _identifier
from .scripting import Robot, ScriptStopped
from .selection import RuntimeSelection, validate_lease_binding, validate_runtime_grant
from .session import ControlsError

_STATES = frozenset({"queued", "preparing", "ready", "releasing", "released", "expired", "failed"})
_ACTIVE = frozenset({"queued", "preparing", "ready"})
_TERMINAL = frozenset({"released", "expired", "failed"})
_POLL_INTERVAL = 0.5
_CLEANUP_TIMEOUT = 30.0
_Result = typing.TypeVar("_Result")


def _positive(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError(f"{label} must be positive and finite")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError(f"{label} must be positive and finite") from None
    if not math.isfinite(result) or result <= 0:
        raise ValueError(f"{label} must be positive and finite")
    return result


@dataclasses.dataclass(frozen=True)
class _View:
    state: str
    reason: str | None
    selection: RuntimeSelection | None
    component_id: str
    playground_url: str
    expires_at: datetime
    renew_after_s: float
    generation: int
    viewer_connected: bool

    @classmethod
    def parse(cls, data: dict[str, typing.Any], session: LeasedSession) -> _View:
        invalid = ControlsError("Cell broker returned an invalid or mismatched leased session")
        expected = {"schema_version", "id", "state", "reason", "selection", "robots", "playground_url",
                    "expires_at", "renew_after_s", "generation", "viewer_connected"}
        if (set(data) != expected or type(data["schema_version"]) is not int or data["schema_version"] != 1
                or data["id"] != session.id or not isinstance(data["state"], str)
                or data["state"] not in _STATES
                or (data["reason"] is not None and not isinstance(data["reason"], str))
                or type(data["generation"]) is not int or not 0 <= data["generation"] <= 2**53 - 1
                or type(data["viewer_connected"]) is not bool):
            raise invalid
        roles = data["robots"]
        if (not isinstance(roles, list) or len(roles) != 1 or not isinstance(roles[0], dict)
                or set(roles[0]) != {"name", "kind", "component_id"}
                or roles[0]["name"] != session._cell.robots[0].name or roles[0]["kind"] != "yam"):
            raise invalid
        try:
            component = _identifier(roles[0]["component_id"], "component_id")
            parsed = urlparse(data["playground_url"])
            origin = urlparse(session._cell.broker_url)
            if (parsed.scheme != "https" or parsed.netloc != origin.netloc
                    or parsed.path != f"/playground/sessions/{session.id}"
                    or parsed.username or parsed.password or parsed.query or parsed.fragment):
                raise invalid
            expires = datetime.fromisoformat(data["expires_at"].replace("Z", "+00:00"))
            if expires.tzinfo is None:
                raise invalid
            renewal = _positive(data["renew_after_s"], "renew_after_s")
            if renewal > session._ttl_s:
                raise invalid
            selected = data["selection"]
            selection = RuntimeSelection(**selected) if isinstance(selected, dict) else None
            if selected is not None and selection is None:
                raise invalid
        except (ValueError, TypeError, AttributeError, KeyError):
            raise invalid from None
        if selection is not None and (
                selection.host_id != session._cell.host_id or selection.cell_id != session._cell.cell_id
                or selection.configuration_id != session._cell.configuration_id
                or selection.target_id != session._target):
            raise invalid
        if data["state"] == "ready" and (selection is None or data["generation"] <= 0):
            raise invalid
        if data["state"] in _ACTIVE and expires <= datetime.now(timezone.utc):
            raise ControlsError("The cell lease has expired")
        return cls(data["state"], data["reason"], selection, component, data["playground_url"],
                   expires, renewal, data["generation"], data["viewer_connected"])


class RobotHandles(Sequence[Robot]):
    """Ordered robot handles with stable role lookup, such as ``robots['arm']``."""

    def __init__(self, names: Sequence[str], robots: Sequence[Robot]) -> None:
        self._names = tuple(names)
        self._robots = tuple(robots)

    @typing.overload
    def __getitem__(self, key: int | str) -> Robot: ...

    @typing.overload
    def __getitem__(self, key: slice) -> tuple[Robot, ...]: ...

    def __getitem__(self, key: int | str | slice) -> Robot | tuple[Robot, ...]:
        if isinstance(key, str):
            try:
                return self._robots[self._names.index(key)]
            except ValueError:
                raise KeyError(key) from None
        return self._robots[key]

    def __len__(self) -> int:
        return len(self._robots)

    def __iter__(self) -> Iterator[Robot]:
        return iter(self._robots)

    @property
    def names(self) -> tuple[str, ...]:
        return self._names


class _LeaseRobot(Robot):
    def __init__(self, owner: LeasedSession, cell: typing.Any, loop: asyncio.AbstractEventLoop) -> None:
        super().__init__(cell, loop)
        self._owner = owner
        self._thread_id = owner._caller_thread

    def _call(self, operation: typing.Callable[[], typing.Awaitable[_Result]]) -> _Result:
        self._owner._check_usable()
        try:
            return super()._call(operation)
        except ScriptStopped:
            self._owner._check_usable()
            raise


class _NetworkLoop:
    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self._started = threading.Event()
        self.thread = threading.Thread(target=self._run, name="worldcompute-lease", daemon=True)

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._started.set()
        try:
            self.loop.run_forever()
        finally:
            tasks = asyncio.all_tasks(self.loop)
            for task in tasks:
                task.cancel()
            if tasks:
                try:
                    self.loop.run_until_complete(asyncio.wait_for(
                        asyncio.gather(*tasks, return_exceptions=True), timeout=2))
                except asyncio.TimeoutError:
                    pass
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.close()

    def start(self) -> None:
        self.thread.start()
        self._started.wait()

    def run(self, operation: typing.Coroutine[typing.Any, typing.Any, _Result],
            *, timeout: float | None = None) -> _Result:
        future = asyncio.run_coroutine_threadsafe(operation, self.loop)
        try:
            return future.result(timeout=timeout)
        except BaseException:
            future.cancel()
            raise

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(timeout=5)


class LeasedSession:
    """One context-managed simulation reservation and its synchronous robots.

    Create this with ``Cell(...).lease()``. Network I/O and lease renewal run on
    their own event loop while ordinary Python commands use the caller thread.
    Neither lost commands nor allocation requests are automatically replayed.
    """

    def __init__(self, cell: Cell, *, target: str, timeout: float, ttl_s: int) -> None:
        if target != "simulation":
            raise ValueError("Only simulation leases are supported")
        self._timeout = _positive(timeout, "timeout")
        if type(ttl_s) is not int or not 30 <= ttl_s <= 120:
            raise ValueError("ttl_s must be an integer between 30 and 120")
        self._ttl_s = ttl_s
        self._cell = cell
        self._target = target
        self._id = str(uuid.uuid4())
        self._view: _View | None = None
        self._client: WorldCompute | None = None
        self._network: _NetworkLoop | None = None
        self._transport: typing.Any = None
        self._connection: typing.Any = None
        self._robot: _LeaseRobot | None = None
        self._robots: RobotHandles | None = None
        self._renewal: asyncio.Task[None] | None = None
        self._grant_lock: asyncio.Lock | None = None
        self._failure: Exception | None = None
        self._entered = False
        self._closed = False
        self._create_attempted = False
        self._caller_thread: int | None = None

    @property
    def id(self) -> str:
        """The immutable client-known session identifier."""
        return self._id

    @property
    def playground_url(self) -> str:
        if self._view is None:
            raise ControlsError("Enter the leased session before accessing its playground")
        return self._view.playground_url

    @property
    def selection(self) -> RuntimeSelection:
        if self._view is None or self._view.selection is None:
            raise ControlsError("The leased simulation is not ready")
        return self._view.selection

    @property
    def robots(self) -> RobotHandles:
        self._check_usable()
        assert self._robots is not None
        return self._robots

    def _check_usable(self) -> None:
        if self._failure is not None:
            raise ControlsError("The leased session ended; no further commands can be sent") from self._failure
        if self._closed or self._robots is None:
            raise ControlsError("The leased session is not active")

    def _accept_view(self, data: dict[str, typing.Any]) -> _View:
        view = _View.parse(data, self)
        previous = self._view
        if previous is not None:
            if (view.playground_url != previous.playground_url or view.component_id != previous.component_id
                    or (previous.generation > 0 and view.generation != previous.generation)
                    or (previous.selection is not None and view.selection != previous.selection)):
                raise ControlsError("The leased session changed its robot, generation, or runtime")
        self._view = view
        return view

    def _require_active(self, view: _View) -> None:
        if view.state not in _ACTIVE:
            raise ControlsError(f"The leased session is {view.state}")

    async def _request(self, method: str, suffix: str = "", body: dict | None = None) -> dict:
        assert self._client is not None
        return await self._client._broker_request(method, f"/v2/sessions/{self.id}{suffix}", body)

    async def _access(self) -> tuple[dict, dict]:
        grant = await self._request("POST", "/access", {"access": "control"})
        lease = validate_lease_binding(grant.get("lease"))
        assert self._view is not None
        if (lease["session_id"] != self.id or lease["generation"] != self._view.generation
                or lease["expires_at"] > self._view.expires_at.timestamp()):
            raise ControlsError("Cell broker returned a mismatched session lease")
        validate_runtime_grant(grant, self.selection, "control", lease=lease)
        if grant["livekit"]["identity"] != f"wc-operator-session-{self.id}":
            raise ControlsError("Cell broker returned a mismatched session controller")
        return grant, lease

    async def _start(self) -> None:
        self._grant_lock = asyncio.Lock()
        self._client = WorldCompute(broker_url=self._cell.broker_url)
        await self._client.__aenter__()
        await self._client.login()
        self._create_attempted = True
        data = await self._client._broker_request("POST", "/v2/sessions", {
            "host_id": self._cell.host_id, "cell_id": self._cell.cell_id,
            "configuration_id": self._cell.configuration_id, "target_id": self._target,
            "robots": [{"name": role.name, "kind": "yam"} for role in self._cell.robots],
            "ttl_s": self._ttl_s,
        }, idempotency_key=self.id)
        view = self._accept_view(data)
        print(f"Session {self.id}: {view.state}\nPlayground: {view.playground_url}", flush=True)
        self._require_active(view)
        self._renewal = asyncio.create_task(self._maintain(), name="worldcompute-lease-renewal")
        deadline = time.monotonic() + self._timeout
        while view.state != "ready":
            if self._failure is not None:
                raise self._failure
            if time.monotonic() >= deadline:
                raise ControlsError("Timed out waiting for the leased simulation to become ready")
            await asyncio.sleep(min(_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
            async with self._grant_lock:
                view = self._accept_view(await self._request("GET"))
            self._require_active(view)
        async with self._grant_lock:
            if self._failure is not None:
                raise self._failure
            grant, lease = await self._access()
            self._connection = self._client._connect_runtime_grant(grant, self.selection, "control", lease=lease)
            self._transport = await self._connection.__aenter__()
            if (await self._transport.status()).get("fresh") is not True:
                raise ControlsError("The leased simulation returned stale feedback")
            self._robot = _LeaseRobot(self, self._transport, asyncio.get_running_loop())
            self._robots = RobotHandles([role.name for role in self._cell.robots], [self._robot])

    async def _maintain(self) -> None:
        try:
            while True:
                assert self._view is not None and self._grant_lock is not None
                remaining = self._view.expires_at.timestamp() - datetime.now(timezone.utc).timestamp()
                delay = min(self._view.renew_after_s, max(0.0, remaining / 2))
                await asyncio.sleep(delay)
                async with self._grant_lock:
                    view = self._accept_view(await self._request("POST", "/renew", {}))
                    self._require_active(view)
                    if self._transport is not None:
                        grant, lease = await self._access()
                        self._transport._refresh_lease_permission(grant, lease)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._failure = error
            if self._robot is not None:
                await self._robot.aclose()
            await self._disconnect()

    async def _disconnect(self) -> None:
        if self._connection is not None:
            connection, self._connection = self._connection, None
            try:
                await asyncio.wait_for(connection.__aexit__(None, None, None), timeout=15)
            finally:
                self._transport = None

    async def _close(self) -> None:
        errors: list[BaseException] = []
        if self._renewal is not None:
            self._renewal.cancel()
            await asyncio.gather(self._renewal, return_exceptions=True)
        if self._robot is not None:
            await self._robot.aclose()
        try:
            await self._disconnect()
        except Exception as error:
            errors.append(error)
        if self._create_attempted and self._client is not None:
            try:
                result = await self._request("DELETE")
                deadline = time.monotonic() + 10
                while result.get("id") == self.id and result.get("state") == "releasing":
                    if time.monotonic() >= deadline:
                        raise ControlsError("The broker has not confirmed lease release")
                    await asyncio.sleep(_POLL_INTERVAL)
                    result = await self._request("GET")
                if (type(result.get("schema_version")) is not int or result.get("schema_version") != 1
                        or result.get("id") != self.id or result.get("state") not in _TERMINAL):
                    raise ControlsError("The broker did not confirm lease release")
            except Exception as error:
                errors.append(error)
        if self._client is not None:
            try:
                await self._client.__aexit__(None, None, None)
            except Exception as error:
                errors.append(error)
        if errors:
            raise ControlsError("Session cleanup could not be confirmed; the lease will expire") from errors[0]

    def __enter__(self) -> LeasedSession:
        if self._entered:
            raise ControlsError("A leased session context can only be entered once")
        self._entered = True
        self._caller_thread = threading.get_ident()
        self._network = _NetworkLoop()
        self._network.start()
        try:
            self._network.run(self._start())
            if self._cell.playground:
                self.open_playground(wait=True, timeout=self._timeout)
        except BaseException:
            self._finish(preserve_error=True)
            raise
        return self

    def _finish(self, *, preserve_error: bool) -> None:
        self._closed = True
        assert self._network is not None
        try:
            self._network.run(self._close(), timeout=_CLEANUP_TIMEOUT)
        except BaseException:
            if not preserve_error:
                raise
            print("Session cleanup was not confirmed; the server lease remains bounded by expiry.", file=sys.stderr)
        finally:
            self._network.stop()

    def __exit__(self, exc_type: typing.Any, exc: typing.Any, traceback: typing.Any) -> None:
        self._finish(preserve_error=exc_type is not None)
        if exc_type is None and self._failure is not None:
            raise ControlsError("The lease ended before the session completed") from self._failure

    def open_playground(self, *, wait: bool = True, timeout: float = 120) -> str:
        """Open this session's observer page, optionally waiting for its camera.

        The browser uses its own authenticated observer access. Opening it never
        transfers control away from Python. Waiting has a bounded timeout and
        never starts a trajectory by itself.
        """
        self._check_usable()
        if type(wait) is not bool:
            raise ValueError("wait must be a boolean")
        timeout = _positive(timeout, "timeout")
        webbrowser.open(self.playground_url, new=2)
        if wait:
            assert self._network is not None
            self._network.run(self._wait_for_viewer(timeout))
        return self.playground_url

    async def _wait_for_viewer(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        while True:
            self._check_usable()
            assert self._grant_lock is not None
            async with self._grant_lock:
                view = self._accept_view(await self._request("GET"))
            self._require_active(view)
            if view.viewer_connected:
                return
            if time.monotonic() >= deadline:
                raise ControlsError("Timed out waiting for the playground observer; no trajectory was started")
            await asyncio.sleep(min(_POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
