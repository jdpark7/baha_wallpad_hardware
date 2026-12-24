"""
BHNP 32바이트 헤더 템플릿 / 체크섬 key 생성기.

캡처한 6개 템플릿(CAPTURED_SAMPLES)을 분석한 결과, 헤더는 다음 규칙으로
만들어집니다 (6개 모두 이 규칙으로 재현되는 것을 확인함 -- verify_captured() 참고):

    [0:8]   b"BHNP0.0a"
    [8:20]  수신측 주소 필드 (12바이트 ASCII)
    [20:32] 발신측 주소 필드 (12바이트 ASCII)

    주소 필드 = "0000" + 동(4자리) + 장비번호(4자리)
        월패드(WP) 101동 905호   -> "0000" "0101" "0905"
        로비폰(LP) 101동 9번     -> "0000" "0101" "LP09"
        경비실기(GP) 0번         -> "0000" "0000" "GP00"

체크섬 key 역시 따로 캡처할 필요가 없습니다. key는 페이로드 [0:48]
(헤더 32바이트 + reserved 12바이트)를 4바이트 단위로 모두 XOR한 값과 같습니다.
즉 tail = 페이로드 [0:48]의 4바이트 워드 12개를 XOR한 값 (cmd 포함).

어떤 IP가 어떤 장비(동/호)인지는 IPTABLE.txt에서 읽어옵니다.
  형식: 종류, 동, 호(번호), ip1, ip2, ip3, ip4, 넷마스크비트, 기타...
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache, reduce

# 주의: config.py가 PEERS를 만들 때 이 모듈을 import하므로, 여기서는 config를
# 모듈 최상단에서 import하지 않습니다 (순환 import 방지 -- 필요한 곳에서 지연 import).

IPTABLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "IPTABLE.txt")

HEADER_PREFIX = b"BHNP0.0a"

# Wireshark로 캡처한 원본 (src_ip, dst_ip) -> (헤더 hex, key hex). 생성 규칙 검증용.
CAPTURED_SAMPLES = {
    ("10.2.9.5", "10.0.250.1"): ("42484e50302e3061303030303030303047503030303030303031303130393035", "050e7e35"),
    ("10.0.250.1", "10.2.9.5"): ("42484e50302e3061303030303031303130393035303030303030303047503030", "050e7e35"),
    ("10.0.100.9", "10.0.250.1"): ("42484e50302e306130303030303030304750303030303030303130314c503039", "79677e39"),
    ("10.0.250.1", "10.0.100.9"): ("42484e50302e306130303030303130314c503039303030303030303047503030", "79677e39"),
    ("10.0.100.9", "10.2.9.5"): ("42484e50302e306130303030303130313039303530303030303130314c503039", "0e0f7e3d"),
    ("10.2.9.5", "10.0.100.9"): ("42484e50302e306130303030303130314c503039303030303031303130393035", "0e0f7e3d"),
}

# IPTABLE.txt에 없는 IP(루프백 테스트, PC-PC 테스트 등)용 주소 필드 오버라이드.
# register_device_as() / register_test_device()로만 채웁니다. 값은 12바이트 주소 필드.
_extra_fields: dict[str, bytes] = {}


@dataclass(frozen=True)
class Device:
    kind: str   # "WP"(월패드) / "LP"(로비폰) / "GP"(경비실기) / "TV" ...
    dong: int
    num: int    # WP면 호수(905), LP/GP면 장비 번호
    ip: str
    label: str = ""  # IPTABLE 9번째 열 (GP는 '관리실' 같은 이름, WP는 모델/타입 코드로 보임)

    @property
    def display_name(self) -> str:
        if self.kind == "WP":
            return f"{self.dong}동 {self.num}호"
        if self.kind == "LP":
            return f"로비폰({self.dong}동 {self.num}번)"
        if self.kind == "GP":
            return f"경비실기({self.label or self.num})"
        return f"{self.kind}({self.ip})"

    @property
    def sip_id(self) -> str:
        """SIP 상에서 쓰는 ID. WP/LP는 device_id와 같고, GP는 캡처상 '00000000'
        (GP 0번)이라 동(4자리)+번호(4자리)로 추정합니다 -- GP 1번 이상은 미확인."""
        if self.kind == "GP":
            return f"{self.dong:04d}{self.num:04d}"
        return self.device_id

    @property
    def device_id(self) -> str:
        """SIP/BHNP에서 쓰는 8자리 ID (예: '01010905', '0101LP09', '0000GP00')."""
        if self.kind == "WP":
            suffix = f"{self.num:04d}"
        elif self.kind in ("LP", "GP"):
            suffix = f"{self.kind}{self.num:02d}"
        else:
            raise ValueError(f"{self.kind} 장비의 BHNP 주소 규칙은 확인되지 않았습니다 ({self.ip})")
        return f"{self.dong:04d}{suffix}"

    @property
    def bhnp_field(self) -> bytes:
        """BHNP 헤더에 들어가는 12바이트 주소 필드."""
        return ("0000" + self.device_id).encode("ascii")


@lru_cache(maxsize=None)
def load_iptable(path: str = IPTABLE_PATH) -> dict[str, Device]:
    """IPTABLE.txt를 읽어서 {ip: Device} 딕셔너리를 반환."""
    devices: dict[str, Device] = {}
    with open(path, encoding="cp949", errors="replace") as f:
        for line in f:
            cols = [c.strip() for c in line.split(",")]
            if len(cols) < 7:
                continue  # 빈 줄, 첫 줄(버전 번호) 등
            try:
                kind = cols[0]
                dong, num = int(cols[1]), int(cols[2])
                ip = ".".join(str(int(c)) for c in cols[3:7])
            except ValueError:
                continue
            label = cols[8] if len(cols) > 8 else ""
            devices[ip] = Device(kind=kind, dong=dong, num=num, ip=ip, label=label)
    return devices


def register_device_as(ip: str, like_ip: str) -> None:
    """테스트용: ip를 IPTABLE의 like_ip 장비와 같은 주소 필드로 취급.
    예) register_device_as("127.0.0.1", "10.2.9.5")  # 루프백을 905호처럼"""
    _extra_fields[ip] = lookup_device(like_ip).bhnp_field


def register_test_device(ip: str, device_id: str) -> None:
    """테스트용: IPTABLE에 없는 ip에 임의 ID(최대 12자 ASCII)를 붙임.
    12자 미만이면 앞을 '0'으로 채움 (8자리 ID면 실제 규칙 "0000"+ID와 동일)."""
    field = device_id.rjust(12, "0").encode("ascii")
    if len(field) != 12:
        raise ValueError(f"device_id는 12자 이하 ASCII여야 합니다: {device_id!r}")
    _extra_fields[ip] = field


def _address_field(ip: str) -> bytes:
    if ip in _extra_fields:
        return _extra_fields[ip]
    return lookup_device(ip).bhnp_field


def lookup_device(ip: str) -> Device:
    try:
        return load_iptable()[ip]
    except KeyError:
        raise KeyError(f"{ip}가 IPTABLE.txt에 없습니다") from None


def make_bhnp_header(src_ip: str, dst_ip: str) -> bytes:
    """src_ip -> dst_ip 방향 BHNP 32바이트 헤더 템플릿 생성."""
    header = HEADER_PREFIX + _address_field(dst_ip) + _address_field(src_ip)
    assert len(header) == 32
    return header


def _xor_words(data: bytes) -> bytes:
    words = [data[i:i + 4] for i in range(0, len(data), 4)]
    return reduce(lambda a, b: bytes(x ^ y for x, y in zip(a, b)), words)


def make_bhnp_key(src_ip: str, dst_ip: str) -> bytes:
    """src_ip <-> dst_ip 통신 쌍의 4바이트 체크섬 key 생성 (방향과 무관하게 같은 값)."""
    from config import RESERVED_BLOCK
    return _xor_words(make_bhnp_header(src_ip, dst_ip) + RESERVED_BLOCK)


def verify_captured() -> None:
    """캡처 원본(CAPTURED_SAMPLES)과 생성 결과가 일치하는지 확인."""
    for (src, dst), (tpl_hex, key_hex) in CAPTURED_SAMPLES.items():
        gen = make_bhnp_header(src, dst)
        key = make_bhnp_key(src, dst)
        ok = gen.hex() == tpl_hex and key.hex() == key_hex
        print(f"{'OK  ' if ok else 'FAIL'} {src:>11} -> {dst:<11} {gen.decode()} key={key.hex()}")
        assert ok


if __name__ == "__main__":
    import sys

    verify_captured()
    if len(sys.argv) == 3:
        src, dst = sys.argv[1], sys.argv[2]
        print(f"\n{src} -> {dst}")
        print("  header:", make_bhnp_header(src, dst).hex(), make_bhnp_header(src, dst).decode())
        print("  key   :", make_bhnp_key(src, dst).hex())
        print("  ID    :", lookup_device(dst).device_id)
