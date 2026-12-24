"""
UDP 292 BHNP 채널 관리.

- 알고 있는 상대(config.PEERS)로부터 오는 신규 메시지에 자동으로 ACK.
- 문열림(코드 0x07)을 감지하면 콜백 호출.
- 통화 상태 변화(호출중/연결됨/종료임박)에 맞춰 우리 쪽에서도 하트비트를 보낼 수 있음
  (실제 월패드가 그렇게 동작하는 걸 캡처로 확인했음 -- 경비실 콘솔 쪽 상태 표시에
  필요할 수도 있어서 재현. 응답이 없어도 통화 자체엔 지장 없을 걸로 보임).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Callable, Optional

import bhnp
from config import WALLPAD_IP, BHNP_PORT, PEERS, BHNP_CODE_DOOR_OPEN

log = logging.getLogger("bhnp_channel")

DoorOpenCallback = Callable[[str], None]  # 인자: 문열림을 요청한 peer_ip
NewStatusCallback = Callable[[str, int], None]  # 인자: (보낸 peer_ip, BHNP 코드)


class BhnpChannel(asyncio.DatagramProtocol):
    def __init__(
        self, local_ip: str = WALLPAD_IP, on_door_open: Optional[DoorOpenCallback] = None,
        on_new_status: Optional[NewStatusCallback] = None,
    ):
        self.local_ip = local_ip
        self.on_door_open = on_door_open
        # 문열림(0x07) 전용 훅과 별개로, 모든 신규(ACK 아닌) BHNP 메시지를 코드
        # 상관없이 관찰하고 싶을 때 쓰는 범용 훅입니다. 예: run_pc_test.py의
        # --guard-station-sim 모드가 0x01(세션 초기화)을 감지해서 콜백 INVITE를
        # 걸어주는 데 사용 (실물 경비실기/로비폰이 그렇게 동작하는 걸 캡처로 확인).
        self.on_new_status = on_new_status
        self.transport: asyncio.DatagramTransport | None = None
        self._seq_counter: dict[str, int] = {ip: 0x0001 for ip in PEERS}

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(
            lambda: self, local_addr=(self.local_ip, BHNP_PORT)
        )
        log.info("BHNP 채널 시작 (%s:%d)", self.local_ip, BHNP_PORT)

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        peer_ip, peer_port = addr
        log.debug("BHNP 수신 (%s:%d, %d bytes): %s", peer_ip, peer_port, len(data), data.hex())
        if peer_ip not in PEERS:
            # WARNING으로 올림 -- 상대(경비실기/로비폰)가 예상과 다른 IP/인터페이스로
            # 응답을 보내면 여기서 조용히 버려지는데, 기본 INFO 레벨 로그만 보면
            # "콜백이 아예 안 온 것"처럼 보여서 원인 파악이 어려움. 발신 테스트 중
            # 이 로그가 뜬다면 실제로는 응답이 왔지만 IP가 config.PEERS와
            # 안 맞는 것이므로, 아래 %s를 CALL_TARGET_IP/PEERS 값과 대조하세요.
            log.warning("모르는 상대(%s:%d)로부터 BHNP 패킷 -- 무시 (%d bytes)", peer_ip, peer_port, len(data))
            return
        try:
            pkt = bhnp.parse_packet(data, src_ip=peer_ip, dst_ip=self.local_ip)
        except bhnp.BhnpError as e:
            log.warning("BHNP 파싱 실패 (%s): %s", peer_ip, e)
            return

        if pkt.is_ack:
            log.debug("[BHNP] %s -> 우리: ACK (seq=%s)", PEERS[peer_ip]["name"], pkt.seq.hex())
            return

        log.info("[BHNP] %s -> 우리: %s (0x%02x)", PEERS[peer_ip]["name"], pkt.code_name, pkt.code)

        # 신규 메시지는 반드시 ACK 해줘야 함 (실제 장비들도 그렇게 동작).
        # 이 상대 쪽 template/key를 아직 캡처 못 해서 config.py에 없으면
        # build_ack_for가 실패할 수 있음 -- 그래도 SIP 통화 자체는 계속 진행돼야
        # 하므로 여기서 막지 않고 경고만 남김.
        try:
            ack = bhnp.build_ack_for(pkt, local_ip=self.local_ip)
        except bhnp.BhnpError as e:
            log.warning("BHNP ACK 생성 실패 (%s): %s -- ACK 없이 계속 진행", peer_ip, e)
        else:
            self._send(ack, peer_ip)

        if self.on_new_status:
            self.on_new_status(peer_ip, pkt.code)

        if pkt.code == BHNP_CODE_DOOR_OPEN and self.on_door_open:
            self.on_door_open(peer_ip)

    def _send(self, data: bytes, peer_ip: str) -> None:
        if self.transport is None:
            log.error("BHNP transport 준비 안 됨 -- 전송 실패 (%s)", peer_ip)
            return
        # BHNP는 캡처에서 매번 다른 임시 소스포트를 쓰는 걸 확인했지만(3021, 3022 ...),
        # 목적지 포트가 항상 292로 고정이면 상대가 별문제 없이 받는 걸로 보입니다.
        log.debug("BHNP 송신 (%s:%d, %d bytes): %s", peer_ip, BHNP_PORT, len(data), data.hex())
        self.transport.sendto(data, (peer_ip, BHNP_PORT))

    def send_status(self, peer_ip: str, code: int) -> None:
        """우리(월패드) 쪽에서 상태 코드를 신규 메시지로 보냄 (예: 통화 연결됨=0x08).
        이 상대의 BHNP 헤더/key를 만들 수 없으면(IPTABLE.txt에 없는 IP 등)
        조용히 건너뜁니다 -- SIP 통화 자체(오디오)는
        BHNP 없이도 동작하므로 여기서 예외를 던져 전체 콜 흐름을 막지 않습니다."""
        if peer_ip not in PEERS:
            log.debug("BHNP 상태 전송 스킵 -- 모르는 상대 %s", peer_ip)
            return
        seq_val = self._seq_counter[peer_ip]
        self._seq_counter[peer_ip] = (seq_val + 1) & 0xFFFF
        seq = seq_val.to_bytes(2, "little")
        try:
            pkt = bhnp.build_packet(self.local_ip, peer_ip, is_ack=False, code=code, seq=seq)
        except bhnp.BhnpError as e:
            log.warning(
                "[BHNP] %s용 헤더/key를 만들 수 없어 0x%02x 전송 스킵 (%s) -- "
                "IPTABLE.txt에 이 IP가 있는지 확인하세요",
                PEERS[peer_ip]["name"], code, e,
            )
            return
        self._send(pkt, peer_ip)
        log.info("[BHNP] 우리 -> %s: 0x%02x 전송", PEERS[peer_ip]["name"], code)

    def stop(self) -> None:
        if self.transport:
            self.transport.close()
