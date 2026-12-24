#!/usr/bin/env python3
"""
가짜 경비실기를 루프백(127.0.0.x)으로 띄워서 wallpad_ua.WallpadPhoneApp의 콜
흐름(SIP 시그널링 + BHNP 상태/문열림)을 자동으로 검증하는 회귀 테스트입니다.

실제 하드웨어(경비실기/로비폰, 라즈베리파이, GPIO, 마이크/스피커, 인터콤
네트워크)가 전혀 없어도 이 저장소가 있는 아무 PC(Windows 포함)에서 실행할 수
있습니다. 오디오 장치(sounddevice)는 mock으로 대체하므로 사운드카드도 필요
없습니다 -- 이 스크립트는 로직(SIP/BHNP 상태 머신)만 검증합니다.

실행:
    python3 test_call_flow.py

성공하면 각 검증 항목이 [PASS]로 뜨고 마지막에 "모든 시나리오 통과", 종료
코드 0. 실패하면 어느 항목이 실패했는지 [FAIL]로 표시하고 종료 코드 1입니다.

실제 마이크/스피커 + 키보드(또는 GPIO) 버튼으로 라이브 테스트를 해보고
싶다면 config.py의 WALLPAD_IP/PEERS를 실제 인터콤 네트워크 값으로 두고
`sudo python3 main.py`(또는 Windows에서 `python main.py`, 인터콤 LAN에
연결된 상태)를 그대로 실행하면 됩니다. 이 스크립트는 그 전 단계의 순수
로직 검증용입니다.
"""
from __future__ import annotations

import asyncio
import sys

import config

# ---------------------------------------------------------------------------
# 루프백 테스트 환경 -- 실제 config.py 값(10.2.9.5 등)은 건드리지 않고, 이
# 프로세스 안에서만 임시로 127.0.0.x 주소로 바꿔치기합니다. wallpad_ua나
# bhnp_channel 같은 모듈은 "from config import X" 형태로 import 시점에 값을
# 복사해가기 때문에, 이 패치는 반드시 그 모듈들을 import하기 전에 해야 합니다.
# ---------------------------------------------------------------------------
WALLPAD_IP = "127.0.0.1"
WALLPAD_PORT = 15060
PEER_IP = "127.0.0.2"
PEER_PORT = 15060
BHNP_PORT = 15292
PEER_ID = "00000001"

config.WALLPAD_IP = WALLPAD_IP
config.WALLPAD_SIP_PORT = WALLPAD_PORT
config.PEER_SIP_PORT = PEER_PORT
config.BHNP_PORT = BHNP_PORT
config.PEERS = {PEER_IP: {"name": "가짜경비실기", "id": PEER_ID}}
config.CALL_TARGET_IP = PEER_IP
config.RING_TIMEOUT_SEC = 3
config.RTP_PORT_RANGE = (40000, 40100)

# 루프백 IP는 IPTABLE.txt에 없으므로, 실제 장비(905호 / 경비실기)와 같은 BHNP
# 주소로 취급하도록 등록 -> 헤더/key가 실제 캡처값과 동일하게 생성됨.
import bhnp_header  # noqa: E402

bhnp_header.register_device_as(WALLPAD_IP, "10.2.9.5")
bhnp_header.register_device_as(PEER_IP, "10.0.250.1")

from config import (  # noqa: E402
    BHNP_CODE_INIT, BHNP_CODE_CALLING, BHNP_CODE_CONNECTED, BHNP_CODE_HANGUP_SOON, BHNP_CODE_DOOR_OPEN,
)

import audio_io  # noqa: E402

# 오디오 하드웨어 없이 콜 상태 머신만 검증 (실제 마이크/스피커는 배포 환경에서 확인)
audio_io.LocalAudioDevice.start = lambda self, on_encoded_frame: None
audio_io.LocalAudioDevice.stop = lambda self: None
audio_io.LocalAudioDevice.feed_decoded = lambda self, ulaw_payload: None

import bhnp  # noqa: E402
import sip_msg  # noqa: E402
import sdp  # noqa: E402
import wallpad_ua  # noqa: E402

# 경비실기 -> 세대 문열림 감지(on_bhnp_door_open)를 테스트에서 관찰하기 위한 후킹.
# 인스턴스를 만들기 전에 클래스 메서드를 감싸야 합니다.
door_open_events: list[str] = []
_orig_on_door_open = wallpad_ua.WallpadPhoneApp.on_bhnp_door_open


def _patched_on_door_open(self, peer_ip: str) -> None:
    door_open_events.append(peer_ip)
    _orig_on_door_open(self, peer_ip)


wallpad_ua.WallpadPhoneApp.on_bhnp_door_open = _patched_on_door_open


# ---------------------------------------------------------------------------
# 가짜 경비실기: SIP 요청/응답 수신
# ---------------------------------------------------------------------------
class FakePeerSip(asyncio.DatagramProtocol):
    def __init__(self):
        self.transport: asyncio.DatagramTransport | None = None
        self.inbox: asyncio.Queue = asyncio.Queue()

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            msg = sip_msg.SipMessage.parse(data)
        except Exception:
            return
        self.inbox.put_nowait(msg)

    def send(self, msg: sip_msg.SipMessage) -> None:
        self.transport.sendto(msg.to_bytes(), (WALLPAD_IP, WALLPAD_PORT))

    async def recv_until(self, predicate, timeout: float = 2.0) -> sip_msg.SipMessage:
        """predicate(msg)가 True인 메시지가 나올 때까지 큐에서 꺼내면서 기다림
        (중간에 끼는 다른 메시지는 그냥 버림)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise asyncio.TimeoutError(f"기대한 메시지를 {timeout}초 안에 못 받음")
            msg = await asyncio.wait_for(self.inbox.get(), timeout=remaining)
            if predicate(msg):
                return msg


# ---------------------------------------------------------------------------
# 가짜 경비실기: BHNP(UDP 292) 수신 -- 신규 메시지는 자동 ACK, 코드 기록
# ---------------------------------------------------------------------------
class FakePeerBhnp(asyncio.DatagramProtocol):
    def __init__(self):
        self.transport: asyncio.DatagramTransport | None = None
        self.received_codes: list[int] = []
        self._seq = 1

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        try:
            pkt = bhnp.parse_packet(data, src_ip=WALLPAD_IP, dst_ip=PEER_IP)
        except bhnp.BhnpError:
            return
        if pkt.is_ack:
            return
        self.received_codes.append(pkt.code)
        ack = bhnp.build_ack_for(pkt, local_ip=PEER_IP)
        self.transport.sendto(ack, (WALLPAD_IP, BHNP_PORT))

    def send_new(self, code: int) -> None:
        seq = self._seq.to_bytes(2, "little")
        self._seq += 1
        pkt = bhnp.build_packet(PEER_IP, WALLPAD_IP, is_ack=False, code=code, seq=seq)
        self.transport.sendto(pkt, (WALLPAD_IP, BHNP_PORT))


# ---------------------------------------------------------------------------
PASS: list[str] = []
FAIL: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  [PASS] {name}")
        PASS.append(name)
    else:
        print(f"  [FAIL] {name} {detail}")
        FAIL.append(name)


async def scenario_inbound(app, sip_peer: FakePeerSip, bhnp_peer: FakePeerBhnp) -> None:
    print("\n--- 시나리오 1: 인바운드 (경비실기 -> 세대) ---")
    offer = sdp.build_offer_sdp(PEER_IP, 40050, self_id=PEER_ID)
    invite = sip_msg.build_invite(
        call_id="test-inbound-1", cseq=1, from_id=PEER_ID, from_ip=PEER_IP, from_port=PEER_PORT,
        to_id="01010905", to_ip=WALLPAD_IP, to_port=WALLPAD_PORT, sdp_body=offer,
    )
    sip_peer.send(invite)

    trying = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 100)
    check("INVITE에 100 Trying 응답", trying.status_code == 100)

    ringing = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 180)
    check("이어서 180 Ringing 응답", ringing.status_code == 180)
    check("벨 울리는 동안 세션 상태 = ringing",
          app.active_session is not None and app.active_session.state == "ringing")

    await asyncio.sleep(0.1)
    check("벨 울릴 때 BHNP 0x02(호출 시도) 전송",
          BHNP_CODE_CALLING in bhnp_peer.received_codes)

    app._on_answer_button()
    ok = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 200)
    check("응답 버튼 누르면 200 OK 응답", ok.status_code == 200)
    await asyncio.sleep(0.1)
    check("응답 후 세션 상태 = connected",
          app.active_session is not None and app.active_session.state == "connected")
    check("연결 시 BHNP 0x08(통화 연결됨) 전송",
          BHNP_CODE_CONNECTED in bhnp_peer.received_codes)

    app._on_hangup_button()
    bye = await sip_peer.recv_until(lambda m: m.is_request and m.method == "BYE")
    check("종료 버튼 누르면 상대에게 BYE 전송", bye.method == "BYE")
    sip_peer.send(sip_msg.build_response(bye, 200, "OK"))
    await asyncio.sleep(0.1)
    check("종료 후 활성 세션 없음", app.active_session is None)
    check("종료 시 BHNP 0x09(종료 임박) 전송",
          BHNP_CODE_HANGUP_SOON in bhnp_peer.received_codes)


async def scenario_outbound(app, sip_peer: FakePeerSip, bhnp_peer: FakePeerBhnp) -> None:
    print("\n--- 시나리오 2: 아웃바운드 (세대 -> 경비실기, 발신 버튼) ---")
    print("    (실제 캡처 905호 통화.pcap 기준: 세대는 INVITE를 직접 안 보내고,")
    print("     BHNP 0x01로 알리면 상대가 콜백 INVITE를 보내오고 세대가 자동 응답)")
    bhnp_peer.received_codes.clear()

    app._on_call_button()
    deadline = asyncio.get_running_loop().time() + 2.0
    while BHNP_CODE_INIT not in bhnp_peer.received_codes:
        if asyncio.get_running_loop().time() > deadline:
            raise asyncio.TimeoutError("BHNP 0x01(세션 초기화)을 제 시간 안에 못 받음")
        await asyncio.sleep(0.05)
    check("발신 버튼 누르면 BHNP 0x01(세션 초기화) 전송", BHNP_CODE_INIT in bhnp_peer.received_codes)

    # 상대(경비실기)가 콜백으로 BHNP 0x02(호출 시도)/0x08(통화 연결됨)에 이어
    # 실제 SIP INVITE를 보내옴.
    bhnp_peer.send_new(BHNP_CODE_CALLING)
    bhnp_peer.send_new(BHNP_CODE_CONNECTED)

    offer = sdp.build_offer_sdp(PEER_IP, 40060, self_id=PEER_ID)
    callback_invite = sip_msg.build_invite(
        call_id="test-outbound-callback-1", cseq=1,
        from_id=PEER_ID, from_ip=PEER_IP, from_port=PEER_PORT,
        to_id="01010905", to_ip=WALLPAD_IP, to_port=WALLPAD_PORT,
        sdp_body=offer,
    )
    sip_peer.send(callback_invite)

    trying = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 100)
    check("콜백 INVITE에 100 Trying 응답", trying.status_code == 100)
    ringing = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 180)
    check("이어서 180 Ringing 응답", ringing.status_code == 180)
    ok = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 200)
    check("벨 울림 대기 없이 곧바로 200 OK 자동 응답", ok.status_code == 200)
    check("200 OK의 to-tag는 '0' 고정 (실제 캡처 기준)", sip_msg.get_tag(ok.get("To")) == "0")

    ack = sip_msg.build_ack(callback_invite, ok, from_ip=PEER_IP, from_port=PEER_PORT, from_id=PEER_ID)
    sip_peer.send(ack)
    await asyncio.sleep(0.1)
    check("자동 응답 후 세션 상태 = connected",
          app.active_session is not None and app.active_session.state == "connected")

    app._on_door_open_button()
    await asyncio.sleep(0.1)
    check("통화 중 문열림 버튼 -> BHNP 0x07(문열림) 전송",
          BHNP_CODE_DOOR_OPEN in bhnp_peer.received_codes)

    app._on_hangup_button()
    bye = await sip_peer.recv_until(lambda m: m.is_request and m.method == "BYE")
    check("종료 버튼 누르면 상대에게 BYE 전송 (다이얼로그 뒤집기 형식)", bye.method == "BYE")
    check("BYE의 From = 콜백 INVITE의 To (뒤집힘)",
          sip_msg._extract_uri(bye.get("From")) == sip_msg._extract_uri(callback_invite.get("To")))
    check("BYE의 To = 콜백 INVITE의 From (뒤집힘)",
          sip_msg._extract_uri(bye.get("To")) == sip_msg._extract_uri(callback_invite.get("From")))
    sip_peer.send(sip_msg.build_response(bye, 200, "OK"))
    await asyncio.sleep(0.1)
    check("발신 통화 종료 후 활성 세션 없음", app.active_session is None)


async def scenario_cancel(app, sip_peer: FakePeerSip) -> None:
    print("\n--- 시나리오 3: 벨 울리는 중 상대가 취소(CANCEL) ---")
    offer = sdp.build_offer_sdp(PEER_IP, 40070, self_id=PEER_ID)
    invite = sip_msg.build_invite(
        call_id="test-cancel-1", cseq=1, from_id=PEER_ID, from_ip=PEER_IP, from_port=PEER_PORT,
        to_id="01010905", to_ip=WALLPAD_IP, to_port=WALLPAD_PORT, sdp_body=offer,
    )
    sip_peer.send(invite)
    await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 180)
    check("CANCEL 전 상태 = ringing",
          app.active_session is not None and app.active_session.state == "ringing")

    sip_peer.send(sip_msg.build_cancel(invite))
    cancel_ok = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 200)
    check("CANCEL에 200 OK 응답", cancel_ok.status_code == 200)
    terminated = await sip_peer.recv_until(lambda m: not m.is_request and m.status_code == 487)
    check("원래 INVITE에 487 Request Terminated 응답", terminated.status_code == 487)
    await asyncio.sleep(0.1)
    check("CANCEL 처리 후 활성 세션 없음", app.active_session is None)


async def scenario_door_open_from_peer(app, bhnp_peer: FakePeerBhnp) -> None:
    print("\n--- 시나리오 4: 경비실기 -> 세대 문열림 요청 감지 ---")
    door_open_events.clear()
    bhnp_peer.send_new(BHNP_CODE_DOOR_OPEN)
    await asyncio.sleep(0.2)
    check("경비실기가 보낸 문열림 요청(0x07) 감지", door_open_events == [PEER_IP])


async def run_all() -> bool:
    app = wallpad_ua.WallpadPhoneApp()
    await app.start()

    loop = asyncio.get_running_loop()
    _, sip_peer = await loop.create_datagram_endpoint(FakePeerSip, local_addr=(PEER_IP, PEER_PORT))
    _, bhnp_peer = await loop.create_datagram_endpoint(FakePeerBhnp, local_addr=(PEER_IP, BHNP_PORT))

    try:
        await scenario_inbound(app, sip_peer, bhnp_peer)
        await scenario_outbound(app, sip_peer, bhnp_peer)
        await scenario_cancel(app, sip_peer)
        await scenario_door_open_from_peer(app, bhnp_peer)
    except asyncio.TimeoutError as e:
        FAIL.append(f"타임아웃: {e}")
        print(f"  [FAIL] 예상한 메시지를 제 시간 안에 못 받음: {e}")

    print(f"\n=== 결과: {len(PASS)}개 통과, {len(FAIL)}개 실패 ===")
    if FAIL:
        print("실패 항목:", ", ".join(FAIL))
    return len(FAIL) == 0


if __name__ == "__main__":
    result = asyncio.run(run_all())
    if result:
        print("\n모든 시나리오 통과")
    sys.exit(0 if result else 1)
