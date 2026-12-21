"""
월패드 폰 앱 (오디오 전용).

예전 버전은 B2BUA였습니다: 경비실기/로비폰이 걸어온 통화를 받아서 "일반 SIP
전화기"로 다시 걸어주고 오디오를 중계하는 구조였죠. 이 버전은 그 대신
라즈베리파이 자신이 월패드 단말 그 자체로 동작합니다 -- 인터콤 쪽과는 SIP
다이얼로그 하나만 있고, 오디오는 (전화기로 중계하는 대신) 로컬 마이크/
스피커로 바로 재생·녹음합니다. 응답/종료/문열림/발신은 GPIO 버튼으로
누릅니다 (하드웨어가 없으면 키보드 입력으로 시뮬레이션 -- gpio_io.py 참고).

흐름 (인바운드 -- 경비실기/로비폰이 세대로 거는 통화):

    경비실기/로비폰                라즈베리파이(월패드)
         INVITE  ------------------->
                 <---- 100 Trying ---
                 <---- 180 Ringing --      (벨 울림, 응답 버튼 대기)
                                            [응답 버튼 눌림]
                 <----- 200 OK ------      (로컬 마이크/스피커 시작)
         ACK     ------------------->
         (RTP 양방향, 로컬 오디오)
         BYE     ------------------->  또는  [종료 버튼] ------ BYE ------->
                 <---- 200 OK -------

흐름 (아웃바운드 -- 세대에서 발신 버튼을 눌러 거는 통화):

    실제 캡처(905호 통화.pcap)로 확인한 바, 이 시스템은 세대가 SIP INVITE를
    직접 보내지 않습니다. 대신 BHNP로 "통화하고 싶다"고 알리면 상대(경비실기)
    쪽에서 실제 SIP INVITE를 "콜백"으로 보내오고, 세대는 그 INVITE에 벨 울림
    없이 즉시 자동 응답합니다 (사람은 이미 발신 버튼을 눌렀으므로).

    라즈베리파이(월패드)                 CALL_TARGET_IP (기본: 경비실기)
    [발신 버튼 눌림]
    [BHNP] 0x01 세션 초기화 ------------>
                 <----------- [BHNP] 0x02 호출 시도, 0x08 통화 연결됨
                 <------------------- INVITE (상대가 콜백으로 보냄)
         100/180/200 (즉시, 벨 대기 없음) ------------------->
                 <---------------------------------------- ACK
    (RTP 양방향, 로컬 오디오)
         BYE     ------------------->  또는  [종료 버튼] ------ BYE ------->
                 <---- 200 OK -------

통화 중 문열림 버튼을 누르면 현재 통화 상대에게 BHNP 문열림 요청(0x07)을
보냅니다 (예: 로비폰과 통화하다가 방문자를 위해 공동현관을 열어주는 상황).

영상통화는 config.VIDEO_ENABLED일 때만 SDP에 협상돼서 켜집니다. 기본은
False(음성 전용, 실물 경비실기/로비폰과 호환) -- 실물 하드웨어는 H.263을
쓰는데 이 영상 기능은 그것과 호환되지 않는 이 프로젝트 자체 JPEG 규격이라
PC-PC 테스트(run_pc_test.py --video) 전용입니다. video_media.py 참고.
"""
from __future__ import annotations

import asyncio
import logging

import bhnp
import gpio_io
import local_media
import video_media
import sip_msg
import sdp
from audio_io import LocalAudioDevice, TonePlayer
from video_io import LocalVideoCapture, VideoDisplay
from bhnp_channel import BhnpChannel
from config import (
    WALLPAD_IP, WALLPAD_SIP_PORT, WALLPAD_ID, PEERS,
    PEER_SIP_PORT, CALL_TARGET_IP,
    RTP_PORT_RANGE, RING_TIMEOUT_SEC, CALLBACK_INVITE_TIMEOUT_SEC,
    AUDIO_SAMPLE_RATE, AUDIO_FRAME_MS, AUDIO_INPUT_DEVICE, AUDIO_OUTPUT_DEVICE,
    RINGBACK_TONE_PATTERN, BUSY_TONE_PATTERN, BUSY_TONE_DURATION_SEC,
    VIDEO_ENABLED, VIDEO_SEND_ENABLED, VIDEO_DEVICE_INDEX,
    VIDEO_WIDTH, VIDEO_HEIGHT, VIDEO_FPS, VIDEO_JPEG_QUALITY,
    GPIO_ANSWER_PIN, GPIO_HANGUP_PIN, GPIO_DOOR_OPEN_PIN, GPIO_CALL_PIN,
    BHNP_CODE_INIT, BHNP_CODE_CALLING, BHNP_CODE_CONNECTED, BHNP_CODE_HANGUP_SOON, BHNP_CODE_DOOR_OPEN,
)

log = logging.getLogger("wallpad_ua")


class SipUdpProtocol(asyncio.DatagramProtocol):
    """SIP 소켓 하나를 감싸서 요청/응답을 콜백으로 분리해주는 아주 얇은 레이어."""

    def __init__(self, on_request, on_response):
        self._on_request = on_request
        self._on_response = on_response
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.DatagramTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        log.debug("SIP 수신 (%s):\n%s", addr, data.decode("utf-8", errors="replace"))
        try:
            msg = sip_msg.SipMessage.parse(data)
        except Exception:
            log.exception("SIP 파싱 실패 (%s bytes from %s)", len(data), addr)
            return
        if msg.is_request:
            asyncio.create_task(self._on_request(msg, addr))
        else:
            asyncio.create_task(self._on_response(msg, addr))

    def send(self, msg: sip_msg.SipMessage, addr: tuple[str, int]) -> None:
        if self.transport is None:
            log.error("SIP transport 준비 안 됨 -- 전송 실패")
            return
        raw = msg.to_bytes()
        log.debug("SIP 송신 (%s):\n%s", addr, raw.decode("utf-8", errors="replace"))
        self.transport.sendto(raw, addr)


class CallSession:
    """인바운드/아웃바운드 통화 하나. peer(경비실기/로비폰)와의 SIP 다이얼로그 +
    로컬 오디오(local_media.LocalAudioCall)를 관리."""

    def __init__(
        self, app: "WallpadPhoneApp", peer_ip: str, peer_port: int, *,
        direction: str, peer_invite: sip_msg.SipMessage | None = None,
    ):
        assert direction in ("inbound", "outbound")
        self.app = app
        self.peer_ip = peer_ip
        self.peer_port = peer_port
        self.direction = direction
        self.peer_id = PEERS.get(peer_ip, {}).get("id", "00000000")
        self.peer_name = PEERS.get(peer_ip, {}).get("name", peer_ip)

        # 실제 캡처로 확인된 바, 우리 쪽 응답(180/200)의 to-tag는 항상 "0"
        # 고정입니다 (무작위 태그 아님) -- 인바운드/아웃바운드(콜백) 공통.
        self.our_tag = "0"
        if direction == "inbound":
            assert peer_invite is not None
            self.peer_invite = peer_invite
            self.call_id = peer_invite.get("Call-ID") or sip_msg.new_call_id(WALLPAD_IP)
        else:
            # 아웃바운드는 우리가 INVITE를 보내지 않고 상대의 콜백 INVITE를
            # 기다리는 구조라, 그게 도착하기 전까진 call_id/peer_invite를 모릅니다.
            self.peer_invite = None
            self.call_id = None

        self.media: local_media.LocalAudioCall | None = None
        self.local_rtp_port: int | None = None
        self.video_media: video_media.VideoRtpEndpoint | None = None
        self.video_rtp_port: int | None = None
        self._tone: TonePlayer | None = None  # 발신음 등 로컬 전용 안내음 (연결 전까지만)
        self.state = "new"  # new -> ringing/calling -> connected -> ended
        self._bye_cseq = 2
        self._answer_event = asyncio.Event()
        self._local_cancel_event = asyncio.Event()
        self._callback_invite_event = asyncio.Event()  # 아웃바운드: 상대의 콜백 INVITE 도착 신호
        self._cancelled = False   # peer가 CANCEL 보냄 (인바운드, 응답 전)
        self._rejected = False    # 우리가 거절 버튼 누름 (인바운드, 응답 전)

    # -----------------------------------------------------------------
    async def run(self) -> None:
        if self.direction == "inbound":
            await self._run_inbound()
        else:
            await self._run_outbound()

    async def _run_inbound(self) -> None:
        app = self.app
        log.info("[%s] 착신 통화 (call-id=%s)", self.peer_name, self.call_id)
        app.send_to(sip_msg.build_response(self.peer_invite, 100, "Trying"),
                    (self.peer_ip, self.peer_port))

        peer_sdp = sdp.parse_sdp(self.peer_invite.body)
        if not peer_sdp.audio_port:
            log.error("[%s] SDP에 오디오 미디어가 없음 -- 거절", self.peer_name)
            app.send_to(sip_msg.build_response(self.peer_invite, 488, "Not Acceptable Here"),
                        (self.peer_ip, self.peer_port))
            self._cleanup()
            return

        ringing = sip_msg.build_response(
            self.peer_invite, 180, "Ringing", to_tag=self.our_tag,
            contact=f"<sip:{WALLPAD_ID}@{WALLPAD_IP}>",
        )
        app.send_to(ringing, (self.peer_ip, self.peer_port))
        self.state = "ringing"
        app.bhnp.send_status(self.peer_ip, BHNP_CODE_CALLING)
        log.info("[%s] 벨 울림 -- 응답 버튼을 눌러주세요 (%d초)", self.peer_name, RING_TIMEOUT_SEC)

        try:
            await asyncio.wait_for(self._answer_event.wait(), timeout=RING_TIMEOUT_SEC)
        except asyncio.TimeoutError:
            log.warning("[%s] 응답 시간 초과 -- 착신 거절", self.peer_name)
            app.send_to(sip_msg.build_response(self.peer_invite, 480, "Temporarily Unavailable"),
                        (self.peer_ip, self.peer_port))
            self._cleanup()
            return

        if self._cancelled:
            log.info("[%s] 상대가 통화를 취소함 (CANCEL)", self.peer_name)
            self._cleanup()
            return
        if self._rejected:
            log.info("[%s] 거절 버튼 눌림", self.peer_name)
            app.send_to(sip_msg.build_response(self.peer_invite, 486, "Busy Here"),
                        (self.peer_ip, self.peer_port))
            self._cleanup()
            return

        # 100/180은 이미 위에서 보냈으니 여기선 미디어 세팅 + 200 OK만.
        await self._accept_call(self.peer_invite, send_100_180=False)

    async def _run_outbound(self) -> None:
        """발신 버튼으로 시작하는 통화. 실제 캡처(905호 통화.pcap)로 확인된 바,
        세대는 SIP INVITE를 직접 보내지 않습니다 -- BHNP 세션 초기화(0x01)를
        보내면 상대(경비실기)가 실제 SIP INVITE를 콜백으로 보내오고, 세대는
        거기에 벨 울림 없이 곧바로 자동 응답합니다 (사람이 이미 발신 버튼을
        눌렀으므로 다시 벨을 울리며 기다릴 필요가 없음)."""
        app = self.app
        log.info("[%s] 발신 시도 (BHNP 콜백 요청)", self.peer_name)

        app.pending_outbound[self.peer_ip] = self
        self.state = "calling"
        app.bhnp.send_status(self.peer_ip, BHNP_CODE_INIT)
        self._start_ringback()

        wait_task = asyncio.create_task(self._callback_invite_event.wait())
        cancel_task = asyncio.create_task(self._local_cancel_event.wait())
        done, pending = await asyncio.wait(
            {wait_task, cancel_task}, timeout=CALLBACK_INVITE_TIMEOUT_SEC,
            return_when=asyncio.FIRST_COMPLETED,
        )
        for t in pending:
            t.cancel()
        app.pending_outbound.pop(self.peer_ip, None)

        if cancel_task in done:
            log.info("[%s] 발신 취소 (종료 버튼)", self.peer_name)
            self._stop_ringback()
            app.bhnp.send_status(self.peer_ip, BHNP_CODE_HANGUP_SOON)
            self._cleanup()
            return
        if not done:
            log.warning("[%s] 콜백 INVITE 없음 -- 발신 취소 (상대가 안 받거나 무응답)", self.peer_name)
            self._stop_ringback()
            await self._play_busy_tone()
            self._cleanup()
            return

        self._stop_ringback()
        log.info("[%s] 콜백 INVITE 수신 -- 자동 응답", self.peer_name)
        await self._accept_call(self.peer_invite, send_100_180=True)

    def deliver_callback_invite(self, msg: sip_msg.SipMessage, addr: tuple[str, int]) -> None:
        """WallpadPhoneApp이 발신 버튼으로 기다리던 콜백 INVITE를 받으면 호출."""
        self.peer_invite = msg
        self.call_id = msg.get("Call-ID")
        self.peer_port = addr[1]
        self._callback_invite_event.set()

    async def _accept_call(self, invite: sip_msg.SipMessage, *, send_100_180: bool) -> None:
        """peer_invite를 실제로 수락(미디어 세팅 + 200 OK)하는 공통 로직.
        인바운드는 이미 100/180을 보낸 뒤 응답 버튼을 기다렸다가 이걸 호출하고,
        아웃바운드(콜백)는 콜백 INVITE를 받자마자 100/180까지 한번에 보내고
        바로 이어서 호출합니다."""
        app = self.app
        if send_100_180:
            app.send_to(sip_msg.build_response(invite, 100, "Trying"), (self.peer_ip, self.peer_port))

        peer_sdp = sdp.parse_sdp(invite.body)
        if not peer_sdp.audio_port:
            log.error("[%s] SDP에 오디오 미디어가 없음 -- 거절", self.peer_name)
            app.send_to(sip_msg.build_response(invite, 488, "Not Acceptable Here"),
                        (self.peer_ip, self.peer_port))
            self._cleanup()
            return
        if send_100_180:
            app.send_to(sip_msg.build_response(invite, 180, "Ringing", to_tag=self.our_tag,
                                                contact=f"<sip:{WALLPAD_ID}@{WALLPAD_IP}>"),
                        (self.peer_ip, self.peer_port))

        self.local_rtp_port = app.allocate_rtp_port()
        self.media = local_media.LocalAudioCall(WALLPAD_IP, self.local_rtp_port, app.new_audio_device())
        await self.media.start()
        remote_ip = peer_sdp.connection_ip or self.peer_ip
        self.media.set_remote((remote_ip, peer_sdp.audio_port))

        video_port_answer = None
        if VIDEO_ENABLED and peer_sdp.video_port:
            self.video_rtp_port = app.allocate_rtp_port()
            video_port_answer = await self._start_video(remote_ip, peer_sdp.video_port)

        answer = sdp.build_answer_sdp(
            WALLPAD_IP, self.local_rtp_port,
            video_port=video_port_answer, video_send=VIDEO_SEND_ENABLED,
        )
        ok = sip_msg.build_response(
            invite, 200, "OK", to_tag=self.our_tag,
            contact=f"<sip:{WALLPAD_ID}@{WALLPAD_IP}>",
            body=answer, content_type="application/sdp", user_agent=True,
        )
        app.send_to(ok, (self.peer_ip, self.peer_port))
        self.state = "connected"
        log.info("[%s] 통화 연결됨 (local rtp=%d)", self.peer_name, self.local_rtp_port)
        app.bhnp.send_status(self.peer_ip, BHNP_CODE_CONNECTED)

    async def _start_video(self, remote_ip: str, peer_video_port: int) -> int | None:
        """video_rtp_port에 영상 미디어를 실제로 시작. 성공하면 그 로컬 포트
        번호를 돌려주고(SDP 응답에 실어야 하므로), 실패하면 None을 돌려주고
        음성 통화는 그대로 계속 진행합니다."""
        app = self.app
        endpoint = video_media.VideoRtpEndpoint(
            WALLPAD_IP, self.video_rtp_port,
            capture=app.new_video_capture() if VIDEO_SEND_ENABLED else None,
            display=app.new_video_display(),
        )
        try:
            await endpoint.start()
        except Exception:
            log.exception("[%s] 영상 통화 설정 실패 -- 음성만 계속 진행", self.peer_name)
            self.video_rtp_port = None
            return None
        endpoint.set_remote((remote_ip, peer_video_port))
        self.video_media = endpoint
        log.info("[%s] 영상 통화 시작 (local rtp=%d)", self.peer_name, self.video_rtp_port)
        return self.video_rtp_port

    # -----------------------------------------------------------------
    async def handle_request(self, msg: sip_msg.SipMessage, addr: tuple[str, int]) -> None:
        app = self.app
        if msg.method == "ACK":
            log.debug("[%s] ACK 수신", self.peer_name)
            return

        # 상대가 우리에게 보낸 INVITE(인바운드, 또는 아웃바운드의 콜백)를 아직
        # 최종 응답(200) 전에 취소하는 경우. 아웃바운드-콜백 흐름은 _accept_call이
        # 즉시 자동 응답으로 쭉 진행하기 때문에 이 경합은 사실상 인바운드
        # (벨 울리는 중)에서만 의미가 있습니다.
        if msg.method == "CANCEL" and self.direction == "inbound" and self.state == "ringing":
            app.send_to(sip_msg.build_response(msg, 200, "OK"), addr)
            app.send_to(sip_msg.build_response(self.peer_invite, 487, "Request Terminated"),
                        (self.peer_ip, self.peer_port))
            self._cancelled = True
            self._answer_event.set()
            return

        if msg.method == "BYE":
            log.info("[%s] 통화 종료 (상대가 BYE)", self.peer_name)
            app.send_to(sip_msg.build_response(msg, 200, "OK"), addr)
            self._cleanup()
            return

        log.debug("[%s] 처리 안 하는 요청: %s", self.peer_name, msg.method)

    # ---- GPIO 버튼에서 호출되는 것들 (동기 함수, asyncio 루프 스레드에서 실행) ----
    def local_answer(self) -> None:
        if self.state == "ringing":
            self._answer_event.set()

    def local_reject(self) -> None:
        if self.state == "ringing":
            self._rejected = True
            self._answer_event.set()

    def local_hangup(self) -> None:
        if self.state == "calling":
            self._local_cancel_event.set()
        elif self.state == "ringing":
            self.local_reject()
        elif self.state == "connected":
            self._send_bye()
            self._cleanup()

    def local_door_open(self) -> None:
        if self.state != "connected":
            log.debug("문열림 버튼 눌림 -- 통화 중 아님, 무시")
            return
        self.app.bhnp.send_status(self.peer_ip, BHNP_CODE_DOOR_OPEN)
        log.info("[%s] 문열림 요청 전송 (버튼)", self.peer_name)

    # -----------------------------------------------------------------
    def _send_bye(self) -> None:
        app = self.app
        # 실제 캡처(905호 통화.pcap)로 확인한 바, BYE는 우리가 새로 ID 기반
        # 헤더를 만드는 대신 다이얼로그를 연 INVITE(peer_invite)의 From/To를
        # 그대로 뒤집어서 만듭니다. 인바운드/아웃바운드(콜백) 모두 이 시점엔
        # peer_invite가 채워져 있으므로 공통 로직 하나로 처리합니다.
        assert self.peer_invite is not None
        bye = sip_msg.build_bye_for_dialog(
            self.peer_invite, cseq=self._bye_cseq, our_tag=self.our_tag,
            from_ip=WALLPAD_IP, from_port=WALLPAD_SIP_PORT,
        )
        app.send_to(bye, (self.peer_ip, self.peer_port))
        log.info("[%s] 통화 종료 (버튼)", self.peer_name)
        app.bhnp.send_status(self.peer_ip, BHNP_CODE_HANGUP_SOON)

    # ---- 발신음/통화중음 (로컬 스피커 전용, 상대에게는 전송 안 됨) ----
    def _start_ringback(self) -> None:
        self._tone = self.app.new_tone_player()
        try:
            self._tone.start(RINGBACK_TONE_PATTERN)
        except Exception:
            log.exception("[%s] 발신음 재생 실패 (오디오 장치 확인 필요) -- 계속 진행", self.peer_name)
            self._tone = None

    def _stop_ringback(self) -> None:
        if self._tone is not None:
            self._tone.stop()
            self._tone = None

    async def _play_busy_tone(self) -> None:
        tone = self.app.new_tone_player()
        try:
            tone.start(BUSY_TONE_PATTERN)
            await asyncio.sleep(BUSY_TONE_DURATION_SEC)
        except Exception:
            log.exception("[%s] 통화중음 재생 실패", self.peer_name)
        finally:
            tone.stop()

    def _cleanup(self) -> None:
        self._stop_ringback()
        if self.media:
            self.media.stop()
        if self.video_media:
            self.video_media.stop()
        self.state = "ended"
        self.app.forget(self)


class WallpadPhoneApp:
    def __init__(self) -> None:
        self.sip: SipUdpProtocol | None = None
        self.bhnp: BhnpChannel | None = None
        self.buttons: gpio_io.ButtonController | None = None
        self.sessions_by_call_id: dict[str, CallSession] = {}
        # 발신 버튼으로 BHNP 0x01을 보내고 상대의 콜백 INVITE를 기다리는 중인
        # 세션들 (peer_ip -> CallSession). 콜백 INVITE는 call_id를 미리 알 수
        # 없으므로 sessions_by_call_id로는 찾을 수 없어 peer_ip로 매칭합니다.
        self.pending_outbound: dict[str, CallSession] = {}
        self._response_queues: dict[str, asyncio.Queue] = {}
        self._rtp_cursor = RTP_PORT_RANGE[0]
        # 지금은 통화를 한 번에 하나만 처리합니다 (실제 월패드 폰과 동일).
        self.active_session: CallSession | None = None
        # 모든 신규 BHNP 메시지(코드 무관)를 관찰하고 싶은 외부 코드용 훅.
        # main.py(실물 세대)는 안 씀 -- run_pc_test.py의 --guard-station-sim
        # 모드가 여기 걸어서 0x01(세션 초기화)에 콜백 INVITE로 반응합니다.
        self.on_bhnp_new_status: "Callable[[str, int], None] | None" = None

    def allocate_rtp_port(self) -> int:
        port = self._rtp_cursor
        self._rtp_cursor += 2
        if self._rtp_cursor >= RTP_PORT_RANGE[1] - 1:
            self._rtp_cursor = RTP_PORT_RANGE[0]
        return port

    def new_audio_device(self) -> LocalAudioDevice:
        return LocalAudioDevice(
            sample_rate=AUDIO_SAMPLE_RATE, frame_ms=AUDIO_FRAME_MS,
            input_device=AUDIO_INPUT_DEVICE, output_device=AUDIO_OUTPUT_DEVICE,
        )

    def new_tone_player(self) -> TonePlayer:
        return TonePlayer(sample_rate=AUDIO_SAMPLE_RATE, output_device=AUDIO_OUTPUT_DEVICE)

    def new_video_capture(self) -> LocalVideoCapture:
        return LocalVideoCapture(
            device_index=VIDEO_DEVICE_INDEX, width=VIDEO_WIDTH, height=VIDEO_HEIGHT,
            fps=VIDEO_FPS, jpeg_quality=VIDEO_JPEG_QUALITY,
        )

    def new_video_display(self) -> VideoDisplay:
        return VideoDisplay(window_name=f"월패드 영상 - {WALLPAD_ID}")

    def send_to(self, msg: sip_msg.SipMessage, addr: tuple[str, int]) -> None:
        assert self.sip is not None
        self.sip.send(msg, addr)

    def register_response_waiter(self, call_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._response_queues[call_id] = q
        return q

    def forget(self, session: CallSession) -> None:
        self.sessions_by_call_id.pop(session.call_id, None)
        self._response_queues.pop(session.call_id, None)
        if self.pending_outbound.get(session.peer_ip) is session:
            self.pending_outbound.pop(session.peer_ip, None)
        if self.active_session is session:
            self.active_session = None

    # -----------------------------------------------------------------
    async def on_sip_request(self, msg: sip_msg.SipMessage, addr: tuple[str, int]) -> None:
        call_id = msg.get("Call-ID") or ""
        session = self.sessions_by_call_id.get(call_id)
        if session:
            await session.handle_request(msg, addr)
            return

        if msg.method == "INVITE":
            peer_ip, peer_port = addr
            if peer_ip not in PEERS:
                log.warning("등록되지 않은 상대(%s)로부터 INVITE -- 거절", peer_ip)
                self.send_to(sip_msg.build_response(msg, 403, "Forbidden"), addr)
                return

            pending = self.pending_outbound.get(peer_ip)
            if pending is not None:
                # 발신 버튼으로 BHNP 0x01을 보내고 기다리던 콜백 INVITE 도착.
                # active_session은 이미 이 pending 세션 자신이므로 아래
                # "통화 중" 486 거절 로직을 타면 안 됨 -- 여기서 먼저 처리.
                self.pending_outbound.pop(peer_ip, None)
                self.sessions_by_call_id[call_id] = pending
                pending.deliver_callback_invite(msg, addr)
                return

            if self.active_session is not None:
                log.warning("[%s] 통화 중이라 새 INVITE 거절 (486)", peer_ip)
                self.send_to(sip_msg.build_response(msg, 486, "Busy Here"), addr)
                return
            session = CallSession(self, peer_ip, peer_port, direction="inbound", peer_invite=msg)
            self.sessions_by_call_id[call_id] = session
            self.active_session = session
            asyncio.create_task(session.run())
        else:
            log.debug("연결된 세션 없는 %s 요청 (call-id=%s) -- 무시", msg.method, call_id)

    async def on_sip_response(self, msg: sip_msg.SipMessage, addr: tuple[str, int]) -> None:
        call_id = msg.get("Call-ID") or ""
        q = self._response_queues.get(call_id)
        if q:
            await q.put(msg)
        else:
            log.debug("대기 중인 트랜잭션 없는 응답 (call-id=%s, %s %s) -- 무시",
                       call_id, msg.status_code, msg.reason)

    def on_bhnp_door_open(self, peer_ip: str) -> None:
        name = PEERS.get(peer_ip, {}).get("name", peer_ip)
        log.warning("*** 문열림 요청 감지 (%s) ***", name)
        # TODO: 실제 도어스트라이크 릴레이(GPIO)나 알림 연동 지점.

    # ---- GPIO 버튼 콜백 ----
    def _on_answer_button(self) -> None:
        if self.active_session is not None and self.active_session.state == "ringing":
            self.active_session.local_answer()
        else:
            log.debug("응답 버튼 눌림 -- 벨 울리는 통화 없음")

    def _on_hangup_button(self) -> None:
        if self.active_session is not None:
            self.active_session.local_hangup()
        else:
            log.debug("종료 버튼 눌림 -- 진행 중인 통화 없음")

    def _on_door_open_button(self) -> None:
        if self.active_session is not None:
            self.active_session.local_door_open()
        else:
            log.debug("문열림 버튼 눌림 -- 통화 중 아님, 무시")

    def _on_call_button(self) -> None:
        if self.active_session is not None:
            log.warning("발신 버튼 눌림 -- 이미 통화 중/진행 중이라 무시")
            return
        if CALL_TARGET_IP not in PEERS:
            log.error("CALL_TARGET_IP(%s)가 config.PEERS에 없음 -- 발신 취소", CALL_TARGET_IP)
            return
        session = CallSession(self, CALL_TARGET_IP, PEER_SIP_PORT, direction="outbound")
        # call_id는 상대의 콜백 INVITE가 도착해야 알 수 있으므로 여기선
        # sessions_by_call_id에 등록하지 않음 (on_sip_request가 콜백 INVITE
        # 수신 시 pending_outbound를 통해 매칭하고 그때 등록함).
        self.active_session = session
        asyncio.create_task(session.run())

    # -----------------------------------------------------------------
    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, proto = await loop.create_datagram_endpoint(
            lambda: SipUdpProtocol(self.on_sip_request, self.on_sip_response),
            local_addr=(WALLPAD_IP, WALLPAD_SIP_PORT),
        )
        self.sip = proto
        log.info("SIP 리스너 시작 (%s:%d)", WALLPAD_IP, WALLPAD_SIP_PORT)

        self.bhnp = BhnpChannel(
            WALLPAD_IP, on_door_open=self.on_bhnp_door_open,
            on_new_status=lambda peer_ip, code: (
                self.on_bhnp_new_status(peer_ip, code) if self.on_bhnp_new_status else None
            ),
        )
        await self.bhnp.start()

        self.buttons = gpio_io.ButtonController({
            "answer": GPIO_ANSWER_PIN,
            "hangup": GPIO_HANGUP_PIN,
            "door_open": GPIO_DOOR_OPEN_PIN,
            "call": GPIO_CALL_PIN,
        })
        self.buttons.on("answer", self._on_answer_button)
        self.buttons.on("hangup", self._on_hangup_button)
        self.buttons.on("door_open", self._on_door_open_button)
        self.buttons.on("call", self._on_call_button)
        self.buttons.start()
