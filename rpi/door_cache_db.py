"""
door_cache_db.py

LxDB(dbo.RF_CARD_Person)의 Ho/Password 값을 로컬 SQLite 캐시로 저장/조회하는
헬퍼. 네트워크나 SQL Server가 잠깐 끊겨도 로비 출입문이 계속 동작하도록 하는
오프라인 캐시이다.

** 보안 설계 (중요) **
CRC-32 체크섬 원본 값을 그대로 저장하지 않는다. 원본 DB의 CRC-32는 암호학적
해시가 아니라 4자리 비밀번호 기준 경우의 수가 1만 개뿐이라 즉시 전수 대입이
가능하기 때문에, 로컬 캐시를 그대로 복사해두면 SD카드 하나만 뽑아도 전 세대
암호를 오프라인에서 순식간에 크랙할 수 있다.

이를 완화하기 위해, 캐시에 저장할 때 CRC-32 값을 다시 한번 salt + bcrypt로
감싼다(cost factor는 BCRYPT_ROUNDS 참고). 이렇게 하면:
    - 행마다 salt가 달라서 미리 만든 테이블(rainbow table)을 재사용할 수 없다.
    - 한 번 비교(bcrypt.checkpw)에 수십~수백 ms가 걸려서, CRC-32를 그대로 들고
      전수 대입하는 것보다 자릿수 기준 수백만 배 느려진다.

** 그래도 한계는 명확히 알아둘 것 **
근본적으로 4자리 비밀번호는 경우의 수가 1만 개뿐이라, 시간과 장비(특히
bcrypt를 지원하는 GPU 크래커)가 있는 공격자라면 결국 뚫릴 수 있는 양이다.
bcrypt 래핑은 "즉시 크랙"을 "시간이 걸리는 크랙"으로 바꿔주는 것이지,
"크랙 불가능"으로 만들어주지는 않는다. 진짜로 강력하게 막고 싶다면:
    - 입주민 비밀번호 자릿수를 늘리는 정책(자릿수 1개 늘 때마다 경우의 수 10배)
    - 하드웨어 보안 모듈(TPM/Secure Element)에 키를 보관해 SD카드만으로는
      복호화 자체가 불가능하게 만드는 방법
  을 함께 검토할 것. 그리고 여전히:
    - 파일 권한을 600으로 제한 (connect() 호출 시 자동으로 적용됨)
    - 장치 인클로저에 개봉 감지(탬퍼 스위치)·잠금 적용
  은 기본으로 지킬 것.
"""

import os
import sqlite3
from pathlib import Path

import bcrypt

BCRYPT_ROUNDS = 12  # 올릴수록 안전하지만 인증 지연도 늘어남 (RPi4 기준 12 ~ 200~300ms/건)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS door_codes (
    ho            TEXT NOT NULL,
    password_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_door_codes_ho ON door_codes (ho);

CREATE TABLE IF NOT EXISTS sync_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def _ensure_file_permissions(path: Path):
    if path.exists():
        os.chmod(path, 0o600)


def connect(path: Path) -> sqlite3.Connection:
    path = Path(path)
    conn = sqlite3.connect(str(path))
    conn.executescript(_SCHEMA)
    conn.commit()
    _ensure_file_permissions(path)
    return conn


def _hash_checksum(checksum: str) -> str:
    return bcrypt.hashpw(checksum.encode("ascii"), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def replace_all(conn: sqlite3.Connection, rows):
    """rows: (ho, checksum) 튜플들의 iterable. checksum은 원본 DB의 CRC-32 값(평문).

    기존 내용을 전부 지우고 새로 채운다 — 소스 DB에서 삭제/변경된 암호도
    로컬 캐시에 그대로 반영되도록 매번 전체 교체 방식을 사용한다.
    저장 직전에 checksum을 bcrypt로 해싱하므로, 이 함수를 벗어나면 평문 CRC
    값은 메모리에도 남지 않는다.
    """
    hashed = [(str(ho), _hash_checksum(str(checksum))) for ho, checksum in rows]
    with conn:
        conn.execute("DELETE FROM door_codes")
        conn.executemany(
            "INSERT INTO door_codes (ho, password_hash) VALUES (?, ?)",
            hashed,
        )
        conn.execute(
            "INSERT INTO sync_meta (key, value) VALUES ('last_sync', datetime('now'))"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        conn.execute(
            "INSERT INTO sync_meta (key, value) VALUES ('row_count', ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(len(hashed)),),
        )


def check(conn: sqlite3.Connection, ho: str, checksum: str) -> bool:
    """ho가 일치하는 모든 행에 대해 bcrypt로 checksum을 검증한다.

    한 세대에 카드/사용자가 여러 명 등록돼 있을 수 있어 ho만으로는 유일하지
    않으므로, 후보 행들을 가져와 하나씩 bcrypt.checkpw로 비교한다.
    """
    needle = checksum.encode("ascii")
    for (stored_hash,) in conn.execute(
        "SELECT password_hash FROM door_codes WHERE ho = ?", (ho,)
    ):
        try:
            if bcrypt.checkpw(needle, stored_hash.encode("ascii")):
                return True
        except ValueError:
            continue
    return False


def last_sync(conn: sqlite3.Connection):
    cur = conn.execute("SELECT value FROM sync_meta WHERE key = 'last_sync'")
    row = cur.fetchone()
    return row[0] if row else None
