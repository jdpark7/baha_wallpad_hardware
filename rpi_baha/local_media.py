"""
peer(경비실기/로비폰) 쪽 RTP 소켓을 로컬 마이크/스피커에 직접 연결.

예전 rtp_relay.AudioRelay는 "인터콤 다리"와 "전화기 다리" 두 개의 UDP 소켓을
그대로 맞바꿔주는 역할이었습니다 (B2BUA 구조). 이 프로그램은 더 이상 별도의
SIP 전화기로 중계하지 않고, 라즈베리파이 자신이 월패드 단말이므로 다리가
하나만 필요합니다: peer <-> (RTP 인코딩/디코딩) <-> 로컬 오디오 장치.
"""
from __future__ import annotations

import asyncio
import logging
import random

import rtp
from audio_io import LocalAudioDevice

log = logging.getLogger("local_media")

PAYLOAD_TYPE_PCMU = 0


class LocalAudioCall(asyncio.DatagramProtocol):
    """bind_ip:local_port에서 peer와 RTP를 주고받으며, 오디오는 로컬 하드웨어로."""

    def __init__(self, bind_ip: str, local_port: int, audio: LocalAudioDevice):
        self.bind_ip = bind_ip
        self.local_port = local_port
        self.audio = audio
        self.transport: asyncio.DatagramTransport | None = None
        self.remote_addr: tuple[str, int] | None = None

        self._ssrc = random.randint(1, 0xFFFFFFFF)
        self._seq = random.randint(0, 0xFFFF)
        self._timestamp = random.randint(0, 0xFFFFFFFF)

        # 진단용 카운터 -- "상대 목소리는 들리는데 내 목소리가 안 들린다" 같은
        # 한쪽만 되는 오디오 문제를 로그만 보고 구분하기 위함 (송신 자체가
        # 전혀 안 되는지, remote_addr이 잘못됐는지, 수신은 되는지 등).
        self._sent_count = 0
        self._recv_count = 0
        self._warned_no_remote = False

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=(self.bind_ip, self.local_port)
        )
        self.audio.start(on_encoded_frame=self._send_frame)
        log.info("로컬 미디어 시작: %s:%d", self.bind_ip, self.local_port)

    def set_remote(self, addr: tuple[str, int]) -> None:
        self.remote_addr = addr
        log.info("[RTP] 상대 주소 설정: %s:%d (여기로 마이크 오디오를 보냅니다)", addr[0], addr[1])

    # ---- 마이크에서 인코딩된 프레임 -> peer로 전송 (asyncio 루프 스레드에서 실행됨) ----
    def _send_frame(self, ulaw_payload: bytes) -> None:
        if self.transport is None:
            return
        if self.remote_addr is None:
            # 마이크 캡처는 되는데 아직(또는 끝내) 상대 주소를 모르는 상태 --
            # 이러면 마이크 소리가 조용히 버려지므로 한 번은 꼭 알려줌.
            if not self._warned_no_remote:
                log.warning("[RTP] remote_addr 없음 -- 마이크 프레임을 보낼 곳이 없어 버림")
                self._warned_no_remote = True
            return
        packet = rtp.build_rtp_packet(
            seq=self._seq, timestamp=self._timestamp, ssrc=self._ssrc,
            payload=ulaw_payload, payload_type=PAYLOAD_TYPE_PCMU,
        )
        self._seq = (self._seq + 1) & 0xFFFF
        self._timestamp = (self._timestamp + self.audio.frame_samples) & 0xFFFFFFFF
        self.transport.sendto(packet, self.remote_addr)
        self._sent_count += 1
        if self._sent_count == 1:
            log.info("[RTP] 첫 프레임 송신 (-> %s:%d)", self.remote_addr[0], self.remote_addr[1])
        elif self._sent_count % 250 == 0:  # 20ms 프레임 기준 약 5초마다
            log.debug("[RTP] 지금까지 %d개 프레임 송신 (-> %s:%d)",
                      self._sent_count, self.remote_addr[0], self.remote_addr[1])

    # ---- peer로부터 RTP 수신 -> 디코딩 -> 스피커 ----
    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if self.remote_addr is None:
            self.remote_addr = addr
        try:
            pkt = rtp.parse_rtp_packet(data)
        except rtp.RtpError as e:
            log.debug("RTP 파싱 실패 (%s): %s", addr, e)
            return
        if pkt.payload_type != PAYLOAD_TYPE_PCMU:
            log.debug("지원 안 하는 payload type %d -- 무시", pkt.payload_type)
            return
        self._recv_count += 1
        if self._recv_count == 1:
            log.info("[RTP] 첫 프레임 수신 (<- %s:%d)", addr[0], addr[1])
        elif self._recv_count % 250 == 0:
            log.debug("[RTP] 지금까지 %d개 프레임 수신 (<- %s:%d)", self._recv_count, addr[0], addr[1])
        self.audio.feed_decoded(pkt.payload)

    def error_received(self, exc: Exception) -> None:
        log.debug("RTP 소켓 오류: %s", exc)

    def stop(self) -> None:
        self.audio.stop()
        if self.transport is not None:
            self.transport.close()
            self.transport = None
        log.info(
            "로컬 미디어 종료 (local port %d, 송신 %d프레임 / 수신 %d프레임)",
            self.local_port, self._sent_count, self._recv_count,
        )
