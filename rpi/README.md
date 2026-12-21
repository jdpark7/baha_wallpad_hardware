[README.md](https://github.com/user-attachments/files/36652746/README.md)
# 로비 출입문 컨트롤러 (Raspberry Pi)

ESP32 펌웨어(`../firmware/lobby_lcd/lobby_lcd.ino`)를 Python으로 옮긴 버전. Raspberry Pi가 로비 기판(J1)을 직접 구동하고, 세대별 비밀번호는 `door_cache.db`(참조: `C:\nature\lobby`)에서 확인한다.

| 파일 | 내용 |
|---|---|
| `lobby_door.py` | 메인. 화면 상태 머신, 비밀번호 확인, 릴레이, 입력 잠금 |
| `lobby_board.py` | 기판 드라이버: ST7565R LCD(6800 방식), 574/245 키패드 스캔, 디바운스 |
| `screen.py` | 128x64 화면 그리기 (Pillow + NanumGothic) |
| `door_cache_db.py`, `crc32_lx.py`, `sync_lxdb_to_sqlite.py` | 참조 코드 그대로 (DB 캐시 / CRC / 동기화) |

## 배선 (J1 → Raspberry Pi 40핀 헤더)

| J1 | 신호 | BCM | 물리 핀 |
|---|---|---|---|
| 1 | +3.3V | 3V3 | 1 |
| 4~11 | BUS0~7 | 5, 6, 12, 13, 16, 19, 20, 21 | 29, 31, 32, 33, 36, 35, 38, 40 |
| 12 | KEY_OE | 22 | 15 |
| 13 | KEY_CLK | 23 | 16 |
| 14 | A0 | 24 | 18 |
| 15 | CSB | 25 | 22 |
| 16 | RES | 26 | 37 |
| 17 | EWR (LCD R/W) | 27 | 13 |
| 18 | ERD (LCD E) | 4 | 7 |
| 19, 20 | GND | GND | 6, 9, 14 … |
| – | 릴레이 | 17 | 11 |

핀은 `config.ini`의 `[board]`에서 바꿀 수 있다. 기판은 3.3V 로직이라 RPi GPIO와 바로 연결해도 된다.

## 설치 / 실행

```bash
sudo apt install python3-lgpio python3-pil python3-bcrypt fonts-nanum
cp config.example.ini config.ini         # [db] 는 기존 config.ini 값을 옮겨 적기
cp /path/to/door_cache.db .              # 또는 python3 sync_lxdb_to_sqlite.py
python3 lobby_door.py
```

PC에서 하드웨어 없이 확인: `python lobby_door.py --sim` (키를 콘솔에 입력, 화면은 콘솔과 `screen.png`)
