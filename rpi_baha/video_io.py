"""
로컬 웹캠 캡처 + 수신 영상 화면 표시.

OpenCV(cv2)를 씁니다. 이 모듈은 opencv-python이 없어도 import 자체는 되게
만들었습니다 (실제 사용하는 함수를 호출하는 시점에만 import) -- 음성 전용으로
쓸 때는 opencv-python을 설치 안 해도 되게 하려는 목적입니다.

캡처(webcam -> JPEG)와 표시(수신 JPEG -> 창)는 각각 독립된 스레드에서
돕니다 (cv2.VideoCapture.read()와 cv2.imshow/waitKey 모두 블로킹/폴링
API라 asyncio 루프를 막지 않으려면 별도 스레드가 필요합니다). asyncio
루프로 결과를 넘길 때는 loop.call_soon_threadsafe를 씁니다.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable, Optional

log = logging.getLogger("video_io")

EncodedFrameCallback = Callable[[bytes], None]


class LocalVideoCapture:
    """웹캠에서 프레임을 읽어 JPEG로 인코딩해서 콜백으로 넘김."""

    def __init__(
        self, *, device_index: int = 0, width: int = 320, height: int = 240,
        fps: int = 15, jpeg_quality: int = 60,
    ):
        self.device_index = device_index
        self.width = width
        self.height = height
        self.fps = max(1, fps)
        self.jpeg_quality = jpeg_quality

        self._cap = None
        self._loop = None
        self._on_encoded_frame: Optional[EncodedFrameCallback] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self, on_encoded_frame: EncodedFrameCallback) -> None:
        import asyncio

        try:
            import cv2
        except ImportError as e:
            raise RuntimeError(
                "opencv-python 패키지가 없습니다. 'pip install opencv-python'으로 설치하세요."
            ) from e

        self._cap = cv2.VideoCapture(self.device_index)
        if not self._cap.isOpened():
            self._cap.release()
            self._cap = None
            raise RuntimeError(
                f"웹캠(장치 {self.device_index})을 열 수 없습니다. 다른 프로그램이 "
                "쓰고 있거나 장치 번호가 잘못됐을 수 있습니다."
            )
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
        self._cap.set(cv2.CAP_PROP_FPS, self.fps)

        self._loop = asyncio.get_running_loop()
        self._on_encoded_frame = on_encoded_frame
        self._stop.clear()
        self._thread = threading.Thread(target=self._capture_loop, daemon=True, name="video-capture")
        self._thread.start()
        log.info("웹캠 캡처 시작 (장치=%d, %dx%d @ %dfps)",
                  self.device_index, self.width, self.height, self.fps)

    def _capture_loop(self) -> None:
        import cv2

        interval = 1.0 / self.fps
        encode_params = [cv2.IMWRITE_JPEG_QUALITY, self.jpeg_quality]
        while not self._stop.is_set():
            t0 = time.monotonic()
            ok, frame = self._cap.read()
            if not ok or frame is None:
                time.sleep(0.05)
                continue
            ok2, buf = cv2.imencode(".jpg", frame, encode_params)
            if ok2:
                jpeg_bytes = buf.tobytes()
                loop = self._loop
                cb = self._on_encoded_frame
                if loop is not None and cb is not None:
                    loop.call_soon_threadsafe(cb, jpeg_bytes)
            elapsed = time.monotonic() - t0
            time.sleep(max(0.0, interval - elapsed))

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        log.info("웹캠 캡처 종료")


class VideoDisplay:
    """받은 JPEG 프레임을 화면 창에 띄움. 최신 프레임만 유지하고 오래된 건 버림
    (지연 누적 방지)."""

    def __init__(self, *, window_name: str = "wallpad video"):
        self.window_name = window_name
        self._queue: "queue.Queue[bytes]" = queue.Queue(maxsize=2)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        try:
            import cv2  # noqa: F401  -- 여기서 미리 import해서 없으면 바로 에러
        except ImportError as e:
            raise RuntimeError(
                "opencv-python 패키지가 없습니다. 'pip install opencv-python'으로 설치하세요."
            ) from e
        self._stop.clear()
        self._thread = threading.Thread(target=self._display_loop, daemon=True, name="video-display")
        self._thread.start()
        log.info("영상 표시 창 시작 (%s)", self.window_name)

    def _display_loop(self) -> None:
        import cv2
        import numpy as np

        while not self._stop.is_set():
            try:
                jpeg_bytes = self._queue.get(timeout=0.1)
            except queue.Empty:
                cv2.waitKey(1)
                continue
            frame = cv2.imdecode(np.frombuffer(jpeg_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
            if frame is not None:
                cv2.imshow(self.window_name, frame)
            cv2.waitKey(1)
        try:
            cv2.destroyWindow(self.window_name)
        except Exception:
            pass

    def show_frame(self, jpeg_bytes: bytes) -> None:
        """asyncio 쪽(수신 루프)에서 호출. 큐가 꽉 차 있으면 오래된 프레임을 버림."""
        try:
            self._queue.put_nowait(jpeg_bytes)
        except queue.Full:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self._queue.put_nowait(jpeg_bytes)
            except queue.Full:
                pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        log.info("영상 표시 창 종료")
