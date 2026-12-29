"""Watch the exact GPU simulation camera through LiveKit in a local browser."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import struct
import threading
import time
import webbrowser
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
from worldcompute import ControlsError, RuntimeSelection, WorldCompute
from worldcompute._console import livekit_console_logs

_PAGE = '''<!doctype html><html><head><meta charset="utf-8"><title>YAM simulation</title>
<style>body{margin:0;padding:28px;background:#131a21;color:#e4ebef;font:16px system-ui}main{max-width:1000px;margin:auto}h1{font-weight:550;margin:0 0 8px}p{color:#9db1be}img{display:block;width:100%;background:#202d38;border-radius:12px}img[hidden]{display:none}pre{white-space:pre-wrap;color:#bdd5e4;font-size:13px}#state{font-weight:600;color:#71d8b4}#empty{height:300px;display:grid;place-items:center;background:#202d38;border-radius:12px}</style>
</head><body><main><h1>YAM simulation</h1><p>Live view from the selected GPU runtime. This viewer sends no motion.</p><p id="state">Connecting...</p><div id="empty">Waiting for a verified camera frame</div><img id="view" hidden><pre id="info"></pre></main>
<script>
let previous=0,url;
const view=document.querySelector('#view'),empty=document.querySelector('#empty'),state=document.querySelector('#state'),info=document.querySelector('#info');
async function tick(){
  try {
    const response=await fetch('/state.json',{cache:'no-store'}),s=await response.json();
    if(!s.ready){
      view.hidden=true;view.removeAttribute('src');empty.style.display='grid';state.textContent=s.message||'Camera unavailable';
    } else {
      if(s.frame_id!==previous){
        const image=await fetch('/frame.png?frame_id='+s.frame_id,{cache:'no-store'});
        if(!image.ok){setTimeout(tick,10);return;}
        const next=URL.createObjectURL(await image.blob()),decoded=new Image();
        decoded.src=next;await decoded.decode();view.src=next;
        if(url)URL.revokeObjectURL(url);url=next;previous=s.frame_id;
      }
      view.hidden=false;empty.style.display='none';
      state.textContent='Live · '+s.camera_id+' · '+s.width+' × '+s.height;
      info.textContent='Runtime: '+s.runtime_id+'\\nSimulation: '+s.simulation_time_s.toFixed(3)+' s · step '+s.snapshot_step+' · frame '+s.frame_id+'\\nMatched frames: '+s.stats.received+' · viewer drops: '+s.stats.consumer_dropped;
    }
  } catch(e){view.hidden=true;view.removeAttribute('src');empty.style.display='grid';state.textContent='Viewer disconnected';}
  setTimeout(tick,100);
}
tick();
</script></body></html>'''.encode()


def rgb_png(width: int, height: int, pixels: bytes) -> bytes:
    """Encode the received RGB24 frame without an additional image dependency."""
    if len(pixels) != width * height * 3:
        raise ValueError("Invalid RGB frame size")
    def chunk(kind: bytes, value: bytes) -> bytes:
        return struct.pack("!I", len(value)) + kind + value + struct.pack("!I", zlib.crc32(kind + value))
    stride = width * 3
    rows = b"".join(b"\x00" + pixels[offset:offset + stride] for offset in range(0, len(pixels), stride))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows, 2)) + chunk(b"IEND", b"")


class LocalViewer:
    """Loopback-only latest-image display. No credentials reach the HTTP page."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._png: bytes | None = None
        self._updated = 0.0
        self._state: dict = {"ready": False, "message": "Waiting for a verified camera frame"}
        viewer = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.connection.settimeout(2)

            def do_GET(self):
                origin = "http://" + self.headers.get("Host", "")
                if (self.headers.get("Host") != f"127.0.0.1:{viewer.server.server_port}"
                        or self.headers.get("Origin", origin) != origin
                        or self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")):
                    self.send_error(403)
                    return
                with viewer._lock:
                    state = dict(viewer._state)
                    png = viewer._png
                    fresh = time.monotonic() - viewer._updated < 2
                if self.path == "/":
                    content, content_type = _PAGE, "text/html; charset=utf-8"
                elif self.path == "/state.json":
                    if not fresh:
                        state.update(ready=False, message="Camera unavailable — no fresh matched frame")
                    content, content_type = json.dumps(state).encode(), "application/json"
                elif self.path.startswith("/frame.png?frame_id=") and state["ready"] and fresh and png is not None:
                    if self.path != "/frame.png?frame_id=" + str(state["frame_id"]):
                        self.send_error(409, "Frame replaced; read current state again")
                        return
                    content, content_type = png, "image/png"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' blob:; frame-ancestors 'none'")
                self.end_headers()
                try:
                    self.wfile.write(content)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    pass

            def log_message(self, *_args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .1}, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/"

    def update(self, frame, png: bytes, stats: dict) -> None:
        metadata = frame.metadata
        with self._lock:
            self._png, self._updated = png, time.monotonic()
            self._state = {"ready": True, "camera_id": metadata["camera_id"], "runtime_id": metadata["runtime_id"],
                           "width": frame.width, "height": frame.height, "frame_id": frame.frame_id,
                           "simulation_time_s": metadata["simulation_time_s"], "snapshot_step": metadata["snapshot_step"],
                           "stats": dict(stats)}

    def close(self) -> None:
        with self._lock:
            self._png = None
            self._state = {"ready": False, "message": "Viewer disconnected"}
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


def parser() -> argparse.ArgumentParser:
    command = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    command.add_argument("--host", default="gpu-pc")
    command.add_argument("--cell", default="yam-sim")
    command.add_argument("--configuration", default="yam-simulation")
    command.add_argument("--target", default="simulation")
    command.add_argument("--camera", default="overview")
    command.add_argument("--frames", type=int, default=0, help="Exit after this many matched frames; zero watches continuously")
    command.add_argument("--save-frame", type=Path, help="Save the last received frame as PNG")
    command.add_argument("--metadata", type=Path, help="Save the last matching frame metadata and selection as JSON")
    command.add_argument("--no-browser", action="store_true", help="Print the loopback viewer URL without opening it")
    command.add_argument("--no-viewer", action="store_true", help="Receive frames without starting the local browser server")
    command.add_argument("--broker-url")
    command.add_argument("--verbose", action="store_true")
    return command


async def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    if not 0 <= args.frames <= 100_000:
        raise ValueError("--frames must be between zero and 100000")
    viewer = None
    with livekit_console_logs(verbose=args.verbose):
        async with WorldCompute(broker_url=args.broker_url) as wc:
            if not wc.access_token:
                await wc.login(open_browser=not args.no_browser)
            selection = RuntimeSelection.from_discovery(await wc.discover(version=2), host_id=args.host,
                cell_id=args.cell, configuration_id=args.configuration, target_id=args.target)
            print(f"Selected: {selection.host_id}/{selection.cell_id}/{selection.configuration_id}/{selection.target_id}", flush=True)
            print(f"Runtime: {selection.runtime_id}; camera: {args.camera}", flush=True)
            try:
                async with wc.connect(selection, access="observe") as cell:
                    async with cell.camera(args.camera) as camera:
                        if not args.no_viewer:
                            viewer = LocalViewer()
                            print("Viewer: " + viewer.url, flush=True)
                            if not args.no_browser:
                                await asyncio.to_thread(webbrowser.open, viewer.url)
                        count = 0
                        async for frame in camera:
                            count += 1
                            png = await asyncio.to_thread(rgb_png, frame.width, frame.height, frame.data)
                            if viewer:
                                viewer.update(frame, png, camera.stats)
                            if args.save_frame:
                                await asyncio.to_thread(args.save_frame.write_bytes, png)
                            if args.metadata:
                                evidence = {"selection": selection.to_dict(), "description": camera.description,
                                            "frame_id": frame.frame_id, "capture_timestamp_us": frame.capture_timestamp_us,
                                            "metadata": frame.metadata, "received_frames": count, "stats": camera.stats}
                                await asyncio.to_thread(args.metadata.write_text, json.dumps(evidence, indent=2) + "\n")
                            if count == 1:
                                print(f"PASS: received matched RGB frame {frame.width}x{frame.height}; simulation time {frame.metadata['simulation_time_s']:.3f}s", flush=True)
                            if args.frames and count >= args.frames:
                                print(f"PASS: received {count} matched frames; no motion requested", flush=True)
                                break
            finally:
                if viewer:
                    await asyncio.to_thread(viewer.close)


def run() -> None:
    try:
        asyncio.run(main())
    except (ControlsError, ValueError) as error:
        raise SystemExit(str(error)) from None
    except httpx.RequestError:
        raise SystemExit("Could not reach World Compute; reconnect explicitly.") from None
    except KeyboardInterrupt:
        raise SystemExit("Viewer stopped; no motion requested.") from None


if __name__ == "__main__":
    run()
