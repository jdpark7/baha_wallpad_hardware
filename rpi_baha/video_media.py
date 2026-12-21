"""
peer 쪽 영상 RTP 소켓을 로컬 웹캠 캡처/화면 표시(video_io.py)에 연결.

local_media.py(오디오)와 같은 구조입니다. 영상은 JPEG로 인코딩한 프레임을
rtp.py의 표준 RTP 헤더(seq/timestamp/marker)에 실어서, MTU를 넘는 프레임은
여러 조각으로 나눠 보냅니다 -- 조각 헤더는 따로 없고, 같은 timestamp를 가진
패킷들을 seq 순서로 이어붙이면 원본 JPEG가 되고 marker=1인 패킷이 그 프레임의
마지막 조각이라는 아주 단순한 규칙만 씁니다.

주의: 이건 RFC 2435(JPEG/RTP)나 실물 경비실기/로비폰이 쓰는 H.263/RTP 표준과
호환되지 않는, 이 프로젝트 자체(PC-PC 테스트/원격 개발용)의 단순 포맷입니다.
실물 하드웨어와는 통신할 수 없습니다 -- config.VIDEO_ENABLED 주석 참고.
"""
from __future__ import annotations

import asyncio
import logging
import random

import rtp
from video_io import LocalVideoCapture, VideoDisplay

log = logging.getLogger("video_media")

PAYLOAD_TYPE_JPEG = 26  # RFC 3551 고정 payload type 번호를 재사용 (형식 자체는 독자 규격)
MAX_FRAGMENT = 1200     # 조각 하나의 최대 바이트 수 (UDP/네트워크 MTU 여유 감안)
MAX_PENDING_FRAMES = 8  # 재조립 중 버퍼로 들고 있을 최대 프레임(timestamp) 수


class VideoRtpEndpoint(asyncio.DatagramProtocol):
    def __init__(
        self, bind_ip: str, local_port: int, *,
        capture: LocalVideoCapture | None = None,
        display: VideoDisplay | None = None,
    ):
        self.bind_ip = bind_ip
        self.local_port = local_port
        self.capture = capture  # None이면 웹캠 캡처/전송을 안 함 (수신 전용)
        self.display = display  # None이면 받은 영상을 화면에 안 띄움
        self.transport: asyncio.DatagramTransport | None = None
        self.remote_addr: tuple[str, int] | None = None

        self._ssrc = random.randint(1, 0xFFFFFFFF)
        self._seq = random.randint(0, 0xFFFF)
        self._frame_ts = random.randint(0, 0xFFFFFFFF)
        self._recv_frames: dict[int, dict[int, bytes]] = {}

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=(self.bind_ip, self.local_port)
        )
        if self.display is not None:
            self.display.start()
        if self.capture is not None:
            self.capture.start(on_encoded_frame=self._send_frame)
        log.info(
            "영상 미디어 시작: %s:%d (송신=%s, 수신표시=%s)",
            self.bind_ip, self.local_port,
            "켬" if self.capture else "끔", "켬" if self.display else "끔",
        )

    def set_remote(self, addr: tuple[str, int]) -> None:
        self.remote_addr = addr

    # ---- 웹캠에서 인코딩된 JPEG 프레임 -> 조각내서 peer로 전송 ----
    def _send_frame(self, jpeg_bytes: bytes) -> None:
        if self.transport is None or self.remote_addr is None or not jpeg_bytes:
            return
        ts = self._frame_ts
        self._frame_ts = (self._frame_ts + 3000) & 0xFFFFFFFF  # 90kHz 기준 임의 증가분

        chunks = [jpeg_bytes[i:i + MAX_FRAGMENT] for i in range(0, len(jpeg_bytes), MAX_FRAGMENT)]
        last = len(chunks) - 1
        for i, chunk in enumerate(chunks):
            packet = rtp.build_rtp_packet(
                seq=self._seq, timestamp=ts, ssrc=self._ssrc,
                payload=chunk, payload_type=PAYLOAD_TYPE_JPEG, marker=(i == last),
            )
            self._seq = (self._seq + 1) & 0xFFFF
            self.transport.sendto(packet, self.remote_addr)

    # ---- peer로부터 조각 수신 -> 재조립 -> 화면 표시 ----
    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.remote_addr is None:
            self.remote_addr = addr
        try:
            pkt = rtp.parse_rtp_packet(data)
        except rtp.RtpError as e:
            log.debug("영상 RTP 파싱 실패 (%s): %s", addr, e)
            return
        if pkt.payload_type != PAYLOAD_TYPE_JPEG:
            return

        frame_buf = self._recv_frames.setdefault(pkt.timestamp, {})
        frame_buf[pkt.seq] = pkt.payload

        if pkt.marker:
            complete = self._recv_frames.pop(pkt.timestamp, {})
            self._gc_old_frames()
            if self.display is None:
                return
            try:
                jpeg_bytes = b"".join(complete[s] for s in sorted(complete))
            except KeyError:
                log.debug("영상 프레임 조각 유실로 재조립 실패 (timestamp=%d)", pkt.timestamp)
                return
            self.display.show_frame(jpeg_bytes)

    def _gc_old_frames(self) -> None:
        """패킷 유실로 영원히 안 끝나는 프레임 버퍼가 쌓이는 것 방지."""
        if len(self._recv_frames) > MAX_PENDING_FRAMES:
            for ts in sorted(self._recv_frames)[:-MAX_PENDING_FRAMES]:
                self._recv_frames.pop(ts, None)

    def error_received(self, exc: Exception) -> None:
        log.debug("영상 RTP 소켓 오류: %s", exc)

    def stop(self) -> None:
        if self.capture is not None:
            self.capture.stop()
        if self.display is not None:
            self.display.stop()
        if self.transport is not None:
            self.transport.close()
            self.transport = None
        log.info("영상 미디어 종료 (local port %d)", self.local_port)
