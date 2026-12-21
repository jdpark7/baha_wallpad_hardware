"""
crc32_lx.py

LxDB dbo.RF_CARD_Person.Password 컬럼과 동일한 방식으로 체크섬을 계산한다.

원본 로직 출처: RFIssue/RFIssue/RFProcess.cs
    (GetCRCStringFromNumber / GetCRC32FromNumber / CreateCRCTable / UpdateChecksum)
    동일 로직이 interface.LBS/Interface.LBS/DataBase/Utility.cs 에도 중복되어 있음.

표준 CRC-32(다항식 0xEDB88320)가 아니라 커스텀 다항식 0x7DB88320을 사용하는
reflected CRC-32 변형이며, 초기값 0 / 최종 XOR 없음 / 결과는 8자리 대문자 HEX.

검증: encode_password("9050") == "0AD1DF1F"  (실제 LxDB 저장값과 대조 확인됨)
"""

POLY = 0x7DB88320  # 2109244192


def _build_table():
    table = [0] * 256
    for n in range(256):
        c = n
        for _ in range(8):
            c = (c >> 1) ^ POLY if c & 1 else c >> 1
        table[n] = c & 0xFFFFFFFF
    return table


_TABLE = _build_table()


def encode_password(password: str) -> str:
    """숫자 비밀번호 문자열을 LxDB와 동일한 8자리 대문자 HEX 체크섬으로 변환.

    예: encode_password("9050") -> "0AD1DF1F"
    """
    crc = 0
    for byte in password.encode("ascii"):
        crc = (crc >> 8) ^ _TABLE[(crc & 0xFF) ^ byte]
        crc &= 0xFFFFFFFF
    return f"{crc:08X}"


if __name__ == "__main__":
    result = encode_password("9050")
    assert result == "0AD1DF1F", f"self-test failed: {result}"
    print("self-test OK:", result)
