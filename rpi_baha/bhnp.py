"""
BHNP 프로토콜 (UDP 292) 인코딩/디코딩.

패킷 캡처 분석으로 밝혀진 내용:
  - 52바이트 고정 길이 UDP 페이로드
  - SIP 시그널링과 별개로 통화 상태(호출중/연결됨/문열림/종료임박)를 상대방에게
    알리는 부가 채널. 신규 메시지에는 상대가 ACK로 응답해야 함.
  - 체크섬은 XOR 기반이며 통신 쌍(두 장비 조합)마다 고정된 4바이트 key를 씀.

자세한 리버스엔지니어링 과정은 대화 로그 참고. 여기서는 확정된 규칙만 구현합니다.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Optional

from config import BHNP_TEMPLATES, BHNP_KEYS, RESERVED_BLOCK, BHNP_CODE_NAMES
from bhnp_header import make_bhnp_header, make_bhnp_key

MSG_TYPE_NEW = 0x01
MSG_TYPE_ACK = 0x10
ACK_SECOND_BYTE = 0x80

PAYLOAD_LEN = 52
MAGIC = b"BHNP"


class BhnpError(ValueError):
    pass


@dataclass
class BhnpPacket:
    is_ack: bool
    code: int          # cmd[1] -- 신규 메시지일 때만 의미 있음 (ack면 0x80)
    seq: bytes          # cmd[2:4], 2바이트, 그대로 echo 해야 하는 세션 시퀀스
    src_ip: str
    dst_ip: str

    @property
    def code_name(self) -> str:
        if self.is_ack:
            return "ACK"
        return BHNP_CODE_NAMES.get(self.code, f"알수없음(0x{self.code:02x})")


def _lookup_template(src_ip: str, dst_ip: str) -> bytes:
    # 캡처값(또는 테스트에서 패치한 값)이 있으면 우선 사용, 없으면 IPTABLE.txt로 생성
    if (src_ip, dst_ip) in BHNP_TEMPLATES:
        return BHNP_TEMPLATES[(src_ip, dst_ip)]
    try:
        return make_bhnp_header(src_ip, dst_ip)
    except (KeyError, ValueError) as e:
        raise BhnpError(f"{src_ip} -> {dst_ip} 방향 BHNP 템플릿을 만들 수 없습니다: {e}")


def _lookup_key(src_ip: str, dst_ip: str) -> bytes:
    if (src_ip, dst_ip) in BHNP_KEYS:
        return BHNP_KEYS[(src_ip, dst_ip)]
    try:
        return make_bhnp_key(src_ip, dst_ip)
    except (KeyError, ValueError):
        raise BhnpError(f"{src_ip} -> {dst_ip} 방향 BHNP key가 config.py에 없습니다.")


def _xor_bytes(a: bytes, b: bytes) -> bytes:
    return bytes(x ^ y for x, y in zip(a, b))


def build_packet(src_ip: str, dst_ip: str, *, is_ack: bool, code: int = 0, seq: bytes = b"\x00\x00") -> bytes:
    """
    src_ip -> dst_ip 방향으로 보낼 BHNP 패킷 52바이트를 생성.

    - 신규 메시지: is_ack=False, code=상태코드(예: config.BHNP_CODE_DOOR_OPEN),
      seq는 이 세션에서 아직 안 쓴 2바이트 값(보통 이전 값 +1).
    - ACK: is_ack=True, seq는 방금 받은 신규 메시지의 seq를 그대로 넣어야 함.
    """
    if len(seq) != 2:
        raise BhnpError("seq는 2바이트여야 합니다")

    template = _lookup_template(src_ip, dst_ip)
    key = _lookup_key(src_ip, dst_ip)

    if is_ack:
        cmd = bytes([MSG_TYPE_ACK, ACK_SECOND_BYTE]) + seq
    else:
        cmd = bytes([MSG_TYPE_NEW, code]) + seq

    tail = _xor_bytes(cmd, key)
    packet = template + cmd + RESERVED_BLOCK + tail
    assert len(packet) == PAYLOAD_LEN, f"패킷 길이 이상함: {len(packet)}"
    return packet


def parse_packet(data: bytes, src_ip: str, dst_ip: str) -> BhnpPacket:
    """수신한 UDP 페이로드를 파싱. src_ip/dst_ip는 IP 헤더에서 얻은 실제 값."""
    if len(data) != PAYLOAD_LEN:
        raise BhnpError(f"길이가 {PAYLOAD_LEN}바이트가 아님: {len(data)}")
    if data[:4] != MAGIC:
        raise BhnpError("BHNP 매직 바이트 불일치")

    cmd = data[32:36]
    tail = data[48:52]

    # 체크섬 검증 (key를 알고 있으면)
    try:
        key = _lookup_key(src_ip, dst_ip)
        expected_tail = _xor_bytes(cmd, key)
        if expected_tail != tail:
            raise BhnpError(
                f"체크섬 불일치: cmd={cmd.hex()} tail={tail.hex()} "
                f"expected={expected_tail.hex()} (key={key.hex()})"
            )
    except BhnpError as e:
        if "key가 config.py에" in str(e):
            pass  # key를 모르는 상대면 체크섬 검증은 건너뜀
        else:
            raise

    is_ack = cmd[0] == MSG_TYPE_ACK
    code = cmd[1]
    seq = cmd[2:4]
    return BhnpPacket(is_ack=is_ack, code=code, seq=seq, src_ip=src_ip, dst_ip=dst_ip)


def build_ack_for(received: BhnpPacket, *, local_ip: str) -> bytes:
    """받은 신규 메시지에 대한 ACK 패킷 생성 (local_ip가 보내는 쪽)."""
    return build_packet(local_ip, received.src_ip, is_ack=True, seq=received.seq)
