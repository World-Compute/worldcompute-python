"""Exact camera admission and unordered per-frame matching, without networking."""

import asyncio
import copy
from datetime import datetime, timedelta, timezone
import json
import types

import pytest
from livekit import rtc

from worldcompute import ControlsError
from worldcompute.camera import CameraStream, FrameMatcher, TOPIC, validate_description
from worldcompute.cell import CellSession
from test_connect import SELECTION, STATION, grant


DESCRIPTION = {"schema_version": 1, "selection": SELECTION.to_dict(), "camera_id": "overview",
    "camera_revision": "sha256:" + "c" * 64, "model_revision": "sha256:" + "d" * 64,
    "runtime_id": SELECTION.runtime_id, "world_id": SELECTION.runtime_id,
    "track_name": "wc.camera.overview", "track_sid": "TR_camera", "width": 2, "height": 2,
    "fps": 15, "pixel_format": "rgb24"}


def packet(frame_id=1, **changes):
    metadata = {key: DESCRIPTION[key] for key in ("camera_id", "camera_revision", "model_revision", "runtime_id", "world_id")}
    metadata.update(frame_sequence=frame_id, snapshot_step=frame_id * 10, reset_epoch=0,
        simulation_time_s=frame_id / 10, captured_unix_ns=frame_id * 100_000,
        captured_monotonic_ns=frame_id * 50_000, rendered_unix_ns=frame_id * 100_000 + 10)
    return {"schema_version": 1, "selection": SELECTION.to_dict(), "track_sid": "TR_camera",
            "frame_id": frame_id, "capture_timestamp_us": frame_id * 100, "metadata": metadata, **changes}


def metadata(matcher, value, identity=STATION):
    return matcher.packet(json.dumps(value).encode(), participant_identity=identity, station=STATION)


@pytest.mark.parametrize("first", ["video", "metadata"])
def test_frames_match_native_id_and_timestamp_in_either_arrival_order(first):
    matcher = FrameMatcher(DESCRIPTION, SELECTION)
    pixels = b"\xff\x80\x00" * 4
    calls = [lambda: matcher.video(1, 100, 2, 2, pixels), lambda: metadata(matcher, packet())]
    if first == "metadata":
        calls.reverse()
    assert calls[0]() is None
    result = calls[1]()
    assert result.data == pixels and result.frame_id == 1 and result.metadata["snapshot_step"] == 10


@pytest.mark.parametrize("changed", ["selection", "track_sid", "camera_revision", "world_id", "runtime_id", "model_revision", "camera_id", "timestamp"])
def test_substitution_or_wrong_timestamp_never_matches(changed):
    value = packet()
    if changed == "selection":
        value["selection"] = {**SELECTION.to_dict(), "runtime_id": "f" * 32}
    elif changed == "track_sid":
        value[changed] = "TR_replacement"
    elif changed == "timestamp":
        value["capture_timestamp_us"] += 1
    else:
        value["metadata"][changed] = "wrong"
    matcher = FrameMatcher(DESCRIPTION, SELECTION)
    assert matcher.video(1, 100, 2, 2, b"x" * 12) is None
    assert metadata(matcher, value) is None
    assert matcher.last_id == 0


def test_unauthenticated_sender_malformed_packets_and_missing_metadata_are_dropped():
    matcher = FrameMatcher(DESCRIPTION, SELECTION)
    assert metadata(matcher, packet(), "another-observer") is None
    for value in (b"not json", b"x" * 12001, b"[]"):
        assert matcher.packet(value, participant_identity=STATION, station=STATION) is None
    for key in (None, True, -1, 2**32):
        assert matcher.video(key, 100, 2, 2, b"x" * 12) is None
    assert matcher.video(1, 100, 2, 2, b"short") is None
    assert not matcher.records and not matcher.frames


def test_pairing_is_bounded_expires_and_never_delivers_older_frame():
    now = [0.0]
    matcher = FrameMatcher(DESCRIPTION, SELECTION, clock=lambda: now[0])
    for frame_id in range(1, 101):
        matcher.video(frame_id, frame_id * 100, 2, 2, b"x" * 12)
    assert len(matcher.frames) == 4
    for frame_id in range(101, 201):
        metadata(matcher, packet(frame_id))
    assert len(matcher.records) == 32
    assert matcher.video(200, 20000, 2, 2, b"x" * 12).frame_id == 200
    assert metadata(matcher, packet(199)) is None
    now[0] = 3
    metadata(matcher, packet(201))
    assert not matcher.frames and len(matcher.records) == 1


@pytest.mark.parametrize("key,value", [("runtime_id", "old"), ("world_id", "other"), ("track_name", "other"), ("track_sid", ""),
    ("width", True), ("height", 2000), ("fps", float("inf")), ("camera_revision", "mutable"), ("pixel_format", "bgr24")])
def test_invalid_or_unbound_descriptor_rejected(key, value):
    with pytest.raises(ControlsError):
        validate_description({**DESCRIPTION, key: value}, SELECTION, "overview")


class Video:
    def __init__(self):
        self.events = asyncio.Queue()
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self.events.get()

    async def aclose(self):
        self.closed = True


class Publication:
    def __init__(self, sid="TR_camera"):
        self.sid, self.name, self.kind = sid, "wc.camera.overview", rtc.TrackKind.KIND_VIDEO
        self.track = object()
        self.subscriptions = []

    def set_subscribed(self, value):
        self.subscriptions.append(value)


class Room:
    def __init__(self):
        self.publication = Publication()
        self.remote_participants = {STATION: types.SimpleNamespace(identity=STATION, track_publications={"TR_camera": self.publication})}
        self.handlers = {}
        self.calls = []

    def on(self, event, callback):
        self.handlers[event] = callback

    def off(self, event, callback):
        assert self.handlers[event] == callback
        del self.handlers[event]

    async def perform_rpc(self, **kwargs):
        value = json.loads(kwargs["payload"])
        self.calls.append(value["operation"])
        assert kwargs["destination_identity"] == STATION and kwargs["method"] == "wc.cell.v2"
        assert value["operation"] == "camera.info"
        return json.dumps({"ok": True, "result": DESCRIPTION})


def setup(monkeypatch):
    room, video = Room(), Video()
    session = CellSession(room, STATION, grant(), selection=SELECTION, room=room)
    monkeypatch.setattr(rtc.VideoStream, "from_track", lambda **kwargs: video)
    return room, video, session


async def emit(room, video, frame_id):
    room.handlers["data_received"](types.SimpleNamespace(topic=TOPIC, participant=types.SimpleNamespace(identity=STATION), data=json.dumps(packet(frame_id)).encode()))
    await video.events.put(types.SimpleNamespace(metadata=rtc.FrameMetadata(frame_id=frame_id, user_timestamp=frame_id * 100),
        frame=types.SimpleNamespace(width=2, height=2, data=b"x" * 12)))
    await asyncio.sleep(0)


async def test_session_camera_is_observe_only_latest_frame_and_cleans_all_resources(monkeypatch):
    room, video, session = setup(monkeypatch)
    async with session.camera("overview") as camera:
        for frame_id in range(1, 4):
            await emit(room, video, frame_id)
        assert (await camera.next_frame()).frame_id == 3
        assert camera.stats == {"received": 3, "consumer_dropped": 2, "unmatched_dropped": 0}
    assert room.calls == ["camera.info"]
    assert room.publication.subscriptions == [True, False]
    assert video.closed and not room.handlers
    assert not session._cameras


@pytest.mark.parametrize("event", ["departed", "unpublished", "disconnected", "expired", "closed"])
async def test_camera_cannot_survive_runtime_track_session_or_permission_end(monkeypatch, event):
    room, video, session = setup(monkeypatch)
    async with session.camera("overview") as camera:
        if event == "departed":
            room.handlers["participant_disconnected"](room.remote_participants[STATION])
        elif event == "unpublished":
            room.handlers["track_unpublished"](room.publication, room.remote_participants[STATION])
        elif event == "disconnected":
            room.handlers["disconnected"]()
        elif event == "expired":
            session._expires = datetime.now(timezone.utc) - timedelta(seconds=1)
        else:
            await session.close()
        with pytest.raises(ControlsError):
            await camera.next_frame(.01)
    assert video.closed and room.publication.subscriptions[-1] is False


async def test_missing_or_duplicate_publication_never_subscribes(monkeypatch):
    room, _, session = setup(monkeypatch)
    room.remote_participants[STATION].track_publications["TR_other"] = Publication("TR_other")
    with pytest.raises(ControlsError, match="publication"):
        async with session.camera("overview"):
            pytest.fail("Wrong camera yielded")
    assert not room.publication.subscriptions and not room.handlers


async def test_native_metadata_missing_or_unmatched_frame_times_out(monkeypatch):
    room, video, session = setup(monkeypatch)
    async with session.camera("overview") as camera:
        await video.events.put(types.SimpleNamespace(metadata=None, frame=types.SimpleNamespace(width=2, height=2, data=b"x" * 12)))
        await asyncio.sleep(0)
        with pytest.raises(ControlsError, match="No matched"):
            await camera.next_frame(.01)
        assert camera.stats["unmatched_dropped"] == 1


async def test_unsubscribe_failure_after_disconnect_still_closes_reader_and_stream(monkeypatch):
    room, video, session = setup(monkeypatch)
    async with session.camera("overview") as camera:
        def gone(_value):
            raise RuntimeError("Publication already disposed")
        room.publication.set_subscribed = gone
    assert camera.closed and video.closed and camera._reader.done()
    assert not room.handlers


def test_legacy_session_has_no_camera_path():
    session = CellSession(object(), "legacy", grant())
    with pytest.raises(ControlsError, match="exact runtime"):
        CameraStream(session, "overview")
