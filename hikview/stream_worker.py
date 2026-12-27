"""
Real-time low-latency RTSP Video Stream Worker for Hikvision / HiLook cameras.
Runs in a dedicated QThread per camera channel with automatic reconnection,
off-thread hardware-friendly frame scaling, zero-copy QImage buffer wrapping,
latest-frame mailbox delivery, FPS measurement, and main/sub stream switching.
"""

import logging
import os
import sys
import time
from typing import Optional, Tuple
import cv2
import numpy as np

try:  # Optional: without PyAV the OpenCV path is used
    import av
    from av.codec.hwaccel import HWAccel
    from av.video.reformatter import VideoReformatter
except Exception:
    av = None

from PyQt6.QtCore import QThread, pyqtSignal, QMutex, QMutexLocker
from PyQt6.QtGui import QImage


class RTSPStreamWorker(QThread):
    """
    Background worker thread that connects to a Hikvision/HiLook RTSP stream
    using OpenCV's FFmpeg backend and emits decoded QImages to the UI.
    """
    frame_ready = pyqtSignal(int, object)                 # (channel_id, QImage)
    status_changed = pyqtSignal(int, str, str)            # (channel_id, state, message)
    stats_updated = pyqtSignal(int, float, int, int, str) # (channel_id, fps, width, height, stream_type)

    _init_mutex = QMutex()

    # Give up on a silent decoder after this long. The first picture may take much longer: it needs a key
    # frame, and cameras with a long I-frame interval or H.265+ can send those a minute apart
    STALL_SECONDS = 15
    FIRST_PICTURE_SECONDS = 90

    def __init__(
        self,
        channel_id: int,
        rtsp_url: str,
        stream_type: str = "main",
        transport: str = "tcp",
        reconnect_interval: int = 5,
        camera_name: str = "",
        parent=None,
    ):
        super().__init__(parent)
        self.channel_id = channel_id
        self.rtsp_url = rtsp_url
        self.stream_type = stream_type
        self.transport = transport.lower()
        self.reconnect_interval = max(2, reconnect_interval)
        self.camera_name = camera_name or f"CAM {channel_id:02d}"

        self._running = False
        self._wake = False
        self._paused = False
        self._pending_frames = 0
        self._frame_in_flight = False
        self._mutex = QMutex()
        self._latest_bgr_frame: Optional[np.ndarray] = None
        self._latest_qimg: Optional[QImage] = None
        self.last_loop_time: float = time.monotonic()   # proof that this thread is not stuck
        self.last_frame_time: float = time.monotonic()  # for the watchdog in MainWindow
        self._display_qimg: Optional[QImage] = None
        self._latest_av_frame = None      # full-resolution decoded frame, possibly still on the GPU
        # 0 = GPU decode, only displayed frames are downloaded; 1 = GPU decode, all are downloaded; 2 = CPU
        self._av_tier: int = 0 if sys.platform == "win32" else 2

        # Target viewport hints for off-thread C++ SIMD scaling (0 = unscaled full resolution)
        self._target_width: int = 0
        self._target_height: int = 0
        self._maintain_aspect: bool = True
        self._is_zoomed: bool = False
        self._max_fps: int = 0

    def set_target_render_params(
        self,
        width: int,
        height: int,
        maintain_aspect: bool = True,
        is_zoomed: bool = False,
        max_fps: int = 0,
    ):
        """
        Update target display viewport dimensions so the worker thread can scale frames
        off-thread in C++ (with the GIL released), allowing 1:1 blitting on the GUI thread.
        """
        self._target_width = max(0, int(width))
        self._target_height = max(0, int(height))
        self._maintain_aspect = bool(maintain_aspect)
        self._is_zoomed = bool(is_zoomed)
        self._max_fps = max(0, int(max_fps))  # 0 = every frame

    def set_paused(self, paused: bool):
        """Pause full frame decoding and UI delivery when window is minimized."""
        self._paused = paused
        if not paused:
            with QMutexLocker(self._mutex):
                self._pending_frames = 0
                self._frame_in_flight = False
                self._latest_qimg = None

    def consume_latest_frame(self) -> Optional[QImage]:
        """
        Atomically retrieve the freshest decoded QImage from the mailbox and reset
        in-flight backpressure counters.
        """
        with QMutexLocker(self._mutex):
            qimg = self._latest_qimg
            self._latest_qimg = None
            self._pending_frames = 0
            self._frame_in_flight = False
            return qimg

    def mark_frame_consumed(self):
        """Signal that the UI has processed a pending frame."""
        with QMutexLocker(self._mutex):
            self._latest_qimg = None
            self._pending_frames = 0
            self._frame_in_flight = False

    def update_stream_config(self, rtsp_url: str, stream_type: str, transport: str = "tcp"):
        """Update stream URL/type and trigger a clean reconnect."""
        with QMutexLocker(self._mutex):
            self._wake = True  # end a pending reconnect delay
            self.rtsp_url = rtsp_url
            self.stream_type = stream_type
            self.transport = transport.lower()
            self._pending_frames = 0
            self._frame_in_flight = False
            self._latest_qimg = None

    def has_frame(self) -> bool:
        """True once video is being received."""
        return self._latest_av_frame is not None or self._display_qimg is not None

    def get_display_image(self) -> Optional[QImage]:
        """Return the most recent picture at display size. Cheap: nothing is converted."""
        with QMutexLocker(self._mutex):
            return self._display_qimg

    def get_latest_frame(self) -> Optional[np.ndarray]:
        """Return a copy of the most recent full-resolution BGR frame for high-res snapshots."""
        with QMutexLocker(self._mutex):
            av_frame = self._latest_av_frame
        if av_frame is not None:
            try:
                return av_frame.to_ndarray(format="bgr24")
            except Exception as e:
                logging.warning("CH%02d full-resolution frame failed: %s", self.channel_id, e)
                return None
        with QMutexLocker(self._mutex):
            if self._latest_bgr_frame is not None:
                return self._latest_bgr_frame.copy()
            return None

    def request_stop(self):
        """Signal the worker loop to exit without blocking the caller."""
        self._running = False

    def stop(self, wait_ms: int = 1500):
        """Signal the worker loop to exit cleanly and wait up to wait_ms."""
        self._running = False
        if wait_ms > 0:
            self.wait(wait_ms)

    def _display_size(self, w: int, h: int) -> Tuple[int, int]:
        """Size at which to deliver a w x h frame for the current tile."""
        tw, th = self._target_width, self._target_height
        if self._is_zoomed:
            return w, h
        if tw <= 32 or th <= 32:  # not on screen: keep only a small preview for instant layout switches
            return 640, max(2, round(640 * h / w))
        if self._maintain_aspect:
            scale = min(tw / w, th / h)
            return max(2, round(w * scale)), max(2, round(h * scale))
        return tw, th

    def _run_av(self, url: str, stream_type: str, transport: str) -> bool:
        """
        Stream with PyAV until it is interrupted. Frames are decoded on the GPU and converted straight to
        tile size, without a full-resolution BGR copy. Returns False if this decode tier does not work here.
        """
        # Sub-streams are so small that decoding on the CPU costs less than copying frames back from the GPU
        tier = 2 if stream_type == "sub" else self._av_tier
        hwaccel = None
        if tier < 2:
            hwaccel = HWAccel("d3d11va", allow_software_fallback=True, is_hw_owned=(tier == 0))
        options = {
            "rtsp_transport": transport,
            # Do not add low-latency flags (flags=low_delay, fflags=nobuffer+discardcorrupt) here: together with
            # GPU decoding they leaked about 50 MB per minute for 7 cameras. Skipping keeps the picture live
            "probesize": "524288",
            "analyzeduration": "500000",
        }
        frames_shown = 0
        container = av.open(url, options=options, timeout=(8.0, 5.0), hwaccel=hwaccel)
        try:
            video = container.streams.video[0]
            if tier == 2:
                video.codec_context.thread_type = "SLICE"
                video.codec_context.thread_count = 2
            self.status_changed.emit(self.channel_id, "connected", f"LIVE ({stream_type.upper()})")

            src_fps = float(video.average_rate or 0)
            if not 5 <= src_fps <= 60:
                src_fps = 15.0
            behind_below = 0.25 / src_fps
            last_shown = next_due = 0.0
            grabbed = skipped = 0
            convert_time = 0.0
            t_report = t_wait = t_stats = time.perf_counter()
            stats_count = 0
            reformatter = VideoReformatter()  # reused, so scaler tables are not rebuilt for every frame
            report_after = 15.0

            last_frame = time.monotonic()
            key_packets = 0
            for packet in container.demux(video):
                self.last_loop_time = time.monotonic()
                key_packets += packet.is_keyframe
                silent = self.last_loop_time - last_frame
                if silent > (self.STALL_SECONDS if frames_shown or key_packets > 2 else self.FIRST_PICTURE_SECONDS):
                    # Data arrives but no picture comes out of it
                    logging.warning("CH%02d no picture for %d s, reconnecting", self.channel_id, silent)
                    # Key frames without any picture mean that this decode tier does not work here
                    return not (frames_shown == 0 and key_packets > 2 and tier < 2)
                if not self._running or self.rtsp_url != url or self.stream_type != stream_type:
                    return True
                try:
                    frames = packet.decode()
                except av.error.InvalidDataError:
                    continue  # damaged packet: the decoder recovers at the next key frame
                for frame in frames:
                    now = time.perf_counter()
                    waited, t_wait = now - t_wait, now
                    grabbed += 1
                    stats_count += 1
                    self._latest_av_frame = frame
                    last_frame = self.last_frame_time = time.monotonic()
                    w, h = frame.width, frame.height

                    if now - t_stats >= 1.0:
                        self.stats_updated.emit(
                            self.channel_id, stats_count / (now - t_stats), w, h, stream_type
                        )
                        stats_count, t_stats = 0, now
                    if now - t_report >= report_after:
                        logging.info(
                            "CH%02d %s [PyAV tier %d, %s]: %.1f fps in, %d%% not drawn, convert %.1f ms",
                            self.channel_id, stream_type, tier, frame.format.name,
                            grabbed / (now - t_report), 100 * skipped // grabbed,
                            1000 * convert_time / max(1, grabbed - skipped),
                        )
                        grabbed = skipped = 0
                        convert_time = 0.0
                        t_report, report_after = now, (60.0 if report_after < 60 else 300.0)

                    hidden = self._target_width <= 32 or self._target_height <= 32
                    max_fps = self._max_fps
                    if (
                        self._paused
                        or self._pending_frames >= 2
                        or (hidden and now - last_shown < 1.0)
                        or (max_fps and now < next_due)
                        or (waited < behind_below and now - last_shown < 0.5)
                    ):
                        skipped += 1
                        continue

                    # Fixed schedule rather than "time since last", so 20 or 25 fps sources average out to the cap
                    if max_fps:
                        next_due = max(next_due + 1 / max_fps, now - 1 / max_fps)
                    dw, dh = self._display_size(w, h)
                    # 32-bit pixels are what the screen uses, so drawing them needs no further conversion
                    picture = reformatter.reformat(frame, width=dw, height=dh, format="bgra").to_ndarray()
                    self._publish(np.ascontiguousarray(picture))
                    frames_shown += 1
                    last_shown = t_wait = time.perf_counter()
                    convert_time += last_shown - now
            return frames_shown > 0 or tier == 2
        except av.error.FFmpegError as e:
            # Network trouble is handled by reconnecting; a failure before the first picture on a GPU
            # tier may instead mean that this GPU or driver cannot do it
            if self._latest_av_frame is not None and frames_shown == 0 and tier < 2:
                logging.warning("CH%02d GPU tier %d failed: %s", self.channel_id, tier, type(e).__name__)
                return False
            logging.info("CH%02d stream ended: %s", self.channel_id, type(e).__name__)
            return True
        finally:
            self._latest_av_frame = None
            container.close()

    def _publish(self, bgra: np.ndarray):
        """Put a finished picture in the mailbox and notify the GUI thread."""
        h, w = bgra.shape[:2]
        qimg = QImage(bgra.data, w, h, int(bgra.strides[0]), QImage.Format.Format_RGB32)
        qimg._frame_ref = bgra
        with QMutexLocker(self._mutex):
            self._display_qimg = qimg
            self._latest_qimg = qimg
            self._pending_frames += 1
            should_emit = not self._frame_in_flight
            if should_emit:
                self._frame_in_flight = True
        if should_emit:
            self.frame_ready.emit(self.channel_id, qimg)

    def run(self):
        self._running = True
        retries = 0

        while self._running:
            self.last_loop_time = time.monotonic()
            with QMutexLocker(self._mutex):
                current_url = self.rtsp_url
                current_stream_type = self.stream_type
                current_transport = self.transport

            if not current_url:
                self.status_changed.emit(self.channel_id, "disconnected", "No RTSP URL configured")
                break

            self.status_changed.emit(
                self.channel_id,
                "connecting",
                f"Connecting ({current_stream_type.upper()})...",
            )

            if av is not None:
                supported = True
                rejected = False
                attempt_start = time.monotonic()
                try:
                    supported = self._run_av(current_url, current_stream_type, current_transport)
                except (av.error.HTTPUnauthorizedError, av.error.HTTPForbiddenError):
                    rejected = True
                except av.error.FFmpegError as e:
                    # str(e) contains the URL with the password, so log only the error type
                    logging.warning("CH%02d connection failed: %s", self.channel_id, type(e).__name__)
                except Exception as e:
                    logging.warning("CH%02d decode tier %d error: %r", self.channel_id, self._av_tier, e)
                    supported = False
                with QMutexLocker(self._mutex):
                    self._pending_frames = 0
                    self._frame_in_flight = False
                    self._latest_qimg = None
                if not supported and self._av_tier < 2:
                    self._av_tier += 1
                    logging.info("CH%02d switching to decode tier %d", self.channel_id, self._av_tier)
                    continue
                if self._running and self.rtsp_url == current_url and self.stream_type == current_stream_type:
                    if rejected:
                        # Retrying quickly with a wrong password makes recorders lock the account
                        delay = 600
                        message = "Login rejected: check the password. Next attempt in 10 min."
                        logging.error("CH%02d login rejected by the device", self.channel_id)
                    else:
                        # Back off while a device stays away; start over after a connection that worked
                        if self.last_frame_time > attempt_start:
                            retries = 0
                        delay = min(60, self.reconnect_interval * 2 ** min(retries, 5))
                        retries += 1
                        message = f"Stream interrupted. Reconnecting in {delay}s..."
                    self.status_changed.emit(self.channel_id, "error", message)
                    self._sleep_interruptible(delay)
                continue

            # Configure FFmpeg capture options for high throughput, low latency,
            # zero RTP reorder delay, fast keyframe lock, and optimal 2-thread slice decoding.
            capture_options = (
                f"rtsp_transport;{current_transport}"
                f"|buffer_size;1048576"
                f"|max_delay;250000"
                f"|stimeout;5000000"
                f"|fflags;nobuffer+discardcorrupt"
                f"|flags;low_delay"
                f"|reorder_queue_size;0"
                f"|probesize;524288"
                f"|analyzeduration;500000"
                f"|threads;2"
            )

            cap = None
            try:
                with QMutexLocker(RTSPStreamWorker._init_mutex):
                    os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = capture_options
                # Decode on the GPU when available (D3D11 on Windows); OpenCV falls back to the CPU otherwise
                cap = cv2.VideoCapture(
                    current_url,
                    cv2.CAP_FFMPEG,
                    [cv2.CAP_PROP_HW_ACCELERATION, cv2.VIDEO_ACCELERATION_ANY],
                )
                logging.info(
                    "CH%02d %s opened=%s hw_acceleration=%s",
                    self.channel_id, current_stream_type, cap.isOpened(),
                    cap.get(cv2.CAP_PROP_HW_ACCELERATION) if cap.isOpened() else "-",
                )
                if cap.isOpened():
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

                if not cap.isOpened():
                    self.status_changed.emit(
                        self.channel_id,
                        "error",
                        f"Connection failed. Retrying in {self.reconnect_interval}s...",
                    )
                    self._sleep_interruptible(self.reconnect_interval)
                    continue

                self.status_changed.emit(
                    self.channel_id,
                    "connected",
                    f"LIVE ({current_stream_type.upper()})",
                )

                frame_count = 0
                t_start = time.perf_counter()

                # Catch-up control: a grab() that returns much sooner than one frame interval means old
                # frames are queued. Skipping their costly colour conversion drains the queue, which keeps
                # the picture live and stops the recorder from dropping packets.
                src_fps = cap.get(cv2.CAP_PROP_FPS)
                if not 5 <= src_fps <= 60:
                    src_fps = 15.0
                behind_below = 0.25 / src_fps
                last_shown = 0.0
                grabbed = skipped = 0
                grab_time = convert_time = 0.0
                t_report = t_start
                report_after = 15.0

                while self._running:
                    if self.rtsp_url != current_url or self.stream_type != current_stream_type:
                        break

                    # When minimized: drain network packets via cap.grab() to keep RTSP in sync
                    # with near-zero CPU and memory consumption.
                    if self._paused:
                        if not cap.grab():
                            break
                        self._sleep_interruptible(0.04)
                        continue

                    # If the UI thread is backed up by 2+ frames (e.g. during OS window drag),
                    # drain packet via cap.grab() to skip YUV->BGR sws_scale and keep latency at zero.
                    if self._pending_frames >= 2:
                        if not cap.grab():
                            break
                        continue

                    t_grab = time.perf_counter()
                    self.last_loop_time = time.monotonic()
                    ret = cap.grab()
                    t_grabbed = time.perf_counter()
                    grab_time += t_grabbed - t_grab
                    grabbed += 1

                    if t_grabbed - t_report >= report_after:
                        logging.info(
                            "CH%02d %s: %.1f fps in, %d%% skipped to catch up, grab %.0f ms, convert %.0f ms",
                            self.channel_id, current_stream_type, grabbed / (t_grabbed - t_report),
                            100 * skipped // grabbed, 1000 * grab_time / grabbed,
                            1000 * convert_time / max(1, grabbed - skipped),
                        )
                        grabbed = skipped = 0
                        grab_time = convert_time = 0.0
                        t_report = t_grabbed
                        report_after = 300.0

                    if ret and t_grabbed - t_grab < behind_below and t_grabbed - last_shown < 0.5:
                        skipped += 1
                        continue

                    frame = None
                    if ret:
                        ret, frame = cap.retrieve()
                        last_shown = time.perf_counter()
                        convert_time += last_shown - t_grabbed
                    if not ret or frame is None or frame.size == 0:
                        self.status_changed.emit(
                            self.channel_id,
                            "error",
                            f"Stream interrupted. Reconnecting in {self.reconnect_interval}s...",
                        )
                        break

                    if len(frame.shape) != 3 or frame.shape[2] != 3:
                        continue

                    h, w, _ch = frame.shape

                    # Off-thread C++ SIMD scaling to match the target tile viewport when not digitally zoomed.
                    # This releases the Python GIL and turns GUI thread rendering into a fast 1:1 blit.
                    display_frame = frame
                    tw = self._target_width
                    th = self._target_height
                    if not self._is_zoomed and tw > 32 and th > 32:
                        if self._maintain_aspect:
                            scale = min(tw / w, th / h)
                            dst_w = max(1, int(round(w * scale)))
                            dst_h = max(1, int(round(h * scale)))
                        else:
                            dst_w, dst_h = tw, th

                        if abs(dst_w - w) > 4 or abs(dst_h - h) > 4:
                            display_frame = cv2.resize(
                                frame,
                                (dst_w, dst_h),
                                interpolation=cv2.INTER_LINEAR,
                            )

                    if not display_frame.flags["C_CONTIGUOUS"]:
                        display_frame = np.ascontiguousarray(display_frame)

                    dh, dw, _dch = display_frame.shape
                    bytes_per_line = int(display_frame.strides[0])

                    # Zero-copy QImage construction: wrap numpy buffer directly and bind its lifetime
                    # to the QImage instance via `_frame_ref` (eliminates 5-25MB memcpy per frame).
                    qimg = QImage(display_frame.data, dw, dh, bytes_per_line, QImage.Format.Format_BGR888)
                    qimg._frame_ref = display_frame

                    with QMutexLocker(self._mutex):
                        self._latest_bgr_frame = frame
                        self._display_qimg = qimg
                        self._latest_qimg = qimg
                        self._pending_frames += 1
                        should_emit = not self._frame_in_flight
                        if should_emit:
                            self._frame_in_flight = True

                    if should_emit:
                        self.frame_ready.emit(self.channel_id, qimg)

                    frame_count += 1
                    now = time.perf_counter()
                    elapsed = now - t_start
                    if elapsed >= 1.0:
                        fps = frame_count / elapsed
                        self.stats_updated.emit(self.channel_id, fps, w, h, current_stream_type)
                        frame_count = 0
                        t_start = now

            except Exception as e:
                self.status_changed.emit(self.channel_id, "error", f"Stream error: {e}")
            finally:
                with QMutexLocker(self._mutex):
                    self._pending_frames = 0
                    self._frame_in_flight = False
                    self._latest_qimg = None
                if cap is not None:
                    cap.release()

            if self._running and (self.rtsp_url == current_url and self.stream_type == current_stream_type):
                self._sleep_interruptible(self.reconnect_interval)

        self.status_changed.emit(self.channel_id, "disconnected", "Disconnected")

    def _sleep_interruptible(self, seconds: float):
        steps = max(1, int(seconds * 10))
        for _ in range(steps):
            self.last_loop_time = time.monotonic()
            if not self._running or self._wake:
                break
            time.sleep(0.1)
        self._wake = False
