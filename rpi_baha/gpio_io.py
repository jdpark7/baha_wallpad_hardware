"""
GPIO 버튼 입력 처리.

실제 라즈베리파이에서는 gpiozero(Button)로 응답/종료/문열림/발신 네 개의
버튼을 처리합니다. gpiozero를 가져올 수 없거나(GPIO 하드웨어가 없는 개발
PC 등) 핀 팩토리를 찾지 못하면, 자동으로 키보드 입력 시뮬레이션으로
대체됩니다 -- 터미널에 아래 키를 입력하고 Enter를 누르면 해당 버튼이 눌린
것으로 처리됩니다.

    a = 응답(answer)   h = 종료(hangup)   d = 문열림(door_open)   c = 발신(call)
"""
from __future__ import annotations

import asyncio
import logging
import sys
import threading
from typing import Callable, Optional

log = logging.getLogger("gpio_io")

ButtonCallback = Callable[[], None]

_KEY_MAP = {"a": "answer", "h": "hangup", "d": "door_open", "c": "call"}


class ButtonController:
    """answer / hangup / door_open / call, 네 개의 논리 버튼을 관리."""

    def __init__(self, pins: dict[str, Optional[int]]):
        """pins: {"answer": 17, "hangup": 27, "door_open": 22, "call": 23} 형태.
        값이 None인 버튼은 등록하지 않습니다."""
        self._pins = pins
        self._callbacks: dict[str, list[ButtonCallback]] = {name: [] for name in pins}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._gpio_buttons: dict[str, object] = {}

    def on(self, name: str, callback: ButtonCallback) -> None:
        if name not in self._callbacks:
            raise KeyError(f"알 수 없는 버튼: {name}")
        self._callbacks[name].append(callback)

    def _fire(self, name: str) -> None:
        log.debug("버튼 이벤트: %s", name)
        for cb in self._callbacks.get(name, []):
            try:
                cb()
            except Exception:
                log.exception("버튼(%s) 콜백 처리 중 오류", name)

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        try:
            self._start_gpio()
        except Exception as e:
            log.warning("GPIO 사용 불가 (%s) -- 키보드 입력으로 대체합니다", e)
            self._start_keyboard_fallback()

    def _start_gpio(self) -> None:
        from gpiozero import Button  # 하드웨어/백엔드 없으면 여기서 예외

        configured = 0
        for name, pin in self._pins.items():
            if pin is None:
                continue
            btn = Button(pin, bounce_time=0.05)
            btn.when_pressed = (lambda n=name: self._on_gpio_press(n))
            self._gpio_buttons[name] = btn
            configured += 1
        if configured == 0:
            raise RuntimeError("설정된 GPIO 핀이 하나도 없음")
        active = ", ".join(f"{n}=GPIO{p}" for n, p in self._pins.items() if p is not None)
        log.info("GPIO 버튼 사용 (%s)", active)

    def _on_gpio_press(self, name: str) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._fire, name)

    def _start_keyboard_fallback(self) -> None:
        configured = {name for name, pin in self._pins.items() if pin is not None}
        log.info(
            "키보드 시뮬레이션 모드: a=응답 h=종료 d=문열림 c=발신 (입력 후 Enter) "
            "[설정된 버튼: %s]", ", ".join(sorted(configured)) or "없음",
        )

        def reader() -> None:
            for line in sys.stdin:
                key = line.strip().lower()
                name = _KEY_MAP.get(key)
                if name is None:
                    if key:
                        log.debug("알 수 없는 키 입력: %r", key)
                    continue
                if self._loop is not None:
                    self._loop.call_soon_threadsafe(self._fire, name)

        threading.Thread(target=reader, daemon=True, name="gpio-keyboard-fallback").start()

    def stop(self) -> None:
        for btn in self._gpio_buttons.values():
            try:
                btn.close()  # type: ignore[attr-defined]
            except Exception:
                pass
        self._gpio_buttons.clear()
