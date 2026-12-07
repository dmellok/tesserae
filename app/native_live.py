"""Live camera frames for a native screen (experimental).

A lit screen that shows a camera asks for its picture several times a second.
Asking Home Assistant for a still each time is slow, and many cameras hand
back the same still for seconds at a stretch. So while a screen is asking, one
thread per camera reads the camera's own stream through Home Assistant
(``/api/camera_proxy_stream/<entity>``, a run of JPEGs) and keeps the newest
frame. A request is answered from that frame at once.

A camera that has no such stream to give, or whose stream Home Assistant
makes up (a video camera: see _stills_only), is asked for stills instead, four
a second. A camera nobody has asked about for a while is let go: nothing is read
from Home Assistant for a screen that is not looking.
"""

from __future__ import annotations

import contextlib
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

# How long a camera is kept after the last ask.
_IDLE_S = 15.0
# How long a first ask waits for a first frame.
_FIRST_FRAME_S = 4.0
# A stream that gives nothing for this long is not one.
_STREAM_QUIET_S = 6.0
# Stills, when there is no stream.
_STILL_EVERY_S = 0.25
# A stream that ended is opened again after this long, not at once.
_REOPEN_AFTER_S = 1.0
_FRAME_MAX_BYTES = 8 * 1024 * 1024

_LENGTH = re.compile(rb"content-length:\s*(\d+)", re.IGNORECASE)
_SOI, _EOI = b"\xff\xd8", b"\xff\xd9"


def split_frames(buf: bytearray) -> list[bytes]:
    """Take the whole JPEGs off the front of a stream's bytes, leaving what is
    not yet whole. A part that says its length is cut by it; one that does not
    is cut at the end-of-image mark."""
    frames: list[bytes] = []
    while True:
        start = buf.find(_SOI)
        if start < 0:
            # Keep a tail a part's headers may still be arriving in.
            del buf[: max(0, len(buf) - 512)]
            return frames
        said = _LENGTH.search(bytes(buf[:start]))
        if said:
            end = start + int(said.group(1))
            if end > len(buf):
                return frames
        else:
            mark = buf.find(_EOI, start + 2)
            if mark < 0:
                if len(buf) - start > _FRAME_MAX_BYTES:
                    del buf[: start + 2]
                return frames
            end = mark + 2
        frames.append(bytes(buf[start:end]))
        del buf[:end]


class _Camera(threading.Thread):
    def __init__(self, app: Any, mod: Any, entity_id: str, *, stills_only: bool) -> None:
        super().__init__(name=f"tesserae-native-live-{entity_id}", daemon=True)
        self.app = app
        self.mod = mod
        self.stills_only = stills_only
        self.entity_id = entity_id
        self.frame: bytes | None = None
        self.seq = 0
        self.asked = time.monotonic()
        self.fresh = threading.Condition()

    def _idle(self) -> bool:
        return time.monotonic() - self.asked > _IDLE_S

    def _take(self, frame: bytes) -> None:
        with self.fresh:
            self.frame = frame
            self.seq += 1
            self.fresh.notify_all()

    def _request(self, path: str) -> urllib.request.Request:
        url = self.mod.base_url().rstrip("/") + path + urllib.parse.quote(self.entity_id)
        return urllib.request.Request(url, headers={**self.mod._headers(), "Accept": "*/*"})

    def _stream(self) -> bool:
        """Read the camera's stream until nobody is asking. False when it gave
        no frame at all, which is a camera with no stream."""
        got = False
        buf = bytearray()
        try:
            with self.mod._urlopen(
                self._request("/api/camera_proxy_stream/"), timeout=_STREAM_QUIET_S
            ) as resp:
                while not self._idle():
                    chunk = resp.read1(65536)
                    if not chunk:
                        break
                    buf += chunk
                    for frame in split_frames(buf):
                        got = True
                        self._take(frame)
        except Exception:
            return got
        return got

    def _stills(self) -> None:
        while not self._idle():
            started = time.monotonic()
            try:
                with self.mod._urlopen(self._request("/api/camera_proxy/"), timeout=10) as resp:
                    frame = bytes(resp.read(_FRAME_MAX_BYTES))
                if frame:
                    self._take(frame)
            except Exception:
                time.sleep(2.0)
            time.sleep(max(0.0, _STILL_EVERY_S - (time.monotonic() - started)))

    def run(self) -> None:
        # The Home Assistant module reads its address and token from the
        # app's settings, which it finds through the app context.
        with self.app.app_context():
            self._watch()

    def _watch(self) -> None:
        try:
            while not self._idle():
                # A stream that ran and then stopped is opened again, after a
                # breath; one that never gave a frame is a camera to ask for
                # stills.
                if self.stills_only:
                    self._stills()
                elif self._stream():
                    time.sleep(_REOPEN_AFTER_S)
                elif not self._idle():
                    self._stills()
        finally:
            with _lock:
                if _cameras.get(self.entity_id) is self:
                    del _cameras[self.entity_id]


_lock = threading.Lock()
_cameras: dict[str, _Camera] = {}


# Home Assistant's CameraEntityFeature.STREAM: the camera is a video stream
# (RTSP, HLS) that Home Assistant takes stills out of.
_FEATURE_STREAM = 2


def _stills_only(mod: Any, entity_id: str) -> bool:
    """True for a camera whose run of JPEGs is not to be trusted. A camera that
    is a video stream has none of its own: Home Assistant makes one up, and for
    some (a Bambu printer's, seen 7 Dec 2026) what it hands out is a
    placeholder with an exclamation mark while its stills are the real
    picture. Those are asked for stills, which is what Home Assistant's own
    pages show. A camera that only makes JPEGs (an ESP32-CAM, an MJPEG
    camera) is read as the stream it is."""
    try:
        attrs = (mod.get_state(entity_id) or {}).get("attributes") or {}
        return bool(int(attrs.get("supported_features") or 0) & _FEATURE_STREAM)
    except Exception:
        return True


def frame(app: Any, mod: Any, entity_id: str) -> tuple[bytes, int] | None:
    """The camera's newest frame (a JPEG as the camera made it) and its number,
    which goes up with each new one. Starts watching the camera when nobody
    was. None when no frame has come."""
    with _lock:
        camera = _cameras.get(entity_id)
        if camera is None or not camera.is_alive():
            camera = _Camera(app, mod, entity_id, stills_only=_stills_only(mod, entity_id))
            _cameras[entity_id] = camera
            camera.start()
        camera.asked = time.monotonic()
    with camera.fresh:
        if camera.frame is None:
            camera.fresh.wait(_FIRST_FRAME_S)
        return (camera.frame, camera.seq) if camera.frame is not None else None


def watching() -> list[str]:
    """The cameras being read now."""
    with _lock:
        return sorted(_cameras)


def stop_all() -> None:
    """For tests: let every camera go."""
    with _lock:
        cameras = list(_cameras.values())
    for camera in cameras:
        camera.asked = float("-inf")
    for camera in cameras:
        with contextlib.suppress(RuntimeError):
            camera.join(timeout=2.0)
