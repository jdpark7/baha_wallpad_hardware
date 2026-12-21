"""
screen.py

128x64 화면 내용을 Pillow 로 그려서 ST7565 page 형식(8 page × 128 바이트)으로 변환한다.
ESP32 펌웨어와 달리 TTF 글꼴을 직접 쓰므로 폰트 헤더를 따로 만들 필요가 없다.

    sudo apt install fonts-nanum python3-pil

글자 크기 (ESP32 펌웨어와 같은 배치)
    기본 : 12px, 줄 높이 16px
    큰   : 17px (기본의 약 1.4배), 줄 높이 24px   - "* 환영합니다 *", "문이 열렸습니다"
    2배  : 24px, 줄 높이 32px                     - 세대번호 / 비밀번호 입력 화면
"""

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from lobby_board import LCD_H, LCD_W

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",   # Raspberry Pi OS (fonts-nanum)
    "C:/Windows/Fonts/NanumGothic.ttf",                  # Windows (시뮬레이션용)
]

# (글꼴 크기, 줄 높이, 줄 안에서 세로 위치)
SIZE_NORMAL = (12, 16, 1)
SIZE_BIG = (17, 24, 2)
SIZE_DOUBLE = (24, 32, 2)

PAD_1PX = "|"   # 옆 글자와 붙어 보이지 않게 좌우 1px 여백을 더할 글자


def find_font(path: str = "") -> str:
    for p in ([path] if path else []) + FONT_CANDIDATES:
        if p and Path(p).exists():
            return p
    raise FileNotFoundError("NanumGothic.ttf 를 찾을 수 없습니다. `sudo apt install fonts-nanum` 또는 "
                            "config.ini [screen] font 에 경로를 지정하세요.")


class Screen:
    def __init__(self, font_path: str = ""):
        path = find_font(font_path)
        self._fonts = {}
        for size in (SIZE_NORMAL, SIZE_BIG, SIZE_DOUBLE):
            self._fonts[size] = ImageFont.truetype(path, size[0])
        self.clear()

    # ── 기본 그리기 ───────────────────────────────────────────────────
    def clear(self):
        self.img = Image.new("1", (LCD_W, LCD_H), 0)
        self.draw = ImageDraw.Draw(self.img)
        self.draw.fontmode = "1"          # 안티앨리어싱 끔

    def _advance(self, ch: str, size) -> int:
        w = max(1, int(round(self._fonts[size].getlength(ch))))
        return w + (2 if ch in PAD_1PX else 0)

    def text_width(self, s: str, size=SIZE_NORMAL) -> int:
        return sum(self._advance(ch, size) for ch in s)

    def text(self, x: int, y: int, s: str, size=SIZE_NORMAL) -> int:
        """글자 단위로 그린다 (ESP32 펌웨어와 같은 글자 간격). 끝 x 반환"""
        font, yoff = self._fonts[size], size[2]
        for ch in s:
            pad = 1 if ch in PAD_1PX else 0
            self.draw.text((x + pad, y + yoff), ch, font=font, fill=1)
            x += self._advance(ch, size)
        return x

    def centered(self, y: int, s: str, size=SIZE_NORMAL):
        self.text((LCD_W - self.text_width(s, size)) // 2, y, s, size)

    def input_box(self, y: int, s: str, slots: int, size=SIZE_DOUBLE):
        """가운데 정렬된 [    ] 입력칸. 입력된 글자는 칸마다 가운데에 표시"""
        slot_w = self._advance("0", size) + 4
        bw = self._advance("[", size)
        pad = 4
        x = (LCD_W - (bw + pad + slots * slot_w + pad + bw)) // 2
        x = self.text(x, y, "[", size) + pad
        for i, ch in enumerate(s[:slots]):
            self.text(x + i * slot_w + (slot_w - self._advance(ch, size)) // 2, y, ch, size)
        self.text(x + slots * slot_w + pad, y, "]", size)

    # ── ST7565 page 변환 ──────────────────────────────────────────────
    def pages(self):
        px = self.img.load()
        out = []
        for page in range(LCD_H // 8):
            row = bytearray(LCD_W)
            for x in range(LCD_W):
                b = 0
                for bit in range(8):
                    if px[x, page * 8 + bit]:
                        b |= 1 << bit
                row[x] = b
            out.append(bytes(row))
        return out

    # ── 화면들 ────────────────────────────────────────────────────────
    def idle(self):
        self.clear()
        self.centered(0, "* 환영합니다 *", SIZE_BIG)
        self.centered(18, "--------------")
        self.centered(32, "|세대번호|를 누른 후")
        self.centered(48, "|비밀번호|를 입력하세요")

    def room(self, room: str, slots: int):
        self.clear()
        self.centered(0, "세대번호", SIZE_DOUBLE)
        self.input_box(32, room, slots)

    def password(self, n: int, slots: int):
        self.clear()
        self.centered(0, "비밀번호", SIZE_DOUBLE)
        self.input_box(32, "*" * n, slots)

    def opened(self):
        self.clear()
        self.centered(20, "문이 열렸습니다", SIZE_BIG)

    def denied(self):
        self.clear()
        self.centered(16, "비밀번호가")
        self.centered(32, "틀렸습니다")

    def locked(self, seconds: int):
        self.clear()
        self.centered(8, "입력 오류가 많습니다")
        self.centered(24, "잠시 후 다시")
        self.centered(40, f"시도해 주세요 ({seconds}초)")
