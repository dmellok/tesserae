"""Live camera frames for a native screen (experimental).

A lit screen that shows a camera asks for its picture several times a second.
Asking Home Assistant for a still each time is slow, and many cameras hand
back the same still for seconds at a stretch. So while a screen is asking, one
thread per camera reads the camera's own stream through Home Assistant
(``/api/camera_proxy_stream/<entity>``, a run of JPEGs) and keeps the newest
frame. A request is answered from that frame at once.

A camera that is a video stream (RTSP behind Home Assistant: a printer's, most
IP cameras) has no run of JPEGs of its own, and the one Home Assistant makes
up is not to be trusted (see _is_video). Its video is read instead, one of
two ways.

WebRTC first, where Home Assistant offers it for the camera (2024.11 and
later, through the go2rtc it carries): the server is the camera's viewer as a
browser would be, the offer and answer passing over Home Assistant's
WebSocket API and the video then coming straight from Home Assistant, and
the pictures are decoded here (aiortc, with PyAV). That runs a fraction of a
second behind the camera.

Where that gives no picture (an older Home Assistant, a camera it has no
WebRTC for, a codec that cannot be read, a network the video cannot cross),
Home Assistant is asked for the camera's HLS address and the pictures are
decoded out of that (PyAV, which carries FFmpeg), each handed on at the
moment it is due. That runs a few seconds behind the camera, as HLS does.

A camera that gives neither is asked for stills, four a second. A camera nobody has asked about for a while is let go: nothing is read
from Home Assistant for a screen that is not looking.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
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
# Video: the most pictures a second handed on, and their longest side.
_VIDEO_FPS = 30.0
_VIDEO_LONG_SIDE = 960
# WebRTC: how long its first picture may take, and how long a camera it gave
# nothing for is left to HLS before it is tried again.
_WEBRTC_FIRST_S = 10.0
_WEBRTC_AGAIN_S = 600.0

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


def keeps(at: float, kept: float | None) -> bool:
    """Whether a video picture stamped `at` (seconds) is handed on, the last
    one handed on being stamped `kept`. A camera faster than _VIDEO_FPS has
    pictures left out, and which ones is told by their own stamps, with a
    tenth of a picture's time to spare: a camera that gives 60 a second has
    every second one kept, 30 a second. Told by the clock and to the
    millisecond, the second picture of each pair came a hair too soon and
    it was every third that was kept, 20 a second."""
    return kept is None or at < kept or at - kept >= 0.9 / _VIDEO_FPS


class _Camera(threading.Thread):
    def __init__(self, app: Any, mod: Any, entity_id: str, *, is_video: bool) -> None:
        super().__init__(name=f"tesserae-native-live-{entity_id}", daemon=True)
        self.app = app
        self.mod = mod
        self.is_video = is_video
        self.entity_id = entity_id
        # A JPEG as the camera made it, or a decoded picture (PIL) from video.
        self.frame: Any = None
        self.seq = 0
        self.asked = time.monotonic()
        self.fresh = threading.Condition()

    def _idle(self) -> bool:
        return time.monotonic() - self.asked > _IDLE_S

    def _take(self, frame: Any) -> None:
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

    @staticmethod
    def _picture(frame: Any) -> Any:
        """A decoded video frame as a picture, no wider than any screen is:
        the rest is work for nothing."""
        scale = min(1.0, _VIDEO_LONG_SIDE / max(frame.width, frame.height))
        return frame.to_image(
            width=max(2, int(frame.width * scale) // 2 * 2),
            height=max(2, int(frame.height * scale) // 2 * 2),
        )

    def _webrtc(self) -> bool:
        """Watch the camera over WebRTC until nobody is asking. False when it
        gave no picture at all: no library for it, a Home Assistant or a
        camera without it, or video that never arrived."""
        opener = getattr(self.mod, "ws_open", None)
        if opener is None:
            return False
        try:
            import aiortc  # noqa: F401
        except ImportError:
            return False
        try:
            return asyncio.run(self._webrtc_session(opener))
        except Exception:
            return False

    async def _webrtc_session(self, opener: Any) -> bool:
        from aiortc import RTCPeerConnection, RTCSessionDescription
        from aiortc.sdp import candidate_from_sdp

        pc = RTCPeerConnection()
        state = {"got": False, "last": time.monotonic()}
        over = asyncio.Event()
        pumps: list[asyncio.Task[None]] = []

        async def pump(track: Any) -> None:
            kept: float | None = None
            try:
                while not self._idle():
                    frame = await track.recv()
                    state["last"] = time.monotonic()
                    at = frame.time
                    stamp = at if at is not None else time.monotonic()
                    if not keeps(stamp, kept):
                        continue
                    kept = stamp
                    self._take(self._picture(frame))
                    state["got"] = True
            except Exception:
                pass
            finally:
                over.set()

        @pc.on("track")
        def on_track(track: Any) -> None:
            if track.kind == "video":
                pumps.append(asyncio.ensure_future(pump(track)))

        async def add(told: dict[str, Any]) -> None:
            line = str(told.get("candidate") or "")
            if not line:
                return  # the end of them
            candidate = candidate_from_sdp(
                line.split(":", 1)[1] if line.startswith("candidate:") else line
            )
            candidate.sdpMid = told.get("sdpMid")
            candidate.sdpMLineIndex = told.get("sdpMLineIndex")
            if candidate.sdpMid is None and candidate.sdpMLineIndex is None:
                candidate.sdpMLineIndex = 0
            await pc.addIceCandidate(candidate)

        try:
            pc.addTransceiver("video", direction="recvonly")
            # aiortc gathers its addresses here, so the offer carries them all.
            await pc.setLocalDescription(await pc.createOffer())
            with opener(timeout=15.0) as ws:
                ws.send(
                    json.dumps(
                        {
                            "id": 1,
                            "type": "camera/webrtc/offer",
                            "entity_id": self.entity_id,
                            "offer": pc.localDescription.sdp,
                        }
                    )
                )
                started = time.monotonic()
                answered = False
                early: list[dict[str, Any]] = []
                while not self._idle() and not over.is_set():
                    try:
                        said = json.loads(await asyncio.to_thread(ws.recv, 0.25))
                    except TimeoutError:
                        said = None
                    if isinstance(said, dict) and said.get("id") == 1:
                        if said.get("type") == "result" and not said.get("success"):
                            break  # no WebRTC for this camera
                        told_us = said.get("event") if said.get("type") == "event" else None
                        event: dict[str, Any] = told_us if isinstance(told_us, dict) else {}
                        kind = event.get("type")
                        if kind == "answer":
                            await pc.setRemoteDescription(
                                RTCSessionDescription(sdp=str(event["answer"]), type="answer")
                            )
                            answered = True
                            for told in early:
                                await add(told)
                            early.clear()
                        elif kind == "candidate" and isinstance(event.get("candidate"), dict):
                            if answered:
                                await add(event["candidate"])
                            else:
                                early.append(event["candidate"])
                        elif kind == "error":
                            break
                    now = time.monotonic()
                    if pc.connectionState in ("failed", "closed"):
                        break
                    if not state["got"] and now - started > _WEBRTC_FIRST_S:
                        break
                    if state["got"] and now - float(state["last"]) > _STREAM_QUIET_S:
                        break
        finally:
            for task in pumps:
                task.cancel()
            await pc.close()
        return bool(state["got"])

    def _video(self) -> bool:
        """Decode the camera's video until nobody is asking. False when it gave
        no picture at all: no video library, no HLS address, or a stream that
        would not open."""
        try:
            import av
        except ImportError:
            return False
        got = False
        try:
            answer = self.mod.ws_command(
                {"type": "camera/stream", "entity_id": self.entity_id, "format": "hls"},
                timeout=20.0,
            )
            url = str(((answer or {}).get("result") or {}).get("url") or "")
            if not (answer or {}).get("success") or not url:
                return False
            if url.startswith("/"):
                url = self.mod.base_url().rstrip("/") + url
            with av.open(url, timeout=(15.0, _STREAM_QUIET_S * 2)) as container:
                stream = container.streams.video[0]
                stream.thread_type = "AUTO"
                wall0 = at0 = None
                kept: float | None = None
                for frame in container.decode(stream):
                    if self._idle():
                        break
                    now = time.monotonic()
                    at = frame.time
                    if at is not None:
                        # HLS arrives a few seconds at a time. Each picture is
                        # handed on when it is due, not when it was decoded;
                        # a clock that has drifted two seconds starts again.
                        if wall0 is None or at0 is None or abs((now - wall0) - (at - at0)) > 2.0:
                            wall0, at0 = now, at
                        due = wall0 + (at - at0)
                        if due > now:
                            time.sleep(due - now)
                    stamp = at if at is not None else time.monotonic()
                    if not keeps(stamp, kept):
                        continue
                    kept = stamp
                    self._take(self._picture(frame))
                    got = True
        except Exception:
            return got
        return got

    def _still(self) -> bool:
        try:
            with self.mod._urlopen(self._request("/api/camera_proxy/"), timeout=10) as resp:
                frame = bytes(resp.read(_FRAME_MAX_BYTES))
        except Exception:
            return False
        if frame:
            self._take(frame)
        return bool(frame)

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
                if self.is_video:
                    # A still at once, so there is a picture while the video
                    # is being opened, which takes Home Assistant seconds.
                    self._still()
                    # WebRTC, which is the quicker; a camera it gave nothing
                    # for is left to HLS for a while.
                    refused = _no_webrtc.get(self.entity_id)
                    if refused is None or time.monotonic() - refused > _WEBRTC_AGAIN_S:
                        if self._webrtc():
                            _no_webrtc.pop(self.entity_id, None)
                            time.sleep(_REOPEN_AFTER_S)
                            continue
                        if self._idle():
                            break
                        _no_webrtc[self.entity_id] = time.monotonic()
                    if self._video():
                        time.sleep(_REOPEN_AFTER_S)
                    elif not self._idle():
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
# When WebRTC last gave nothing for a camera.
_no_webrtc: dict[str, float] = {}


# Home Assistant's CameraEntityFeature.STREAM: the camera is a video stream
# (RTSP, HLS) that Home Assistant takes stills out of.
_FEATURE_STREAM = 2


def _is_video(mod: Any, entity_id: str) -> bool:
    """True for a camera that is a video stream. It has no run of JPEGs of its
    own: Home Assistant makes one up, and for some (a Bambu printer's, seen
    7 Dec 2026) what it hands out is a placeholder with an exclamation mark
    while its stills and its video are the real picture. A camera that only
    makes JPEGs (an ESP32-CAM, an MJPEG camera) is read as the stream it is."""
    try:
        attrs = (mod.get_state(entity_id) or {}).get("attributes") or {}
        return bool(int(attrs.get("supported_features") or 0) & _FEATURE_STREAM)
    except Exception:
        return True


def frame(
    app: Any, mod: Any, entity_id: str, *, newer_than: int | None = None, wait_s: float = 0.0
) -> tuple[Any, int] | None:
    """The camera's newest frame (a JPEG as the camera made it, or a picture
    decoded out of its video) and its number, which goes up with each new one.
    Starts watching the camera when nobody was. None when no frame has come.

    `newer_than` is the number of the frame the asker already has: the answer
    waits up to `wait_s` for a newer one, so a screen that asks faster than
    the camera gives is handed each frame once and not the same one again."""
    with _lock:
        camera = _cameras.get(entity_id)
        if camera is None or not camera.is_alive():
            camera = _Camera(app, mod, entity_id, is_video=_is_video(mod, entity_id))
            _cameras[entity_id] = camera
            camera.start()
        camera.asked = time.monotonic()
    with camera.fresh:
        if camera.frame is None:
            camera.fresh.wait(_FIRST_FRAME_S)
        elif newer_than is not None and camera.seq == newer_than and wait_s > 0:
            camera.fresh.wait(wait_s)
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
    _no_webrtc.clear()
