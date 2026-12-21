"""
lobby_board.py

로비 기판(lobby_orig.kicad_sch)을 Raspberry Pi GPIO로 직접 구동한다.
(ESP32 펌웨어 firmware/lobby_lcd/lobby_lcd.ino 의 저수준 부분을 Python 으로 옮긴 것)

  - LCD : JHD12864-G39IBFWD-F1-B3 (ST7565R, 128x64), 6800 병렬 방식
  - 키패드 : 74LVC574(U3, 행 출력) + 74LVC245(U1, 열 입력) 4x4

GPIO 는 lgpio 로 제어한다 (Raspberry Pi 4 / 5 모두 동작, 데몬 불필요).
    sudo apt install python3-lgpio

── J1 신호 (기판 회로도 기준) ─────────────────────────────────────────
  J1.1  +3.3V          J1.19,20 GND
  J1.4~11  BUS0~BUS7   (U1, U2, U3 공용 데이터 버스)
  J1.12 KEY_OE  -> U1 /OE   키패드 열 읽기 (LOW=활성)
  J1.13 KEY_CLK -> U3 CLK   키패드 행 래치 (상승엣지)
  J1.14 A0      -> LCD A0
  J1.15 CSB     -> LCD /CS + U2 /OE
  J1.16 RES     -> LCD /RES
  J1.17 EWR     -> LCD R/W (LOW=쓰기)
  J1.18 ERD     -> LCD E   (HIGH 펄스) + U2 DIR

  버스 공유 규칙 (충돌 방지)
   - LCD 쓰기 : KEY_OE=HIGH(U1 off), 버스=출력, CSB=LOW 구간에만 U2 on
   - 키 읽기  : CSB=HIGH(U2 off), 버스=입력(외부 10k 풀업), 그 다음 KEY_OE=LOW
     ※ U1 은 BUS0~7 전부를 구동하므로 키 읽기 동안은 8비트 모두 입력이어야 함
"""

import time
from dataclasses import dataclass, field

LCD_W, LCD_H = 128, 64

# 키맵 (Row 2, Col 3 = 'C' 자리는 미구현 → None)
KEY_MAP = [
    ["1", "2", "3", "A"],
    ["4", "5", "6", "B"],
    ["7", "8", "9", None],
    ["*", "0", "#", "D"],
]


@dataclass
class BoardPins:
    """J1 신호 → Raspberry Pi BCM GPIO 번호 (config.ini [board] 에서 변경 가능)"""
    bus: list = field(default_factory=lambda: [5, 6, 12, 13, 16, 19, 20, 21])  # BUS0..7
    key_oe: int = 22
    key_clk: int = 23
    a0: int = 24
    csb: int = 25
    res: int = 26
    rw: int = 27
    e: int = 4


@dataclass
class LcdConfig:
    adc_reverse: bool = False   # 좌우 반전(0xA1)
    com_reverse: bool = True    # 상하 반전(0xC8)
    col_offset: int = 0         # ADC 반전 시 보통 4
    bias_1_7: bool = False      # False: 1/9 bias(0xA2)
    reg_ratio: int = 5          # 내부 저항비 0~7
    contrast: int = 0x10        # 전자볼륨 0~63


def _busy_wait_us(us: float):
    end = time.perf_counter() + us / 1e6
    while time.perf_counter() < end:
        pass


def _wait_us(us: float):
    # 0.5ms 이상은 sleep (CPU 절약), 그보다 짧으면 busy-wait
    if us >= 500:
        time.sleep(us / 1e6)
    else:
        _busy_wait_us(us)


class LobbyBoard:
    KEY_ROW_SETTLE_US = 700   # 행 래치 후 RC 안정화 대기 (기존 기판 특성)

    def __init__(self, pins: BoardPins = None, lcd: LcdConfig = None, gpiochip: int = 0):
        import lgpio  # RPi 에서만 필요 (시뮬레이션 모드는 이 클래스를 쓰지 않음)

        self.lg = lgpio
        self.p = pins or BoardPins()
        self.lcfg = lcd or LcdConfig()
        self.h = lgpio.gpiochip_open(gpiochip)
        self._bus_out = None   # None: 미설정, True: 출력, False: 입력
        self._sent = [None] * (LCD_H // 8)   # 페이지별 마지막 전송 내용 (변경분만 전송)

        w = lgpio.gpio_claim_output
        # 가장 먼저: U1/U2 off 로 버스 충돌 방지
        w(self.h, self.p.key_oe, 1)    # U1 off
        w(self.h, self.p.csb, 1)       # LCD 비선택, U2 off
        w(self.h, self.p.e, 0)         # LCD E 비활성
        w(self.h, self.p.rw, 1)
        w(self.h, self.p.a0, 0)
        w(self.h, self.p.key_clk, 0)
        w(self.h, self.p.res, 1)
        self._bus_input()

        self._key_latch(0xFF)          # 574 래치 초기화 (모든 행 HIGH)
        self.lcd_init()

    def close(self):
        try:
            self.lg.gpio_write(self.h, self.p.csb, 1)
            self.lg.gpio_write(self.h, self.p.key_oe, 1)
            self._bus_input()
        finally:
            self.lg.gpiochip_close(self.h)

    # ── 공용 버스 ─────────────────────────────────────────────────────
    def _bus_output(self):
        if self._bus_out is True:
            return
        self.lg.gpio_write(self.h, self.p.key_oe, 1)        # U1 이 버스를 잡지 않게 먼저 끔
        if self._bus_out is False:
            self.lg.group_free(self.h, self.p.bus[0])
        self.lg.group_claim_output(self.h, self.p.bus, [1] * 8)
        self._bus_out = True

    def _bus_input(self):
        if self._bus_out is False:
            return
        if self._bus_out is True:
            self.lg.group_free(self.h, self.p.bus[0])
        self.lg.group_claim_input(self.h, self.p.bus)       # 외부 10k 풀업 사용
        self._bus_out = False

    def _bus_write(self, v: int):
        self._bus_output()
        self.lg.group_write(self.h, self.p.bus[0], v & 0xFF)

    # ── LCD (ST7565R, 6800 방식) ──────────────────────────────────────
    # 쓰기: A0, R/W=LOW, 데이터 → E HIGH → /CS LOW → /CS HIGH(래치) → E LOW
    #   E 는 U2 DIR 도 겸하므로 E=HIGH(A→B)가 된 뒤에만 /CS(=U2 /OE)를 내리고,
    #   E 를 내리기 전에 /CS 를 먼저 올려 U2 방향이 바뀌는 동안 버스 충돌을 막는다.
    #   (Python 호출 자체가 수 µs 라 데이터시트 타이밍(수십~수백 ns)은 자동으로 만족)
    def _lcd_write(self, is_data: bool, v: int):
        g = self.lg.gpio_write
        g(self.h, self.p.a0, 1 if is_data else 0)
        g(self.h, self.p.rw, 0)
        self._bus_write(v)
        g(self.h, self.p.e, 1)
        g(self.h, self.p.csb, 0)
        g(self.h, self.p.csb, 1)
        g(self.h, self.p.e, 0)

    def _lcd_cmd(self, *cmds):
        for c in cmds:
            self._lcd_write(False, c)
        self.lg.gpio_write(self.h, self.p.rw, 1)

    def lcd_init(self):
        c = self.lcfg
        g = self.lg.gpio_write
        g(self.h, self.p.res, 0); time.sleep(0.005)          # 하드웨어 리셋
        g(self.h, self.p.res, 1); time.sleep(0.005)
        self._lcd_cmd(0xE2); time.sleep(0.002)              # 소프트 리셋
        self._lcd_cmd(0xA3 if c.bias_1_7 else 0xA2,
                      0xA1 if c.adc_reverse else 0xA0,
                      0xC8 if c.com_reverse else 0xC0,
                      0x40)
        self._lcd_cmd(0x2C); time.sleep(0.05)               # 부스터 ON
        self._lcd_cmd(0x2E); time.sleep(0.05)               # + 레귤레이터
        self._lcd_cmd(0x2F); time.sleep(0.05)               # + 팔로워
        self._lcd_cmd(0x20 | (c.reg_ratio & 7),
                      0x81, c.contrast & 0x3F,              # 전자볼륨(명암)
                      0xA6, 0xA4, 0xAF)                     # 정상표시, 전체점등 OFF, 표시 ON
        self._sent = [None] * (LCD_H // 8)

    def lcd_show(self, pages, force: bool = False):
        """pages: 8개 page × 128바이트 (ST7565 page 구조). 바뀐 page 만 전송."""
        off = self.lcfg.col_offset
        for page, data in enumerate(pages):
            data = bytes(data)
            if not force and self._sent[page] == data:
                continue
            self._lcd_write(False, 0xB0 | page)
            self._lcd_write(False, 0x10 | (off >> 4))
            self._lcd_write(False, 0x00 | (off & 0x0F))
            for b in data:
                self._lcd_write(True, b)
            self._sent[page] = data
        self.lg.gpio_write(self.h, self.p.rw, 1)

    # ── 키패드 ────────────────────────────────────────────────────────
    def _key_latch(self, v: int):
        g = self.lg.gpio_write
        g(self.h, self.p.key_oe, 1)                          # U1 off
        self._bus_write(v)
        g(self.h, self.p.key_clk, 0)
        g(self.h, self.p.key_clk, 1)                         # 상승엣지에서 래치
        g(self.h, self.p.key_clk, 0)

    def scan_keys(self) -> int:
        """16개 키 상태 비트마스크 (bit = row*4 + col, 1=눌림). 모든 행을 끝까지 읽음."""
        g, r = self.lg.gpio_write, self.lg.gpio_read
        mask = 0
        g(self.h, self.p.csb, 1)                             # U2 off 확인
        for row in range(4):
            self._key_latch(0xF0 | (~(1 << row) & 0x0F))     # 선택한 행만 LOW
            _wait_us(self.KEY_ROW_SETTLE_US)
            self._bus_input()
            _wait_us(100)
            g(self.h, self.p.key_oe, 0)                      # U1 on
            _wait_us(20)
            for col in range(4):
                if KEY_MAP[row][col] and r(self.h, self.p.bus[col]) == 0:
                    mask |= 1 << (row * 4 + col)
            g(self.h, self.p.key_oe, 1)                      # U1 off
        self._key_latch(0xFF)                                # 래치를 All HIGH 로 복귀
        return mask


class KeyDebouncer:
    """키마다 따로 디바운스. 새로 눌린 키를 순서대로 돌려준다.

    press_cnt 회 연속 눌림 → 눌림 확정(이때 1번 반환)
    release_cnt 회 연속 떨어짐 → 떼짐 확정 (뗄 때 바운스로 두 번 입력되는 것 방지)
    """

    def __init__(self, press_cnt: int = 2, release_cnt: int = 3):
        self.press_cnt = press_cnt
        self.release_cnt = release_cnt
        self.down = 0
        self.cnt = [0] * 16

    def update(self, raw: int):
        pressed = []
        for i in range(16):
            bit = 1 << i
            is_down, raw_down = bool(self.down & bit), bool(raw & bit)
            if raw_down == is_down:
                self.cnt[i] = 0
                continue
            self.cnt[i] += 1
            if self.cnt[i] >= (self.press_cnt if raw_down else self.release_cnt):
                self.cnt[i] = 0
                self.down ^= bit
                if raw_down:
                    pressed.append(KEY_MAP[i // 4][i % 4])
        return pressed
