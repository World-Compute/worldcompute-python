"""Exact-runtime camera frames with native frame-ID/metadata correspondence."""

from __future__ import annotations

import asyncio
import collections
import copy
import dataclasses
import json
import math
import re
import time
import typing
from datetime import datetime, timezone

from .selection import RuntimeSelection
from .session import ControlsError

TOPIC = "wc.camera.frame.v1"
_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}")
_REVISION = re.compile(r"sha256:[a-f0-9]{64}")
_MAX_PACKET = 12_000


@dataclasses.dataclass(frozen=True)
class CameraFrame:
    """Decoded RGB24 pixels and metadata from the exact same encoded frame."""

    width: int
    height: int
    data: bytes
    metadata: dict[str, typing.Any]
    frame_id: int
    capture_timestamp_us: int


def validate_description(value: typing.Any, selection: RuntimeSelection, camera_id: str) -> dict[str, typing.Any]:
    if (not isinstance(value, dict) or type(value.get("schema_version")) is not int
            or value["schema_version"] != 1 or value.get("selection") != selection.to_dict()
            or value.get("camera_id") != camera_id or value.get("runtime_id") != selection.runtime_id
            or value.get("track_name") != "wc.camera." + camera_id
            or not isinstance(value.get("track_sid"), str) or not value["track_sid"]
            or value.get("world_id") != selection.runtime_id
            or value.get("pixel_format") != "rgb24"
            or any(not _REVISION.fullmatch(str(value.get(key, ""))) for key in ("camera_revision", "model_revision"))):
        raise ControlsError("Camera descriptor does not match the admitted runtime")
    for key, maximum in (("width", 1920), ("height", 1080)):
        if type(value.get(key)) is not int or not 1 <= value[key] <= maximum:
            raise ControlsError("Invalid camera dimensions")
    fps = value.get("fps")
    if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not math.isfinite(fps) or not 0 < fps <= 60:
        raise ControlsError("Invalid camera frame rate")
    return copy.deepcopy(value)


class FrameMatcher:
    """Bounded unordered join of decoded video and its authenticated sidecar.

    At most four unmatched decoded frames and 32 small metadata records are
    retained for two seconds. A late frame can never replace a newer delivered
    frame. Neither packet arrival order nor an RTP timestamp is used as identity.
    """

    def __init__(self, description: dict[str, typing.Any], selection: RuntimeSelection,
                 *, clock: typing.Callable[[], float] = time.monotonic) -> None:
        self.description, self.selection, self.clock = description, selection, clock
        self.frames: collections.OrderedDict[tuple[int, int], tuple[float, bytes, int, int]] = collections.OrderedDict()
        self.records: collections.OrderedDict[tuple[int, int], tuple[float, dict[str, typing.Any]]] = collections.OrderedDict()
        self.last_id = 0
        self.dropped = 0

    def _trim(self) -> None:
        now = self.clock()
        for values, maximum in ((self.frames, 4), (self.records, 32)):
            for key, entry in tuple(values.items()):
                if now - entry[0] > 2 or key[0] <= self.last_id:
                    values.pop(key, None)
                    self.dropped += 1
            while len(values) > maximum:
                values.popitem(last=False)
                self.dropped += 1

    @staticmethod
    def _key(frame_id: typing.Any, timestamp: typing.Any) -> tuple[int, int] | None:
        if type(frame_id) is not int or not 1 <= frame_id <= 0xFFFFFFFF or type(timestamp) is not int or timestamp < 0:
            return None
        return frame_id, timestamp

    def packet(self, payload: bytes, *, participant_identity: str, station: str) -> CameraFrame | None:
        self._trim()
        if participant_identity != station or len(payload) > _MAX_PACKET:
            self.dropped += 1
            return None
        try:
            value = json.loads(payload)
            if (not isinstance(value, dict) or type(value.get("schema_version")) is not int
                    or value["schema_version"] != 1 or value.get("selection") != self.selection.to_dict()
                    or value.get("track_sid") != self.description["track_sid"]):
                raise ValueError
            key = self._key(value.get("frame_id"), value.get("capture_timestamp_us"))
            metadata = value.get("metadata")
            if key is None or key[0] <= self.last_id or not isinstance(metadata, dict):
                raise ValueError
            for field in ("runtime_id", "world_id", "model_revision", "camera_id", "camera_revision"):
                if metadata.get(field) != self.description[field]:
                    raise ValueError
            for field in ("frame_sequence", "snapshot_step", "reset_epoch", "captured_unix_ns", "captured_monotonic_ns", "rendered_unix_ns"):
                if type(metadata.get(field)) is not int or metadata[field] < 0:
                    raise ValueError
            if metadata["captured_unix_ns"] // 1000 != key[1]:
                raise ValueError
            sim_time = metadata.get("simulation_time_s")
            if isinstance(sim_time, bool) or not isinstance(sim_time, (int, float)) or not math.isfinite(sim_time) or sim_time < 0:
                raise ValueError
        except (ValueError, TypeError, KeyError, UnicodeError):
            self.dropped += 1
            return None
        self.records[key] = (self.clock(), metadata)
        self._trim()
        return self._match(key)

    def video(self, frame_id: typing.Any, capture_timestamp_us: typing.Any,
              width: int, height: int, data: bytes) -> CameraFrame | None:
        self._trim()
        key = self._key(frame_id, capture_timestamp_us)
        if (key is None or key[0] <= self.last_id or width != self.description["width"]
                or height != self.description["height"] or len(data) != width * height * 3):
            self.dropped += 1
            return None
        self.frames[key] = (self.clock(), data, width, height)
        self._trim()
        return self._match(key)

    def _match(self, key: tuple[int, int]) -> CameraFrame | None:
        if key not in self.frames or key not in self.records:
            return None
        _, data, width, height = self.frames.pop(key)
        _, metadata = self.records.pop(key)
        self.last_id = key[0]
        self._trim()
        return CameraFrame(width, height, data, copy.deepcopy(metadata), key[0], key[1])


class CameraStream:
    """One explicitly subscribed video publication owned by a CellSession."""

    def __init__(self, session: typing.Any, camera_id: str, *, rtc_module: typing.Any = None) -> None:
        if not isinstance(camera_id, str) or not _ID.fullmatch(camera_id):
            raise ValueError("Invalid camera ID")
        if session.selection is None or session._room is None:
            raise ControlsError("Camera viewing requires an exact runtime connection")
        self.session, self.camera_id = session, camera_id
        self._room, self._rtc = session._room, rtc_module
        self.description: dict[str, typing.Any] | None = None
        self._matcher: FrameMatcher | None = None
        self._publication: typing.Any = None
        self._stream: typing.Any = None
        self._reader: asyncio.Task[None] | None = None
        self._queue: asyncio.Queue[CameraFrame | None] = asyncio.Queue(maxsize=1)
        self._handlers: list[tuple[str, typing.Callable[..., typing.Any]]] = []
        self._failure: ControlsError | None = None
        self.closed = False
        self.received = 0
        self.consumer_dropped = 0

    def _valid_session(self) -> None:
        if self.closed or self.session.closed or self.session.failure:
            raise ControlsError("Camera session is disconnected or closed")
        if datetime.now(timezone.utc) >= self.session._expires:
            raise ControlsError("Camera permission expired; reconnect explicitly")
        if self._failure:
            raise self._failure

    def _on(self, event: str, callback: typing.Callable[..., typing.Any]) -> None:
        self._room.on(event, callback)
        self._handlers.append((event, callback))

    async def start(self) -> CameraStream:
        self._valid_session()
        if self._reader is not None:
            raise ControlsError("Camera stream already started")
        if self._rtc is None:
            from livekit import rtc
            self._rtc = rtc
        deadline = time.monotonic() + 15
        while True:
            try:
                raw = await self.session._rpc("camera.info", {"camera_id": self.camera_id})
                break
            except ControlsError as error:
                if "camera_unavailable" not in str(error) or time.monotonic() >= deadline:
                    raise
                await asyncio.sleep(.2)
        self.description = validate_description(raw, self.session.selection, self.camera_id)
        self._matcher = FrameMatcher(self.description, self.session.selection)
        self._on("data_received", self._data)
        self._on("participant_disconnected", self._departed)
        self._on("track_unpublished", self._unpublished)
        self._on("disconnected", lambda *_: self._fail("LiveKit disconnected; rediscover explicitly"))
        try:
            participant = self._room.remote_participants.get(self.session.station)
            if participant is None:
                raise ControlsError("Selected runtime left the camera room")
            publications = list(participant.track_publications.values())
            named = [item for item in publications if item.name == self.description["track_name"]]
            if (len(named) != 1 or named[0].sid != self.description["track_sid"]
                    or named[0].kind != self._rtc.TrackKind.KIND_VIDEO):
                raise ControlsError("Camera publication does not match its admitted descriptor")
            self._publication = named[0]
            self._publication.set_subscribed(True)
            deadline = time.monotonic() + 10
            while self._publication.track is None:
                self._valid_session()
                if time.monotonic() >= deadline:
                    raise ControlsError("Camera track subscription timed out")
                await asyncio.sleep(.05)
            self._stream = self._rtc.VideoStream.from_track(track=self._publication.track,
                                                           format=self._rtc.VideoBufferType.RGB24, capacity=1)
            self._reader = asyncio.create_task(self._read())
            return self
        except BaseException:
            await self.aclose()
            raise

    def _data(self, packet: typing.Any) -> None:
        if self.closed or self._matcher is None or packet.topic != TOPIC:
            return
        participant = packet.participant
        identity = participant.identity if participant is not None else ""
        self._deliver(self._matcher.packet(packet.data, participant_identity=identity, station=self.session.station))

    def _departed(self, participant: typing.Any) -> None:
        if participant.identity == self.session.station:
            self._fail("Selected runtime left; rediscover explicitly")

    def _unpublished(self, publication: typing.Any, participant: typing.Any) -> None:
        if (participant.identity == self.session.station and self.description is not None
                and publication.sid == self.description["track_sid"]):
            self._fail("Selected camera publication ended; reconnect explicitly")

    def _fail(self, reason: str) -> None:
        self._failure = ControlsError(reason)
        if self._queue.full():
            self._queue.get_nowait()
        self._queue.put_nowait(None)

    def _deliver(self, frame: CameraFrame | None) -> None:
        if frame is None or self.closed or self._failure:
            return
        self.received += 1
        if self._queue.full():
            self._queue.get_nowait()
            self.consumer_dropped += 1
        self._queue.put_nowait(frame)

    async def _read(self) -> None:
        try:
            async for event in self._stream:
                self._valid_session()
                metadata = event.metadata
                if metadata is None or not metadata.HasField("frame_id") or not metadata.HasField("user_timestamp"):
                    self._matcher.dropped += 1
                    continue
                frame = event.frame
                self._deliver(self._matcher.video(metadata.frame_id, metadata.user_timestamp,
                                                  frame.width, frame.height, bytes(frame.data)))
            self._fail("Camera video ended; reconnect explicitly")
        except asyncio.CancelledError:
            raise
        except Exception:
            self._fail("Camera stream became unavailable; reconnect explicitly")

    @property
    def stats(self) -> dict[str, int]:
        return {"received": self.received, "consumer_dropped": self.consumer_dropped,
                "unmatched_dropped": self._matcher.dropped if self._matcher else 0}

    async def next_frame(self, timeout: float = 5) -> CameraFrame:
        self._valid_session()
        if not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError("Camera timeout must be between zero and 30 seconds")
        try:
            frame = await asyncio.wait_for(self._queue.get(), timeout)
        except asyncio.TimeoutError:
            raise ControlsError("No matched camera frame received; view is unavailable") from None
        self._valid_session()
        if frame is None:
            raise ControlsError("Camera stream ended")
        return frame

    def __aiter__(self) -> CameraStream:
        return self

    async def __anext__(self) -> CameraFrame:
        return await self.next_frame()

    async def aclose(self) -> None:
        if self.closed:
            return
        self.closed = True
        for event, handler in self._handlers:
            self._room.off(event, handler)
        self._handlers.clear()
        if self._publication is not None:
            try:
                self._publication.set_subscribed(False)
            except Exception:
                # A disconnected room may already have disposed the publication;
                # still close its frame reader, buffers and native stream.
                pass
        if self._reader is not None:
            self._reader.cancel()
            try:
                await self._reader
            except asyncio.CancelledError:
                pass
        if self._stream is not None:
            try:
                await asyncio.wait_for(self._stream.aclose(), 3)
            except Exception:
                pass
        while not self._queue.empty():
            self._queue.get_nowait()
        self._queue.put_nowait(None)
        self._matcher = None
