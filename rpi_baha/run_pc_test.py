#!/usr/bin/env python3
"""
PC와 PC 간 실제 네트워크 통신 테스트용 실행기.

wallpad_ua.py의 콜 로직(SIP 시그널링 + 로컬 마이크/스피커 + BHNP)을 그대로
재사용하되, config.py를 고치는 대신 커맨드라인 인자로 "내 IP/ID"와 "상대
IP/ID"를 지정합니다. 같은 스크립트를 양쪽 PC에서 역할만 바꿔서 실행하면
됩니다 -- 즉 한쪽이 "세대(월패드)", 다른 쪽이 "경비실기/로비폰" 역할을
맡아서 실제 LAN(또는 같은 Wi-Fi)을 통해 SIP INVITE, RTP 오디오, BHNP
문열림/상태 메시지를 진짜로 주고받습니다.

라즈베리파이나 실물 경비실기/로비폰이 없어도, USB 마이크/스피커가 달린 PC
두 대만 있으면 실제 오디오 통화 + 문열림 버튼까지 전부 테스트할 수 있습니다.
(BHNP 체크섬 key/템플릿은 실제 하드웨어 캡처값이 아니라, 두 PC가 각자 입력한
--my-id/--peer-id로부터 독립적으로 계산해서 서로 맞춥니다 -- 실제 경비실기와
통신할 때는 이 스크립트가 아니라 main.py + 캡처로 확인된 config.py를 쓰세요.)

사용 예 (PC A, IP 192.168.0.10 -- "세대" 역할):
    python3 run_pc_test.py --my-ip 192.168.0.10 --my-id AAAA --my-name "세대(PC-A)" \\
                            --peer-ip 192.168.0.20 --peer-id BBBB --peer-name "경비실기(PC-B)"

사용 예 (PC B, IP 192.168.0.20 -- "경비실기" 역할, 위와 정확히 대칭):
    python3 run_pc_test.py --my-ip 192.168.0.20 --my-id BBBB --my-name "경비실기(PC-B)" \\
                            --peer-ip 192.168.0.10 --peer-id AAAA --peer-name "세대(PC-A)"

버튼은 GPIO가 없는 PC라 자동으로 키보드로 대체됩니다 (실행하면 안내가 뜸):
    a=응답  h=종료/취소  d=문열림 요청 전송  c=발신

오디오 장치 목록만 보고 싶으면:
    python3 run_pc_test.py --list-audio-devices

영상통화까지 테스트하려면 양쪽에 --video를 추가하세요 (opencv-python 필요).
상대 카메라 영상을 창으로 보기만 하려면 --video만, 이쪽 웹캠도 상대에게
보내려면 --video --video-send를 추가합니다. 이 영상 기능은 이 프로젝트
자체 JPEG 규격이라 실물 경비실기/로비폰(H.263)과는 호환되지 않습니다 --
PC-PC 테스트 전용입니다.

    python3 run_pc_test.py --my-ip ... --peer-ip ... --video --video-send

웹캠 장치 목록만 보고 싶으면:
    python3 run_pc_test.py --list-video-devices

발신(--call 버튼, 'c') 테스트를 하려면 한쪽에 --guard-station-sim을 켜세요.
실제 캡처(905호 통화.pcap)로 확인된 바, 이 프로그램은 발신 버튼을 눌러도 SIP
INVITE를 직접 보내지 않고 BHNP로만 "통화하고 싶다"고 알린 뒤 상대(경비실기/
로비폰)가 실제 SIP INVITE를 콜백으로 걸어주길 기다립니다. PC-PC 테스트에서
양쪽 다 "세대" 역할이면 이 콜백을 걸어줄 쪽이 없어 발신이 영원히 타임아웃
납니다. --guard-station-sim을 켠 쪽이 실물 경비실기/로비폰 역할을 대신
흉내내어, 상대의 BHNP 0x01을 감지하면 자동으로 0x02/0x08 응답 + 콜백
INVITE를 걸어줍니다:

    (PC A, "세대" 역할 -- 그냥 평소처럼 실행, c로 발신)
    python3 run_pc_test.py --my-ip 192.168.0.10 --my-id AAAA \\
                            --peer-ip 192.168.0.20 --peer-id BBBB

    (PC B, "경비실기" 역할 -- --guard-station-sim 추가)
    python3 run_pc_test.py --my-ip 192.168.0.20 --my-id BBBB \\
                            --peer-ip 192.168.0.10 --peer-id AAAA --guard-station-sim
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import logging
import signal
import sys

import local_media
import sdp
import sip_msg
from config import BHNP_CODE_INIT, BHNP_CODE_CALLING, BHNP_CODE_CONNECTED, CALLBACK_INVITE_TIMEOUT_SEC

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("run_pc_test")

INVITE_TIMEOUT_SEC = CALLBACK_INVITE_TIMEOUT_SEC


class _GuardCall:
    """GuardStationSimulator가 콜백 INVITE로 만든 통화 하나. WallpadPhoneApp이
    active_session/sessions_by_call_id에 기대하는 최소 인터페이스(call_id,
    peer_ip, state, async handle_request(), local_hangup(), local_door_open())
    만 구현합니다 -- wallpad_ua.CallSession의 실물 배포용 로직과는 별개로,
    테스트 전용이라 여기서 가볍게 흉내만 냅니다."""

    def __init__(self, *, app, call_id, my_id, my_ip, my_port, peer_ip, peer_port, peer_id, peer_name):
        self.app = app
        self.call_id = call_id
        self.my_id = my_id
        self.my_ip = my_ip
        self.my_port = my_port
        self.peer_ip = peer_ip
        self.peer_port = peer_port
        self.peer_id = peer_id
        self.peer_name = peer_name
        self.state = "calling"
        self.media = None
        self._bye_cseq = 2

    async def handle_request(self, msg: sip_msg.SipMessage, addr) -> None:
        if msg.method == "ACK":
            return
        if msg.method == "BYE":
            log.info("[guard-sim] %s 가 통화 종료 (BYE)", self.peer_name)
            self.app.send_to(sip_msg.build_response(msg, 200, "OK"), addr)
            self._cleanup()
            return
        log.debug("[guard-sim] 처리 안 하는 요청: %s", msg.method)

    def local_hangup(self) -> None:
        if self.state != "connected":
            return
        # 실제 캡처 기준 이 시스템은 태그가 항상 "0" 고정이라(양쪽 다),
        # 원래의 ID 기반 build_bye를 그대로 써도 형식이 어긋나지 않습니다.
        bye = sip_msg.build_bye(
            call_id=self.call_id, cseq=self._bye_cseq,
            from_id=self.my_id, from_ip=self.my_ip, from_port=self.my_port,
            to_id=self.peer_id, to_ip=self.peer_ip, to_port=self.peer_port,
            to_tag="0", from_tag="0",
        )
        self.app.send_to(bye, (self.peer_ip, self.peer_port))
        log.info("[guard-sim] %s 통화 종료 (버튼)", self.peer_name)
        self._cleanup()

    def local_door_open(self) -> None:
        log.debug("[guard-sim] 문열림 버튼은 이 역할에서 의미 없음 -- 무시")

    def _cleanup(self) -> None:
        if self.media:
            self.media.stop()
        self.state = "ended"
        self.app.forget(self)


class GuardStationSimulator:
    """--guard-station-sim 전용. 실물 경비실기/로비폰이 그러는 것처럼, 상대가
    보낸 BHNP 0x01(세션 초기화)에 반응해서 0x02/0x08을 보내고 실제 SIP
    INVITE를 콜백으로 걸어줍니다 (905호 통화.pcap으로 확인된 흐름)."""

    def __init__(self, app, *, my_id, my_ip, my_port, peer_ip, peer_port, peer_id, peer_name):
        self.app = app
        self.my_id = my_id
        self.my_ip = my_ip
        self.my_port = my_port
        self.peer_ip = peer_ip
        self.peer_port = peer_port
        self.peer_id = peer_id
        self.peer_name = peer_name
        self._busy = False

    def on_bhnp_new_status(self, peer_ip: str, code: int) -> None:
        if peer_ip != self.peer_ip or code != BHNP_CODE_INIT:
            return
        if self._busy or self.app.active_session is not None:
            log.warning("[guard-sim] 이미 통화 중이라 %s의 BHNP 0x01에 콜백 INVITE 생략", self.peer_name)
            return
        asyncio.create_task(self._place_callback_call())

    async def _place_callback_call(self) -> None:
        self._busy = True
        app = self.app
        try:
            log.info("[guard-sim] %s 로부터 BHNP 0x01 감지 -- 콜백 INVITE 준비", self.peer_name)
            app.bhnp.send_status(self.peer_ip, BHNP_CODE_CALLING)
            app.bhnp.send_status(self.peer_ip, BHNP_CODE_CONNECTED)

            local_rtp_port = app.allocate_rtp_port()
            offer = sdp.build_offer_sdp(self.my_ip, local_rtp_port, self_id=self.my_id)
            call_id = sip_msg.new_call_id(self.my_ip)
            invite = sip_msg.build_invite(
                call_id=call_id, cseq=1,
                from_id=self.my_id, from_ip=self.my_ip, from_port=self.my_port,
                to_id=self.peer_id, to_ip=self.peer_ip, to_port=self.peer_port,
                sdp_body=offer,
            )
            q = app.register_response_waiter(call_id)
            app.send_to(invite, (self.peer_ip, self.peer_port))
            log.info("[guard-sim] %s 에게 콜백 INVITE 전송 (call-id=%s)", self.peer_name, call_id)

            resp200 = await self._wait_for_200(q)
            app._response_queues.pop(call_id, None)
            if resp200 is None:
                log.warning("[guard-sim] %s 로부터 콜백 INVITE 응답 없음/거절 -- 취소", self.peer_name)
                return

            ack = sip_msg.build_ack(invite, resp200, from_ip=self.my_ip, from_port=self.my_port, from_id=self.my_id)
            app.send_to(ack, (self.peer_ip, self.peer_port))

            peer_sdp = sdp.parse_sdp(resp200.body)
            if not peer_sdp.audio_port:
                log.warning("[guard-sim] %s 의 응답 SDP에 오디오 없음 -- 통화 종료", self.peer_name)
                return

            call = _GuardCall(
                app=app, call_id=call_id, my_id=self.my_id, my_ip=self.my_ip, my_port=self.my_port,
                peer_ip=self.peer_ip, peer_port=self.peer_port, peer_id=self.peer_id, peer_name=self.peer_name,
            )
            app.sessions_by_call_id[call_id] = call
            app.active_session = call

            media = local_media.LocalAudioCall(self.my_ip, local_rtp_port, app.new_audio_device())
            await media.start()
            remote_ip = peer_sdp.connection_ip or self.peer_ip
            media.set_remote((remote_ip, peer_sdp.audio_port))
            call.media = media
            call.state = "connected"
            log.info("[guard-sim] %s 와 통화 연결됨 (local rtp=%d)", self.peer_name, local_rtp_port)
        finally:
            self._busy = False

    async def _wait_for_200(self, q: asyncio.Queue):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + INVITE_TIMEOUT_SEC
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            try:
                msg = await asyncio.wait_for(q.get(), timeout=remaining)
            except asyncio.TimeoutError:
                return None
            if msg.status_code in (100, 180):
                continue
            if msg.status_code is not None and 200 <= msg.status_code < 300:
                return msg
            if msg.status_code is not None and msg.status_code >= 300:
                return None


def _derive_test_key(id_a: str, id_b: str) -> bytes:
    """두 ID로부터 결정론적으로 4바이트 BHNP 체크섬 key를 만듦 (순서 무관 --
    양쪽 PC가 --my-id/--peer-id를 서로 바꿔 넣기만 하면 같은 값이 나옴)."""
    pair = "|".join(sorted([id_a, id_b]))
    return hashlib.sha256(f"bhnp-pc-test-key:{pair}".encode()).digest()[:4]


def _derive_test_template(local_id: str, remote_id: str) -> bytes:
    """이 PC가 상대에게 보낼 때 쓰는 32바이트 BHNP 템플릿. 수신 측은 magic
    바이트(BHNP)만 확인하고 템플릿 내용 자체는 검사하지 않으므로(bhnp.py 참고),
    각자 자기 발신 방향 템플릿만 있으면 되고 서로 맞출 필요는 없습니다."""
    h = hashlib.sha256(f"bhnp-pc-test-template:{local_id}:{remote_id}".encode()).digest()
    return b"BHNP0.0a" + h[:24]


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="PC-PC 실네트워크 월패드 프로토콜 테스트 도구",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--my-ip", help="이 PC가 이 테스트에서 쓸 IP (자신의 실제 LAN IP)")
    p.add_argument("--my-port", type=int, default=5060, help="이 PC의 SIP 리스닝 포트 (기본 5060)")
    p.add_argument("--my-id", default="TESTA", help="이 PC가 SIP/BHNP에서 자신을 지칭할 ID")
    p.add_argument("--my-name", default="이쪽(PC)", help="로그에 표시할 이 PC의 이름")

    p.add_argument("--peer-ip", help="상대 PC의 IP")
    p.add_argument("--peer-port", type=int, default=5060, help="상대 PC의 SIP 리스닝 포트 (기본 5060)")
    p.add_argument("--peer-id", default="TESTB", help="상대 PC가 자신을 지칭하는 ID (상대 쪽 --my-id와 동일해야 함)")
    p.add_argument("--peer-name", default="상대방(PC)", help="로그에 표시할 상대 PC의 이름")

    p.add_argument("--bhnp-port", type=int, default=292,
                    help="BHNP(UDP) 포트, 양쪽 PC가 같은 값이어야 함 (기본 292, "
                         "1024 미만이라 Linux에서는 sudo나 setcap 필요 -- 관리자 권한 없이 "
                         "테스트하려면 예: --bhnp-port 8292)")
    p.add_argument("--ring-timeout", type=int, default=30, help="벨 울릴 때 응답 대기 시간(초)")
    p.add_argument("--guard-station-sim", action="store_true",
                    help="이 PC가 실물 경비실기/로비폰 역할을 흉내냄 (테스트 전용). 상대의 "
                         "발신 버튼(BHNP 0x01)에 반응해서 0x02/0x08 + 콜백 INVITE를 자동으로 "
                         "걸어줍니다. PC-PC 발신 테스트를 하려면 두 PC 중 한쪽에만 켜세요.")

    p.add_argument("--audio-input-device", default=None, help="sounddevice 입력 장치 이름/인덱스 (기본: 시스템 기본값)")
    p.add_argument("--audio-output-device", default=None, help="sounddevice 출력 장치 이름/인덱스 (기본: 시스템 기본값)")
    p.add_argument("--list-audio-devices", action="store_true", help="오디오 장치 목록만 출력하고 종료")

    p.add_argument("--video", action="store_true",
                    help="영상통화 협상 켜기 (opencv-python 필요). 상대가 보내는 영상을 "
                         "창으로 표시. 실물 경비실기/로비폰(H.263)과는 호환 안 됨 -- PC-PC 테스트 전용")
    p.add_argument("--video-send", action="store_true",
                    help="--video와 같이 써야 함. 이 PC의 웹캠도 캡처해서 상대에게 보냄 (기본은 수신만)")
    p.add_argument("--video-device", type=int, default=0, help="웹캠 장치 번호 (기본 0)")
    p.add_argument("--video-width", type=int, default=320, help="캡처 해상도 가로 (기본 320)")
    p.add_argument("--video-height", type=int, default=240, help="캡처 해상도 세로 (기본 240)")
    p.add_argument("--video-fps", type=int, default=15, help="캡처 프레임레이트 (기본 15)")
    p.add_argument("--video-quality", type=int, default=60, help="JPEG 품질 0~100 (기본 60, 낮을수록 가벼움)")
    p.add_argument("--list-video-devices", action="store_true", help="열리는 웹캠 장치 번호 목록만 출력하고 종료")

    return p.parse_args()


def list_audio_devices() -> None:
    try:
        import sounddevice as sd
    except ImportError:
        print("sounddevice가 설치되어 있지 않습니다. 'pip install sounddevice'로 설치하세요.")
        sys.exit(1)
    print(sd.query_devices())


def list_video_devices() -> None:
    try:
        import cv2
    except ImportError:
        print("opencv-python이 설치되어 있지 않습니다. 'pip install opencv-python'으로 설치하세요.")
        sys.exit(1)
    print("열리는 웹캠 장치 번호 확인 중 (0~9)...")
    found = False
    for i in range(10):
        cap = cv2.VideoCapture(i)
        if cap.isOpened():
            ok, frame = cap.read()
            size = f"{frame.shape[1]}x{frame.shape[0]}" if ok and frame is not None else "읽기 실패"
            print(f"  장치 {i}: 열림 ({size})")
            found = True
        cap.release()
    if not found:
        print("  열리는 장치를 못 찾음.")


def _coerce_device(value: str | None):
    """숫자 문자열이면 int(장치 인덱스)로, 아니면 이름 그대로 sounddevice에 넘김."""
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return value


def build_app(args: argparse.Namespace):
    """config를 이 실행에 맞게 패치하고 WallpadPhoneApp 인스턴스를 만들어 반환.
    config를 참조하는 다른 모듈(wallpad_ua, bhnp_channel 등)은 이 함수 안에서
    처음 import해야 패치된 값을 가져갑니다."""
    import config

    config.WALLPAD_IP = args.my_ip
    config.WALLPAD_SIP_PORT = args.my_port
    config.WALLPAD_ID = args.my_id
    config.PEER_SIP_PORT = args.peer_port
    config.BHNP_PORT = args.bhnp_port
    config.RING_TIMEOUT_SEC = args.ring_timeout
    config.PEERS = {args.peer_ip: {"name": args.peer_name, "id": args.peer_id}}
    config.CALL_TARGET_IP = args.peer_ip
    config.AUDIO_INPUT_DEVICE = _coerce_device(args.audio_input_device)
    config.AUDIO_OUTPUT_DEVICE = _coerce_device(args.audio_output_device)

    config.VIDEO_ENABLED = args.video
    config.VIDEO_SEND_ENABLED = args.video_send
    config.VIDEO_DEVICE_INDEX = args.video_device
    config.VIDEO_WIDTH = args.video_width
    config.VIDEO_HEIGHT = args.video_height
    config.VIDEO_FPS = args.video_fps
    config.VIDEO_JPEG_QUALITY = args.video_quality

    config.BHNP_TEMPLATES[(args.my_ip, args.peer_ip)] = _derive_test_template(args.my_id, args.peer_id)
    key = _derive_test_key(args.my_id, args.peer_id)
    config.BHNP_KEYS[(args.my_ip, args.peer_ip)] = key
    config.BHNP_KEYS[(args.peer_ip, args.my_ip)] = key

    import wallpad_ua  # config 패치 이후에 import

    return wallpad_ua.WallpadPhoneApp()


async def run(args: argparse.Namespace) -> None:
    log.info("=== PC-PC 테스트: %s <-> %s ===", args.my_name, args.peer_name)
    log.info("나: %s:%d (id=%s)", args.my_ip, args.my_port, args.my_id)
    log.info("상대: %s:%d (id=%s)", args.peer_ip, args.peer_port, args.peer_id)
    log.info("BHNP 포트: %d", args.bhnp_port)
    log.info(
        "방화벽에서 이 PC의 UDP %d/%d 포트를 상대 PC IP(%s)로부터 허용해야 합니다.",
        args.my_port, args.bhnp_port, args.peer_ip,
    )
    if args.video:
        log.info("영상통화: 켬 (송신=%s) -- 실물 경비실기/로비폰과는 호환 안 됨, PC-PC 테스트 전용",
                  "켬" if args.video_send else "끔(수신만)")
    if args.guard_station_sim:
        log.info("경비실기/로비폰 흉내 모드 켬 -- 상대의 BHNP 0x01에 자동으로 콜백 INVITE를 걸어줍니다")

    app = build_app(args)
    if args.guard_station_sim:
        sim = GuardStationSimulator(
            app, my_id=args.my_id, my_ip=args.my_ip, my_port=args.my_port,
            peer_ip=args.peer_ip, peer_port=args.peer_port, peer_id=args.peer_id, peer_name=args.peer_name,
        )
        app.on_bhnp_new_status = sim.on_bhnp_new_status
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


def main() -> None:
    args = parse_args()
    if args.list_audio_devices:
        list_audio_devices()
        return
    if args.list_video_devices:
        list_video_devices()
        return
    if not args.my_ip or not args.peer_ip:
        print("--my-ip 와 --peer-ip 는 필수입니다. --help 참고.")
        sys.exit(2)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
