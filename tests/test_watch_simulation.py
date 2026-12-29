"""Source viewer format, local boundary and one-session read-only example."""

from contextlib import asynccontextmanager
import importlib.util
import json
from pathlib import Path
import struct
import sys
import types
import zlib

import httpx
import pytest

from worldcompute.camera import CameraFrame
from test_connect import SELECTION
from test_camera import DESCRIPTION, packet


spec = importlib.util.spec_from_file_location("watch_simulation_example", Path(__file__).parents[1] / "examples/watch_simulation.py")
example = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = example
spec.loader.exec_module(example)


def test_png_encoder_has_exact_top_left_rgb_pixels():
    pixels = bytes(range(12))
    png = example.rgb_png(2, 2, pixels)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    position, compressed = 8, b""
    while position < len(png):
        length = struct.unpack("!I", png[position:position + 4])[0]
        kind = png[position + 4:position + 8]
        data = png[position + 8:position + 8 + length]
        checksum = struct.unpack("!I", png[position + 8 + length:position + 12 + length])[0]
        assert checksum == zlib.crc32(kind + data)
        if kind == b"IDAT":
            compressed += data
        position += length + 12
    assert zlib.decompress(compressed) == b"\x00" + pixels[:6] + b"\x00" + pixels[6:]
    with pytest.raises(ValueError):
        example.rgb_png(2, 2, b"short")


def test_local_viewer_only_serves_fresh_pixels_and_rejects_foreign_origin():
    viewer = example.LocalViewer()
    try:
        assert viewer.server.server_address[0] == "127.0.0.1"
        with httpx.Client(base_url=viewer.url, trust_env=False, timeout=3) as client:
            assert client.get("/state.json").json()["ready"] is False
            assert client.get("/frame.png").status_code == 404
            frame = CameraFrame(2, 2, b"x" * 12, packet()["metadata"], 1, 100)
            viewer.update(frame, example.rgb_png(2, 2, frame.data), {"received": 1, "consumer_dropped": 0})
            assert client.get("/state.json").json()["frame_id"] == 1
            assert client.get("/frame.png?frame_id=1").headers["content-type"] == "image/png"
            assert client.get("/frame.png?frame_id=2").status_code == 409
            for headers in ({"Host": "attacker.test"}, {"Origin": "https://attacker.test"}, {"Sec-Fetch-Site": "cross-site"}):
                assert client.get("/state.json", headers=headers).status_code == 403
            viewer._updated = 0
            assert client.get("/state.json").json()["ready"] is False
            assert client.get("/frame.png").status_code == 404
            page = client.get("/")
            assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
            assert "access_token" not in page.text and "permission" not in page.text
    finally:
        viewer.close()
    assert not viewer.thread.is_alive()


async def test_example_only_observes_selected_camera_and_saves_correlated_output(monkeypatch, tmp_path):
    calls = []
    frame = CameraFrame(2, 2, b"x" * 12, packet()["metadata"], 1, 100)
    class Camera:
        description = DESCRIPTION
        stats = {"received": 1, "consumer_dropped": 0, "unmatched_dropped": 0}
        def __aiter__(self):
            return self
        async def __anext__(self):
            return frame
    class Session:
        @asynccontextmanager
        async def camera(self, camera_id):
            calls.append(("camera", camera_id))
            yield Camera()
    class Client:
        access_token = "test-opaque"
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_): calls.append("client_closed")
        async def discover(self, *, version):
            calls.append(("discovery", version))
            return {}
        @asynccontextmanager
        async def connect(self, selection, *, access):
            calls.append(("connect", selection, access))
            yield Session()
            calls.append("session_closed")
    monkeypatch.setattr(example, "WorldCompute", Client)
    monkeypatch.setattr(example.RuntimeSelection, "from_discovery", lambda *_args, **_kwargs: SELECTION)
    image, metadata = tmp_path / "frame.png", tmp_path / "frame.json"
    await example.main(["--no-viewer", "--frames", "1", "--save-frame", str(image), "--metadata", str(metadata)])
    assert calls == [("discovery", 2), ("connect", SELECTION, "observe"), ("camera", "overview"), "session_closed", "client_closed"]
    saved = json.loads(metadata.read_text())
    assert saved["selection"] == SELECTION.to_dict() and saved["frame_id"] == 1
    assert saved["metadata"]["snapshot_step"] == frame.metadata["snapshot_step"]
    assert image.read_bytes().startswith(b"\x89PNG")
