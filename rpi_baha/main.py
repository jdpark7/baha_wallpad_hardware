#!/usr/bin/env python3
"""
월패드 폰 진입점 (오디오 전용).

라즈베리파이 자신이 세대 월패드 단말 역할을 합니다 (경비실기/로비폰과 직접
SIP 통화, 오디오는 로컬 마이크/스피커, 응답/종료/문열림/발신은 GPIO 버튼).

실행 전에 라즈베리파이 네트워크 인터페이스에 config.WALLPAD_IP가 실제로
잡혀 있어야 합니다 (기존 월패드 IP를 그대로 이어받는 구조). README.md 참고.

실행:
    sudo python3 main.py
(포트 5060/292는 1024 미만이 아니지만, 관습적으로 표준 SIP 포트를 쓰다 보니
 다른 프로세스와의 충돌 확인 차원에서 권한 이슈가 생기면 sudo로 실행)
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal

from wallpad_ua import WallpadPhoneApp
from config import WALLPAD_IP, WALLPAD_SIP_PORT, PEERS, CALL_TARGET_IP

# 환경변수 WALLPAD_DEBUG=1 로 실행하면 실제 주고받는 SIP 메시지 원문(요청/응답
# 전체)까지 로그에 찍힙니다. 실물 장비와 통화가 이상하게 동작할 때 원인 파악용.
#   Windows PowerShell: $env:WALLPAD_DEBUG=1; python main.py
#   Windows cmd:        set WALLPAD_DEBUG=1 && python main.py
_DEBUG = os.environ.get("WALLPAD_DEBUG") == "1"

logging.basicConfig(
    level=logging.DEBUG if _DEBUG else logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("main")


async def main() -> None:
    log.info("=== 월패드 폰 (오디오 전용) ===")
    log.info("월패드 역할 IP: %s:%d", WALLPAD_IP, WALLPAD_SIP_PORT)
    log.info("등록된 인터콤 상대: %s", ", ".join(f"{ip}({v['name']})" for ip, v in PEERS.items()))
    log.info("발신 버튼 대상: %s (%s)", CALL_TARGET_IP, PEERS.get(CALL_TARGET_IP, {}).get("name", "?"))

    app = WallpadPhoneApp()
    await app.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass  # Windows(ProactorEventLoop)는 시그널 핸들러 등록을 지원 안 함 -- Ctrl+C(KeyboardInterrupt)로 대체

    log.info("준비 완료 -- 대기 중 (Ctrl+C로 종료)")
    try:
        await stop_event.wait()
    except KeyboardInterrupt:
        pass
    log.info("종료합니다")


if __name__ == "__main__":
    asyncio.run(main())
