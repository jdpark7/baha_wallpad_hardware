"""
lobby_door.py

로비 출입문 컨트롤러 (Raspberry Pi 4B/5 → 로비 기판 J1 직결)
ESP32 펌웨어(firmware/lobby_lcd/lobby_lcd.ino)의 동작을 Python 으로 옮기고,
세대별 비밀번호는 로컬 SQLite 캐시(door_cache.db)에서 확인한다.

화면 / 동작
    0) 대기화면 : 아무 키나 누르면 세대번호 입력으로 (숫자면 첫 자리로 입력됨)
    1) 세대번호 : 3~4자리, '*' = 지우기, '#' = 확인, 4자리가 차면 자동으로 비밀번호로
    2) 비밀번호 : 4자리(화면엔 '*'), 4자리가 되면 자동 확인
    3) 결과     : "문이 열렸습니다"(릴레이 구동) / "비밀번호가 틀렸습니다" 3초 후 대기화면
    'A' = 취소(어느 화면에서든 대기화면으로). 입력 중 30초간 키가 없어도 대기화면으로.
    비밀번호를 연속 5회 틀리면 30초간 입력 잠금.

비밀번호 확인 (참조: C:\\nature\\lobby)
    door_cache.db 의 door_codes(ho, password_hash) 에서
    bcrypt(CRC32_LX(비밀번호)) 가 일치하는 행이 있는지 확인 (door_cache_db.check).
    캐시는 sync_lxdb_to_sqlite.py 가 LxDB 에서 주기적으로 채운다.

실행
    python3 lobby_door.py           # Raspberry Pi (기판 연결)
    python3 lobby_door.py --sim     # PC 시뮬레이션: 키는 콘솔에 입력, 화면은 콘솔 + screen.png
"""

import argparse
import configparser
import logging
import queue
import sys
import threading
import time
from pathlib import Path

import door_cache_db
from crc32_lx import encode_password
from lobby_board import BoardPins, KeyDebouncer, LcdConfig, LCD_W, LCD_H
from screen import Screen

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger("lobby_door")

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "config.ini"

ROOM_MIN, ROOM_MAX = 3, 4
PW_LEN = 4
KEY_CANCEL = "A"

KEY_SCAN_S = 0.010          # 키 스캔 주기 (1회 스캔 ≈ 4~5ms)
ROOM_FULL_SHOW_S = 0.4      # 세대번호 4자리 입력 후 비밀번호 화면으로 넘어가기 전 표시 시간
RESULT_S = 3.0              # 결과 화면 표시 시간
IDLE_TIMEOUT_S = 30.0       # 입력 중 키가 없으면 대기화면으로
FAIL_LOCKOUT_THRESHOLD = 5  # 연속 실패 횟수
FAIL_LOCKOUT_S = 30         # 잠금 시간


# ── 하드웨어 / 시뮬레이션 ─────────────────────────────────────────────
class Relay:
    def __init__(self, board, pin: int, open_seconds: float):
        self.board, self.pin, self.open_seconds = board, pin, open_seconds
        self._timer = None
        if board is not None:
            board.lg.gpio_claim_output(board.h, pin, 0)

    def _write(self, v: int):
        if self.board is not None:
            self.board.lg.gpio_write(self.board.h, self.pin, v)
        else:
            log.info("[sim] relay %s", "ON" if v else "OFF")

    def pulse(self):
        """문 열기: open_seconds 동안 ON (메인 루프를 막지 않음)"""
        if self._timer:
            self._timer.cancel()
        self._write(1)
        self._timer = threading.Timer(self.open_seconds, self._write, args=(0,))
        self._timer.daemon = True
        self._timer.start()

    def close(self):
        if self._timer:
            self._timer.cancel()
        self._write(0)


class SimBoard:
    """PC 시뮬레이션: 콘솔에서 키 입력(한 줄에 여러 키 가능, 예: 905#9050), 화면은 콘솔 + PNG"""

    def __init__(self, png_path: Path):
        self.png_path = png_path
        self.keys = queue.Queue()
        threading.Thread(target=self._read_stdin, daemon=True).start()

    def _read_stdin(self):
        for line in sys.stdin:
            for ch in line.strip().upper():
                self.keys.put(ch)

    def lcd_show(self, pages, force=False):
        rows = []
        for y in range(0, LCD_H, 2):           # 2줄을 한 글자(▀▄█)로
            line = []
            for x in range(LCD_W):
                top = pages[y // 8][x] >> (y % 8) & 1
                bot = pages[(y + 1) // 8][x] >> ((y + 1) % 8) & 1
                line.append(" ▀▄█"[top | bot << 1])
            rows.append("".join(line).rstrip())
        print("┌" + "─" * LCD_W + "┐")
        for r in rows:
            print("│" + r.ljust(LCD_W) + "│")
        print("└" + "─" * LCD_W + "┘", flush=True)

    def scan_keys(self):
        return None   # 시뮬레이션은 get_key 사용

    def close(self):
        pass


# ── 컨트롤러 ──────────────────────────────────────────────────────────
class DoorController:
    def __init__(self, board, screen: Screen, relay: Relay, db_conn, sim: bool):
        self.board, self.screen, self.relay, self.db = board, screen, relay, db_conn
        self.sim = sim
        self.debouncer = KeyDebouncer(press_cnt=2, release_cnt=3)
        self.stage = "idle"          # idle / room / pw / open / fail / locked
        self.room = ""
        self.pw = ""
        self.stage_t = time.monotonic()
        self.fail_count = 0
        self.locked_until = 0.0
        self._shown_lock_s = None
        self._go_idle()

    # 화면
    def _redraw(self):
        s = self.screen
        if self.stage == "idle":
            s.idle()
        elif self.stage == "room":
            s.room(self.room, ROOM_MAX)
        elif self.stage == "pw":
            s.password(len(self.pw), PW_LEN)
        elif self.stage == "open":
            s.opened()
        elif self.stage == "fail":
            s.denied()
        elif self.stage == "locked":
            s.locked(self._lock_remaining())
        self.board.lcd_show(s.pages())
        if self.sim:
            s.img.convert("L").point(lambda v: 0 if v else 255).resize(
                (LCD_W * 4, LCD_H * 4), 0).save(self.board.png_path)

    def _set_stage(self, stage: str):
        self.stage = stage
        self.stage_t = time.monotonic()
        self._redraw()

    def _go_idle(self):
        self.room = ""
        self.pw = ""
        self._set_stage("idle")

    def _lock_remaining(self) -> int:
        return max(0, int(self.locked_until - time.monotonic() + 0.999))

    # 비밀번호 확인
    def _verify(self):
        try:
            ok = door_cache_db.check(self.db, self.room, encode_password(self.pw))
        except Exception:
            log.exception("로컬 캐시 조회 실패")
            ok = False
        self.pw = ""                      # 평문 비밀번호는 바로 지움
        if ok:
            log.info("ACCESS GRANTED - Ho=%s", self.room)
            self.fail_count = 0
            self.relay.pulse()
            self._set_stage("open")
        else:
            self.fail_count += 1
            log.warning("ACCESS DENIED - Ho=%s (fail_count=%d)", self.room, self.fail_count)
            if self.fail_count >= FAIL_LOCKOUT_THRESHOLD:
                self.fail_count = 0
                self.locked_until = time.monotonic() + FAIL_LOCKOUT_S
                log.warning("Too many failed attempts. Locked for %ds", FAIL_LOCKOUT_S)
                self._set_stage("locked")
            else:
                self._set_stage("fail")

    # 키 처리
    def on_key(self, k: str):
        log.debug("Key: %s", k)
        if self.stage == "locked":
            return
        if k == KEY_CANCEL:                       # 취소: 어느 화면에서든 대기화면으로
            if self.stage != "idle":
                self._go_idle()
            return

        digit = k.isdigit()
        if self.stage == "idle":                  # 아무 키나 → 세대번호 입력
            self.room = k if digit else ""
            self.pw = ""
            self._set_stage("room")
            return

        if self.stage == "room":
            if len(self.room) >= ROOM_MAX:        # 4자리 다 참 → 곧 비밀번호로 넘어감
                return
            if digit:
                self.room += k
            elif k == "*":
                self.room = self.room[:-1]
            elif k == "#" and ROOM_MIN <= len(self.room) <= ROOM_MAX:
                self.pw = ""
                self._set_stage("pw")
                return
        elif self.stage == "pw":
            if digit and len(self.pw) < PW_LEN:
                self.pw += k
            elif k == "*":
                self.pw = self.pw[:-1]
            if len(self.pw) == PW_LEN or (k == "#" and self.pw):
                self._redraw()                    # 마지막 '*' 를 보여준 뒤 확인
                self._verify()
                return
        else:                                     # 결과 화면 표시 중엔 키 무시
            return
        self.stage_t = time.monotonic()
        self._redraw()

    # 주기 처리
    def tick(self):
        dt = time.monotonic() - self.stage_t
        if self.stage == "room" and len(self.room) >= ROOM_MAX and dt > ROOM_FULL_SHOW_S:
            self.pw = ""
            self._set_stage("pw")
        elif self.stage in ("open", "fail") and dt > RESULT_S:
            self._go_idle()
        elif self.stage in ("room", "pw") and dt > IDLE_TIMEOUT_S:
            self._go_idle()
        elif self.stage == "locked":
            remain = self._lock_remaining()
            if remain == 0:
                self._go_idle()
            elif remain != self._shown_lock_s:
                self._shown_lock_s = remain
                self._redraw()

    def run(self):
        log.info("Door controller started. Waiting for keypad input...")
        next_scan = time.monotonic()
        while True:
            if self.sim:
                try:
                    self.on_key(self.board.keys.get(timeout=KEY_SCAN_S))
                except queue.Empty:
                    pass
            else:
                for k in self.debouncer.update(self.board.scan_keys()):
                    self.on_key(k)
                next_scan += KEY_SCAN_S
                time.sleep(max(0.0, next_scan - time.monotonic()))
                if time.monotonic() - next_scan > 0.5:   # 오래 밀렸으면 기준 재설정
                    next_scan = time.monotonic()
            self.tick()


# ── 설정 / 시작 ───────────────────────────────────────────────────────
def load_config() -> configparser.ConfigParser:
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    if CONFIG_PATH.exists():
        cfg.read(CONFIG_PATH, encoding="utf-8")
    else:
        log.warning("%s 가 없어 기본값으로 실행합니다 (config.example.ini 참고)", CONFIG_PATH)
    return cfg


def make_pins(cfg) -> BoardPins:
    p = BoardPins()
    if cfg.has_section("board"):
        b = cfg["board"]
        if "bus" in b:
            p.bus = [int(x) for x in b["bus"].replace(",", " ").split()]
            if len(p.bus) != 8:
                raise ValueError("[board] bus 에는 GPIO 8개가 필요합니다")
        for name in ("key_oe", "key_clk", "a0", "csb", "res", "rw", "e"):
            if name in b:
                setattr(p, name, b.getint(name))
    return p


def make_lcd_config(cfg) -> LcdConfig:
    c = LcdConfig()
    if cfg.has_section("lcd"):
        l = cfg["lcd"]
        c.contrast = l.getint("contrast", c.contrast)
        c.reg_ratio = l.getint("reg_ratio", c.reg_ratio)
        c.adc_reverse = l.getboolean("adc_reverse", c.adc_reverse)
        c.com_reverse = l.getboolean("com_reverse", c.com_reverse)
        c.col_offset = l.getint("col_offset", c.col_offset)
    return c


def resolve_sqlite_path(cfg) -> Path:
    raw = cfg.get("sqlite", "path", fallback="door_cache.db")
    path = Path(raw)
    return path if path.is_absolute() else HERE / raw


def main():
    ap = argparse.ArgumentParser(description="로비 출입문 컨트롤러")
    ap.add_argument("--sim", action="store_true", help="하드웨어 없이 PC 에서 시뮬레이션")
    args = ap.parse_args()

    cfg = load_config()
    sqlite_path = resolve_sqlite_path(cfg)
    if not sqlite_path.exists():
        raise FileNotFoundError(f"{sqlite_path} 가 없습니다. sync_lxdb_to_sqlite.py 로 먼저 만드세요.")
    db_conn = door_cache_db.connect(sqlite_path)
    synced_at = door_cache_db.last_sync(db_conn)
    if synced_at is None:
        log.warning("로컬 캐시(%s)가 비어 있습니다. sync_lxdb_to_sqlite.py 를 먼저 실행하세요.", sqlite_path)
    else:
        log.info("로컬 캐시 마지막 동기화: %s", synced_at)

    screen = Screen(cfg.get("screen", "font", fallback=""))

    if args.sim:
        board = SimBoard(HERE / "screen.png")
        relay = Relay(None, 0, cfg.getfloat("gpio", "open_seconds", fallback=3.0))
        print("시뮬레이션: 키를 입력하고 Enter (예: 905#9050, A=취소). Ctrl+C 로 종료.")
    else:
        from lobby_board import LobbyBoard
        board = LobbyBoard(make_pins(cfg), make_lcd_config(cfg),
                           gpiochip=cfg.getint("board", "gpiochip", fallback=0))
        relay = Relay(board, cfg.getint("gpio", "relay_pin", fallback=17),
                      cfg.getfloat("gpio", "open_seconds", fallback=3.0))

    ctrl = DoorController(board, screen, relay, db_conn, sim=args.sim)
    try:
        ctrl.run()
    except KeyboardInterrupt:
        pass
    finally:
        relay.close()
        board.close()
        db_conn.close()


if __name__ == "__main__":
    main()
