"""
sync_lxdb_to_sqlite.py

LxDB(dbo.RF_CARD_Person)의 Ho/Password 컬럼을 로컬 SQLite 캐시(config.ini의
[sqlite] path, 기본 door_cache.db)로 동기화한다. door_controller.py는 이 로컬
캐시를 조회해서 문을 여닫으므로, 네트워크나 SQL Server가 잠깐 끊겨도 로비
출입은 계속 동작한다.

동기화 중 DB 조회가 실패하면 기존 로컬 캐시는 건드리지 않고 그대로 둔다
(네트워크 장애 때문에 캐시가 비어버려서 아무도 못 들어오는 상황을 방지).

주기 실행 예시 (systemd timer, 5분마다):

    /etc/systemd/system/lxdb-sync.service
        [Unit]
        Description=Sync LxDB RF_CARD_Person to local SQLite cache

        [Service]
        Type=oneshot
        WorkingDirectory=/home/pi/lobby
        ExecStart=/usr/bin/python3 sync_lxdb_to_sqlite.py

    /etc/systemd/system/lxdb-sync.timer
        [Unit]
        Description=Run lxdb-sync every 5 minutes

        [Timer]
        OnBootSec=30
        OnUnitActiveSec=5min

        [Install]
        WantedBy=timers.target

    sudo systemctl daemon-reload
    sudo systemctl enable --now lxdb-sync.timer

보안 참고:
    이 스크립트가 쓰는 [db] 계정은 RF_CARD_Person에 대한 SELECT 권한만 있는
    전용 계정으로 교체할 것을 강력히 권장한다 (door_controller.py 상단 주석의
    CREATE LOGIN 예시 참고). sa 그대로 두면, 이 스크립트가 도는 장치가 뚫렸을 때
    DB 전체 관리자 권한까지 함께 유출된다.
"""

import configparser
import logging
import sys
from pathlib import Path

import pymssql

import door_cache_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("lxdb_sync")

CONFIG_PATH = Path(__file__).with_name("config.ini")


def load_config() -> configparser.ConfigParser:
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"{CONFIG_PATH} 가 없습니다.")
    cfg = configparser.ConfigParser()
    cfg.read(CONFIG_PATH, encoding="utf-8")
    return cfg


def resolve_sqlite_path(cfg: configparser.ConfigParser) -> Path:
    raw = cfg.get("sqlite", "path", fallback="door_cache.db")
    path = Path(raw)
    if not path.is_absolute():
        path = Path(__file__).with_name(raw)
    return path


def fetch_rows(cfg: configparser.ConfigParser):
    conn = pymssql.connect(
        server=cfg.get("db", "server"),
        user=cfg.get("db", "user"),
        password=cfg.get("db", "password"),
        database=cfg.get("db", "database"),
        timeout=10,
        login_timeout=10,
    )
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT Ho, Password FROM dbo.RF_CARD_Person "
            "WHERE Ho IS NOT NULL AND Password IS NOT NULL AND Password <> ''"
        )
        return cur.fetchall()
    finally:
        conn.close()


def main():
    cfg = load_config()
    sqlite_path = resolve_sqlite_path(cfg)

    try:
        rows = fetch_rows(cfg)
    except Exception:
        log.exception("LxDB 조회 실패 - 기존 로컬 캐시를 그대로 유지합니다")
        sys.exit(1)

    conn = door_cache_db.connect(sqlite_path)
    try:
        door_cache_db.replace_all(conn, rows)
        log.info("동기화 완료: %d건 (%s)", len(rows), sqlite_path)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
