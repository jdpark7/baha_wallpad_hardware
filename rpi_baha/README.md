[README.md](https://github.com/user-attachments/files/36653217/README.md)
# 월패드 폰 (오디오 전용 MVP)

## Python 3.13

이 레포지토리는 Python 3.13 이상 환경에서의 실행을 지원하도록 설정되어 있습니다. 로컬에서 Python 3.13을 쓰려면 가상환경을 만들고 의존성을 설치하세요.

- Windows (PowerShell):

```powershell
python3.13 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

- Windows (cmd):

```cmd
python3.13 -m venv .venv
.\.venv\Scripts\activate.bat
pip install -r requirements.txt
```

- macOS / Linux:

```bash
python3.13 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

팁: Windows에서 `requirements.txt`를 읽을 때 인코딩 문제로 설치가 실패하면 환경변수로 UTF-8 모드를 켜거나 `python -X utf8 -m pip install -r requirements.txt` 형태로 pip를 실행하세요 (예: `set PYTHONUTF8=1`).

`pyproject.toml`에 `requires-python = ">=3.13,<4"`가 설정되어 있어 패키징 도구나 일부 배포 파이프라인에서 Python 버전 요구사항을 확인할 수 있습니다.


URANUS(C&S MoIP) 칩 기반 월패드/현관기/경비실기가 쓰는 SIP 방언을 그대로 흉내내서,
라즈베리파이가 세대 월패드 **자체**로 동작하는 프로그램입니다. 예전 버전은 통화를
일반 SIP 전화기로 중계(B2BUA)했지만, 이 버전은 그 대신 라즈베리파이에 연결한
USB 마이크/스피커로 직접 통화하고, GPIO 버튼으로 응답/종료/문열림/발신을
조작합니다 -- 즉 라즈베리파이 = 월패드 폰입니다.

패킷 캡처 5건(경비실기↔월패드, 로비폰↔경비실기 x3, 로비폰↔월패드, 그리고 문열림
있음/없음 대조군)을 리버스엔지니어링해서 나온 결과를 그대로 구현했습니다.

## 지금 되는 것 / 안 되는 것

**되는 것 (이 MVP 범위)**
- 경비실기 또는 로비폰이 세대로 거는 통화 감지 → 벨 울림(180 Ringing) → **응답
  버튼**을 누르면 로컬 마이크/스피커로 바로 통화 (오디오, PCMU/G.711)
- **발신 버튼**으로 세대에서 먼저 `config.CALL_TARGET_IP`(기본: 경비실기)로 거는
  아웃바운드 통화. **실제 통화 캡처(905호 통화.pcap)로 확인된 바, 이 시스템은
  세대가 SIP INVITE를 직접 보내지 않습니다.** 대신 BHNP로 세션 초기화(0x01)를
  알리면 상대(경비실기/로비폰)가 실제 SIP INVITE를 "콜백"으로 보내오고, 세대는
  벨 울림 없이 즉시 자동 응답합니다 (사람이 이미 발신 버튼을 눌렀으므로). 발신
  중(콜백 INVITE를 기다리는 동안)에는 로컬 스피커로만 들리는 **발신음**이
  재생되고, 콜백이 오지 않거나(무응답) 시간 초과되면 짧은 **통화중음**이 남
  (상대에게는 전송되지 않음, `config.RINGBACK_TONE_PATTERN`/`BUSY_TONE_PATTERN`
  으로 조정 가능)
- **종료 버튼**으로 통화 중 종료 / 벨 울리는 중 거절 / 발신 중(콜백 대기 중) 취소
- **문열림 버튼**으로 통화 중 상대(경비실기/로비폰)에게 BHNP 문열림 요청(0x07) 전송
  (예: 로비폰과 통화하며 방문자를 위해 공동현관을 열어줄 때)
- 반대 방향 문열림 요청(경비실기 → 세대) 감지도 그대로 유지 --
  `wallpad_ua.WallpadPhoneApp.on_bhnp_door_open()` 훅
- SDP 협상에서 영상(H.263)은 표준 방식(`m=video 0`)으로 명시 거절
- BYE/CANCEL로 인한 정상 종료를 양쪽에 전파
- UDP 292 BHNP 하트비트 채널 참여 (ACK 응답, 통화 상태 코드 송수신)
- 하드웨어(GPIO)가 없는 개발 환경에서는 자동으로 **키보드 입력**으로 버튼을
  시뮬레이션할 수 있음 (`gpio_io.py` 참고)

- **영상통화(실험적, PC-PC 테스트 전용)** -- `config.VIDEO_ENABLED`(또는
  `run_pc_test.py --video`)를 켜면 웹캠 영상을 주고받아 창에 표시. 이 프로젝트
  자체 JPEG 기반 규격이라 **실물 경비실기/로비폰(H.263)과는 호환되지 않음**
  (아래 "영상통화" 절 참고). 기본값은 꺼짐이라 실물 배포에는 영향 없음.

**안 되는 것 (다음 단계)**
- 실물 경비실기/로비폰과의 영상통화 (H.263 코덱 지원 필요 -- 아직 영상 있는
  실제 통화를 캡처/리버스엔지니어링하지 못한 상태. 위 실험적 영상통화 기능은
  이걸 대체하지 않음)
- SIP 재전송/타임아웃 등 견고성 (LAN 안에서 패킷 유실이 거의 없다고 가정한 MVP)
- 세대 3곳(월패드↔경비실기, 로비폰↔경비실기, 월패드↔로비폰) 이외의 BHNP 통신 쌍
  -- 새 장비 쌍은 캡처해서 `config.py`에 key/template을 추가해야 함
- 동시 통화 (지금은 한 번에 하나의 통화만 -- 실제 월패드 폰과 동일한 제약)
- 벨소리/화면 표시 등 UI (지금은 로그 + 버튼뿐)

## 파일 구성

| 파일 | 역할 |
|---|---|
| `config.py` | IP/포트, BHNP 템플릿·체크섬 key, 오디오 장치, GPIO 핀 등 설정값 |
| `bhnp.py` | UDP 292 BHNP 패킷 인코딩/디코딩, 체크섬 |
| `bhnp_channel.py` | BHNP 소켓 관리, ACK 자동응답, 문열림 감지 |
| `sip_msg.py` | 최소 SIP 메시지 파서/빌더 (BSSPAD 방언) |
| `sdp.py` | 최소 SDP 파서/빌더 (오디오 중심) |
| `rtp.py` | RTP 헤더 인코딩/디코딩 (PCMU 전용) |
| `audio_io.py` | 로컬 마이크/스피커 입출력 (sounddevice) + PCMU 코덱 + 발신음/통화중음(TonePlayer) |
| `local_media.py` | peer RTP 소켓 ↔ 로컬 오디오 장치 브릿지 |
| `video_io.py` | 웹캠 캡처(JPEG 인코딩) + 수신 영상 창 표시 (opencv, 실험적) |
| `video_media.py` | peer RTP 소켓 ↔ 로컬 웹캠/화면 브릿지 (JPEG 프레임 조각화/재조립, 실험적) |
| `gpio_io.py` | GPIO 버튼(응답/종료/문열림/발신), 하드웨어 없으면 키보드로 대체 |
| `wallpad_ua.py` | 콜 상태 머신 (SIP 시그널링 + 로컬 미디어 + BHNP + 버튼 연동) |
| `main.py` | 실행 진입점 |

## 하드웨어 없이 로직 테스트

실제 경비실기/로비폰, 라즈베리파이, GPIO, 마이크/스피커가 전혀 없어도
`test_call_flow.py`로 SIP/BHNP 콜 흐름을 자동 검증할 수 있습니다 (루프백으로
가짜 경비실기를 띄워서 벨→응답→통화→종료, 발신, 문열림, CANCEL을 전부
돌려봅니다). Windows를 포함한 아무 PC에서나 실행됩니다.

```bash
python3 test_call_flow.py
```

모두 통과하면 `모든 시나리오 통과`가 뜨고 종료 코드 0입니다. 실물 마이크/
스피커 + 키보드(또는 GPIO) 버튼으로 직접 테스트하고 싶다면, 아래 설정을
마친 뒤 `main.py`를 그대로 실행하면 됩니다 -- 인터콤 LAN에 연결돼 있지
않다면 `config.py`의 `WALLPAD_IP`/`PEERS`를 임시로 루프백 주소로 바꿔서
같은 방식으로 테스트할 수도 있습니다.

## PC 두 대로 실네트워크 테스트

`test_call_flow.py`는 한 프로세스 안에서 루프백으로 로직만 검증합니다. 진짜
마이크/스피커 소리와 실제 LAN을 통한 SIP/RTP/BHNP 왕복까지 확인하고 싶다면
`run_pc_test.py`를 씁니다 -- USB 마이크/스피커가 달린(또는 내장 마이크/
스피커가 있는) PC 두 대만 있으면 됩니다. 같은 스크립트를 양쪽에서 역할만
바꿔서 실행하면, 한쪽은 "세대(월패드)", 다른 쪽은 "경비실기/로비폰" 역할을
맡아 실제로 통화·문열림·발신을 주고받습니다.

같은 Wi-Fi/LAN에 연결된 두 PC의 IP를 확인한 뒤 (예: `ipconfig`/`ifconfig`):

```bash
# PC A (192.168.0.10) -- "세대" 역할
python3 run_pc_test.py --my-ip 192.168.0.10 --my-id AAAA --my-name "세대(PC-A)" \
                        --peer-ip 192.168.0.20 --peer-id BBBB --peer-name "경비실기(PC-B)" \
                        --bhnp-port 8292

# PC B (192.168.0.20) -- "경비실기" 역할 (정확히 대칭으로 --my-*/--peer-* 만 바꿈)
python3 run_pc_test.py --my-ip 192.168.0.20 --my-id BBBB --my-name "경비실기(PC-B)" \
                        --peer-ip 192.168.0.10 --peer-id AAAA --peer-name "세대(PC-A)" \
                        --bhnp-port 8292
```

- `--bhnp-port`는 292 대신 8292처럼 1024 이상 값을 쓰면 Linux에서도 관리자
  권한 없이 테스트할 수 있습니다 (Windows는 원래 상관없음). 양쪽 PC가 같은
  값을 써야 합니다.
- BHNP 체크섬 key/템플릿은 실제 하드웨어 캡처값이 아니라 `--my-id`/`--peer-id`
  로부터 양쪽이 각자 계산해서 맞추므로, 두 PC에서 id를 서로 바꿔 넣기만 하면
  따로 값을 복사해서 맞출 필요가 없습니다.
- 버튼은 키보드로 대체됩니다: `a`=응답 `h`=종료/취소 `d`=문열림 요청 전송
  `c`=발신 (입력 후 Enter).
- 특정 오디오 장치를 쓰려면 `python3 run_pc_test.py --list-audio-devices`로
  목록을 보고 `--audio-input-device`/`--audio-output-device`에 인덱스나
  이름을 넣습니다.
- 방화벽에서 상대 PC IP로부터 오는 UDP(SIP 포트, BHNP 포트)를 허용해야
  합니다.

한쪽에서 `a` + Enter로 받으면(인바운드) 양쪽 마이크/스피커로 실제 통화가
됩니다. `d` + Enter로 문열림 버튼도 테스트할 수 있습니다.

**발신(`c`) 테스트를 하려면 한쪽에 `--guard-station-sim`을 켜야 합니다.**
실제 캡처(905호 통화.pcap)로 확인된 바, 발신 버튼은 SIP INVITE를 직접 보내지
않고 BHNP로만 "통화하고 싶다"고 알린 뒤 상대(경비실기/로비폰)가 실제 SIP
INVITE를 콜백으로 걸어주길 기다리는 구조입니다. 위 예시처럼 양쪽 다 "세대"
역할로만 실행하면 콜백을 걸어줄 쪽이 없어 발신이 타임아웃 납니다.
`--guard-station-sim`을 켠 쪽이 경비실기/로비폰처럼 동작해서, 상대의 BHNP
0x01을 감지하면 자동으로 0x02/0x08 응답 + 콜백 INVITE를 걸어줍니다:

```bash
# PC A -- "세대" 역할 (평소처럼 실행, c로 발신)
python3 run_pc_test.py --my-ip 192.168.0.10 --my-id AAAA --my-name "세대(PC-A)" \
                        --peer-ip 192.168.0.20 --peer-id BBBB --peer-name "경비실기(PC-B)" \
                        --bhnp-port 8292

# PC B -- "경비실기" 역할, --guard-station-sim 추가
python3 run_pc_test.py --my-ip 192.168.0.20 --my-id BBBB --my-name "경비실기(PC-B)" \
                        --peer-ip 192.168.0.10 --peer-id AAAA --peer-name "세대(PC-A)" \
                        --bhnp-port 8292 --guard-station-sim
```

PC A에서 `c` + Enter로 발신하면 PC B가 BHNP 0x01을 감지해서 자동으로
콜백 INVITE를 걸어주고, PC A가 벨 울림 없이 곧바로 응답 -- 양쪽 마이크/
스피커로 통화가 연결됩니다. 이렇게 확인이 끝나면 실제 배포 때는 `main.py` +
캡처로 확인된 `config.py`(실제 경비실기/로비폰 IP와 BHNP key/템플릿)를 그대로
쓰면 됩니다 -- `run_pc_test.py`는 테스트 전용이라 실제 하드웨어와는 통신할 수
없습니다 (합성 BHNP key라서).

## 영상통화 (실험적, PC-PC 테스트 전용)

`config.VIDEO_ENABLED`(또는 `run_pc_test.py --video`)를 켜면 통화 중 서로의
웹캠 영상을 주고받아 화면에 창으로 띄웁니다.

**중요: 실물 경비실기/로비폰과는 호환되지 않습니다.** 실물 장비는 영상에
H.263 코덱을 쓰는데, 아직 영상이 포함된 실제 통화를 캡처/리버스엔지니어링
하지 못해서 정확한 SDP/RTP 파라미터(해상도, 패킷화 방식 등)를 모릅니다.
그래서 이 기능은 H.263이 아니라 이 프로젝트 자체의 단순 JPEG 프레임 규격을
씁니다 (`video_media.py` 상단 주석 참고) -- **PC-PC 테스트/원격 개발용으로만
쓰세요.** 실물 하드웨어를 상대할 때(`main.py` + 실제 캡처로 만든
`config.py`)는 `VIDEO_ENABLED`를 반드시 `False`로 둬야 합니다 (기본값이 이미
`False`이므로 따로 손대지 않으면 안전합니다).

`opencv-python`이 필요합니다 (`pip install -r requirements.txt`에 포함,
음성 전용으로만 쓴다면 설치 안 해도 됩니다).

두 PC에서 테스트 (한쪽만 웹캠으로 영상을 보내도 되고, 양쪽 다 보내도 됩니다):

```bash
# PC A -- 상대 영상만 받아서 보기
python3 run_pc_test.py --my-ip <A IP> --my-id AAAA --peer-ip <B IP> --peer-id BBBB \
                        --bhnp-port 8292 --video

# PC B -- 웹캠으로 영상도 같이 보냄
python3 run_pc_test.py --my-ip <B IP> --my-id BBBB --peer-ip <A IP> --peer-id AAAA \
                        --bhnp-port 8292 --video --video-send
```

- 통화가 연결되면(응답 버튼 `a` 또는 발신 버튼 `c` 이후) 영상을 보내는 쪽마다
  받는 쪽 화면에 창이 뜹니다. 통화가 끝나면 창도 자동으로 닫힙니다.
- 해상도/프레임레이트/화질은 `--video-width`/`--video-height`/`--video-fps`/
  `--video-quality`로 조정합니다 (기본 320x240 @ 15fps, 대역폭이 부족하면
  낮추세요).
- 웹캠 장치 번호 확인: `python3 run_pc_test.py --list-video-devices`
- 이 기능은 SIP 표준 offer/answer 규칙을 지킵니다 -- 상대가 영상을 안 켰으면
  (`--video` 없이 실행) 이쪽에서 `--video`를 켜도 자동으로 음성만으로
  진행됩니다.

## 라즈베리파이 설정

1. **월패드 IP 이어받기**: 기존 세대 월패드가 쓰던 IP(`config.WALLPAD_IP`, 기본값
   `10.2.9.5`)를 라즈베리파이 인터페이스에 그대로 올려야 합니다. 기존 월패드는
   전원을 내리거나 네트워크에서 분리해서 IP 충돌을 피하세요.

   ```bash
   sudo ip addr add 10.2.9.5/24 dev eth0   # 서브넷 마스크는 실제 환경에 맞게
   ```

   영구 설정은 `/etc/dhcpcd.conf` 또는 netplan 등으로 고정하는 걸 권장합니다.

2. **오디오 하드웨어 연결**: USB 마이크/스피커(또는 마이크+스피커 겸용 USB
   헤드셋/스피커폰)를 라즈베리파이에 꽂습니다. 장치 목록/기본 장치 확인:

   ```bash
   python3 -c "import sounddevice as sd; print(sd.query_devices())"
   ```

   특정 장치를 강제로 쓰려면 `config.py`의 `AUDIO_INPUT_DEVICE` /
   `AUDIO_OUTPUT_DEVICE`에 위 목록의 이름 또는 인덱스를 넣으세요 (기본값
   `None`은 시스템 기본 장치 사용). **PC 내장 마이크/스피커를 쓰고 싶다면**
   목록에서 내장 장치의 인덱스나 이름을 찾아 넣으면 됩니다 -- USB 오디오가
   꽂혀 있어도 시스템 기본 장치가 USB로 안 잡혀 있다면 `None`으로 둬도 내장
   사운드가 그대로 쓰입니다. `run_pc_test.py`를 쓴다면
   `--audio-input-device`/`--audio-output-device` 인자로 같은 값을 넘기면
   됩니다 (`python3 run_pc_test.py --list-audio-devices`로 목록 확인).

3. **GPIO 버튼 연결**: 응답/종료/문열림/발신 4개 버튼을 각각
   `config.GPIO_ANSWER_PIN` / `GPIO_HANGUP_PIN` / `GPIO_DOOR_OPEN_PIN` /
   `GPIO_CALL_PIN` (기본 BCM 17/27/22/23)에 연결합니다. 버튼의 반대쪽 다리는
   GND에 연결하면 됩니다 (gpiozero 기본값이 내부 풀업 사용). 안 쓰는 버튼은
   `None`으로 비워두면 됩니다.

   GPIO 하드웨어가 없는 PC에서 테스트할 때는 자동으로 키보드 입력으로
   대체됩니다: 터미널에서 `a`(응답) `h`(종료) `d`(문열림) `c`(발신) 입력 후
   Enter.

4. **`config.py` 수정**:
   - 오디오 장치, GPIO 핀은 위 2/3번 참고
   - `CALL_TARGET_IP` -- 발신 버튼을 눌렀을 때 걸 대상 (기본: 경비실기)
   - 여러 세대에 배포한다면 `WALLPAD_IP`, `WALLPAD_ID`, `PEERS`도 그 세대에 맞게

5. **의존성 설치**:
   ```bash
   sudo apt install -y libportaudio2   # sounddevice(PortAudio) 실행에 필요
   pip install -r requirements.txt
   ```

6. **포트 292/5060은 1024 미만 포트라 바인딩에 권한이 필요합니다.** 다음 중 하나로
   해결하세요.
   - `sudo python3 main.py` 로 실행, 또는
   - `sudo setcap 'cap_net_bind_service=+ep' $(which python3)` 로 python3 바이너리에
     권한 부여 후 일반 사용자로 실행 (단, GPIO 접근 권한은 별도로 필요할 수 있음 --
     보통 `gpio` 그룹에 사용자를 추가)

7. **실행**:
   ```bash
   cd wallpad_proxy
   sudo python3 main.py
   ```
   정상 기동 시 아래처럼 로그가 뜹니다.
   ```
   SIP 리스너 시작 (10.2.9.5:5060)
   BHNP 채널 시작 (10.2.9.5:292)
   GPIO 버튼 사용 (answer=GPIO17, hangup=GPIO27, door_open=GPIO22, call=GPIO23)
   준비 완료 -- 대기 중 (Ctrl+C로 종료)
   ```

8. **부팅 시 자동 시작**하려면 systemd 서비스로 등록하는 걸 권장합니다 (예시):
   ```ini
   # /etc/systemd/system/wallpad-proxy.service
   [Unit]
   Description=Wallpad Phone
   After=network-online.target sound.target
   Wants=network-online.target

   [Service]
   WorkingDirectory=/home/pi/wallpad_proxy
   ExecStart=/usr/bin/python3 /home/pi/wallpad_proxy/main.py
   Restart=on-failure
   User=root
   SupplementaryGroups=audio gpio

   [Install]
   WantedBy=multi-user.target
   ```

## 동작 확인 방법

**인바운드 (경비실기/로비폰 → 세대)**
1. 실제 경비실기나 로비폰에서 이 세대로 호출을 겁니다.
2. 라즈베리파이 로그에서 다음 순서가 보이면 정상입니다.
   ```
   [경비실기] 착신 통화 (call-id=...)
   [경비실기] 벨 울림 -- 응답 버튼을 눌러주세요 (30초)
   ```
3. 응답 버튼(또는 키보드 `a`)을 누릅니다.
   ```
   로컬 오디오 시작 (in=기본 out=기본, 8000Hz, 20ms 프레임)
   [경비실기] 통화 연결됨 (local rtp=30000)
   ```
4. 스피커에서 소리가 들리는지, 경비실기 쪽에서도 이쪽 마이크 음성이 들리는지
   확인합니다.
5. 종료 버튼(또는 `h`)으로 통화를 끊습니다.

**아웃바운드 (세대 → 경비실기)**
1. 발신 버튼(또는 키보드 `c`)을 누릅니다.
2. 로그에 `발신 시도 (BHNP 콜백 요청)` → `콜백 INVITE 수신 -- 자동 응답` →
   `통화 연결됨`이 뜨는지 확인합니다 (벨 울림/응답 버튼 대기 없이 곧바로
   연결됩니다 -- 실제 캡처로 확인된 정상 동작입니다). `콜백 INVITE 없음 --
   발신 취소`가 뜬다면 상대가 BHNP 0x01에 반응해 콜백 INVITE를 보내주지
   않은 것이므로 상대 장비 쪽(경비실기/로비폰)을 확인하세요.

**문열림**
1. 통화 중에 문열림 버튼(또는 `d`)을 누릅니다.
   ```
   [BHNP] 우리 -> 로비폰: 0x07 전송
   [로비폰] 문열림 요청 전송 (버튼)
   ```
2. 반대로 경비실기에서 문열림 버튼을 누르면 로그에 다음이 뜨는지 확인합니다.
   ```
   [BHNP] 경비실기 -> 우리: 문열림 요청 (0x07)
   *** 문열림 요청 감지 (경비실기) ***
   ```

문제가 있으면 `tcpdump -i eth0 port 5060 or port 292 -w debug.pcap` 로 다시 캡처해서
비교하는 게 가장 빠릅니다 -- 지금까지의 리버스엔지니어링 작업도 전부 이 방식으로
진행했습니다.

**한쪽 오디오만 들리는 경우 (상대 목소리는 들리는데 내 목소리가 안 들린다는 등)**
1. 통화 종료 로그에서 `로컬 미디어 종료 (local port ..., 송신 N프레임 / 수신 N프레임)`을
   확인하세요. 송신이 0이면 마이크가 아예 캡처되지 않았거나(장치 문제) `set_remote`가
   호출 안 된 것이고, 송신은 되는데(N > 0) 상대가 못 듣는다면 SDP에서 잘못된 상대
   IP/포트로 보내고 있거나(`WALLPAD_DEBUG=1`로 `[RTP] 상대 주소 설정: ...` 로그 확인)
   마이크 장치 자체가 무음을 캡처하고 있는 것입니다.
2. `python3 -c "import sounddevice as sd; print(sd.query_devices())"`로 장치 목록을
   보고, Windows가 자동으로 고른 "기본" 입력 장치가 실제로 쓰려는 마이크가 맞는지
   확인하세요 (내장 마이크/웹캠 마이크/헤드셋이 여러 개면 엉뚱한 게 기본으로 잡힐 수
   있습니다). 맞지 않으면 `config.AUDIO_INPUT_DEVICE`(또는 `run_pc_test.py`라면
   `--audio-input-device`)에 정확한 인덱스나 이름을 지정하세요.
3. Windows 개인정보 설정에서 앱(또는 이 프로그램을 실행하는 터미널/Python)이
   마이크에 접근할 권한이 있는지도 확인하세요.

## 코드 검증 상태

- `bhnp.py`: 실제 캡처된 패킷(문열림 포함) 바이트와 1바이트도 틀리지 않게 일치하는 것을
  프로그램으로 대조 확인
- `sip_msg.py` / `sdp.py`: 실제 캡처된 INVITE/200 OK 원문을 파싱 + 재직렬화 왕복 테스트
  통과
- **아웃바운드(발신) 흐름은 실제 성공한 통화 캡처(905호 통화.pcap, 세대
  10.2.9.5 → 경비실기 10.0.250.1)를 기준으로 전면 재작성했습니다.** 원래는
  세대가 SIP INVITE를 직접 보내는 구조로 구현했었는데, 실제로는 세대가
  INVITE를 보내지 않고 BHNP 세션 초기화(0x01)만 보낸 뒤 상대가 실제 SIP
  INVITE를 콜백으로 걸어주면 세대가 벨 울림 없이 즉시 자동 응답하는 구조라는
  게 이 캡처로 확인됐습니다 (기존 구현으로 실물 경비실기에 걸었을 때 "486
  Busy Here" 또는 완전 무응답이 나던 원인). 200 OK의 to-tag가 항상 `"0"`
  고정인 것, BYE가 다이얼로그를 연 INVITE의 From/To를 그대로 뒤집어 쓰는
  것도 이 캡처로 확인해서 반영했습니다. `test_call_flow.py`의 시나리오
  2(아웃바운드)가 이 새 흐름 전체(BHNP 0x01 → 콜백 INVITE → 100/180/200
  자동 응답 → BYE)를 검증합니다.
- `run_pc_test.py --guard-station-sim`으로 콜백 INVITE를 걸어주는 쪽(가짜
  경비실기 역할)의 신호 처리도 별도 루프백 검증을 거쳤습니다 (BHNP 0x01 감지
  → 0x02/0x08 → INVITE → 200 OK/ACK → BYE 전부 정상).
- `wallpad_ua.py` 전체 흐름(인바운드/아웃바운드 SIP 시그널링, BHNP 문열림)은
  루프백 시뮬레이션으로 로직 검증됐지만, **로컬 오디오(GPIO 버튼 + 실제
  마이크/스피커) 경로는 아직 실물 하드웨어로 테스트하지 못했습니다.** 현장
  배포 전에 꼭 먼저 확인하세요.
- 실물 하드웨어(진짜 경비실기/로비폰, 실제 USB 오디오 장치, GPIO 버튼)로는
  인바운드 흐름만 확인됐고, 아웃바운드(발신) 흐름은 이번 재작성 이후 아직
  실물 재테스트가 필요합니다. 특히 "일반 SIP폰이 아니라 이 시스템의 오래된
  SIP 스택이 우리가 보내는 `m=video 0` 거절 응답을 실제로 정상 처리하는지"는
  시뮬레이션으로는 검증할 수 없는 부분입니다.

## 다음 단계 제안

1. 실제 하드웨어로 현장 테스트 (USB 오디오 지연/노이즈, GPIO 버튼 디바운스,
   video 거절 응답 호환성)
2. 영상 있는 실제 통화를 캡처해서 H.263/RTP 파라미터를 리버스엔지니어링하고,
   지금의 실험적 JPEG 영상통화 기능을 실물 호환(H.263 디코드/인코드, ffmpeg
   서브프로세스 파이프 방식 추천)으로 바꾸기
3. `on_bhnp_door_open()` 콜백에 실제 도어스트라이크 GPIO 릴레이나 알림 연동
4. 벨소리(스피커/부저) 재생, 상태 LED 등 사용자 피드백 강화
5. 다른 세대로 확장 시 BHNP key/template 자동 유도 (지금은 세대마다 캡처 필요)
